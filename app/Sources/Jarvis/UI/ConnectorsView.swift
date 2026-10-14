import AppKit
import SwiftUI

extension Notification.Name {
    static let jarvisConnectorsChanged = Notification.Name("jarvisConnectorsChanged")
}

struct ConnectorInfo: Identifiable, Hashable {
    let id: String
    let name: String
    let enabled: Bool
    let status: String
    let error: String
    let tools: Int
    let auth: String
    let signedIn: Bool
    let url: String
    let command: String
    let description: String
    let tokenURL: String
    let tokenHint: String

    init(_ o: JSONObject) {
        id = o.str("id") ?? ""
        name = o.str("name") ?? id
        enabled = o.bool("enabled") ?? true
        status = o.str("status") ?? "off"
        error = o.str("error") ?? ""
        tools = o.int("tools") ?? 0
        auth = o.str("auth") ?? "none"
        signedIn = o.bool("signed_in") ?? false
        url = o.str("url") ?? ""
        command = o.str("command") ?? ""
        description = o.str("description") ?? ""
        tokenURL = o.str("token_url") ?? ""
        tokenHint = o.str("token_hint") ?? ""
    }

    var statusText: String {
        if !enabled { return "Off" }
        switch status {
        case "connected": return "\(tools) tool\(tools == 1 ? "" : "s")"
        case "connecting": return "Connecting…"
        case "needs_sign_in": return auth == "token" ? "Needs a token" : "Needs sign-in"
        case "error": return "Couldn't connect"
        default: return "Not connected"
        }
    }

    var statusColor: Color {
        if !enabled { return .secondary }
        switch status {
        case "connected": return .green
        case "connecting": return .yellow
        case "needs_sign_in": return .orange
        case "error": return .red
        default: return .secondary
        }
    }
}

struct CatalogEntry: Identifiable {
    let id: String
    let name: String
    let description: String
    let added: Bool
    let raw: JSONObject

    init(_ o: JSONObject) {
        raw = o
        id = o.str("id") ?? UUID().uuidString
        name = o.str("name") ?? id
        description = o.str("description") ?? ""
        added = o.bool("added") ?? false
    }
}

struct ConnectorToolInfo: Identifiable {
    let id: String
    let title: String
    let description: String
    let tier: String
}

final class ConnectorsModel: ObservableObject {
    static let addPane = "__add"

    @Published var connectors: [ConnectorInfo] = []
    @Published var catalog: [CatalogEntry] = []
    @Published var importable: [CatalogEntry] = []
    @Published var results: [CatalogEntry] = []
    @Published var tools: [ConnectorToolInfo] = []
    @Published var selected: String? = ConnectorsModel.addPane
    @Published var token = ""
    @Published var query = ""
    @Published var searching = false
    @Published var message = ""
    @Published var customName = ""
    @Published var customKind = 0
    @Published var customTarget = ""
    @Published var customAuth = "oauth"
    private var observer: NSObjectProtocol?

    init() {
        observer = NotificationCenter.default.addObserver(forName: .jarvisConnectorsChanged, object: nil, queue: .main) { [weak self] _ in
            self?.reload()
        }
    }

    var current: ConnectorInfo? { connectors.first { $0.id == selected } }

    func reload() {
        BrainProcess.shared.request("connectors.list", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            let list = (r["connectors"] as? [JSONObject] ?? []).map(ConnectorInfo.init)
            let cat = (r["catalog"] as? [JSONObject] ?? []).map(CatalogEntry.init)
            DispatchQueue.main.async {
                self.connectors = list
                self.catalog = cat
                if self.selected == nil || (self.selected != Self.addPane && !list.contains { $0.id == self.selected }) {
                    self.selected = list.first?.id ?? Self.addPane
                }
                self.loadTools()
            }
        }
        BrainProcess.shared.request("connectors.importable", [:]) { resp in
            let list = (((resp["result"] as? JSONObject)?["servers"] as? [JSONObject]) ?? []).map(CatalogEntry.init)
            DispatchQueue.main.async { self.importable = list }
        }
    }

    func select(_ id: String?) {
        selected = id
        token = ""
        message = ""
        tools = []
        loadTools()
    }

    func loadTools() {
        guard let c = current, c.status == "connected" else {
            tools = []
            return
        }
        BrainProcess.shared.request("connectors.tools", ["id": c.id]) { resp in
            let list = (((resp["result"] as? JSONObject)?["tools"] as? [JSONObject]) ?? []).map {
                ConnectorToolInfo(id: $0.str("name") ?? "", title: $0.str("title") ?? "", description: $0.str("description") ?? "",
                                  tier: $0.str("tier") ?? "")
            }
            DispatchQueue.main.async {
                if self.selected == c.id { self.tools = list }
            }
        }
    }

