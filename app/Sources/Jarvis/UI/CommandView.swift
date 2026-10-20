import AppKit
import SwiftUI

private struct HeightKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

private struct TimelineHeightKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

struct VisualEffect: NSViewRepresentable {
    func makeNSView(context: NSViewRepresentableContext<VisualEffect>) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        return v
    }
    func updateNSView(_ nsView: NSVisualEffectView, context: NSViewRepresentableContext<VisualEffect>) {}
}

struct VoiceBars: View {
    var level: Float
    var speaking: Bool

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30.0)) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate
            HStack(spacing: 2.5) {
                ForEach(0..<4, id: \.self) { i in
                    Capsule()
                        .fill(Color.white)
                        .frame(width: 3, height: height(i, t))
                }
            }
            .frame(width: 20, height: 16)
        }
    }

    private func height(_ i: Int, _ t: Double) -> CGFloat {
        let weights: [Double] = [0.55, 1.0, 0.8, 0.45]
        let wobble = (sin(t * 9 + Double(i) * 1.7) + 1) / 2
        let base: Double = speaking ? 0.3 + 0.6 * wobble : Double(level) * (0.75 + 0.25 * wobble)
        return CGFloat(max(3, min(16, 3 + 13 * base * weights[i])))
    }
}

struct CommandView: View {
    @EnvironmentObject var state: AppState
    @ObservedObject var voice = VoiceController.shared
    @FocusState private var inputFocused: Bool
    @State private var timelineHeight: CGFloat = 0
    @State private var answerText = ""

