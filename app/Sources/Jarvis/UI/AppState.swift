import AppKit
import SwiftUI

enum ItemKind { case user, narration, step, answer, error, info }
enum ItemStatus { case none, running, ok, failed, denied }

struct TimelineItem: Identifiable, Equatable {
    let id: String
    var kind: ItemKind
    var title: String
    var detail: String = ""
    var icon: String = ""
    var status: ItemStatus = .none
    var ms: Int?
    var via: String = ""
}

struct ApprovalRequest: Identifiable {
    let id: String
    let title: String
    let detail: String
    let risk: String
    let allowAlways: Bool
    var touchID = false
    var allowTask = false
    var taskID: String? = nil
    let reply: (String) -> Void
    var shown = Date()
}

struct QuestionRequest: Identifiable {
    let id: String
    let question: String
    let reply: (String) -> Void
}

struct ContextChip: Equatable {
    var app: String
    var bundleID: String
    var detail: String
    var selected: String?
    var raw: [String: String]
    var files: [String]

    static func from(_ ctx: JSONObject) -> ContextChip? {
        guard let app = ctx.str("app"), !app.isEmpty else { return nil }
        var detail = ctx.str("url") ?? ctx.str("window") ?? ""
        if detail == app { detail = "" }
        var files = ctx["finder_selection"] as? [String] ?? []
        if let folder = ctx.str("finder_folder") {
            detail = (folder as NSString).abbreviatingWithTildeInPath
            if !files.isEmpty { detail += " · \(files.count) selected" }
        }
        if files.count > 50 { files = Array(files.prefix(50)) }
        var raw: [String: String] = [:]
        for (k, v) in ctx {
            if let s = v as? String { raw[k] = s }
        }
        return ContextChip(app: app, bundleID: ctx.str("bundle_id") ?? "", detail: detail, selected: ctx.str("selected_text"), raw: raw, files: files)
    }

    var payload: JSONObject {
        var d: JSONObject = raw
        if !files.isEmpty { d["finder_selection"] = files }
        return d
    }
}

struct ConversationSnapshot {
    var id: String
    var items: [TimelineItem] = []
    var running = false
    var taskID: String?
    var footer = ""
    var lastAnswer = ""
    var unread = false
    var updated = Date()

    var title: String {
        items.first(where: { $0.kind == .user })?.title ?? "New conversation"
    }
}

struct TrayItem: Identifiable, Equatable {
    let id: String
    let title: String
    let running: Bool
    let unread: Bool
}

final class AppState: ObservableObject {
    static let shared = AppState()

    @Published var input = ""
    @Published var chip: ContextChip?
    @Published var useContext = true
    @Published var running = false
    @Published var items: [TimelineItem] = []
    @Published var approval: ApprovalRequest?
    @Published var question: QuestionRequest?
    @Published var brainReady = false
    @Published var brainMessage = "Starting brain…"
    @Published var footer = ""
    @Published var focusTick = 0
    @Published var model = ""
    @Published var tray: [TrayItem] = []

    var sessionID = UUID().uuidString
    var taskID: String?
    var history: [String] = []
    var lastActivity = Date()
    var lastAnswer = ""
    private var parked: [String: ConversationSnapshot] = [:]
    private var taskSession: [String: String] = [:]
    private var waiting: [ApprovalRequest] = []

    func ask(_ a: ApprovalRequest) {
        if approval == nil { present(a) } else { waiting.append(a) }
    }

    func answered(_ id: String) {
        waiting.removeAll { $0.id == id }
        guard approval?.id == id else { return }
        approval = nil
        showNextApproval()
    }

    private func present(_ a: ApprovalRequest) {
        focusTask(a.taskID)
        var a = a
        a.shown = Date()
        approval = a
    }

    private func showNextApproval() {
        guard approval == nil, !waiting.isEmpty else { return }
        let next = waiting.removeFirst()
        present(next)
        PanelController.shared.show(focus: !VoiceController.shared.isActive, captureContext: false)
        if VoiceController.shared.isActive { VoiceController.shared.approvalRequested(title: next.title) }
    }

