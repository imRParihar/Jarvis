import AppKit
import AVFoundation
import SwiftUI

struct ProviderInfo: Identifiable, Hashable {
    let id: String
    let name: String
    let needsKey: Bool
    var hasKey: Bool
    var baseURL: String
    let models: [String]
    let note: String
    let keyURL: String
    var model: String
    let selected: Bool
}

final class SettingsModel: ObservableObject {
    @Published var providers: [ProviderInfo] = []
    @Published var current = ""
    @Published var chosen: String?
    @Published var model = ""
    @Published var baseURL = ""
    @Published var key = ""
    @Published var fetched: [String] = []
    @Published var status = ""
    @Published var busy = false
    @Published var tab = 0
    let connectors = ConnectorsModel()
    let skills = SkillsModel()
    let routines = RoutinesModel()

    var chosenInfo: ProviderInfo? { providers.first { $0.id == chosen } }

    func reload() {
        BrainProcess.shared.request("providers.list", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            let list = (r["providers"] as? [JSONObject] ?? []).map {
                ProviderInfo(id: $0.str("id") ?? "", name: $0.str("name") ?? "", needsKey: $0.bool("needs_key") ?? false,
                             hasKey: $0.bool("has_key") ?? false, baseURL: $0.str("base_url") ?? "", models: $0["models"] as? [String] ?? [],
                             note: $0.str("note") ?? "", keyURL: $0.str("key_url") ?? "", model: $0.str("model") ?? "",
                             selected: $0.bool("selected") ?? false)
            }
            DispatchQueue.main.async {
                self.providers = list
                self.current = r.str("current") ?? ""
                if self.chosen == nil { self.pick(list.first(where: { $0.selected })?.id ?? list.first?.id) }
            }
        }
    }

    func pick(_ id: String?) {
        chosen = id
        guard let p = chosenInfo else { return }
        model = p.model.isEmpty ? (p.models.first ?? "") : p.model
        baseURL = p.baseURL
        key = ""
        fetched = p.models
        status = ""
        fetchModels()
    }

    func fetchModels() {
        guard let p = chosenInfo else { return }
        BrainProcess.shared.request("providers.models", ["provider": p.id, "base_url": baseURL]) { resp in
            let list = ((resp["result"] as? JSONObject)?["models"] as? [String]) ?? []
            DispatchQueue.main.async {
                if !list.isEmpty { self.fetched = list }
                if self.model.isEmpty, let first = list.first { self.model = first }
            }
        }
    }

    func saveKey() {
        guard let p = chosenInfo else { return }
        busy = true
        BrainProcess.shared.request("providers.set_key", ["provider": p.id, "key": key]) { resp in
            let ok = ((resp["result"] as? JSONObject)?.bool("ok")) ?? false
            DispatchQueue.main.async {
                self.busy = false
                self.key = ""
                self.status = ok ? "Key saved to your Keychain." : "Couldn't save the key."
                self.reload()
                self.fetchModels()
            }
        }
    }

    func use() {
        guard let p = chosenInfo else { return }
        busy = true
        status = "Switching…"
        var params: JSONObject = ["provider": p.id, "model": model]
        if !baseURL.isEmpty { params["base_url"] = baseURL }
        BrainProcess.shared.request("providers.select", params) { resp in
            DispatchQueue.main.async {
                self.busy = false
                if let err = resp["error"] as? JSONObject {
                    self.status = err.str("message") ?? "Failed"
                } else {
                    self.status = "Now using \((resp["result"] as? JSONObject)?.str("current") ?? p.name)."
                }
                self.reload()
            }
        }
    }

    func test() {
        busy = true
        status = "Testing…"
        BrainProcess.shared.request("providers.test", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            DispatchQueue.main.async {
                self.busy = false
                let ok = r.bool("ok") ?? false
                self.status = ok ? "✓ Works — replied “\(r.str("reply") ?? "")” in \(r.int("ms") ?? 0) ms" : "✗ \(r.str("reply") ?? "failed")"
            }
        }
    }
}

