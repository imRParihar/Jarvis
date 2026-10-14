import AppKit
import SwiftUI

struct Conversation: Identifiable, Hashable {
    let id: String
    let title: String
    let when: String
    let turns: Int
    let lastAnswer: String
}

struct Turn: Identifiable {
    let id: String
    let text: String
    let status: String
    let answer: String
    let when: String
    let seconds: Double
    let steps: [JSONObject]
    let usage: [String: Int]
    let cost: Double?
    let methods: [String: Int]
    let model: String

    var usageLine: String? {
        guard usage.values.contains(where: { $0 > 0 }) || cost != nil else { return nil }
        var parts: [String] = []
        if let cost { parts.append("$" + String(format: "%.4f", cost)) }
        parts.append("input \((usage["input"] ?? 0).formatted())")
        parts.append("cache write \((usage["cache_write"] ?? 0).formatted())")
        parts.append("cache read \((usage["cache_read"] ?? 0).formatted())")
        parts.append("output \((usage["output"] ?? 0).formatted())")
        if let t = usage["turns"], t > 0 { parts.append("\(t) model turn\(t == 1 ? "" : "s")") }
        if let w = usage["web_searches"], w > 0 { parts.append("\(w) web search\(w == 1 ? "" : "es")") }
        return parts.joined(separator: " · ")
    }
}

final class HistoryModel: ObservableObject {
    @Published var tab = 0
    @Published var conversations: [Conversation] = []
    @Published var query = ""
    @Published var selected: Conversation?
    @Published var turns: [Turn] = []
    var pendingSession: String?

    func reload() {
        BrainProcess.shared.request("sessions.list", ["query": query, "limit": 200]) { resp in
            let rows = ((resp["result"] as? JSONObject)?["sessions"] as? [JSONObject]) ?? []
            let list = rows.map {
                Conversation(id: $0.str("id") ?? "", title: $0.str("title") ?? "", when: $0.str("when") ?? "", turns: $0.int("turns") ?? 0,
                             lastAnswer: $0.str("last_answer") ?? "")
            }
            DispatchQueue.main.async {
                self.conversations = list
                if let p = self.pendingSession {
                    self.pendingSession = nil
                    self.select(list.first(where: { $0.id == p }) ?? Conversation(id: p, title: "Routine run", when: "", turns: 1, lastAnswer: ""))
                }
            }
        }
    }

    func select(_ c: Conversation?) {
        selected = c
        turns = []
        guard let c else { return }
        BrainProcess.shared.request("sessions.turns", ["session_id": c.id]) { resp in
            let rows = ((resp["result"] as? JSONObject)?["turns"] as? [JSONObject]) ?? []
            let list = rows.map {
                Turn(id: $0.str("id") ?? UUID().uuidString, text: $0.str("text") ?? "", status: $0.str("status") ?? "",
                     answer: $0.str("answer") ?? "", when: $0.str("when") ?? "", seconds: $0.double("seconds") ?? 0,
                     steps: $0["step_list"] as? [JSONObject] ?? [], usage: ($0["usage"] as? [String: Int]) ?? [:],
                     cost: $0["cost"] is NSNull ? nil : $0.double("cost"), methods: ($0["methods"] as? [String: Int]) ?? [:],
                     model: $0.str("model") ?? "")
            }
            DispatchQueue.main.async { self.turns = list }
        }
    }

    func openTrace(session sessionID: String) {
        BrainProcess.shared.request("trace.report", ["session_id": sessionID]) { resp in
            DispatchQueue.main.async {
                if let path = (resp["result"] as? JSONObject)?.str("path") {
                    NSWorkspace.shared.open(URL(fileURLWithPath: path))
                } else {
                    let alert = NSAlert()
                    alert.messageText = "No trace for this conversation"
                    alert.informativeText = ((resp["error"] as? JSONObject)?.str("message")) ?? "The trace couldn't be opened."
                    alert.runModal()
                }
            }
        }
    }

    func continueSelected() {
        guard let c = selected else { return }
        AppState.shared.resume(sessionID: c.id, turns: turns.map { ($0.text, $0.answer, $0.status) })
        HistoryWindow.shared.close()
        PanelController.shared.show(focus: true, captureContext: true)
        VoiceController.shared.panelOpened()
    }

}

struct HistoryView: View {
    @ObservedObject var model: HistoryModel
    @StateObject private var memoryModel = MemoryModel()

    var body: some View {
        VStack(spacing: 0) {
            Picker("", selection: $model.tab) {
                Text("History").tag(0)
                Text("Memory").tag(1)
            }
            .pickerStyle(.segmented)
            .frame(width: 240)
            .padding(10)
            Divider()
            if model.tab == 0 { history } else { MemoryView(model: memoryModel) }
        }
        .frame(minWidth: 820, minHeight: 520)
        .onAppear { model.reload() }
    }