    var body: some View {
        VStack(spacing: 0) {
            inputRow
            if !voice.hint.isEmpty {
                HStack(spacing: 6) {
                    if case .failed = voice.state {
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).font(.system(size: 10))
                    } else {
                        Circle().fill(voice.isActive ? Color.cyan : Color.secondary).frame(width: 5, height: 5)
                    }
                    Text(voice.hint).font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(2)
                    Spacer()
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 8)
                .padding(.top, -6)
            }
            if state.useContext, let chip = state.chip, !state.running || state.items.isEmpty {
                contextRow(chip)
            }
            if !state.items.isEmpty {
                Divider().opacity(0.4)
                timeline
            }
            if let a = state.approval {
                Divider().opacity(0.4)
                approvalCard(a)
            }
            if let q = state.question {
                Divider().opacity(0.4)
                questionCard(q)
            }
            if !state.tray.isEmpty {
                trayRow
            }
            if !state.brainReady || !state.footer.isEmpty {
                footerRow
            }
        }
        .frame(width: PanelController.width)
        .fixedSize(horizontal: false, vertical: true)
        .background(VisualEffect())
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(Color.white.opacity(0.10), lineWidth: 1))
        .background(GeometryReader { g in Color.clear.preference(key: HeightKey.self, value: g.size.height) })
        .onPreferenceChange(HeightKey.self) { h in PanelController.shared.setHeight(h) }
        .onChange(of: state.focusTick) {
            if state.approval == nil && state.question == nil { inputFocused = true }
        }
        .onChange(of: state.approval?.id) { _, id in if id != nil { inputFocused = false } }
        .onExitCommand { PanelController.shared.hide() }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private var inputRow: some View {
        HStack(alignment: .top, spacing: 12) {
            ZStack {
                Circle().fill(LinearGradient(colors: voice.state == .speaking ? [.purple, .blue] : [.cyan, .blue],
                                             startPoint: .topLeading, endPoint: .bottomTrailing))
                    .frame(width: 24, height: 24)
                    .overlay(Circle().stroke(Color.cyan.opacity(voice.isListening ? 0.35 + Double(voice.level) * 0.6 : 0), lineWidth: 2.5).scaleEffect(1.22))
                    .transaction { $0.animation = nil }
                if voice.state == .listening || voice.state == .speaking {
                    VoiceBars(level: voice.level, speaking: voice.state == .speaking)
                } else if state.running {
                    ProgressView().controlSize(.small).tint(.white)
                } else {
                    Text("J").font(.system(size: 14, weight: .bold, design: .rounded)).foregroundStyle(.white)
                }
            }
            TextField(placeholder, text: $state.input, axis: .vertical)
                .textFieldStyle(.plain)
                .font(.system(size: 16, weight: .regular))
                .lineLimit(1...6)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 2)
                .focused($inputFocused)
                .onKeyPress(.return, phases: .down) { press in
                    if press.modifiers.contains(.shift) || press.modifiers.contains(.option) {
                        state.input += "\n"
                    } else {
                        state.submit()
                    }
                    return .handled
                }
                .onSubmit { state.submit() }
                .disabled(state.running)
                .onChange(of: state.input) { _, v in voice.userTyped(v) }
            Button(action: { voice.toggle() }) {
                Image(systemName: voice.isActive ? "mic.fill" : "mic.slash")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(voice.isActive ? Color.cyan : Color.secondary)
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(.plain)
            .help(voice.isActive ? "Voice on — click to mute" : "Talk to Jarvis")
            settingsMenu
            if state.running {
                Button(action: { state.newSession() }) {
                    Image(systemName: "plus.circle").font(.system(size: 14))
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .keyboardShortcut("n", modifiers: .command)
                .help("Start another task while this one keeps running (⌘N)")
                Button(action: { state.cancel() }) {
                    Label("Stop", systemImage: "stop.fill").labelStyle(.iconOnly)
                        .font(.system(size: 12, weight: .bold))
                        .frame(width: 26, height: 26)
                        .background(Circle().fill(Color.red.opacity(0.85)))
                        .foregroundStyle(.white)
                }
                .buttonStyle(.plain)
                .keyboardShortcut(".", modifiers: .command)
                .help("Stop (⌘.)")
            } else if state.items.isEmpty {
                Button(action: { HistoryWindow.shared.show() }) {
                    Image(systemName: "clock.arrow.circlepath").font(.system(size: 14))
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .keyboardShortcut("y", modifiers: .command)
                .help("History & Memory (⌘Y)")
            } else {
                Button(action: { state.newSession() }) {
                    Image(systemName: "plus.bubble").font(.system(size: 14))
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .keyboardShortcut("n", modifiers: .command)
                .help("New conversation (⌘N)")
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
    }

    private var settingsMenu: some View {
        Menu {
            Button("Settings…") { SettingsWindow.shared.show() }
                .keyboardShortcut(",", modifiers: .command)
            Button("Connectors…") { SettingsWindow.shared.show(tab: 1) }
            Button("Skills…") { SettingsWindow.shared.show(tab: 2) }
            Button("Routines…") { SettingsWindow.shared.show(tab: 3) }
            Button("History & Memory…") { HistoryWindow.shared.show() }
            Divider()
            Toggle("Voice (uses the microphone)", isOn: Binding(
                get: { voice.autoOn },
                set: { on in
                    voice.autoOn = on
                    if on { voice.start() } else { voice.stop() }
                    StatusBar.shared.update()
                }
            ))
            Toggle("Always listen for “\(voice.name)” (hands-free)", isOn: Binding(
                get: { voice.alwaysWake },
                set: { voice.alwaysWake = $0 }
            ))
            Button(VoiceID.shared.enrolled ? "Voice ID: on…" : "Set up voice ID…") { SettingsWindow.shared.show(tab: 4) }
            Toggle("Echo cancellation (turn off while screen recording)", isOn: Binding(
                get: { VoiceEngine.echoCancelPreferred },
                set: { _ in StatusBar.shared.toggleEcho() }
            ))
            Toggle("Open Jarvis at login", isOn: Binding(
                get: { LoginItem.enabled },
                set: { LoginItem.set($0) }
            ))
            Divider()
            Button("Permissions…") { PermissionsWindow.shared.show() }
            Button("Restart brain") { BrainProcess.shared.restart() }
            Button("Open logs folder") { NSWorkspace.shared.open(Paths.logs) }
            Divider()
            Button("Quit Jarvis") { NSApp.terminate(nil) }
        } label: {
            Image(systemName: "ellipsis.circle")
                .font(.system(size: 14))
                .foregroundStyle(.secondary)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("Settings")
    }

    private var placeholder: String {
        if state.running { return voice.isActive ? "Working… say “stop” to cancel" : "Working… ⌘N starts another task" }
        switch voice.state {
        case .listening: return "Listening…"
        case .standby: return "Say “\(voice.name), …” anytime"
        case .speaking: return "Speaking…"
        case .starting: return "Starting voice…"
        default: return "Ask Jarvis to do anything on your Mac…"
        }
    }

    private func contextRow(_ chip: ContextChip) -> some View {
        HStack(spacing: 8) {
            HStack(spacing: 6) {
                if let icon = appIcon(chip.bundleID) {
                    Image(nsImage: icon).resizable().frame(width: 14, height: 14)
                }
                Text(chip.app).font(.system(size: 11.5, weight: .semibold))
                if !chip.detail.isEmpty {
                    Text(chip.detail).font(.system(size: 11.5)).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                }
            }
            .padding(.horizontal, 8).padding(.vertical, 4)
            .background(Capsule().fill(Color.white.opacity(0.08)))
            if let sel = chip.selected {
                HStack(spacing: 4) {
                    Image(systemName: "text.cursor").font(.system(size: 10))
                    Text("\"\(sel.replacingOccurrences(of: "\n", with: " "))\"").font(.system(size: 11.5)).lineLimit(1).truncationMode(.tail)
                }
                .padding(.horizontal, 8).padding(.vertical, 4)
                .background(Capsule().fill(Color.cyan.opacity(0.15)))
                .frame(maxWidth: 260, alignment: .leading)
            }
            Spacer(minLength: 0)
            Button(action: { state.useContext = false }) {
                Image(systemName: "xmark").font(.system(size: 9, weight: .bold))
            }
            .buttonStyle(.plain).foregroundStyle(.secondary).help("Don't send this context")
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 10)
    }

    private func appIcon(_ bundleID: String) -> NSImage? {
        guard !bundleID.isEmpty, let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleID) else { return nil }
        return NSWorkspace.shared.icon(forFile: url.path)
    }

    private var timeline: some View {
        ScrollViewReader { proxy in
            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(state.items) { item in
                        row(item).id(item.id)
                    }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
                .background(GeometryReader { g in Color.clear.preference(key: TimelineHeightKey.self, value: g.size.height) })
            }
            .frame(height: min(max(timelineHeight, 30), 300))
            .onPreferenceChange(TimelineHeightKey.self) { timelineHeight = $0 }
            .onChange(of: state.items) {
                withAnimation(.easeOut(duration: 0.15)) { proxy.scrollTo("bottom", anchor: .bottom) }
            }
        }
    }

    @ViewBuilder
    private func row(_ item: TimelineItem) -> some View {
        switch item.kind {
        case .user:
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "chevron.right").font(.system(size: 11, weight: .bold)).foregroundStyle(.cyan).padding(.top, 3)
                Text(item.title).font(.system(size: 13, weight: .semibold)).textSelection(.enabled)
            }
            .padding(.top, 4)
        case .narration:
            Text(item.title)
                .font(.system(size: 13))
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
                .padding(.leading, 19)
        case .step:
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: item.icon.isEmpty ? "gearshape" : item.icon)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .frame(width: 14)
                    .padding(.top, 2)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(item.title).font(.system(size: 12.5, weight: .medium)).lineLimit(2)
                        if !item.via.isEmpty { MethodTag(via: item.via) }
                    }
                    if !item.detail.isEmpty {
                        Text(item.detail)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(3)
                            .textSelection(.enabled)
                    }
                }
                Spacer(minLength: 4)
                statusView(item)
            }
            .padding(.leading, 3)
        case .answer:
            Text(markdown(item.title))
                .font(.system(size: 13))
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Color.white.opacity(0.06)))
                .padding(.top, 2)
        case .error:
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).font(.system(size: 12))
                Text(item.title).font(.system(size: 12.5)).foregroundStyle(.orange).textSelection(.enabled)
            }
        case .info:
            Text(item.title).font(.system(size: 12)).foregroundStyle(.secondary).padding(.leading, 19)
        }
    }

    @ViewBuilder
    private func statusView(_ item: TimelineItem) -> some View {
        HStack(spacing: 4) {
            if let ms = item.ms, item.status != .running {
                Text(ms >= 1000 ? String(format: "%.1fs", Double(ms) / 1000) : "\(ms)ms")
                    .font(.system(size: 10, design: .monospaced)).foregroundStyle(.tertiary)
            }
            switch item.status {
            case .running: ProgressView().controlSize(.mini)
            case .ok: Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(.green)
            case .failed: Image(systemName: "xmark").font(.system(size: 10, weight: .bold)).foregroundStyle(.red)
            case .denied: Image(systemName: "hand.raised.fill").font(.system(size: 10)).foregroundStyle(.orange)
            case .none: EmptyView()
            }
        }
        .padding(.top, 2)
    }

    private func markdown(_ s: String) -> AttributedString {
        (try? AttributedString(markdown: s, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(s)
    }

    private func approvalCard(_ a: ApprovalRequest) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "hand.raised.fill").foregroundStyle(.orange)
                Text(a.title).font(.system(size: 13.5, weight: .semibold))
                Spacer()
                if !a.risk.isEmpty {
                    Text(a.risk.uppercased())
                        .font(.system(size: 9.5, weight: .bold))
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(Capsule().fill(Color.orange.opacity(0.25)))
                }
            }
            if !a.detail.isEmpty {
                ScrollView {
                    Text(a.detail)
                        .font(.system(size: 11.5, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 120)
                .padding(8)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.black.opacity(0.25)))
            }
            HStack {
                Spacer()
                Button("Deny") { a.reply("deny") }
                    .keyboardShortcut(.cancelAction)
                if a.allowTask {
                    Button("Allow rest of task") { ApprovalGate.approve(a, decision: "task") }
                        .help("Approve this and every similar change for the rest of this task. Sending, posting, buying and signing in still ask.")
                }
                if a.allowAlways {
                    Button("Always allow") { ApprovalGate.approve(a, decision: "always") }
                }
                Button(ApprovalGate.needsAuth(a) ? "Approve with Touch ID" : "Approve") { ApprovalGate.approve(a) }
                    .keyboardShortcut(.defaultAction)
                    .tint(.orange)
            }
            .controlSize(.regular)
            if ApprovalGate.needsAuth(a) {
                Text("High-risk action: confirm with Touch ID or your Mac's password.")
                    .font(.system(size: 10.5)).foregroundStyle(.secondary)
            }
        }
        .padding(14)
        .background(Color.orange.opacity(0.06))
    }

    private func questionCard(_ q: QuestionRequest) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "questionmark.bubble.fill").foregroundStyle(.cyan)
                Text(q.question).font(.system(size: 13.5, weight: .semibold)).textSelection(.enabled)
            }
            HStack {
                TextField("Your answer…", text: $answerText)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { send(q) }
                Button("Send") { send(q) }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(14)
        .background(Color.cyan.opacity(0.06))
    }

    private func send(_ q: QuestionRequest) {
        let a = answerText
        answerText = ""
        q.reply(a)
    }

    private var trayRow: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                Text("Also:").font(.system(size: 10.5)).foregroundStyle(.tertiary)
                ForEach(state.tray) { t in
                    Button(action: { state.switchTo(t.id) }) {
                        HStack(spacing: 5) {
                            if t.running {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "checkmark.circle.fill").font(.system(size: 10)).foregroundStyle(.green)
                            }
                            Text(t.title).font(.system(size: 11)).lineLimit(1).frame(maxWidth: 160, alignment: .leading)
                        }
                        .padding(.horizontal, 8).padding(.vertical, 4)
                        .background(Capsule().fill(t.unread ? Color.cyan.opacity(0.18) : Color.white.opacity(0.07)))
                    }
                    .buttonStyle(.plain)
                    .help(t.running ? "Running — click to view" : "Finished — click to view")
                }
            }
            .padding(.horizontal, 16)
        }
        .padding(.vertical, 6)
    }

    private var footerRow: some View {
        HStack(spacing: 6) {
            if !state.brainReady {
                Circle().fill(Color.orange).frame(width: 6, height: 6)
                Text(state.brainMessage).font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(2)
            } else {
                Text(state.footer).font(.system(size: 10.5, design: .monospaced)).foregroundStyle(.tertiary).lineLimit(2)
                    .textSelection(.enabled)
            }
            Spacer()
            if state.brainReady && state.canSaveSkill {
                Button(action: { state.saveAsSkill() }) {
                    Label("Save as skill", systemImage: "wand.and.stars").font(.system(size: 10.5))
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .help("Teach Jarvis this task so it can repeat it faster")
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
    }
}