struct SettingsView: View {
    @ObservedObject var model: SettingsModel
    @ObservedObject var voice = VoiceController.shared
    @State private var voiceID = UserDefaults.standard.string(forKey: "voiceIdentifier") ?? ""
    @State private var rate = Double(UserDefaults.standard.object(forKey: "voiceRate") as? Float ?? 0.53)
    @State private var loginItem = LoginItem.enabled
    @State private var echo = VoiceEngine.echoCancelPreferred
    @State private var touchID = ApprovalGate.touchIDForHighRisk
    @State private var devAccess = HandsServer.developerAccess
    @State private var shellSandbox = false
    @State private var securityLevel = "standard"
    @State private var shotEdge = 1280
    @State private var spendLimit = ""
    @State private var spendNote = ""
    @State private var journalState = ""
    @State private var journalOK: Bool?
    @State private var traceOn = true
    @State private var traceDays = 14
    @State private var traceInfo = ""
    @State private var traceFolder = ""
    @State private var browserState = ""
    @State private var browserMessage = "Checking…"
    @State private var browserName = "Chrome"

    var body: some View {
        VStack(spacing: 0) {
            Picker("", selection: $model.tab) {
                Text("Model").tag(0)
                Text("Connectors").tag(1)
                Text("Skills").tag(2)
                Text("Routines").tag(3)
                Text("Voice").tag(4)
                Text("General").tag(5)
            }
            .pickerStyle(.segmented)
            .frame(width: 560)
            .padding(10)
            Divider()
            switch model.tab {
            case 0: modelTab
            case 1: ConnectorsView(model: model.connectors)
            case 2: SkillsView(model: model.skills)
            case 3: RoutinesView(model: model.routines)
            case 4: voiceTab
            default: generalTab
            }
        }
        .frame(width: 780, height: 580)
        .onAppear { model.reload() }
    }

