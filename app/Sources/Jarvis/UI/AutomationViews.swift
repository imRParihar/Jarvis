import AppKit
import SwiftUI

extension Notification.Name {
    static let jarvisRoutinesChanged = Notification.Name("jarvisRoutinesChanged")
}

struct SkillInfo: Identifiable {
    let id: String
    let description: String
    let uses: Int
    let path: String
    let created: String
    let lastUsed: String
}

final class SkillsModel: ObservableObject {
    @Published var skills: [SkillInfo] = []
    @Published var dir = ""

    func reload() {
        BrainProcess.shared.request("skills.list", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            let list = (r["skills"] as? [JSONObject] ?? []).map {
                SkillInfo(id: $0.str("name") ?? "", description: $0.str("description") ?? "", uses: $0.int("uses") ?? 0,
                          path: $0.str("path") ?? "", created: $0.str("created") ?? "", lastUsed: $0.str("last_used") ?? "")
            }
            DispatchQueue.main.async {
                self.skills = list
                self.dir = r.str("dir") ?? ""
            }
        }
    }

    func delete(_ name: String) {
        BrainProcess.shared.request("skills.delete", ["name": name]) { _ in DispatchQueue.main.async { self.reload() } }
    }

    func run(_ name: String) {
        AppState.shared.newSession()
        AppState.shared.input = "Use my \(name) skill"
        PanelController.shared.show(focus: true, captureContext: false)
    }
}

struct SkillsView: View {
    @ObservedObject var model: SkillsModel

    var body: some View {
        Form {
            Section {
                Text("Skills are procedures Jarvis has learned for your recurring tasks, so it can do them again quickly and the same way. After a task, click “Save as skill” in the panel — or just say “remember how to do this”.")
                    .font(.callout).foregroundStyle(.secondary)
            }
            if model.skills.isEmpty {
                Section { Text("No skills yet.").foregroundStyle(.secondary) }
            } else {
                Section("Your skills (\(model.skills.count))") {
                    ForEach(model.skills) { s in
                        HStack(alignment: .top) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(s.id).font(.system(size: 12.5, weight: .medium))
                                Text(s.description).font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(3)
                                Text("Used \(s.uses)× · created \(s.created)\(s.lastUsed.isEmpty ? "" : " · last used \(s.lastUsed)")")
                                    .font(.system(size: 10)).foregroundStyle(.tertiary)
                            }
                            Spacer()
                            Button("Run") { model.run(s.id) }
                            Button("Edit") { NSWorkspace.shared.open(URL(fileURLWithPath: s.path)) }
                            Button(role: .destructive) { confirmDelete(s.id) } label: { Image(systemName: "trash") }
                                .buttonStyle(.borderless)
                        }
                    }
                }
            }
            Section {
                Button("Open skills folder") {
                    let url = URL(fileURLWithPath: model.dir)
                    try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
                    NSWorkspace.shared.open(url)
                }
                Text("Skills use the standard SKILL.md format — you can edit them in any text editor or drop in skill folders from others.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
        .onAppear { model.reload() }
    }

    private func confirmDelete(_ name: String) {
        let a = NSAlert()
        a.messageText = "Delete the skill “\(name)”?"
        a.informativeText = "Jarvis will forget this procedure."
        a.addButton(withTitle: "Delete")
        a.addButton(withTitle: "Cancel")
        if a.runModal() == .alertFirstButtonReturn { model.delete(name) }
    }
}

struct RoutineInfo: Identifiable {
    let id: String
    let raw: JSONObject
    var name: String { raw.str("name") ?? "Routine" }
    var enabled: Bool { raw.bool("enabled") ?? true }
    var scheduleText: String { raw.str("schedule_text") ?? "" }
    var nextRun: String { raw.str("next_run") ?? "" }
    var lastRun: String { raw.str("last_run") ?? "" }
    var lastStatus: String { raw.str("last_status") ?? "" }
    var lastAnswer: String { raw.str("last_answer") ?? "" }
    var lastResult: String { raw.str("last_result") ?? "" }
    var quiet: Bool { raw.bool("quiet") ?? false }
}

struct RoutineDraft {
    var id: String?
    var name = ""
    var instruction = ""
    var kind = "daily"
    var time = RoutineDraft.clock(9, 0)
    var days: Set<Int> = Set(0..<7)
    var every = 60
    var useWindow = true
    var start = RoutineDraft.clock(9, 0)
    var end = RoutineDraft.clock(18, 0)
    var at = Date().addingTimeInterval(3600)
    var quiet = false
    var allowScreen = false
    var enabled = true
    var mode = "ai"
    var command = ""
    var check = ""
    var notify = "change"