    private func holdApproval() {
        if let a = approval { waiting.insert(a, at: 0) }
        approval = nil
    }

    private func approvalForCurrent() {
        guard approval == nil, let tid = taskID, let i = waiting.firstIndex(where: { $0.taskID == tid }) else { return }
        var a = waiting.remove(at: i)
        a.shown = Date()
        approval = a
    }

    private func dropApprovals(of tid: String?) {
        guard let tid else { return }
        waiting.removeAll { $0.taskID == tid }
    }

    var anyRunning: Bool { running || parked.values.contains { $0.running } }

    private func snapshot() -> ConversationSnapshot {
        ConversationSnapshot(id: sessionID, items: items, running: running, taskID: taskID, footer: footer, lastAnswer: lastAnswer)
    }

    private func load(_ s: ConversationSnapshot) {
        sessionID = s.id
        items = s.items
        running = s.running
        taskID = s.taskID
        footer = s.footer
        lastAnswer = s.lastAnswer
    }

    private func refreshTray() {
        tray = parked.values
            .filter { $0.running || $0.unread }
            .sorted { $0.updated > $1.updated }
            .map { TrayItem(id: $0.id, title: $0.title, running: $0.running, unread: $0.unread) }
        StatusBar.shared.update()
    }

    private func parkCurrent() {
        guard running || !items.isEmpty else { return }
        var s = snapshot()
        s.updated = Date()
        s.unread = false
        if running { parked[s.id] = s } else if s.unread { parked[s.id] = s }
    }

    func switchTo(_ id: String) {
        guard id != sessionID, var target = parked.removeValue(forKey: id) else { return }
        holdApproval()
        question = nil
        parkCurrent()
        target.unread = false
        load(target)
        approvalForCurrent()
        footer = target.running ? "" : target.footer
        lastActivity = Date()
        refreshTray()
    }

    func focusTask(_ taskID: String?) {
        guard let tid = taskID, let sid = taskSession[tid], sid != sessionID else { return }
        switchTo(sid)
    }

    func resume(sessionID: String, turns: [(String, String, String)]) {
        guard sessionID != self.sessionID || !running else { return }
        if let parkedOne = parked[sessionID], parkedOne.running {
            switchTo(sessionID)
            return
        }
        parked.removeValue(forKey: sessionID)
        parkCurrent()
        var s = ConversationSnapshot(id: sessionID)
        for (i, t) in turns.enumerated() {
            s.items.append(TimelineItem(id: "r-u-\(i)", kind: .user, title: t.0))
            if !t.1.isEmpty {
                s.items.append(TimelineItem(id: "r-a-\(i)", kind: t.2 == "completed" || t.2 == "stopped" ? .answer : .error, title: t.1))
            }
        }
        s.footer = "Continuing an earlier conversation"
        load(s)
        holdApproval()
        question = nil
        lastActivity = Date()
        refreshTray()
    }

    func newSession() {
        parkCurrent()
        holdApproval()
        load(ConversationSnapshot(id: UUID().uuidString))
        question = nil
        refreshTray()
    }

    func submit(viaVoice: Bool = false) {
        let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !running else { return }
        if Date().timeIntervalSince(lastActivity) > 15 * 60 && !items.isEmpty { newSession() }
        lastActivity = Date()
        history.append(text)
        input = ""
        let tid = UUID().uuidString
        taskID = tid
        taskSession[tid] = sessionID
        running = true
        footer = ""
        items.append(TimelineItem(id: "u-\(tid)", kind: .user, title: text))
        StatusBar.shared.update()
        lastAnswer = ""
        var params: JSONObject = ["task_id": tid, "session_id": sessionID, "text": text]
        var ctx: JSONObject = (useContext ? chip?.payload : nil) ?? [:]
        if viaVoice {
            ctx["voice"] = true
            VoiceController.shared.voiceTaskStarted(tid)
        }
        if !ctx.isEmpty { params["context"] = ctx }
        BrainProcess.shared.request("task.run", params) { [weak self] resp in
            if let err = resp["error"] as? JSONObject {
                DispatchQueue.main.async {
                    self?.handleEvent(["type": "error", "task_id": tid, "text": err.str("message") ?? "Brain error"])
                    self?.handleEvent(["type": "done", "task_id": tid, "status": "failed"])
                }
            }
        }
    }

