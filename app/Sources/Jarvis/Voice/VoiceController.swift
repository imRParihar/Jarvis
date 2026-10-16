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

    var name: String {
        get {
            let n = (UserDefaults.standard.string(forKey: "voiceName") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return n.isEmpty ? "Jarvis" : n
        }
        set { UserDefaults.standard.set(newValue.trimmingCharacters(in: .whitespacesAndNewlines), forKey: "voiceName") }
    }

    private var standbyUntil: Date?
    private(set) var holding = false
    private static let holdHint = "Listening — release ⌥Space to send"
    private var addressed = false

    private var invited: Bool { AppState.shared.approval != nil || AppState.shared.question != nil }

    private var utteranceOpen: Bool { isOpen(fresh: false, you: VoiceID.shared.enrolled ? true : nil) }

    private func isOpen(fresh: Bool, you: Bool?) -> Bool {
        if addressed { return true }
        let st = AppState.shared
        if st.running && !invited { return you == true }
        if you == true || (you == nil && invited && VoiceID.shared.enrolled) { return true }
        return !otherAudioPlaying(fresh: fresh)
    }

    private func ignoredHint(_ heard: String, notYou: Bool = false) -> String {
        let clip = heard.count > 40 ? String(heard.prefix(40)) + "…" : heard
        if notYou { return "Ignored “\(clip)” — it didn't sound like your voice" }
        if otherAudioPlaying() { return "Ignored “\(clip)” — other audio is playing, so start with “\(name)”" }
        return "Ignored “\(clip)” while working — say “stop”, or “\(name), …” to add a request"
    }

    private var utteranceFrom: Double?
    private var utteranceTo: Double = 0
    private var nameAt: Double?
    private var checkingWake = false
    private var checkingBarge = false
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

    struct Enrollment: Equatable {
        var step = 0
        var spans: [[Double]] = []
        var status = "Read the sentence below aloud, at your normal pace."
        var finished = false
        var failed = false
        var resumeIdle = false
    }

    static let enrollLines = [
        "Open my calendar and show me what is planned for tomorrow morning.",
        "Find the latest report in my downloads folder and summarize it for me.",
        "Turn the volume down a little and pause the video I am watching.",
        "Check my messages and tell me if anything needs a reply today.",
        "Remind me to call the office at four o'clock this afternoon.",
    ]

    @Published var enrollment: Enrollment?

    func beginEnrollment() {
        guard autoOn else {
            hint = "Turn on voice first"
            return
        }
        enrollment = Enrollment(resumeIdle: !isActive || state == .standby)
        VoiceID.shared.prepare()
        if state == .standby {
            beginListening(chime: true)
        } else if !isActive {
            start()
        } else {
            resetUtterance()
        }
        followUpDeadline = nil
    }

    func endEnrollment() {
        guard let e = enrollment else { return }
        enrollment = nil
        resetUtterance()
        if e.resumeIdle && !PanelController.shared.isVisible && !AppState.shared.running { settle() }
    }

    private func enrollHeard(_ text: String, from: Double, to: Double) {
        guard var e = enrollment, !e.finished, e.step < Self.enrollLines.count else { return }
        let want = Set(normalize(Self.enrollLines[e.step]).split(separator: " ").map(String.init))
        let got = Set(normalize(text).split(separator: " ").map(String.init))
        let overlap = want.isEmpty ? 0 : Double(want.intersection(got).count) / Double(want.count)
        guard overlap >= 0.5, to - from >= 1.5 else {
            e.status = "I didn't quite catch that — please read it again."
            enrollment = e
            return
        }
        e.spans.append([max(0, from - 0.2), to + 0.2])
        e.step += 1
        if e.step < Self.enrollLines.count {
            e.status = "Got it. Next sentence:"
            enrollment = e
            return
        }
        e.status = "Learning your voice…"
        enrollment = e
        VoiceID.shared.enroll(spans: e.spans.map { ($0[0], $0[1]) }) { [weak self] r in
            guard let self, var e = self.enrollment else { return }
            if r?.bool("ok") == true {
                e.finished = true
                e.status = "Done — from now on, while other audio plays, Jarvis listens only to your voice."
            } else {
                e.failed = true
                e.status = "That didn't work: \(r?.str("error") ?? "the voice model isn't ready yet — try again in a minute")."
            }
            self.enrollment = e
        }
    }

    private func requestWake() {
        guard !checkingWake else { return }
        guard let from = nameAt ?? utteranceFrom, VoiceID.shared.enrolled else {
            wakeFromName()
            return
        }
        checkingWake = true
        VoiceID.shared.verify(from: from, to: utteranceTo) { [weak self] you, r in
            guard let self else { return }
            self.checkingWake = false
            self.note("wake", r)
            guard self.state == .standby else { return }
            if you == false {
                self.hint = self.ignoredHint(self.current, notYou: true)
                self.finalized = ""
                self.volatile = ""
                self.utteranceStart = self.utteranceTo
                self.utteranceFrom = nil
                self.nameAt = nil
                self.utteranceBegan = nil
                return
            }
            self.wakeFromName()
        }
    }

    private func wakeFromName() {
        if !PanelController.shared.isVisible { PanelController.shared.show(focus: false, captureContext: true) }
        state = AppState.shared.running ? .working : .listening
        hint = "Listening…"
        chime()
        duck(true)
        followUpDeadline = nil
        if dryRun { dryHeard.append("[woke]") }
        setPartial(stripName(current))
    }

    private static let stopWatchingPhrases = ["stop watching", "stop recording", "done watching", "finish watching", "you can stop"]

    private func stopsWatching(_ text: String) -> Bool {
        let n = " " + normalize(text) + " "
        return Self.stopWatchingPhrases.contains { n.contains(" " + $0 + " ") }
    }

    private func submitWhileWatching(_ text: String) {
        if !PanelController.shared.isVisible { PanelController.shared.show(focus: false, captureContext: false) }
        chime()
        if dryRun {
            dryHeard.append(text)
            return
        }
        let st = AppState.shared
        setPartial("")
        lastWritten = text
        st.input = text
        st.submit(viaVoice: true)
        state = .working
        hint = "Say “stop” to cancel"
    }

    private func narrate(_ text: String, you: Bool?) {
        guard text.split(separator: " ").count >= 3, !Self.isFiller(text, name: name) else { return }
        let mine = you == true || (you == nil && !VoiceID.shared.enrolled && !otherAudioPlaying(fresh: true))
        guard mine else { return }
        Watcher.shared.note(text, from: spokeFrom, to: spokeTo)
        if dryRun { dryHeard.append("[noted: \(text)]") }
        let clip = text.count > 50 ? String(text.prefix(50)) + "…" : text
        hint = "Noted while watching: “\(clip)”"
    }

    private func note(_ what: String, _ r: JSONObject?) {
        guard let r else { return }
        rawEvents.append("V \(what) score=\(r["score"] ?? "-") voiced=\(r["voiced"] ?? "-") match=\(r["match"] ?? "-")")
        if rawEvents.count > 40 { rawEvents.removeFirst(rawEvents.count - 40) }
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
        VoiceID.shared.start()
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
        return [name, "Finder", "Downloads", "Desktop", "Documents"] + apps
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
        utteranceFrom = nil
        utteranceTo = utteranceStart
        nameAt = nil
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
        if enrollment != nil { return }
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
        if utteranceFrom == nil { utteranceFrom = max(start, utteranceStart) }
        utteranceTo = max(utteranceTo, end)
        if nameAt == nil, let w = words.first(where: { $0.start != nil && NameMatch.isName($0.text, name: name) }), let at = w.start {
            nameAt = max(at - 0.1, utteranceFrom ?? at)
        }
        if enrollment != nil || state == .standby {
            lastResult = Date()
            if utteranceBegan == nil { utteranceBegan = Date() }
            if enrollment == nil, nameCommand(current) != nil { requestWake() }
            return
        }
        if !utteranceOpen && nameCommand(current) == nil {
            if final {
                let heard = Self.cleanSegment(current)
                let from = utteranceFrom ?? start
                finalized = ""
                volatile = ""
                utteranceStart = end
                utteranceFrom = nil
                if state != .speaking && !heard.isEmpty {
                    let st = AppState.shared
                    if st.running && isExactly(heard, Self.cancelPhrases) {
                        VoiceID.shared.verify(from: from, to: end) { [weak self] you, r in
                            guard let self else { return }
                            self.note("stop", r)
                            guard you != false else {
                                self.hint = self.ignoredHint(heard, notYou: true)
                                return
                            }
                            guard st.running else { return }
                            st.cancel(reason: "Stopped — you said “\(heard)”")
                            self.hint = "Stopping…"
                        }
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
                utteranceFrom = nil
                return
            }
            guard current.split(separator: " ").count >= 2 else { return }
            if VoiceID.shared.enrolled, let from = utteranceFrom {
                guard !checkingBarge else { return }
                checkingBarge = true
                VoiceID.shared.verify(from: from, to: utteranceTo) { [weak self] you, r in
                    guard let self else { return }
                    self.checkingBarge = false
                    self.note("interrupt", r)
                    guard self.state == .speaking else { return }
                    if you == false {
                        self.finalized = ""
                        self.volatile = ""
                        self.utteranceStart = self.utteranceTo
                        self.utteranceFrom = nil
                        return
                    }
                    self.bargeIn()
                }
                return
            }
            bargeIn()
        }
        lastResult = Date()
        if utteranceBegan == nil { utteranceBegan = Date() }
        followUpDeadline = nil
        if state == .listening && !holding { hint = "Listening…" }
        setPartial(stripName(current))
        if final, !holding, finalizingSince == nil, otherAudioPlaying(), !stripName(current).isEmpty {
            finalizingSince = Date()
            finalArrived = true
        }
    }

    private func bargeIn() {
        engine.stopSpeaking()
        state = AppState.shared.running ? .working : .listening
        hint = "Listening…"
        lastResult = Date()
        if utteranceBegan == nil { utteranceBegan = Date() }
        setPartial(stripName(current))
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
        if state == .standby, standbyUntil == nil, !alwaysWake, !Watcher.shared.active, enrollment == nil, current.isEmpty {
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
        drainLater()
        if let d = duckDeadline, now > d, current.isEmpty { duck(false) }
        if let deadline = followUpDeadline, now > deadline, current.isEmpty, state == .listening, enrollment == nil {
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

    private var spokeFrom: Date?
    private var spokeTo = Date()

    private func finishUtterance() {
        let heard = finalized.isEmpty ? volatile : finalized
        spokeFrom = utteranceBegan
        spokeTo = lastResult
        let from = nameAt ?? utteranceFrom
        let began = utteranceFrom
        let to = utteranceTo
        let asleep = state == .standby
        finalizingSince = nil
        finalArrived = false
        resetUtterance()
        utteranceStart = engine.audioTime
        let text = Self.cleanSegment(heard)
        guard !text.isEmpty else { return }
        if enrollment != nil {
            if let began { enrollHeard(text, from: began, to: max(to, began)) }
            return
        }
        if asleep && !(Watcher.shared.active && enrollment == nil) { return }
        guard !addressed, let from, VoiceID.shared.enrolled else {
            complete(text, you: nil)
            return
        }
        VoiceID.shared.verify(from: from, to: max(to, from)) { [weak self] you, r in
            guard let self else { return }
            self.note("said", r)
            self.complete(text, you: you)
        }
    }

    private func goIdle() {
        engine.logChannelStats("idle")
        followUpDeadline = nil
        followPlayback = false
        addressed = false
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

    private static let fillers: Set<String> = ["hey", "ok", "okay", "hi", "yo", "please"]

    func nameCommand(_ text: String) -> String? {
        NameMatch.command(text, name: name)
    }

    func stripName(_ text: String) -> String {
        nameCommand(text) ?? text
    }

    func debugAudio() -> JSONObject {
        ["audio_held": engine.audioHeld, "echo_cancel_active": engine.echoCancelling, "mic_busy_elsewhere": VoiceEngine.micBusyElsewhere(),
         "recorders": MicUsage.otherRecorders(), "players": MicUsage.otherPlayers(),
         "paused_for_call": pausedForCall, "state": "\(state)"]
    }

    func debugParse(_ text: String) -> JSONObject {
        ["name_command": nameCommand(text) ?? NSNull(), "dismiss": isExactly(text, Self.dismissPhrases),
         "cancel": isExactly(text, Self.cancelPhrases), "core": core(text), "voice_id": VoiceID.shared.enrolled]
    }

    private func core(_ text: String) -> String {
        normalize(text).split(separator: " ").map(String.init).filter { !Self.fillers.contains($0) && !NameMatch.isName($0, name: name) }.joined(separator: " ")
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

    private func complete(_ text: String, you: Bool?) {
        let st = AppState.shared
        duck(false)
        let letters = text.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) }.count
        guard letters >= 2 else { return }
        if Watcher.shared.active, enrollment == nil, !addressed, !invited, nameCommand(text) == nil {
            if stopsWatching(text) && you != false {
                submitWhileWatching(text)
            } else {
                narrate(text, you: you)
            }
            return
        }
        if state == .standby { return }
        if you == false && !addressed {
            if dryRun { dryHeard.append("[not you: \(text)]") }
            hint = ignoredHint(text, notYou: true)
            return
        }
        let hadName = nameCommand(text) != nil
        let open = hadName || isOpen(fresh: true, you: you)
        addressed = false
        let text = stripName(text)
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
        if hadName && core(text).isEmpty {
            if dryRun { dryHeard.append("[name only]") }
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
        if Self.isFiller(text, name: name) {
            hint = "Didn't catch a request"
            return
        }
        if st.running {
            if isExactly(text, Self.cancelPhrases) {
                st.cancel(reason: "Stopped — you said “\(text)”")
                hint = "Stopping…"
                return
            }
            passOn(text)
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
                                               "fine", "hey", "hi", "hello", "oh", "well"]

    static func isFiller(_ text: String, name: String = "Jarvis") -> Bool {
        let words = text.lowercased().components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }
        return words.count <= 3 && words.allSatisfy { noiseWords.contains($0) || NameMatch.isName($0, name: name) }
    }

    func taskFinished(answer: String?, status: String, unheard: [String] = []) {
        let mine = voiceTask != nil
        endVoiceTask()
        queued.insert(contentsOf: unheard, at: 0)
        guard isActive || state == .idle else { return }
        if state == .idle { return }
        var spoken = Self.speakable(answer ?? "", status: status)
        if mine && !blockSaid.isEmpty { spoken = Self.remainder(of: spoken, after: blockSaid) }
        blockSaid = ""
        block = ""
        if userSpeaking {
            whenQuiet { [weak self] in self?.deliver(spoken) }
        } else {
            deliver(spoken)
        }
    }

    private func deliver(_ spoken: String) {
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

    private var voiceTask: String?
    private var voiceTasks: Set<String> = []
    private var spokeForTask = false
    private var lastSentence = Date.distantPast
    private var block = ""
    private var blockSaid = ""
    private var nextProgress: String?
    private var progressGen = 0
    private var ackTimer: Timer?
    private var later: [String] = []
    private var ackTurn = 0
    private static let acks = ["On it.", "Sure, one moment.", "Okay, working on it.", "Got it."]

    private var userSpeaking: Bool {
        holding || (!current.isEmpty && Date().timeIntervalSince(max(lastResult, lastVoice)) < 1.5)
    }

    func voiceTaskStarted(_ tid: String) {
        voiceTask = tid
        voiceTasks.insert(tid)
        spokeForTask = false
        lastSentence = .distantPast
        block = ""
        blockSaid = ""
        nextProgress = nil
        ackTimer?.invalidate()
        ackTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: false) { [weak self] _ in self?.acknowledge() }
    }

    private func endVoiceTask() {
        if let t = voiceTask { voiceTasks.remove(t) }
        voiceTask = nil
        ackTimer?.invalidate()
        ackTimer = nil
        nextProgress = nil
        progressGen += 1
    }

    private func acknowledge() {
        guard voiceTask != nil, AppState.shared.running, !spokeForTask, state == .working, !userSpeaking else { return }
        ackTurn += 1
        sayProgress(Self.acks[ackTurn % Self.acks.count])
    }

    func taskEvent(_ type: String, _ e: JSONObject, taskID: String?) {
        guard let tid = taskID, tid == voiceTask, isActive else { return }
        switch type {
        case "narration":
            let t = e.str("text") ?? ""
            block = e.bool("delta") == true ? block + t : t
            if blockSaid.isEmpty, let first = Self.firstSentence(Self.plain(block)) {
                let due = Date().timeIntervalSince(lastSentence) >= 6
                if due {
                    blockSaid = first
                    lastSentence = Date()
                    if state == .speaking { nextProgress = first } else if state == .working && !userSpeaking { sayProgress(first) }
                }
            }
        case "step.start":
            block = ""
            blockSaid = ""
        default:
            break
        }
    }

    private func sayProgress(_ text: String) {
        progressGen += 1
        let gen = progressGen
        spokeForTask = true
        state = .speaking
        hint = engine.echoCancelling ? "Speaking… (talk to interrupt)" : "Speaking…"
        engine.speak(text) { [weak self] _ in
            guard let self, gen == self.progressGen, self.state == .speaking else { return }
            self.backToWork()
        }
    }

    private func backToWork() {
        guard AppState.shared.running, voiceTask != nil else { return }
        do {
            try engine.startListening()
        } catch {
            state = .failed(error.localizedDescription)
            return
        }
        beginListening(chime: false)
        suppressUntil = Date().addingTimeInterval(engine.echoCancelling ? 0.35 : 0.7)
        if let next = nextProgress {
            nextProgress = nil
            if !userSpeaking { sayProgress(next) }
        }
    }

    private func passOn(_ text: String) {
        let st = AppState.shared
        guard let tid = st.taskID else {
            queued.append(text)
            return
        }
        BrainProcess.shared.request("task.interject", ["task_id": tid, "text": text]) { [weak self] resp in
            let delivered = (resp["result"] as? JSONObject)?.bool("delivered") == true
            DispatchQueue.main.async {
                guard let self else { return }
                if delivered {
                    self.hint = "Got it — telling the task"
                    if self.state == .working && !self.userSpeaking { self.sayProgress("Got it.") }
                } else {
                    self.queued.append(text)
                    st.items.append(TimelineItem(id: UUID().uuidString, kind: .info, title: "Queued: “\(text)”"))
                    self.hint = "I'll do that next"
                }
            }
        }
    }

    private func whenQuiet(_ action: @escaping () -> Void, waited: Double = 0) {
        if !userSpeaking || waited >= 5 {
            action()
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in self?.whenQuiet(action, waited: waited + 0.25) }
    }

    func backgroundFinished(taskID: String?, title: String, answer: String) {
        guard let tid = taskID, voiceTasks.remove(tid) != nil, autoOn else { return }
        let first = Self.firstSentence(Self.plain(answer)) ?? String(Self.plain(answer).prefix(160))
        guard !first.isEmpty else { return }
        let short = title.split(separator: " ").prefix(6).joined(separator: " ")
        later.append("Also, “\(short)” is done. \(first)")
    }

    private func drainLater() {
        guard !later.isEmpty, state == .listening, !userSpeaking, current.isEmpty, finalizingSince == nil, !engine.isSpeaking else { return }
        speak(later.removeFirst(), thenListen: true)
    }

    static func firstSentence(_ text: String) -> String? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let m = t.range(of: #"^.{6,}?[.!?](?=\s|$)"#, options: .regularExpression) else { return nil }
        let s = String(t[m])
        return s.split(separator: " ").count <= 30 ? s : nil
    }

    static func remainder(of full: String, after said: String) -> String {
        let f = full.trimmingCharacters(in: .whitespacesAndNewlines)
        if f.hasPrefix(said) { return String(f.dropFirst(said.count)).trimmingCharacters(in: .whitespacesAndNewlines) }
        if let r = f.range(of: said), f.distance(from: f.startIndex, to: r.lowerBound) < 200 {
            return String(f[r.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return f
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
        addressed = false
        duck(false)
        state = .standby
        hint = "Say “\(name), …” anytime"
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
        let how = otherAudioPlaying(fresh: true) && !VoiceID.shared.enrolled ? " Other audio is playing, so say “\(name), yes” or “\(name), no”." : " Say yes or no."
        speak(Self.plain(t) + how, thenListen: true)
    }

    func questionAsked(_ q: String) {
        guard isActive else { return }
        let how = otherAudioPlaying(fresh: true) && !VoiceID.shared.enrolled ? " Other audio is playing, so start your answer with “\(name)”." : ""
        speak(Self.plain(q) + how, thenListen: true)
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