    static let dayKeys = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

    static func clock(_ h: Int, _ m: Int) -> Date {
        Calendar.current.date(bySettingHour: h, minute: m, second: 0, of: Date()) ?? Date()
    }

    static func hm(_ d: Date) -> String {
        let c = Calendar.current.dateComponents([.hour, .minute], from: d)
        return String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
    }

    static func parseHM(_ s: String?) -> Date? {
        guard let s, case let parts = s.split(separator: ":"), parts.count >= 2, let h = Int(parts[0]), let m = Int(parts[1]) else { return nil }
        return clock(h, m)
    }

    init() {}

    init(_ o: JSONObject) {
        id = o.str("id")
        name = o.str("name") ?? ""
        instruction = o.str("instruction") ?? ""
        quiet = o.bool("quiet") ?? false
        allowScreen = o.bool("allow_screen") ?? false
        enabled = o.bool("enabled") ?? true
        mode = o.str("mode") ?? "ai"
        command = o.str("command") ?? ""
        check = o.str("check") ?? ""
        notify = o.str("notify") ?? "change"
        let s = o["schedule"] as? JSONObject ?? [:]
        kind = s.str("kind") ?? "daily"
        if let t = Self.parseHM(s.str("time")) { time = t }
        if let ds = s["days"] as? [String] {
            days = Set(ds.compactMap { Self.dayKeys.firstIndex(of: String($0.prefix(3)).lowercased()) })
        } else if let d = s.str("days") {
            days = d == "weekdays" ? Set(0..<5) : d == "weekends" ? [5, 6] : Set(0..<7)
        }
        if days.isEmpty { days = Set(0..<7) }
        every = s.int("every_minutes") ?? 60
        if let w = s["between"] as? [String], w.count == 2 {
            useWindow = true
            start = Self.parseHM(w[0]) ?? start
            end = Self.parseHM(w[1]) ?? end
        } else if kind == "interval" {
            useWindow = false
        }
        if let a = s.str("at") {
            let f = DateFormatter()
            f.dateFormat = "yyyy-MM-dd'T'HH:mm"
            at = ISO8601DateFormatter().date(from: a) ?? f.date(from: String(a.prefix(16))) ?? at
        }
    }

    var isEmpty: Bool {
        name.trimmingCharacters(in: .whitespaces).isEmpty
            || (mode == "command" ? command : instruction).trimmingCharacters(in: .whitespaces).isEmpty
    }

    var json: JSONObject {
        var sched: JSONObject = ["kind": kind]
        let dayList = Self.dayKeys.enumerated().filter { days.contains($0.offset) }.map { $0.element }
        switch kind {
        case "interval":
            sched["every_minutes"] = every
            sched["days"] = dayList
            if useWindow { sched["between"] = [Self.hm(start), Self.hm(end)] }
        case "once":
            let f = DateFormatter()
            f.dateFormat = "yyyy-MM-dd'T'HH:mm"
            sched["at"] = f.string(from: at)
        default:
            sched["time"] = Self.hm(time)
            sched["days"] = dayList
        }
        var o: JSONObject = ["name": name, "instruction": instruction, "schedule": sched, "quiet": quiet, "allow_screen": allowScreen,
                             "enabled": enabled, "mode": mode, "command": command, "check": check, "notify": notify]
        if let id { o["id"] = id }
        return o
    }
}

struct RoutinePreset: Identifiable {
    let id: String
    let name: String
    let blurb: String
    let make: () -> RoutineDraft
}

final class RoutinesModel: ObservableObject {
    static let newPane = "__new"

    @Published var routines: [RoutineInfo] = []
    @Published var selected: String? = RoutinesModel.newPane
    @Published var draft = RoutineDraft()
    @Published var message = ""
    @Published var paused = false
    @Published var runs: [JSONObject] = []
    private var observer: NSObjectProtocol?