    private func call(_ method: String, _ params: JSONObject, then: ((JSONObject) -> Void)? = nil) {
        BrainProcess.shared.request(method, params) { resp in
            DispatchQueue.main.async {
                if let err = resp["error"] as? JSONObject {
                    self.message = err.str("message") ?? "Failed"
                } else {
                    then?(resp["result"] as? JSONObject ?? [:])
                }
                self.reload()
            }
        }
    }

    func add(_ entry: JSONObject) {
        call("connectors.add", ["entry": entry]) { r in
            if let id = r.str("id") { self.select(id) }
        }
    }

    func addCustom() {
        let name = customName.trimmingCharacters(in: .whitespaces)
        let target = customTarget.trimmingCharacters(in: .whitespaces)
        guard !target.isEmpty else { return }
        var entry: JSONObject = ["name": name.isEmpty ? (URL(string: target)?.host ?? target) : name]
        if customKind == 0 {
            entry["transport"] = target.hasSuffix("/sse") ? "sse" : "http"
            entry["url"] = target
            entry["auth"] = customAuth
        } else {
            let parts = target.split(separator: " ").map(String.init)
            entry["transport"] = "stdio"
            entry["command"] = parts.first ?? ""
            entry["args"] = Array(parts.dropFirst())
            entry["auth"] = "none"
        }
        customName = ""
        customTarget = ""
        add(entry)
    }

    func connect(_ id: String) {
        message = ""
        call("connectors.connect", ["id": id])
    }

    func cancel(_ id: String) { call("connectors.cancel", ["id": id]) }

    func toggle(_ id: String, _ on: Bool) { call("connectors.toggle", ["id": id, "enabled": on]) }

    func signOut(_ id: String) { call("connectors.sign_out", ["id": id]) }

    func remove(_ id: String) {
        call("connectors.remove", ["id": id]) { _ in self.selected = nil }
    }

    func saveToken(_ id: String) {
        let t = token
        token = ""
        call("connectors.set_token", ["id": id, "token": t]) { r in
            self.message = (r.bool("ok") ?? false) ? "Token saved to your Keychain. Connecting…" : "Couldn't save the token."
        }
    }

    func search() {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return }
        searching = true
        BrainProcess.shared.request("connectors.search", ["query": q]) { resp in
            let list = (((resp["result"] as? JSONObject)?["results"] as? [JSONObject]) ?? []).map(CatalogEntry.init)
            DispatchQueue.main.async {
                self.searching = false
                self.results = list
                if list.isEmpty { self.message = "No servers found for “\(q)”." }
            }
        }
    }
}

struct ConnectorsView: View {
    @ObservedObject var model: ConnectorsModel

