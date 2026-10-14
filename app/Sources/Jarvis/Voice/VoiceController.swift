import AppKit
import SwiftUI

enum VoiceState: Equatable {
    case off, starting, listening, working, speaking, idle, standby
    case failed(String)
}

final class VoiceController: ObservableObject {
    static let shared = VoiceController()

    @Published var state: VoiceState = .off
    @Published var level: Float = 0
    @Published var hint = ""

    var autoOn: Bool {
        get { UserDefaults.standard.object(forKey: "voiceAutoOn") as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: "voiceAutoOn") }
    }

    var alwaysWake: Bool {
        get { UserDefaults.standard.object(forKey: "voiceAlwaysWake") as? Bool ?? false }
        set { UserDefaults.standard.set(newValue, forKey: "voiceAlwaysWake") }
    }

    private var standbyUntil: Date?
    private(set) var holding = false
    private static let holdHint = "Listening — release ⌥Space to send"
    private var addressed = false

    private var utteranceOpen: Bool { isOpen(fresh: false) }

    private func isOpen(fresh: Bool) -> Bool {
        if addressed { return true }
        let st = AppState.shared
        if st.running && st.approval == nil && st.question == nil { return false }
        return !otherAudioPlaying(fresh: fresh)
    }

    private func ignoredHint(_ heard: String) -> String {
        let clip = heard.count > 40 ? String(heard.prefix(40)) + "…" : heard
        if otherAudioPlaying() { return "Ignored “\(clip)” — other audio is playing, so start with “\(wakePhrase)”" }
        return "Ignored “\(clip)” while working — say “stop”, or “\(wakePhrase), …” to add a request"
    }

    private var wakePhrase: String { WakeWord.shared.ready ? "Hey Jarvis" : "Jarvis" }
    private var wakeCut: Double?
    private var duckDeadline: Date?
    private var lastChime = Date.distantPast

    private func chime() {
        guard Date().timeIntervalSince(lastChime) > 1.5 else { return }
        lastChime = Date()
        NSSound(named: "Tink")?.play()
    }

    private func duck(_ on: Bool) {
        engine.setDucking(on)
        duckDeadline = on ? Date().addingTimeInterval(12) : nil
    }

    private func wakeDetected(at time: Double, score: Double) {
        rawEvents.append(String(format: "W [%.2f] score=%.2f state=%@", time, score, "\(state)"))
        guard isActive, !holding, !pausedForCall else { return }
        if case .starting = state { return }
        if state == .speaking { engine.stopSpeaking() }
        if !PanelController.shared.isVisible { PanelController.shared.show(focus: false, captureContext: true) }
        if state == .standby || state == .speaking { state = AppState.shared.running ? .working : .listening }
        finalizingSince = nil
        finalArrived = false
        finalized = ""
        volatile = ""
        utteranceBegan = nil
        lastResult = .distantPast
        wakeCut = time - 0.3
        addressed = true
        suppressUntil = .distantPast
        followUpDeadline = state == .listening ? Date().addingTimeInterval(8) : nil
        hint = "Listening…"
        setPartial("")
        chime()
        duck(true)
        if dryRun { dryHeard.append("[wake word]") }
    }

    private static let wakeEcho: Set<String> = wakeWords.union(["hey", "hay", "hi", "jar", "vis", "is"])

    static func dropWakeEcho(_ text: String) -> String {
        func norm(_ w: String) -> String { w.lowercased().trimmingCharacters(in: CharacterSet.alphanumerics.inverted) }
        var words = text.split(separator: " ").map(String.init)
        if let k = words.prefix(5).lastIndex(where: { wakeWords.contains(norm($0)) || ["hey", "hay", "jar"].contains(norm($0)) }) {
            words.removeFirst(k + 1)
        }
        while let f = words.first, wakeEcho.contains(norm(f)) {
            words.removeFirst()
        }
        return cleanSegment(words.joined(separator: " "))
    }

    static func text(after cut: Double, _ words: [TimedWord]) -> String {
        var out = ""
        var keep = false
        for w in words {
            if let s = w.start { keep = s >= cut }
            if keep { out += w.text }
        }
        return out
    }
    private var followPlayback = false
    private var playingCheckedAt = Date.distantPast
    private var playing = false

    private func otherAudioPlaying(fresh: Bool = false) -> Bool {
        if fresh || Date().timeIntervalSince(playingCheckedAt) > 1 {
            playing = !MicUsage.otherPlayers().isEmpty
            playingCheckedAt = Date()
        }
        return playing
    }

    func beginHold() {
        guard autoOn else { return }
        holding = true
        switch state {
        case .speaking:
            engine.stopSpeaking()
            afterSpeaking()
        case .standby:
            wake(command: nil)
        case .listening, .working:
            break
        default:
            start()
        }
        addressed = true
        duck(true)
        followUpDeadline = nil
        hint = Self.holdHint
    }

    func endHold(submit: Bool) {
        guard holding else { return }
        holding = false
        if !submit { addressed = false }
        if submit && !current.isEmpty && finalizingSince == nil {
            finalizingSince = Date()
            finalArrived = false
            engine.finalizeNow()
        } else if hint == Self.holdHint {
            hint = state == .working ? "Say “stop” to cancel" : "Listening…"
        }
    }

    private let engine = VoiceEngine.shared
    private var utteranceStart: Double = 0
    private var finalized = ""
    private var volatile = ""
    private var lastResult = Date.distantPast
    private var lastVoice = Date.distantPast
    private var utteranceBegan: Date?
    private var ticker: Timer?
    private var followUpDeadline: Date?
    private var queued: [String] = []
    private var noiseFloor: Float = -60
    private var suppressUntil = Date.distantPast
    private(set) var writingPartial = false
    private var recentWrites: [String] = []
    private(set) var lastWritten = "" {
        didSet {
            recentWrites.append(lastWritten)
            if recentWrites.count > 60 { recentWrites.removeFirst(recentWrites.count - 60) }
        }
    }
    var dryRun = false
    private(set) var dryHeard: [String] = []
    private(set) var rawEvents: [String] = []

    private init() {
        engine.onTranscript = { [weak self] text, final, start, end, words in
            self?.handle(text: text, final: final, start: start, end: end, words: words)
        }
        WakeWord.shared.onWake = { [weak self] time, score in self?.wakeDetected(at: time, score: score) }
        engine.onLevel = { [weak self] db in
            DispatchQueue.main.async { self?.updateLevel(db) }
        }
        engine.onStatus = { [weak self] s in DispatchQueue.main.async { self?.hint = s } }
    }

    var isActive: Bool {
        switch state {
        case .listening, .working, .speaking, .starting, .standby: return true
        default: return false
        }
    }

    var isListening: Bool { state == .listening }

    func panelOpened() {
        guard autoOn else { return }
        if state == .standby {
            wake(command: nil)
            return
        }
        start()
    }

    func toggle() {
        if isActive { stop(sleepSound: true) } else { start() }
    }

    func start() {
        if case .starting = state { return }
        if state == .listening { return }
        if VoiceEngine.micBusyElsewhere() {
            state = .off
            hint = "Microphone is in use by \(MicUsage.otherRecorders().first ?? "another app") — type instead"
            return
        }
        state = .starting
        hint = ""
        WakeWord.shared.start()
        Task { @MainActor in
            do {
                try await engine.prepare(vocabulary: vocabulary())
                try engine.startListening()
                beginListening(chime: true)
            } catch {
                let msg = (error as? HandsError)?.message ?? error.localizedDescription
                state = .failed(msg)
                hint = msg
                Log.info("voice: start failed \(error)")
            }
        }
    }

    func stop(sleepSound: Bool = false) {
        if isActive { engine.logChannelStats("stop") }
        engine.stopSpeaking()
        engine.releaseAudio()
        callWatch?.invalidate()
        callWatch = nil
        pausedForCall = false
        ticker?.invalidate()
        ticker = nil
        resetUtterance()
        followUpDeadline = nil
        standbyUntil = nil
        followPlayback = false
        addressed = false
        wakeCut = nil
        duck(false)
        queued.removeAll()
        if AppState.shared.input.isEmpty == false && writingPartial { AppState.shared.input = "" }
        if sleepSound && isActive { NSSound(named: "Bottle")?.play() }
        state = .off
        hint = ""
        level = 0
    }

    private func vocabulary() -> [String] {
        let apps = Apps.installed().map { $0.name }
        return ["Jarvis", "Finder", "Safari", "Chrome", "Spotify", "Slack", "TextEdit", "Calculator", "Notes", "Downloads", "Desktop"] + apps
    }

    private var callWatch: Timer?
    private(set) var pausedForCall = false
    private var resumeStandbyAfterCall = false
    private var micFreeSince: Date?

    private func watchForCalls() {
        guard callWatch == nil else { return }
        callWatch = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in self?.checkCall() }
    }

    private func checkCall() {
        if followPlayback, state == .standby, otherAudioPlaying(fresh: true) {
            standbyUntil = max(standbyUntil ?? Date(), Date().addingTimeInterval(120))
        }
        let busy = VoiceEngine.micBusyElsewhere()
        if busy && !pausedForCall && isActive && !AppState.shared.running {
            pausedForCall = true
            resumeStandbyAfterCall = state == .standby || standbyUntil != nil || alwaysWake
            engine.stopSpeaking()
            engine.releaseAudio()
            ticker?.invalidate()
            ticker = nil
            resetUtterance()
            state = .off
            let who = MicUsage.otherRecorders().first ?? "another app"
            hint = "Paused — \(who) is using the microphone"
            Log.info("voice: paused for \(MicUsage.otherRecorders()) using the mic")
        } else if busy && pausedForCall {
            micFreeSince = nil
        } else if !busy && pausedForCall {
            if micFreeSince == nil { micFreeSince = Date() }
            guard let since = micFreeSince, Date().timeIntervalSince(since) > 8 else { return }
            micFreeSince = nil
            pausedForCall = false
            Log.info("voice: mic free again")
            if resumeStandbyAfterCall && (standbyUntil.map { $0 > Date() } ?? false || alwaysWake) {
                enterStandby(hidePanel: true)
            } else {
                callWatch?.invalidate()
                callWatch = nil
                hint = "Press ⌥Space to talk"
            }
        }
    }

    private func beginListening(chime: Bool) {
        resetUtterance()
        state = AppState.shared.running ? .working : .listening
        hint = holding ? Self.holdHint : (AppState.shared.running ? "Say “stop” to cancel" : "Listening…")
        if chime { NSSound(named: "Tink")?.play() }
        watchForCalls()
        suppressUntil = Date().addingTimeInterval(0.25)
        ticker?.invalidate()
        ticker = Timer.scheduledTimer(withTimeInterval: 0.12, repeats: true) { [weak self] _ in self?.tick() }
    }

    private func resetUtterance() {
        utteranceStart = engine.audioTime
        finalized = ""
        volatile = ""
        utteranceBegan = nil
        lastResult = .distantPast
        setPartial("")
    }

    private var loudWindow: [(Date, Bool)] = []

    private var finalizingSince: Date?
    private var finalArrived = false

    private static func cleanSegment(_ t: String) -> String {
        var s = t.trimmingCharacters(in: .whitespacesAndNewlines)
        while let f = s.first, ".,;:!?-–— ".contains(f) { s.removeFirst() }
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func updateLevel(_ db: Float) {
        level = max(0, min(1, (db + 60) / 50))
        if db < noiseFloor { noiseFloor = noiseFloor * 0.9 + db * 0.1 } else { noiseFloor = noiseFloor * 0.999 + db * 0.001 }
        let loud = db > max(noiseFloor + 12, -48)
        if loud { lastVoice = Date() }
        guard state == .listening else { return }
        let now = Date()
        loudWindow.append((now, db > max(noiseFloor + 15, -42)))
        loudWindow.removeAll { now.timeIntervalSince($0.0) > 2.5 }
        let span = loudWindow.first.map { now.timeIntervalSince($0.0) } ?? 0
        let ratio = loudWindow.isEmpty ? 0 : Double(loudWindow.filter { $0.1 }.count) / Double(loudWindow.count)
        let struggling = current.isEmpty && span > 2.2 && ratio > 0.7
        if struggling {
            hint = "I can hear sound but can't make out words yet…"
        } else if hint.hasPrefix("I can hear sound") {
            hint = followUpDeadline != nil ? "Listening for a follow-up…" : "Listening…"
        }
    }

    private var current: String {
        [finalized, volatile].filter { !$0.isEmpty }.joined(separator: " ").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func setPartial(_ s: String) {
        let st = AppState.shared
        guard !st.running || state == .working else { return }
        if state == .working || state == .speaking { return }
        writingPartial = true
        lastWritten = s
        st.input = s
        writingPartial = false
    }

    func userTyped(_ value: String) {
        guard isActive, !value.isEmpty, value != lastWritten, !recentWrites.contains(value) else { return }
        guard state != .speaking && state != .standby else { return }
        engine.stopSpeaking()
        engine.releaseAudio()
        ticker?.invalidate()
        state = .off
        hint = "Voice paused — typing"
    }

    private func handle(text: String, final: Bool, start: Double, end: Double, words: [TimedWord] = []) {
        rawEvents.append(String(format: "%@ [%.2f-%.2f] ustart=%.2f state=%@ %@", final ? "F" : "v", start, end, utteranceStart, "\(state)", text))
        if final, !words.isEmpty {
            rawEvents.append("T " + words.map { w in w.start.map { String(format: "%@@%.2f", w.text.trimmingCharacters(in: .whitespaces), $0) } ?? w.text }.joined(separator: " "))
        }
        if rawEvents.count > 40 { rawEvents.removeFirst(rawEvents.count - 40) }
        guard isActive else { return }
        if end <= utteranceStart + 0.05 { return }
        if Date() < suppressUntil { return }
        var text = text
        if let cut = wakeCut {
            if end <= cut { return }
            if start < cut && !words.isEmpty { text = Self.text(after: cut, words) }
        }
        let t = Self.cleanSegment(text)
        if final {
            if !t.isEmpty { finalized = finalized.isEmpty ? t : finalized + " " + t }
            volatile = ""
            if finalizingSince != nil { finalArrived = true }
        } else {
            if finalizingSince != nil { return }
            volatile = t
        }
        guard !current.isEmpty else { return }
        if state == .standby {
            lastResult = Date()
            if utteranceBegan == nil { utteranceBegan = Date() }
            guard Self.wakeCommand(current) != nil else { return }
            if !PanelController.shared.isVisible { PanelController.shared.show(focus: false, captureContext: true) }
            state = .listening
            hint = "Listening…"
            NSSound(named: "Tink")?.play()
            followUpDeadline = nil
            if dryRun { dryHeard.append("[woke]") }
            setPartial(Self.stripWake(current))
            return
        }
        if !utteranceOpen && Self.wakeCommand(current) == nil {
            if final {
                let heard = Self.cleanSegment(current)
                finalized = ""
                volatile = ""
                utteranceStart = end
                if state != .speaking && !heard.isEmpty {
                    let st = AppState.shared
                    if st.running && isExactly(heard, Self.cancelPhrases) {
                        st.cancel(reason: "Stopped — you said “\(heard)”")
                        hint = "Stopping…"
                    } else if !holding {
                        hint = ignoredHint(heard)
                    }
                }
            }
            return
        }
        if state == .speaking && !engine.echoCancelling {
            finalized = ""
            volatile = ""
            utteranceStart = end
            return
        }
        if state == .speaking {
            if isEcho(current) {
                utteranceStart = end
                finalized = ""
                volatile = ""
                return
            }
            if current.split(separator: " ").count >= 2 {
                engine.stopSpeaking()
                state = AppState.shared.running ? .working : .listening
                hint = "Listening…"
            } else {
                return
            }
        }
        lastResult = Date()
        if utteranceBegan == nil { utteranceBegan = Date() }
        followUpDeadline = nil
        if state == .listening && !holding { hint = "Listening…" }
        setPartial(wakeCut != nil ? Self.dropWakeEcho(Self.stripWake(current)) : Self.stripWake(current))
        if final, wakeCut != nil, !holding, finalizingSince == nil, !Self.dropWakeEcho(Self.stripWake(current)).isEmpty, otherAudioPlaying() {
            finalizingSince = Date()
            finalArrived = true
        }
    }

    private func isEcho(_ heard: String) -> Bool {
        let spoken = Set(normalize(engine.speakingText).split(separator: " ").map(String.init))
        let words = normalize(heard).split(separator: " ").map(String.init)
        guard !words.isEmpty, !spoken.isEmpty else { return false }
        let overlap = words.filter { spoken.contains($0) }.count
        return Double(overlap) / Double(words.count) >= 0.6
    }

    private func normalize(_ s: String) -> String {
        s.lowercased().components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }.joined(separator: " ")
    }

    private func tick() {
        guard state == .listening || state == .working || state == .standby else { return }
        let now = Date()
        if state == .standby, standbyUntil == nil, !alwaysWake, !Watcher.shared.active, current.isEmpty {
            goIdle()
            return
        }
        if state == .standby, let until = standbyUntil, now > until, current.isEmpty {
            standbyUntil = nil
            goIdle()
            return
        }
        if let since = finalizingSince {
            if finalArrived || now.timeIntervalSince(since) > 0.7 {
                finishUtterance()
            }
            return
        }
        if holding { return }
        if let d = duckDeadline, now > d, current.isEmpty { duck(false) }
        if let deadline = followUpDeadline, now > deadline, current.isEmpty, state == .listening {
            settle()
            return
        }
        guard !current.isEmpty, let began = utteranceBegan else { return }
        let quietFor = now.timeIntervalSince(max(lastResult, lastVoice))
        let sinceResult = now.timeIntervalSince(lastResult)
        let long = now.timeIntervalSince(began) > 30
        if (sinceResult > 0.8 && quietFor > 0.75) || long {
            finalizingSince = now
            finalArrived = false
            engine.finalizeNow()
        }
    }

    private func finishUtterance() {
        let heard = finalized.isEmpty ? volatile : finalized
        finalizingSince = nil
        finalArrived = false
        resetUtterance()
        utteranceStart = engine.audioTime
        let text = Self.cleanSegment(heard)
        if !text.isEmpty { complete(text) }
    }

    private func goIdle() {
        engine.logChannelStats("idle")
        followUpDeadline = nil
        followPlayback = false
        addressed = false
        wakeCut = nil
        duck(false)
        engine.releaseAudio()
        callWatch?.invalidate()
        callWatch = nil
        ticker?.invalidate()
        ticker = nil
        state = .idle
        hint = "Press ⌥Space to talk"
        NSSound(named: "Bottle")?.play()
    }

    private static let wakeWords: Set<String> = ["jarvis", "jervis", "jarvas", "jarves", "jarviss", "javis", "jarvie", "jarvys", "garvis",
                                                 "jaris", "jarviz"]
    private static let wakeTails: Set<String> = ["is", "vis", "viz", "wis"]
    private static let fillers: Set<String> = ["hey", "ok", "okay", "hi", "yo", "please", "jarvis", "jervis", "jarvas", "jarves", "javis",
                                               "jaris"]

    static func wakeCommand(_ text: String) -> String? {
        let words = text.split(separator: " ").map(String.init)
        let norm = words.map { $0.lowercased().trimmingCharacters(in: CharacterSet.alphanumerics.inverted) }
        var hit: (Int, Int)?
        for (k, w) in norm.enumerated() {
            if wakeWords.contains(w) {
                hit = (k, k)
                break
            }
            if w == "jar", k + 1 < norm.count, wakeTails.contains(norm[k + 1]) {
                hit = (k, k + 1)
                break
            }
        }
        guard let (i, j) = hit else { return nil }
        var after = Array(words[(j + 1)...])
        while let f = after.first, [",", ".", "!", "?"].contains(f) || f.trimmingCharacters(in: .punctuationCharacters).isEmpty { after.removeFirst() }
        var cmd = after.joined(separator: " ")
        if cmd.trimmingCharacters(in: .punctuationCharacters.union(.whitespaces)).isEmpty, i > 0 {
            let before = words[..<i].filter { !["hey", "ok", "okay", "hi"].contains($0.lowercased().trimmingCharacters(in: .punctuationCharacters)) }
            if before.count >= 2 { cmd = before.joined(separator: " ") }
        }
        return cleanSegment(cmd)
    }

    func debugAudio() -> JSONObject {
        ["audio_held": engine.audioHeld, "echo_cancel_active": engine.echoCancelling, "mic_busy_elsewhere": VoiceEngine.micBusyElsewhere(),
         "recorders": MicUsage.otherRecorders(), "players": MicUsage.otherPlayers(),
         "paused_for_call": pausedForCall, "state": "\(state)"]
    }

    func debugParse(_ text: String) -> JSONObject {
        ["wake_command": Self.wakeCommand(text) ?? NSNull(), "dismiss": isExactly(text, Self.dismissPhrases),
         "cancel": isExactly(text, Self.cancelPhrases), "core": core(text), "media": Self.startsMedia(text), "after_wake": Self.dropWakeEcho(Self.stripWake(text))]
    }

    static func stripWake(_ text: String) -> String {
        guard let cmd = wakeCommand(text) else { return text }
        return cmd
    }

    private func core(_ text: String) -> String {
        normalize(text).split(separator: " ").map(String.init).filter { !Self.fillers.contains($0) }.joined(separator: " ")
    }

    private func isExactly(_ text: String, _ phrases: Set<String>) -> Bool {
        phrases.contains(core(text))
    }

    private static let dismissPhrases: Set<String> = [
        "that s all", "thats all", "that is all", "that will be all", "that ll be all", "goodbye", "bye", "good bye", "bye bye",
        "go to sleep", "sleep", "stop listening", "thank you", "thanks", "thanks that s all", "thank you that s all", "close",
        "dismiss", "close yourself", "go away", "you can go", "all done", "i m done", "done for now", "nothing else",
    ]
    private static let cancelPhrases: Set<String> = [
        "stop", "cancel", "never mind", "nevermind", "hold on", "abort", "stop it", "wait", "that s enough", "stop that",
        "cancel that", "cancel it", "stop stop",
    ]

    private func matches(_ text: String, _ phrases: [String]) -> Bool {
        var words = normalize(text).split(separator: " ").map(String.init)
        while let f = words.first, ["oh", "uh", "um", "hmm", "well", "hey", "so"].contains(f) { words.removeFirst() }
        guard !words.isEmpty, words.count <= 6 else { return false }
        let n = words.joined(separator: " ")
        return phrases.contains { p in n == p || n.hasPrefix(p + " ") }
    }

    private static let yesPhrases = ["yes", "yeah", "yep", "yup", "sure", "go ahead", "do it", "approve", "approved", "okay", "ok", "confirm",
                                     "please do", "go for it", "affirmative", "sounds good", "proceed"]
    private static let noPhrases = ["no", "nope", "don t", "do not", "deny", "denied", "cancel", "stop", "never mind", "negative", "not now"]

    private func complete(_ text: String) {
        let st = AppState.shared
        let fromWake = wakeCut != nil
        if fromWake && Self.dropWakeEcho(Self.stripWake(text)).isEmpty { return }
        wakeCut = nil
        duck(false)
        let letters = text.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) }.count
        guard letters >= 2 else { return }
        if state == .standby { return }
        let hadWake = Self.wakeCommand(text) != nil
        let open = hadWake || isOpen(fresh: true)
        addressed = false
        let text = fromWake ? Self.dropWakeEcho(Self.stripWake(text)) : Self.stripWake(text)
        if !open {
            if st.running && isExactly(text, Self.cancelPhrases) {
                st.cancel(reason: "Stopped — you said “\(text)”")
                hint = "Stopping…"
                return
            }
            if dryRun { dryHeard.append("[ignored: \(text)]") }
            hint = ignoredHint(text)
            return
        }
        if hadWake && core(text).isEmpty {
            if dryRun { dryHeard.append("[wake-only]") }
            wake(command: nil)
            addressed = true
            return
        }
        if dryRun {
            dryHeard.append(text)
            return
        }
        NSSound(named: "Pop")?.play()
        if let approval = st.approval {
            if matches(text, Self.yesPhrases) {
                if ApprovalGate.needsAuth(approval) {
                    hint = "Confirm with Touch ID"
                    speak("Confirm with Touch ID.", thenListen: false)
                    ApprovalGate.approve(approval)
                    return
                }
                approval.reply("approve")
                hint = "Approved"
                return
            }
            if matches(text, Self.noPhrases) {
                approval.reply("deny")
                hint = "Denied"
                return
            }
            speak("Please say yes or no.", thenListen: true)
            return
        }
        if let q = st.question {
            q.reply(text)
            return
        }
        if Self.isFiller(text) {
            hint = "Didn't catch a request"
            return
        }
        if st.running {
            if isExactly(text, Self.cancelPhrases) {
                st.cancel(reason: "Stopped — you said “\(text)”")
                hint = "Stopping…"
                return
            }
            queued.append(text)
            st.items.append(TimelineItem(id: UUID().uuidString, kind: .info, title: "Queued: “\(text)”"))
            hint = "I'll do that next"
            return
        }
        if isExactly(text, Self.dismissPhrases) {
            if standbyUntil != nil && !core(text).contains("stop listening") && !core(text).contains("sleep") {
                speak("Okay.", thenListen: false) { [weak self] in self?.enterStandby(hidePanel: true) }
                return
            }
            stop(sleepSound: true)
            PanelController.shared.hide()
            return
        }
        setPartial("")
        lastWritten = text
        st.input = text
        st.submit(viaVoice: true)
        state = .working
        hint = "Say “stop” to cancel"
    }

    private static let noiseWords: Set<String> = ["ok", "okay", "yeah", "yes", "yep", "no", "nope", "you", "my", "me", "uh", "um", "umm",
                                               "hmm", "mm", "so", "and", "the", "a", "thanks", "thank", "alright", "right", "sure", "cool",
                                               "fine", "hey", "hi", "hello", "oh", "well", "jarvis"]

    static func isFiller(_ text: String) -> Bool {
        let words = text.lowercased().components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }
        return words.count <= 3 && words.allSatisfy { noiseWords.contains($0) }
    }

    private static let mediaStops = ["close", "stop", "pause", "quit", "exit", "mute", "turn off", "kill", "end", "skip", "next", "lower",
                                     "volume", "shut"]
    private static let mediaStarts = ["play", "watch", "listen to", "put on", "stream", "resume", "start playing", "open youtube",
                                      "open spotify", "open netflix", "open apple music", "open music", "open prime video", "open hotstar"]

    static func startsMedia(_ request: String) -> Bool {
        let n = " " + request.lowercased().components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }.joined(separator: " ") + " "
        if mediaStops.contains(where: { n.contains(" " + $0 + " ") }) { return false }
        return mediaStarts.contains { n.contains(" " + $0 + " ") }
    }

    func taskFinished(answer: String?, status: String) {
        guard isActive || state == .idle else { return }
        if state == .idle { return }
        let spoken = Self.speakable(answer ?? "", status: status)
        if Self.startsMedia(AppState.shared.history.last ?? "") && queued.isEmpty && status == "completed" {
            standbyUntil = Date().addingTimeInterval(30 * 60)
            speak(spoken, thenListen: false) { [weak self] in self?.enterStandby(hidePanel: true) }
            return
        }
        if let next = queued.first {
            queued.removeFirst()
            speak(spoken, thenListen: false) { [weak self] in
                guard let self else { return }
                let st = AppState.shared
                self.lastWritten = next
                st.input = next
                st.submit(viaVoice: true)
                self.state = .working
                self.hint = "Say “stop” to cancel"
            }
            return
        }
        speak(spoken, thenListen: true)
    }

    private func settle() {
        if let until = standbyUntil, until > Date() {
            enterStandby(hidePanel: true)
        } else if alwaysWake {
            enterStandby(hidePanel: true)
        } else if otherAudioPlaying(fresh: true) {
            followPlayback = true
            standbyUntil = Date().addingTimeInterval(120)
            enterStandby(hidePanel: true)
        } else if Watcher.shared.active {
            enterStandby(hidePanel: true)
        } else {
            goIdle()
        }
    }

    func enterStandby(hidePanel: Bool) {
        followUpDeadline = nil
        do {
            try engine.startListening()
        } catch {
            state = .failed(error.localizedDescription)
            return
        }
        resetUtterance()
        wakeCut = nil
        addressed = false
        duck(false)
        state = .standby
        hint = "Say “\(wakePhrase), …” anytime"
        watchForCalls()
        suppressUntil = Date().addingTimeInterval(0.4)
        ticker?.invalidate()
        ticker = Timer.scheduledTimer(withTimeInterval: 0.12, repeats: true) { [weak self] _ in self?.tick() }
        if hidePanel {
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { [weak self] in
                guard let self, self.state == .standby, AppState.shared.approval == nil, AppState.shared.question == nil else { return }
                PanelController.shared.hideKeepingVoice()
            }
        }
    }

    private func wake(command: String?) {
        if !PanelController.shared.isVisible { PanelController.shared.show(focus: false, captureContext: true) }
        do {
            try engine.startListening()
        } catch {
            state = .failed(error.localizedDescription)
            return
        }
        beginListening(chime: true)
        followUpDeadline = holding ? nil : Date().addingTimeInterval(8)
    }

    func approvalRequested(title: String) {
        guard isActive else { return }
        let t = title.hasSuffix("?") ? title : title + "?"
        let how = otherAudioPlaying(fresh: true) ? " Other audio is playing, so say “Jarvis, yes” or “Jarvis, no”." : " Say yes or no."
        speak(Self.plain(t) + how, thenListen: true)
    }

    func questionAsked(_ q: String) {
        guard isActive else { return }
        speak(Self.plain(q) + (otherAudioPlaying(fresh: true) ? " Other audio is playing, so start your answer with “Jarvis”." : ""), thenListen: true)
    }

    private func speak(_ text: String, thenListen: Bool, then: (() -> Void)? = nil) {
        guard !text.isEmpty else {
            if thenListen { afterSpeaking() }
            then?()
            return
        }
        state = .speaking
        hint = engine.echoCancelling ? "Speaking… (talk to interrupt)" : "Speaking…"
        resetUtterance()
        engine.speak(text) { [weak self] finished in
            guard let self else { return }
            if let then {
                then()
                return
            }
            if thenListen && (self.state == .speaking) { self.afterSpeaking() }
        }
    }

    private func afterSpeaking() {
        guard isActive else { return }
        if !holding { addressed = false }
        do {
            try engine.startListening()
        } catch {
            state = .failed(error.localizedDescription)
            return
        }
        beginListening(chime: false)
        suppressUntil = Date().addingTimeInterval(engine.echoCancelling ? 0.35 : 0.7)
        if !AppState.shared.running && AppState.shared.approval == nil && AppState.shared.question == nil {
            followUpDeadline = Date().addingTimeInterval(8)
            hint = "Listening for a follow-up…"
        }
    }

    static func plain(_ s: String) -> String {
        var t = s
        t = t.replacingOccurrences(of: #"\[([^\]]+)\]\([^)]+\)"#, with: "$1", options: .regularExpression)
        t = t.replacingOccurrences(of: #"```[\s\S]*?```"#, with: " ", options: .regularExpression)
        t = t.replacingOccurrences(of: #"[*_`#>]+"#, with: "", options: .regularExpression)
        t = t.replacingOccurrences(of: #"(?m)^\s*[-•]\s+"#, with: "", options: .regularExpression)
        t = t.replacingOccurrences(of: #"https?://\S+"#, with: "a link", options: .regularExpression)
        t = t.replacingOccurrences(of: "→", with: " to ")
        t = t.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
        return t.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func speakable(_ answer: String, status: String) -> String {
        var t = plain(answer)
        if t.isEmpty {
            switch status {
            case "cancelled": return "Okay, stopped."
            case "failed": return "Sorry, that didn't work."
            default: return "Done."
            }
        }
        if t.count > 320 {
            var out = ""
            for s in t.components(separatedBy: ". ") {
                if out.count + s.count > 300 { break }
                out += (out.isEmpty ? "" : ". ") + s
            }
            t = (out.isEmpty ? String(t.prefix(300)) : out) + ". The details are on screen."
        }
        return t
    }
}