    private var modelTab: some View {
        HSplitView {
            List(model.providers, selection: Binding(get: { model.chosen }, set: { model.pick($0) })) { p in
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(p.name).font(.system(size: 12.5, weight: p.selected ? .semibold : .regular))
                        if p.needsKey {
                            Text(p.hasKey ? "key saved" : "needs API key").font(.system(size: 10)).foregroundStyle(p.hasKey ? .green : .secondary)
                        }
                    }
                    Spacer()
                    if p.selected { Image(systemName: "checkmark").foregroundStyle(.cyan) }
                }
                .tag(p.id)
            }
            .frame(minWidth: 230, maxWidth: 260)
            if let p = model.chosenInfo {
                Form {
                    Section {
                        Text("Currently using: \(model.current)").font(.callout).foregroundStyle(.secondary)
                        if !p.note.isEmpty { Text(p.note).font(.callout) }
                    }
                    if ["ollama", "lmstudio", "custom"].contains(p.id) || !p.baseURL.isEmpty && p.id != "anthropic" && p.id != "claude_code" {
                        TextField("Base URL", text: $model.baseURL)
                    }
                    if p.needsKey || p.id == "custom" {
                        HStack {
                            SecureField(p.hasKey ? "API key saved — paste to replace" : "API key", text: $model.key)
                            Button("Save key") { model.saveKey() }.disabled(model.key.isEmpty || model.busy)
                        }
                        if !p.keyURL.isEmpty, let url = URL(string: p.keyURL) {
                            Link("Get a key ↗", destination: url).font(.callout)
                        }
                    }
                    HStack {
                        TextField("Model", text: $model.model)
                        Menu("Choose") {
                            ForEach(model.fetched, id: \.self) { m in Button(m) { model.model = m } }
                        }
                        .fixedSize()
                        Button(action: { model.fetchModels() }) { Image(systemName: "arrow.clockwise") }.help("Refresh model list")
                    }
                    HStack {
                        Button("Use this provider") { model.use() }
                            .buttonStyle(.borderedProminent)
                            .disabled(model.busy || (p.needsKey && !p.hasKey))
                        Button("Test") { model.test() }.disabled(model.busy)
                        if model.busy { ProgressView().controlSize(.small) }
                    }
                    if !model.status.isEmpty {
                        Text(model.status).font(.callout).foregroundStyle(model.status.hasPrefix("✗") ? .orange : .secondary).textSelection(.enabled)
                    }
                    Text("Keys are stored in your macOS Keychain. Screen control works best with Anthropic models; other providers use the same tools, and any model that accepts images can see the screen.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                .formStyle(.grouped)
            } else {
                Text("Select a provider").foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    private var voices: [AVSpeechSynthesisVoice] {
        AVSpeechSynthesisVoice.speechVoices()
            .filter { $0.language.hasPrefix("en") && !$0.voiceTraits.contains(.isNoveltyVoice) }
            .sorted { ($0.quality.rawValue, $0.name) > ($1.quality.rawValue, $1.name) }
    }

    private var voiceTab: some View {
        Form {
            Toggle("Voice (uses the microphone)", isOn: Binding(get: { voice.autoOn }, set: { on in
                voice.autoOn = on
                if !on { voice.stop() }
                StatusBar.shared.update()
            }))
            TextField("Name it answers to", text: Binding(get: { voice.name }, set: { voice.name = $0 }), prompt: Text("Jarvis"))
            Toggle("Always listen for “\(voice.name)” (hands-free)", isOn: Binding(get: { voice.alwaysWake }, set: { voice.alwaysWake = $0 }))
            VoiceIDRow()
            Toggle("Echo cancellation (turn off only while screen recording)", isOn: Binding(get: { echo }, set: { _ in
                StatusBar.shared.toggleEcho()
                echo = VoiceEngine.echoCancelPreferred
            }))
            Picker("Jarvis's voice", selection: $voiceID) {
                Text("Best available").tag("")
                ForEach(voices, id: \.identifier) { v in
                    Text("\(v.name) — \(v.language)\(v.quality == .premium ? " · Premium" : v.quality == .enhanced ? " · Enhanced" : "")").tag(v.identifier)
                }
            }
            .onChange(of: voiceID) { _, id in
                if id.isEmpty { UserDefaults.standard.removeObject(forKey: "voiceIdentifier") } else { UserDefaults.standard.set(id, forKey: "voiceIdentifier") }
            }
            HStack {
                Text("Speed")
                Slider(value: $rate, in: 0.4...0.62)
                    .onChange(of: rate) { _, r in UserDefaults.standard.set(Float(r), forKey: "voiceRate") }
                Button("Test voice") { VoiceEngine.shared.speak("Hi, I'm Jarvis. This is how I sound.") { _ in } }
            }
            Text("Want a more natural voice? Download a Premium voice in System Settings → Accessibility → Spoken Content → System Voice → Manage Voices, then pick it here.")
                .font(.footnote).foregroundStyle(.secondary)
        }
        .formStyle(.grouped)
    }

    private func checkBrowser() {
        browserState = ""
        BrainProcess.shared.request("browser.status", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            DispatchQueue.main.async {
                browserState = r.str("state") ?? "error"
                browserMessage = r.str("message") ?? ((resp["error"] as? JSONObject)?.str("message") ?? "")
                browserName = r.str("browser") ?? "Chrome"
            }
        }
    }

    private func loadSettings() {
        BrainProcess.shared.request("settings.get", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            DispatchQueue.main.async {
                shellSandbox = r.bool("shell_sandbox") ?? false
                securityLevel = r.str("security_level") ?? "standard"
                shotEdge = r.int("screenshot_max_edge") ?? 1280
                traceOn = r.bool("trace_llm") ?? true
                traceDays = r.int("trace_keep_days") ?? 14
                let limit = r.double("daily_spend_limit_usd") ?? 0
                spendLimit = limit > 0 ? String(format: "%g", limit) : ""
            }
        }
    }

    private func loadTraceInfo() {
        BrainProcess.shared.request("trace.info", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            DispatchQueue.main.async {
                let bytes = Int64(r.int("bytes") ?? 0)
                let n = r.int("traces") ?? 0
                traceInfo = "\(n) trace\(n == 1 ? "" : "s") · \(ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file))"
                traceFolder = r.str("folder") ?? ""
            }
        }
    }

    private func setSetting(_ key: String, _ value: Any, done: ((JSONObject) -> Void)? = nil) {
        BrainProcess.shared.request("settings.set", ["key": key, "value": value]) { resp in
            DispatchQueue.main.async { done?(resp) }
        }
    }

    private func saveSpendLimit() {
        let text = spendLimit.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "$", with: "")
        guard text.isEmpty || (Double(text) ?? -1) >= 0 else {
            spendNote = "Enter an amount in dollars, like 5, or leave it empty for no limit."
            return
        }
        let value = Double(text) ?? 0
        setSetting("daily_spend_limit_usd", value) { resp in
            let saved = (resp["result"] as? JSONObject)?.double("daily_spend_limit_usd")
            spendNote = saved == nil ? "Couldn't save the limit." : (value > 0 ? "Saved. Tasks pause for the day once providers report $\(String(format: "%g", value))." : "Saved. No daily limit.")
        }
    }

    private func verifyJournal() {
        journalOK = nil
        journalState = "Checking…"
        BrainProcess.shared.request("audit.verify", [:]) { resp in
            let r = resp["result"] as? JSONObject ?? [:]
            DispatchQueue.main.async {
                let ok = r.bool("ok") ?? false
                let entries = r.int("entries") ?? 0
                journalOK = resp["result"] != nil ? ok : false
                if resp["result"] == nil {
                    journalState = "Couldn't check the journal."
                } else if let at = r.str("broken_at") {
                    journalState = "Changed outside Jarvis around \(at)."
                } else if r.str("anchor") == "not found" {
                    journalState = "Entries were removed or rewritten."
                } else if entries == 0 {
                    journalState = "Nothing recorded yet."
                } else {
                    journalState = "Intact · \(entries) entries"
                }
            }
        }
    }

    private var generalTab: some View {
        Form {
            Toggle("Open Jarvis at login", isOn: Binding(get: { loginItem }, set: { on in
                LoginItem.set(on)
                loginItem = LoginItem.enabled
            }))
            LabeledContent("Shortcut", value: "\(StatusBar.shared.hotkeyLabel) — tap to open, hold to talk")
            Section("Security") {
                Picker("Protection level", selection: Binding(get: { securityLevel }, set: { v in
                    let apply = {
                        securityLevel = v
                        setSetting("security_level", v)
                    }
                    if v == "strict" || v == securityLevel { apply() } else { ApprovalGate.confirmOwner("lower Jarvis's protection level") { if $0 { apply() } } }
                })) {
                    Text("Standard").tag("standard")
                    Text("Strict").tag("strict")
                }
                .pickerStyle(.segmented)
                Text(securityLevel == "strict"
                     ? "Strict: shell commands run in a sandbox, anything Jarvis reads counts as untrusted, links that could carry data ask first, and sending, posting, buying or signing in needs Touch ID."
                     : "Standard: fewer prompts. Only web pages, connected services and downloaded files count as untrusted. Sending, posting, buying and signing in still ask every time. Jarvis never types passwords, hides secrets from the model, and other apps can't control it.")
                    .font(.footnote).foregroundStyle(.secondary)
                Toggle("Require Touch ID for high-risk actions (Strict level)", isOn: Binding(get: { touchID }, set: { on in
                    let apply = {
                        UserDefaults.standard.set(on, forKey: "touchIDForHighRisk")
                        touchID = on
                    }
                    if on { apply() } else { ApprovalGate.confirmOwner("stop asking for Touch ID on high-risk actions") { if $0 { apply() } } }
                }))
                .disabled(securityLevel != "strict")
                Toggle("Developer access: let other programs on this Mac control Jarvis", isOn: Binding(get: { devAccess }, set: { on in
                    let apply = {
                        HandsServer.current?.setDeveloperAccess(on)
                        devAccess = HandsServer.developerAccess
                    }
                    if !on { apply() } else { ApprovalGate.confirmOwner("let other programs on this Mac control Jarvis") { if $0 { apply() } } }
                }))
                Text("Leave developer access off unless you're testing or building Jarvis. When it's on, any program running as you can drive Jarvis with all of its permissions. It turns itself off when Jarvis quits.")
                    .font(.footnote).foregroundStyle(.secondary)
                Toggle("Run shell commands in a sandbox", isOn: Binding(get: { shellSandbox || securityLevel == "strict" }, set: { on in
                    shellSandbox = on
                    setSetting("shell_sandbox", on)
                }))
                .disabled(securityLevel == "strict")
                Text("Always on at the Strict level. Commands can't change shell startup files, login items, credential folders, browser profiles or Jarvis's own data, and can't read keys, cookies or password stores unless they name them. After Jarvis reads untrusted content, commands also lose network access and can't open apps or send Apple Events.")
                    .font(.footnote).foregroundStyle(.secondary)
                HStack {
                    Text("Daily spending limit")
                    Spacer()
                    Text("$")
                    TextField("none", text: $spendLimit)
                        .frame(width: 70).multilineTextAlignment(.trailing)
                        .onSubmit { saveSpendLimit() }
                    Button("Save") { saveSpendLimit() }
                }
                Text(spendNote.isEmpty ? "Counts the cost your provider reports for each task (Claude login and OpenRouter report it). When the limit is reached, new tasks and routines wait until tomorrow. With an Anthropic or OpenAI key, also set a limit in that provider's console." : spendNote)
                    .font(.footnote).foregroundStyle(.secondary)
                HStack {
                    Text("Activity journal")
                    Spacer()
                    if let ok = journalOK {
                        Image(systemName: ok ? "checkmark.seal.fill" : "exclamationmark.triangle.fill").foregroundStyle(ok ? .green : .orange)
                    }
                    Text(journalState).foregroundStyle(.secondary).lineLimit(2)
                    Button("Verify") { verifyJournal() }
                }
            }
            Section("Screen control") {
                Picker("Screenshot size", selection: Binding(get: { shotEdge }, set: { v in
                    shotEdge = v
                    setSetting("screenshot_max_edge", v)
                })) {
                    Text("Smaller (1024)").tag(1024)
                    Text("Balanced (1280)").tag(1280)
                    Text("Sharper (1512)").tag(1512)
                }
                Text("Larger screenshots cost more tokens, because the model is billed by image size, not file size. Jarvis zooms in before clicking small things; choose Sharper if you see misclicks.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            Section("Model traces") {
                Toggle("Record everything sent to and received from the model", isOn: Binding(get: { traceOn }, set: { on in
                    traceOn = on
                    setSetting("trace_llm", on) { _ in loadTraceInfo() }
                }))
                Stepper("Keep traces for \(traceDays) day\(traceDays == 1 ? "" : "s")", value: Binding(get: { traceDays }, set: { v in
                    traceDays = v
                    setSetting("trace_keep_days", v)
                }), in: 1...90)
                HStack {
                    Text(traceInfo).foregroundStyle(.secondary)
                    Spacer()
                    Button("Open folder") {
                        if !traceFolder.isEmpty {
                            try? FileManager.default.createDirectory(atPath: traceFolder, withIntermediateDirectories: true)
                            NSWorkspace.shared.open(URL(fileURLWithPath: traceFolder))
                        }
                    }
                    Button("Delete all") {
                        BrainProcess.shared.request("trace.clear", [:]) { _ in DispatchQueue.main.async { loadTraceInfo() } }
                    }
                }
                Text("Each command's trace holds the system prompt, tool definitions, every message, tool output and screenshot, and the model's replies, with the provider's token counts per call. Open a conversation's report from History → Trace. Traces can contain page text and screenshots; they stay on this Mac.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            Section("Web page control") {
                HStack(spacing: 6) {
                    Circle().fill(browserState == "on" ? Color.green : (browserState == "" ? Color.secondary : Color.orange)).frame(width: 7, height: 7)
                    Text(browserState == "on" ? "On in \(browserName)" : (browserState == "closed" ? "\(browserName) isn't open" : (browserState == "" ? "Checking…" : "Off")))
                    Spacer()
                    Button("Check again") { checkBrowser() }
                }
                if browserState == "off" {
                    Text("Lets Jarvis read and operate pages in your own \(browserName) (with your logins) without taking over the screen. Turn it on once: in \(browserName), choose View → Developer → Allow JavaScript from Apple Events.")
                        .font(.callout).foregroundStyle(.secondary)
                } else if browserState == "error" {
                    Text(browserMessage).font(.caption).foregroundStyle(.secondary)
                }
            }
            HStack {
                Button("Permissions…") { PermissionsWindow.shared.show() }
                Button("History & Memory…") { HistoryWindow.shared.show() }
                Button("Open logs folder") { NSWorkspace.shared.open(Paths.logs) }
                Button("Restart brain") { BrainProcess.shared.restart() }
            }
        }
        .formStyle(.grouped)
        .onAppear {
            checkBrowser()
            loadSettings()
            loadTraceInfo()
        }
    }
}

final class SettingsWindow {
    static let shared = SettingsWindow()
    private var window: NSWindow?
    private let model = SettingsModel()

    func show(tab: Int? = nil, connector: String? = nil) {
        if window == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 780, height: 580), styleMask: [.titled, .closable, .miniaturizable],
                             backing: .buffered, defer: false)
            w.title = "Jarvis Settings"
            w.isReleasedWhenClosed = false
            w.contentView = NSHostingView(rootView: SettingsView(model: model))
            w.center()
            window = w
        }
        if let tab { model.tab = tab }
        if let connector {
            model.tab = 1
            model.connectors.select(connector)
        }
        model.reload()
        model.connectors.reload()
        model.skills.reload()
        model.routines.reload()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }
}

struct VoiceIDRow: View {
    @ObservedObject var id = VoiceID.shared
    @ObservedObject var voice = VoiceController.shared