    private var history: some View {
        HSplitView {
            VStack(spacing: 0) {
                TextField("Search conversations…", text: $model.query)
                    .textFieldStyle(.roundedBorder)
                    .padding(8)
                    .onSubmit { model.reload() }
                List(model.conversations, selection: Binding(get: { model.selected }, set: { model.select($0) })) { c in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(c.title).lineLimit(1).font(.system(size: 12.5, weight: .medium))
                        Text("\(c.when) · \(c.turns) turn\(c.turns == 1 ? "" : "s")")
                            .font(.system(size: 10.5)).foregroundStyle(.secondary)
                        if !c.lastAnswer.isEmpty {
                            Text(c.lastAnswer).lineLimit(1).font(.system(size: 10.5)).foregroundStyle(.tertiary)
                        }
                    }
                    .tag(c)
                    .padding(.vertical, 2)
                }
            }
            .frame(minWidth: 300, idealWidth: 340)
            ScrollView {
                if let c = model.selected {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack(alignment: .top) {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(c.title).font(.title3.weight(.semibold)).textSelection(.enabled)
                                Text("\(c.when) · \(c.turns) turns").font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button {
                                model.openTrace(session: c.id)
                            } label: {
                                Label("Trace", systemImage: "waveform.path.ecg.rectangle")
                            }
                            .help("Open a report of everything sent to and received from the model in this conversation, command by command")
                            Button {
                                model.continueSelected()
                            } label: {
                                Label("Continue", systemImage: "arrow.uturn.forward")
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(AppState.shared.running)
                            .help("Reopen this conversation in Jarvis with its context")
                        }
                        ForEach(model.turns) { t in
                            VStack(alignment: .leading, spacing: 6) {
                                HStack(alignment: .top, spacing: 6) {
                                    Image(systemName: "chevron.right").font(.system(size: 10, weight: .bold)).foregroundStyle(.cyan).padding(.top, 3)
                                    Text(t.text).font(.system(size: 13, weight: .semibold)).textSelection(.enabled)
                                    Spacer()
                                    Text(t.when).font(.system(size: 10.5)).foregroundStyle(.tertiary)
                                }
                                if !t.answer.isEmpty {
                                    Text((try? AttributedString(markdown: t.answer, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(t.answer))
                                        .font(.system(size: 12.5))
                                        .textSelection(.enabled)
                                        .padding(9)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.05)))
                                }
                                if let line = t.usageLine {
                                    Text("\(t.model.isEmpty ? "Provider" : t.model) reported: \(line)")
                                        .font(.system(size: 10.5, design: .monospaced)).foregroundStyle(.secondary).textSelection(.enabled)
                                        .help("Exactly as reported by the model provider for this request — Jarvis doesn't estimate or adjust these numbers.")
                                }
                                if !t.methods.isEmpty {
                                    HStack(spacing: 4) {
                                        ForEach(t.methods.sorted { $0.value > $1.value }, id: \.key) { m in
                                            HStack(spacing: 2) {
                                                MethodTag(via: m.key)
                                                Text("×\(m.value)").font(.system(size: 9.5)).foregroundStyle(.secondary)
                                            }
                                        }
                                    }
                                }
                                if !t.steps.isEmpty {
                                    DisclosureGroup("\(t.steps.count) step\(t.steps.count == 1 ? "" : "s") · \(String(format: "%.1fs", t.seconds))") {
                                        ForEach(Array(t.steps.enumerated()), id: \.offset) { _, s in
                                            HStack(alignment: .top, spacing: 8) {
                                                Image(systemName: (s.bool("ok") ?? false) ? "checkmark.circle" : "xmark.circle")
                                                    .foregroundStyle((s.bool("ok") ?? false) ? .green : .red)
                                                VStack(alignment: .leading, spacing: 2) {
                                                    HStack(spacing: 6) {
                                                        Text(s.str("tool") ?? "").font(.system(size: 11, weight: .medium, design: .monospaced))
                                                        if let v = s.str("via"), !v.isEmpty { MethodTag(via: v) }
                                                    }
                                                    Text(s.str("summary") ?? "").font(.system(size: 10.5)).foregroundStyle(.secondary).textSelection(.enabled)
                                                }
                                                Spacer()
                                                if let d = s.str("decision"), d != "auto" {
                                                    Text(d).font(.system(size: 10, weight: .semibold)).foregroundStyle(.orange)
                                                }
                                            }
                                        }
                                    }
                                    .font(.system(size: 11))
                                    .foregroundStyle(.secondary)
                                }
                            }
                            Divider()
                        }
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    Text("Select a conversation").foregroundStyle(.secondary).padding(40)
                }
            }
        }
    }


}

final class HistoryWindow {
    static let shared = HistoryWindow()
    private var window: NSWindow?
    private let model = HistoryModel()

    func show(tab: Int? = nil, session: String? = nil) {
        if let tab { model.tab = tab }
        if let session {
            model.tab = 0
            model.pendingSession = session
        }
        if window == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 900, height: 600), styleMask: [.titled, .closable, .resizable, .miniaturizable],
                             backing: .buffered, defer: false)
            w.title = "Jarvis — History & Memory"
            w.isReleasedWhenClosed = false
            w.contentView = NSHostingView(rootView: HistoryView(model: model))
            w.center()
            window = w
        }
        model.reload()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func close() {
        window?.orderOut(nil)
    }
}