    let presets: [RoutinePreset] = [
        RoutinePreset(id: "brief", name: "Morning brief", blurb: "Weekdays 9:00 — today's calendar, important unread mail, anything due") {
            var d = RoutineDraft()
            d.name = "Morning brief"
            d.instruction = "Give me a short morning brief: today's calendar events (Calendar app), important unread emails from the last 16 hours (Mail app, skip newsletters and promotions), reminders due today, and — if the Jira connector is connected — my open tickets that changed since yesterday. Keep it to a few bullet points."
            d.days = Set(0..<5)
            return d
        },
        RoutinePreset(id: "wrap", name: "End-of-day wrap-up", blurb: "Weekdays 18:00 — what I did today and what's left for tomorrow") {
            var d = RoutineDraft()
            d.name = "End-of-day wrap-up"
            d.instruction = "Summarize my day in a few bullets: meetings I had (Calendar), emails I sent, and git commits in ~/Documents/Workspace from today. Then list what's scheduled for tomorrow morning."
            d.time = RoutineDraft.clock(18, 0)
            d.days = Set(0..<5)
            return d
        },
        RoutinePreset(id: "watch", name: "Watch a web page", blurb: "Every 30 min — tell me when something on a page changes") {
            var d = RoutineDraft()
            d.name = "Watch a page"
            d.instruction = "Open https://example.com in a background browser tab, read it, and tell me if the part I care about changed: <describe what to watch, e.g. price, stock status, a new post>. Close the tab afterwards."
            d.kind = "interval"
            d.every = 30
            d.quiet = true
            return d
        },
    ]

    init() {
        observer = NotificationCenter.default.addObserver(forName: .jarvisRoutinesChanged, object: nil, queue: .main) { [weak self] _ in
            self?.reload()
        }
    }

    var current: RoutineInfo? { routines.first { $0.id == selected } }

    func reload() {
        BrainProcess.shared.request("routines.list", [:]) { resp in
            let result = resp["result"] as? JSONObject ?? [:]
            let list = ((result["routines"] as? [JSONObject]) ?? []).map { RoutineInfo(id: $0.str("id") ?? "", raw: $0) }
            DispatchQueue.main.async {
                self.paused = result.bool("paused") ?? false
                self.routines = list
                if let sel = self.selected, sel != Self.newPane, !list.contains(where: { $0.id == sel }) { self.select(Self.newPane) }
                if let sel = self.selected, sel != Self.newPane { self.loadRuns(sel) }
            }
        }
    }

    func select(_ id: String?) {
        selected = id ?? Self.newPane
        message = ""
        runs = []
        if let r = routines.first(where: { $0.id == selected }) {
            draft = RoutineDraft(r.raw)
            loadRuns(r.id)
        } else {
            draft = RoutineDraft()
        }
    }

    func usePreset(_ p: RoutinePreset) {
        draft = p.make()
        message = "Adjust it and click Create."
    }

    func save() {
        BrainProcess.shared.request("routines.save", ["routine": draft.json]) { resp in
            let r = (resp["result"] as? JSONObject)?["routine"] as? JSONObject
            DispatchQueue.main.async {
                if let r {
                    self.selected = r.str("id")
                    self.draft = RoutineDraft(r)
                    self.message = "Saved · \(r.str("schedule_text") ?? "")"
                } else {
                    self.message = ((resp["error"] as? JSONObject)?.str("message")) ?? "Couldn't save"
                }
                self.reload()
            }
        }
    }

    func loadRuns(_ id: String) {
        BrainProcess.shared.request("routines.runs", ["id": id, "limit": 10]) { resp in
            let list = ((resp["result"] as? JSONObject)?["runs"] as? [JSONObject]) ?? []
            DispatchQueue.main.async { if self.selected == id { self.runs = list } }
        }
    }

    static func outcome(_ status: String, _ answer: String) -> String {
        guard status == "completed" else { return status.isEmpty ? "—" : status }
        if answer == "NOTHING_NEW" { return "checked · nothing new" }
        let line = answer.split(separator: "\n").first.map(String.init) ?? ""
        return line.isEmpty ? "done" : line
    }

    func setPaused(_ on: Bool) {
        paused = on
        RoutinesModel.pauseAll(on) { stopped in
            self.message = on ? (stopped > 0 ? "Paused. Stopped \(stopped) running routine\(stopped == 1 ? "" : "s")." : "Paused. Routines won't run on schedule until you resume them.") : "Resumed."
        }
    }

    static func pauseAll(_ on: Bool, done: ((Int) -> Void)? = nil) {
        BrainProcess.shared.request("routines.pause_all", ["paused": on]) { resp in
            let stopped = (resp["result"] as? JSONObject)?.int("stopped") ?? 0
            DispatchQueue.main.async { done?(stopped) }
        }
    }