    var body: some View {
        HStack(alignment: .center) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Voice ID")
                Text(id.enrolled
                     ? "On — while other audio plays, only your voice counts. Your voiceprint stays on this Mac."
                     : "Off — while other audio plays, start with “\(voice.name)”. Set it up so only your voice counts.")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            Spacer()
            if id.enrolled { Button("Remove") { id.forget() } }
            Button(id.enrolled ? "Set up again…" : "Set up…") { voice.beginEnrollment() }
                .disabled(!voice.autoOn)
        }
        .sheet(isPresented: Binding(get: { voice.enrollment != nil }, set: { if !$0 { voice.endEnrollment() } })) {
            VoiceIDSetup()
        }
    }
}

struct VoiceIDSetup: View {
    @ObservedObject var voice = VoiceController.shared

    var body: some View {
        let e = voice.enrollment ?? .init()
        let lines = VoiceController.enrollLines
        VStack(alignment: .leading, spacing: 14) {
            Text("Set up voice ID").font(.title3.bold())
            Text("Read \(lines.count) short sentences so Jarvis learns your voice. It is stored only on this Mac.")
                .foregroundStyle(.secondary)
            ProgressView(value: Double(e.step), total: Double(lines.count))
            if e.step < lines.count && !e.finished && !e.failed {
                Text("“\(lines[e.step])”")
                    .font(.system(size: 18, weight: .medium))
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.vertical, 6)
            }
            HStack(spacing: 8) {
                Image(systemName: e.finished ? "checkmark.circle.fill" : e.failed ? "exclamationmark.triangle.fill" : "mic.fill")
                    .foregroundStyle(e.finished ? Color.green : e.failed ? Color.orange : Color.accentColor)
                Text(e.status).fixedSize(horizontal: false, vertical: true)
            }
            if !e.finished && !e.failed {
                ProgressView(value: Double(voice.level)).progressViewStyle(.linear).tint(.cyan)
            }
            HStack {
                Spacer()
                Button(e.finished || e.failed ? "Done" : "Cancel") { voice.endEnrollment() }
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(24)
        .frame(width: 460)
    }
}
