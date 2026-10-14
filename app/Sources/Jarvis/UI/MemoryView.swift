import AppKit
import SwiftUI

extension Notification.Name {
    static let jarvisMemoryChanged = Notification.Name("jarvisMemoryChanged")
}

struct MemoryFile {
    var kind: String
    var title: String
    var blurb: String
    var text: String
    var saved: String
    var size: Int
    var limit: Int
    var path: String

    var dirty: Bool { text != saved }
}

struct MemoryLogEntry: Identifiable {
    let id: Int
    let when: String
    let action: String
    let kind: String
    let text: String
    let old: String
    let source: String
    let usage: [String: Int]
    let cost: Double?

    var icon: String {
        switch action {
        case "added": return "plus.circle"
        case "updated": return "arrow.triangle.2.circlepath"
        case "removed": return "minus.circle"
        case "edited": return "pencil"
        default: return "brain"
        }
    }

    var color: Color {
        switch action {
        case "added": return .green
        case "removed": return .orange
        case "run": return .secondary
        default: return .accentColor
        }
    }

    var fileTitle: String { kind == "about_you" ? "About you" : (kind == "your_mac" ? "Your Mac" : "") }

    var usageLine: String? {
        guard action == "run" else { return nil }
        var parts: [String] = []
        if let cost { parts.append("$" + String(format: "%.4f", cost)) }
        for (key, label) in [("input", "input"), ("cache_write", "cache write"), ("cache_read", "cache read"), ("output", "output")] {
            if let v = usage[key], v > 0 { parts.append("\(label) \(v.formatted())") }
        }
        return parts.isEmpty ? nil : "Reported by the provider: " + parts.joined(separator: " · ")
    }
}

final class MemoryModel: ObservableObject {
    static let order = ["about_you", "your_mac"]

    @Published var files: [String: MemoryFile] = [:]
    @Published var learning = true
    @Published var log: [MemoryLogEntry] = []
    @Published var status = ""
    @Published var busy = false
    var notesDir = ""
    private var observer: NSObjectProtocol?

    init() {
        observer = NotificationCenter.default.addObserver(forName: .jarvisMemoryChanged, object: nil, queue: .main) { [weak self] _ in
            self?.reload()
        }
    }

    func reload() {
        BrainProcess.shared.request("memory.get", ["limit": 80]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            let raw = r["files"] as? [String: JSONObject] ?? [:]
            let entries = (r["log"] as? [JSONObject] ?? []).map { o -> MemoryLogEntry in
                let d = o["detail"] as? JSONObject ?? [:]
                return MemoryLogEntry(id: o.int("id") ?? 0, when: o.str("when") ?? "", action: o.str("action") ?? "", kind: o.str("kind") ?? "",
                                      text: o.str("text") ?? "", old: o.str("old") ?? "", source: d.str("source") ?? "",
                                      usage: (d["usage"] as? [String: Int]) ?? [:], cost: d["cost"] is NSNull ? nil : d.double("cost"))
            }
            DispatchQueue.main.async {
                for (kind, f) in raw {
                    let text = f.str("text") ?? ""
                    var next = MemoryFile(kind: kind, title: f.str("title") ?? kind, blurb: f.str("blurb") ?? "", text: text, saved: text,
                                          size: f.int("size") ?? 0, limit: f.int("limit") ?? 0, path: f.str("path") ?? "")
                    if let cur = self.files[kind], cur.dirty { next.text = cur.text }
                    self.files[kind] = next
                }
                self.learning = r.bool("learning") ?? true
                self.log = entries
                self.notesDir = r.str("notes_dir") ?? ""
            }
        }
    }

    func binding(_ kind: String) -> Binding<String> {
        Binding(get: { self.files[kind]?.text ?? "" }, set: { self.files[kind]?.text = $0 })
    }

    func save(_ kind: String) {
        guard let f = files[kind] else { return }
        BrainProcess.shared.request("memory.save", ["kind": kind, "text": f.text]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            DispatchQueue.main.async {
                self.files[kind]?.saved = f.text
                self.status = (r.bool("over") ?? false)
                    ? "\(f.title) is over its \(r.int("limit") ?? 0)-character limit. Jarvis will trim it when it next learns."
                    : "Saved \(f.title)."
                self.reload()
            }
        }
    }

    func revert(_ kind: String) {
        if let saved = files[kind]?.saved { files[kind]?.text = saved }
    }