    func runNow(_ id: String) {
        BrainProcess.shared.request("routines.run", ["id": id]) { _ in
            DispatchQueue.main.async { self.message = "Running — watch the tray in the Jarvis panel." }
        }
    }

    func toggle(_ id: String, _ on: Bool) {
        BrainProcess.shared.request("routines.toggle", ["id": id, "enabled": on]) { _ in DispatchQueue.main.async { self.reload() } }
    }

    func delete(_ id: String) {
        BrainProcess.shared.request("routines.delete", ["id": id]) { _ in DispatchQueue.main.async { self.select(Self.newPane); self.reload() } }
    }
}

struct RoutinesView: View {
    @ObservedObject var model: RoutinesModel

    var body: some View {
        HSplitView {
            VStack(spacing: 0) {
            Toggle("Pause all routines", isOn: Binding(get: { model.paused }, set: { model.setPaused($0) }))
                .toggleStyle(.switch).controlSize(.small)
                .padding(.horizontal, 12).padding(.vertical, 8)
            if model.paused {
                Text("Nothing runs on schedule while paused. Run now still works.")
                    .font(.system(size: 10.5)).foregroundStyle(.orange)
                    .padding(.horizontal, 12).padding(.bottom, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            Divider()
            List(selection: Binding(get: { model.selected }, set: { model.select($0) })) {
                if !model.routines.isEmpty {
                    Section("Your routines") {
                        ForEach(model.routines) { r in
                            HStack(spacing: 8) {
                                Image(systemName: r.raw.bool("quiet") == true ? "eye" : "clock")
                                    .foregroundStyle(r.enabled ? Color.accentColor : .secondary)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(r.name).font(.system(size: 12.5))
                                    Text(!r.enabled ? "Off" : (model.paused ? "Paused · \(r.scheduleText)" : r.scheduleText)).font(.system(size: 10)).foregroundStyle(.secondary)
                                }
                            }
                            .tag(r.id)
                        }
                    }
                }
                Label("New routine…", systemImage: "plus.circle").tag(RoutinesModel.newPane)
            }
            }
            .frame(minWidth: 210, maxWidth: 240)
            editor
        }
        .onAppear { model.reload() }
    }

    private var editor: some View {
        Form {
            if model.draft.id == nil {
                Section("Start from") {
                    ForEach(model.presets) { p in
                        HStack {
                            VStack(alignment: .leading, spacing: 1) {
                                Text(p.name).font(.system(size: 12.5, weight: .medium))
                                Text(p.blurb).font(.system(size: 10.5)).foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button("Use") { model.usePreset(p) }
                        }
                    }
                }
            }
            Section(model.draft.id == nil ? "New routine" : "Routine") {
                TextField("Name", text: $model.draft.name)
                Picker("Runs", selection: $model.draft.mode) {
                    Text("Jarvis (AI)").tag("ai")
                    Text("A command").tag("command")
                }
                .pickerStyle(.segmented)
                if model.draft.mode == "command" {
                    TextField("Shell command", text: $model.draft.command)
                        .font(.system(size: 12, design: .monospaced))
                    Picker("Notify me", selection: $model.draft.notify) {
                        Text("When the output changes").tag("change")
                        Text("Every time").tag("always")
                        Text("Only if it fails").tag("failure")
                    }
                    Text("Runs without the AI, so it costs nothing.").font(.caption).foregroundStyle(.secondary)
                } else {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("What should Jarvis do each time?").font(.caption).foregroundStyle(.secondary)
                        TextEditor(text: $model.draft.instruction)
                            .font(.system(size: 12))
                            .frame(minHeight: 70, maxHeight: 110)
                            .scrollContentBackground(.hidden)
                            .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))
                    }
                    TextField("Only run when this command's output changes (optional)", text: $model.draft.check)
                        .font(.system(size: 12, design: .monospaced))
                }
                Picker("When", selection: $model.draft.kind) {
                    Text("Daily").tag("daily")
                    Text("Repeating").tag("interval")
                    Text("Once").tag("once")
                }
                .pickerStyle(.segmented)
                switch model.draft.kind {
                case "interval":
                    Stepper("Every \(model.draft.every) minutes", value: $model.draft.every, in: 5...1440, step: 5)
                    Toggle("Only between", isOn: $model.draft.useWindow)
                    if model.draft.useWindow {
                        HStack {
                            DatePicker("", selection: $model.draft.start, displayedComponents: .hourAndMinute).labelsHidden()
                            Text("and")
                            DatePicker("", selection: $model.draft.end, displayedComponents: .hourAndMinute).labelsHidden()
                        }
                    }
                    dayPicker
                case "once":
                    DatePicker("At", selection: $model.draft.at, in: Date()..., displayedComponents: [.date, .hourAndMinute])
                default:
                    DatePicker("At", selection: $model.draft.time, displayedComponents: .hourAndMinute)
                    dayPicker
                }
                if model.draft.mode != "command" {
                    Toggle("Only notify me when there's something new (watcher)", isOn: $model.draft.quiet)
                    Toggle("Allow screen control (it may take over the screen while you work)", isOn: $model.draft.allowScreen)
                }
            }
            Section {
                HStack {
                    Button(model.draft.id == nil ? "Create" : "Save") { model.save() }
                        .buttonStyle(.borderedProminent)
                        .disabled(model.draft.isEmpty)
                    if let id = model.draft.id {
                        Button("Run now") { model.runNow(id) }
                        Toggle("Enabled", isOn: Binding(get: { model.current?.enabled ?? true }, set: { model.toggle(id, $0) }))
                            .toggleStyle(.switch)
                        Spacer()
                        Button(role: .destructive) { model.delete(id) } label: { Image(systemName: "trash") }.buttonStyle(.borderless)
                    }
                }
                if !model.message.isEmpty { Text(model.message).font(.callout).foregroundStyle(.secondary) }
            }
            if let r = model.current {
                Section("Status") {
                    LabeledContent("Next run", value: pretty(r.nextRun, fallback: r.enabled ? "—" : "paused"))
                    LabeledContent("Last run", value: r.lastRun.isEmpty ? "never" : "\(pretty(r.lastRun, fallback: "")) · \(RoutinesModel.outcome(r.lastStatus, r.lastAnswer))")
                    if r.quiet, !r.lastResult.isEmpty {
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Later checks compare against").font(.caption).foregroundStyle(.secondary)
                            Text(r.lastResult).font(.system(size: 11)).textSelection(.enabled).lineLimit(8)
                        }
                    } else if !r.lastAnswer.isEmpty, r.lastAnswer != "NOTHING_NEW" {
                        Text(r.lastAnswer).font(.system(size: 11)).foregroundStyle(.secondary).textSelection(.enabled).lineLimit(8)
                    }
                }
                if !model.runs.isEmpty {
                    Section("Recent runs") {
                        ForEach(model.runs.indices, id: \.self) { i in
                            let run = model.runs[i]
                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                Text(run.str("when") ?? "").monospacedDigit().foregroundStyle(.secondary).frame(width: 74, alignment: .leading)
                                Text(RoutinesModel.outcome(run.str("status") ?? "", run.str("answer") ?? "")).lineLimit(2)
                                Spacer()
                                if let c = run.double("cost") { Text(String(format: "$%.4f", c)).monospacedDigit().foregroundStyle(.secondary) }
                                Button("Steps") { HistoryWindow.shared.show(session: run.str("session_id")) }.buttonStyle(.borderless)
                            }
                            .font(.system(size: 11))
                        }
                    }
                }
            }
            Text("Routines run while Jarvis is open (keep “Open Jarvis at login” on). Background runs don't take over your screen unless you allow it, and anything that needs your OK waits for you.")
                .font(.footnote).foregroundStyle(.secondary)
        }
        .formStyle(.grouped)
    }

    private var dayPicker: some View {
        HStack(spacing: 4) {
            ForEach(0..<7, id: \.self) { i in
                let on = model.draft.days.contains(i)
                Button(["M", "T", "W", "T", "F", "S", "S"][i]) {
                    if on { if model.draft.days.count > 1 { model.draft.days.remove(i) } } else { model.draft.days.insert(i) }
                }
                .buttonStyle(.plain)
                .frame(width: 26, height: 22)
                .background(on ? Color.accentColor.opacity(0.85) : Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 5))
                .foregroundStyle(on ? .white : .primary)
            }
        }
    }

    private func pretty(_ iso: String, fallback: String) -> String {
        guard !iso.isEmpty else { return fallback }
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        var d = f.date(from: iso)
        if d == nil {
            f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            d = f.date(from: iso)
        }
        guard let date = d else { return iso }
        let out = DateFormatter()
        out.doesRelativeDateFormatting = true
        out.dateStyle = .medium
        out.timeStyle = .short
        return out.string(from: date)
    }
}