    var canSaveSkill: Bool {
        !running && items.last?.kind == .answer && items.filter { $0.kind == .step && $0.status == .ok }.count >= 2
    }

    func saveAsSkill() {
        guard canSaveSkill else { return }
        input = "Save what you just did as a reusable skill so you can do it faster next time. Generalize the parts that will change."
        submit()
    }

    func adoptBackground(taskID: String, sessionID sid: String, title: String) {
        var s = ConversationSnapshot(id: sid)
        s.items.append(TimelineItem(id: "u-\(taskID)", kind: .user, title: "⏰ \(title)"))
        s.running = true
        s.taskID = taskID
        taskSession[taskID] = sid
        parked[sid] = s
        refreshTray()
    }

    func addAlert(sessionID sid: String, title: String, text: String) {
        var s = ConversationSnapshot(id: sid)
        s.items.append(TimelineItem(id: "u-\(sid)", kind: .user, title: "👁 \(title)"))
        s.items.append(TimelineItem(id: "a-\(sid)", kind: .answer, title: text))
        s.lastAnswer = text
        s.unread = true
        s.footer = "Routine alert"
        parked[sid] = s
        refreshTray()
        Notifier.shared.post(title: title, body: VoiceController.plain(text), sessionID: sid)
    }

    func noteLearned(_ p: JSONObject) {
        let learned = p["items"] as? [JSONObject] ?? []
        guard !learned.isEmpty, let sid = p.str("session_id") else { return }
        let parts = learned.map { i -> String in
            let verb = ["add": "Remembered", "replace": "Updated", "remove": "Forgot", "skill_create": "Learned a new skill",
                        "skill_update": "Improved the skill"][i.str("op") ?? ""] ?? "Noted"
            return "\(verb): \(i.str("text") ?? "")"
        }
        let item = TimelineItem(id: UUID().uuidString, kind: .info, title: "Memory · " + parts.joined(separator: " · "))
        if sid == sessionID {
            items.append(item)
        } else if var p = parked[sid] {
            p.items.append(item)
            parked[sid] = p
        }
    }

    func cancel(reason: String = "Stopped by you") {
        guard running, let tid = taskID else { return }
        BrainProcess.shared.request("task.cancel", ["task_id": tid, "reason": reason]) { _ in }
        let current = approval
        approval = nil
        question = nil
        for w in waiting where w.taskID == tid { w.reply("deny") }
        dropApprovals(of: tid)
        current?.reply("deny")
    }

    func cancelAll(reason: String) {
        cancel(reason: reason)
        let rest = waiting
        waiting.removeAll()
        for w in rest { w.reply("deny") }
        for s in parked.values where s.running {
            if let tid = s.taskID { BrainProcess.shared.request("task.cancel", ["task_id": tid, "reason": reason]) { _ in } }
        }
    }