    var body: some View {
        HSplitView {
            List(selection: Binding(get: { model.selected }, set: { model.select($0) })) {
                if !model.connectors.isEmpty {
                    Section("Your connectors") {
                        ForEach(model.connectors) { c in
                            HStack(spacing: 8) {
                                if c.status == "connecting" && c.enabled {
                                    ProgressView().controlSize(.mini).frame(width: 8, height: 8)
                                } else {
                                    Circle().fill(c.statusColor).frame(width: 8, height: 8)
                                }
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(c.name).font(.system(size: 12.5))
                                    Text(c.statusText).font(.system(size: 10)).foregroundStyle(.secondary)
                                }
                            }
                            .tag(c.id)
                        }
                    }
                }
                Label("Add connector…", systemImage: "plus.circle").tag(ConnectorsModel.addPane)
            }
            .frame(minWidth: 210, maxWidth: 240)
            if let c = model.current {
                detail(c)
            } else {
                addPane
            }
        }
        .onAppear { model.reload() }
    }

    private func detail(_ c: ConnectorInfo) -> some View {
        Form {
            Section {
                HStack {
                    Text(c.name).font(.title3.weight(.semibold))
                    Spacer()
                    Toggle("Enabled", isOn: Binding(get: { c.enabled }, set: { model.toggle(c.id, $0) }))
                        .toggleStyle(.switch).labelsHidden()
                }
                if !c.description.isEmpty { Text(c.description).foregroundStyle(.secondary) }
                LabeledContent("Status") {
                    HStack(spacing: 6) {
                        Circle().fill(c.statusColor).frame(width: 7, height: 7)
                        Text(c.status == "connected" ? "Connected · \(c.statusText)" : c.statusText)
                    }
                }
                if !c.error.isEmpty && c.status != "connected" {
                    Text(c.error).font(.caption).foregroundStyle(.orange).textSelection(.enabled)
                }
                LabeledContent("Server", value: c.url.isEmpty ? c.command : c.url).font(.caption).textSelection(.enabled)
            }
            Section {
                switch c.auth {
                case "oauth":
                    HStack {
                        Button(c.status == "connecting" ? "Open sign-in again" : (c.signedIn ? "Reconnect" : "Sign in with browser…")) {
                            model.connect(c.id)
                        }
                        .buttonStyle(.borderedProminent)
                        if c.status == "connecting" {
                            Button("Cancel") { model.cancel(c.id) }
                            ProgressView().controlSize(.small)
                        } else if c.signedIn {
                            Button("Sign out") { model.signOut(c.id) }
                        }
                    }
                    Text(c.status == "connecting" && !c.signedIn
                         ? "Finish signing in in your browser, then come back here."
                         : "Sign-in happens on \(c.name)'s own page in your browser. Jarvis keeps the sign-in on this Mac only.")
                        .font(.footnote).foregroundStyle(.secondary)
                case "token":
                    HStack {
                        SecureField(c.signedIn ? "Token saved — paste to replace" : (c.tokenHint.isEmpty ? "Access token" : c.tokenHint),
                                    text: $model.token)
                        Button("Save") { model.saveToken(c.id) }.disabled(model.token.isEmpty)
                    }
                    if !c.tokenURL.isEmpty, let url = URL(string: c.tokenURL) {
                        Link("Create a token ↗", destination: url).font(.callout)
                    }
                    Text("Tokens are stored in your macOS Keychain.").font(.footnote).foregroundStyle(.secondary)
                default:
                    HStack {
                        Button("Reconnect") { model.connect(c.id) }.disabled(c.status == "connecting")
                        if c.status == "connecting" { ProgressView().controlSize(.small) }
                    }
                }
                if !model.message.isEmpty { Text(model.message).font(.callout).foregroundStyle(.secondary) }
            }
            if !model.tools.isEmpty {
                Section("What Jarvis can do here (\(model.tools.count))") {
                    ForEach(model.tools) { t in
                        HStack(alignment: .top, spacing: 8) {
                            tierBadge(t.tier)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(t.title).font(.system(size: 12, weight: .medium))
                                if !t.description.isEmpty {
                                    Text(t.description).font(.system(size: 10.5)).foregroundStyle(.secondary).lineLimit(2)
                                }
                            }
                        }
                    }
                }
            }
            Section {
                Button("Remove connector", role: .destructive) { model.remove(c.id) }
            }
        }
        .formStyle(.grouped)
    }

    private func tierBadge(_ tier: String) -> some View {
        let (label, color): (String, Color) = switch tier {
        case "read": ("reads", .green)
        case "external": ("always asks", .red)
        default: ("asks first", .orange)
        }
        return Text(label)
            .font(.system(size: 9.5, weight: .semibold))
            .padding(.horizontal, 5).padding(.vertical, 1.5)
            .background(color.opacity(0.15), in: Capsule())
            .foregroundStyle(color)
            .frame(width: 72, alignment: .leading)
    }

    private func entryRow(_ e: CatalogEntry, action: String) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 1) {
                Text(e.name).font(.system(size: 12.5, weight: .medium))
                if !e.description.isEmpty {
                    Text(e.description).font(.system(size: 10.5)).foregroundStyle(.secondary).lineLimit(2)
                }
            }
            Spacer()
            if e.added {
                Text("Added").font(.caption).foregroundStyle(.secondary)
            } else {
                Button(action) { model.add(e.raw) }
            }
        }
    }

    private var addPane: some View {
        Form {
            Section {
                Text("Connect Jarvis directly to the apps you use. It then works with them through their official connectors instead of clicking around, and asks you before anything that changes data.")
                    .font(.callout).foregroundStyle(.secondary)
            }
            Section("Popular") {
                ForEach(model.catalog) { e in entryRow(e, action: "Add") }
            }
            if !model.importable.isEmpty {
                Section("From Claude Code on this Mac") {
                    ForEach(model.importable) { e in entryRow(e, action: "Import") }
                }
            }
            Section("Search the MCP Registry") {
                HStack {
                    TextField("Slack, Google Drive, Postgres…", text: $model.query).onSubmit { model.search() }
                    Button("Search") { model.search() }.disabled(model.searching)
                    if model.searching { ProgressView().controlSize(.small) }
                }
                ForEach(model.results) { e in entryRow(e, action: "Add") }
                Text("Registry servers are published by the community, not reviewed by Jarvis. A local one runs its code on your Mac, and a remote one sees what you ask it — add only ones you trust.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            Section("Custom server") {
                Picker("Type", selection: $model.customKind) {
                    Text("Remote URL").tag(0)
                    Text("Local command").tag(1)
                }
                .pickerStyle(.segmented)
                TextField("Name", text: $model.customName)
                TextField(model.customKind == 0 ? "https://example.com/mcp" : "npx -y @some/mcp-server", text: $model.customTarget)
                if model.customKind == 0 {
                    Picker("Sign-in", selection: $model.customAuth) {
                        Text("Browser sign-in").tag("oauth")
                        Text("Access token").tag("token")
                        Text("None").tag("none")
                    }
                }
                Button("Add server") { model.addCustom() }.disabled(model.customTarget.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            if !model.message.isEmpty {
                Text(model.message).font(.callout).foregroundStyle(.secondary)
            }
            Text("Connectors use the open Model Context Protocol (MCP), so they work with every AI provider you choose in Jarvis.")
                .font(.footnote).foregroundStyle(.secondary)
        }
        .formStyle(.grouped)
    }
}