    func setLearning(_ on: Bool) {
        learning = on
        BrainProcess.shared.request("memory.learning", ["enabled": on]) { _ in }
    }

    func learnNow() {
        busy = true
        status = "Learning from your latest conversation…"
        BrainProcess.shared.request("memory.learn_now", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            DispatchQueue.main.async {
                self.busy = false
                switch r.str("status") ?? "" {
                case "ok":
                    let n = (r["items"] as? [JSONObject])?.count ?? 0
                    self.status = n == 0 ? "Nothing new worth remembering." : "Learned \(n) thing\(n == 1 ? "" : "s")."
                case "nothing new": self.status = "No new conversations to learn from."
                case "failed": self.status = "Couldn't learn: \(r.str("error") ?? "unknown error")"
                default: self.status = ""
                }
                self.reload()
            }
        }
    }
}

struct MemoryView: View {
    @ObservedObject var model: MemoryModel

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Toggle("Learn from conversations automatically", isOn: Binding(get: { model.learning }, set: { model.setLearning($0) }))
                    .toggleStyle(.switch)
                Spacer()
                if model.busy { ProgressView().controlSize(.small) }
                Button("Learn from latest conversation") { model.learnNow() }.disabled(model.busy)
                Button("Open notes") {
                    if !model.notesDir.isEmpty { NSWorkspace.shared.open(URL(fileURLWithPath: model.notesDir)) }
                }
            }
            Text("Jarvis reads both files before every request. About two minutes after a conversation ends, it reviews what happened and updates them. It never saves secrets or anything taken from web pages, emails or documents. Edit freely: one fact per line.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if !model.status.isEmpty {
                Text(model.status).font(.callout).foregroundStyle(.secondary)
            }
            HStack(alignment: .top, spacing: 12) {
                ForEach(MemoryModel.order, id: \.self) { kind in
                    if let f = model.files[kind] { editor(f) }
                }
            }
            .frame(minHeight: 230, maxHeight: 300)
            Text("Recently learned").font(.headline)
            List(model.log) { e in logRow(e) }
                .frame(minHeight: 160)
        }
        .padding(14)
        .onAppear { model.reload() }
    }

    private func editor(_ f: MemoryFile) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(f.title).font(.headline)
                Spacer()
                Text("\(f.size.formatted()) / \(f.limit.formatted()) characters")
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(f.size > f.limit ? Color.orange : Color.secondary)
            }
            Text(f.blurb).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            TextEditor(text: model.binding(f.kind))
                .font(.system(size: 12, design: .monospaced))
                .scrollContentBackground(.hidden)
                .padding(6)
                .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
            HStack {
                if f.dirty { Text("Unsaved changes").font(.caption).foregroundStyle(.orange) }
                Spacer()
                Button("Revert") { model.revert(f.kind) }.disabled(!f.dirty)
                Button("Save") { model.save(f.kind) }.buttonStyle(.borderedProminent).disabled(!f.dirty)
            }
        }
        .frame(maxWidth: .infinity)
    }

    private func logRow(_ e: MemoryLogEntry) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: e.icon).foregroundStyle(e.color).frame(width: 16)
            VStack(alignment: .leading, spacing: 2) {
                switch e.action {
                case "run":
                    Text("Learning run · \(e.text)").font(.system(size: 12, weight: .medium))
                case "edited":
                    Text("You edited \(e.fileTitle)").font(.system(size: 12, weight: .medium))
                default:
                    Text(e.text).font(.system(size: 12)).textSelection(.enabled)
                    if !e.old.isEmpty {
                        Text("was: \(e.old)").font(.system(size: 10.5)).foregroundStyle(.secondary).textSelection(.enabled)
                    }
                }
                HStack(spacing: 6) {
                    if !e.fileTitle.isEmpty && e.action != "edited" { Text(e.fileTitle) }
                    if !e.source.isEmpty && e.source != "you" { Text("from “\(e.source)”").lineLimit(1) }
                }
                .font(.system(size: 10.5)).foregroundStyle(.secondary)
                if let u = e.usageLine {
                    Text(u).font(.system(size: 10, design: .monospaced)).foregroundStyle(.tertiary)
                }
            }
            Spacer()
            Text(e.when).font(.system(size: 10.5)).foregroundStyle(.tertiary)
        }
        .padding(.vertical, 2)
    }
}