    private static func apply(_ e: JSONObject, to s: inout ConversationSnapshot) {
        guard let type = e.str("type") else { return }
        s.updated = Date()
        switch type {
        case "narration":
            let text = e.str("text") ?? ""
            if e.bool("delta") == true, let last = s.items.last, last.kind == .narration, last.status == .running {
                s.items[s.items.count - 1].title += text
            } else {
                s.items.append(TimelineItem(id: e.str("id") ?? UUID().uuidString, kind: .narration, title: text, status: e.bool("delta") == true ? .running : .none))
            }
        case "narration.end":
            if let idx = s.items.lastIndex(where: { $0.kind == .narration && $0.status == .running }) {
                s.items[idx].status = .none
                if s.items[idx].title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { s.items.remove(at: idx) }
            }
        case "step.start":
            s.items.append(TimelineItem(
                id: e.str("step_id") ?? UUID().uuidString, kind: .step,
                title: e.str("title") ?? "", detail: e.str("detail") ?? "", icon: e.str("icon") ?? "gearshape", status: .running,
                via: e.str("via") ?? ""
            ))
        case "step.end":
            if let sid = e.str("step_id"), let idx = s.items.lastIndex(where: { $0.id == sid }) {
                let st = e.str("status") ?? ((e.bool("ok") ?? true) ? "ok" : "failed")
                s.items[idx].status = st == "ok" ? .ok : (st == "denied" ? .denied : .failed)
                s.items[idx].ms = e.int("ms")
                if let v = e.str("via"), !v.isEmpty { s.items[idx].via = v }
                if let d = e.str("summary"), !d.isEmpty { s.items[idx].detail = d }
            }
        case "answer":
            while let last = s.items.last, last.kind == .narration { s.items.removeLast() }
            s.lastAnswer = e.str("text") ?? ""
            s.items.append(TimelineItem(id: UUID().uuidString, kind: .answer, title: s.lastAnswer))
        case "error":
            s.lastAnswer = e.str("text") ?? "Error"
            s.items.append(TimelineItem(id: UUID().uuidString, kind: .error, title: s.lastAnswer))
        case "info":
            s.items.append(TimelineItem(id: UUID().uuidString, kind: .info, title: e.str("text") ?? ""))
        case "plan":
            let pid = e.str("plan_id") ?? "plan"
            if let idx = s.items.lastIndex(where: { $0.id == pid }) {
                s.items[idx].title = e.str("text") ?? ""
            } else {
                s.items.append(TimelineItem(id: pid, kind: .info, title: e.str("text") ?? ""))
            }
        case "done":
            s.running = false
            s.footer = e.str("footer") ?? ""
            for i in s.items.indices where s.items[i].status == .running {
                s.items[i].status = s.items[i].kind == .narration ? .none : .failed
            }
        default:
            break
        }
    }

    func handleEvent(_ e: JSONObject) {
        guard let type = e.str("type") else { return }
        let tid = e.str("task_id")
        let sid = tid.flatMap { taskSession[$0] } ?? sessionID
        if sid != sessionID, var p = parked[sid] {
            Self.apply(e, to: &p)
            if type == "done" {
                dropApprovals(of: tid)
                VoiceController.shared.backgroundFinished(taskID: tid, title: p.title, answer: p.lastAnswer)
                p.unread = true
                Notifier.shared.post(title: "Jarvis finished: \(p.title)", body: VoiceController.plain(p.lastAnswer), sessionID: sid)
                if let t = tid { taskSession.removeValue(forKey: t) }
                if !anyRunning { Driving.end() }
            }
            parked[sid] = p
            refreshTray()
            return
        }
        guard tid == nil || tid == taskID else { return }
        lastActivity = Date()
        var s = snapshot()
        Self.apply(e, to: &s)
        load(s)
        if type == "narration" || type == "step.start" { VoiceController.shared.taskEvent(type, e, taskID: tid) }
        switch type {
        case "step.start":
            Driving.setLabel(e.str("title") ?? "")
        case "done":
            dropApprovals(of: tid)
            approval = nil
            question = nil
            showNextApproval()
            if let t = tid { taskSession.removeValue(forKey: t) }
            if !anyRunning { Driving.end() }
            PanelController.shared.restoreAfterTask()
            StatusBar.shared.update()
            VoiceController.shared.taskFinished(answer: lastAnswer, status: e.str("status") ?? "completed",
                                                unheard: e["unheard"] as? [String] ?? [])
            if !PanelController.shared.isVisible {
                Notifier.shared.post(title: "Jarvis finished: \(snapshot().title)", body: VoiceController.plain(lastAnswer), sessionID: sessionID)
            }
        default:
            break
        }
    }

    func handleBrainStatus(_ p: JSONObject) {
        brainReady = p.bool("ready") ?? false
        brainMessage = p.str("message") ?? ""
        model = p.str("model") ?? model
    }
}
