import AVFoundation
import CoreMedia
import Speech

struct TimedWord {
    let text: String
    let start: Double?
}

final class VoiceEngine: NSObject {
    static let shared = VoiceEngine()

    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let synth = AVSpeechSynthesizer()
    private let playFormat = AVAudioFormat(standardFormatWithSampleRate: 24000, channels: 1)!
    private let feedQueue = DispatchQueue(label: "jarvis.voice.feed")

    private var analyzer: SpeechAnalyzer?
    private var transcriber: SpeechTranscriber?
    private var inputContinuation: AsyncStream<AnalyzerInput>.Continuation?
    private var resultsTask: Task<Void, Never>?
    private var micConverter: AVAudioConverter?
    private var analyzerFormat: AVAudioFormat?
    private var ttsConverters: [String: AVAudioConverter] = [:]
    private var framesFed: AVAudioFramePosition = 0
    private var graphReady = false
    private var voiceProcessing = false
    private(set) var listening = false
    private(set) var prepared = false

    private var speakGeneration = 0
    private var pendingBuffers = 0
    private var writeFinished = false
    private var speakCompletion: ((Bool) -> Void)?
    private(set) var speakingText = ""
    var isSpeaking: Bool { !speakingText.isEmpty }

    private let statsLock = NSLock()
    private var tapBuffers = 0
    private var fedBuffers = 0
    private var convertFailures = 0
    private var maxDb: Float = -120
    private var lastDb: Float = -120
    private var resultCount = 0
    private var lastResultText = ""
    private var lastResultRange = ""
    private var inputFormatDesc = ""
    private var channelEnergy: [Float] = []
    private var channelMaxDb: [Float] = []
    private var activeChannel = 0
    private var monoFormat: AVAudioFormat?

    func stats() -> JSONObject {
        statsLock.lock()
        defer { statsLock.unlock() }
        return ["tap_buffers": tapBuffers, "fed_buffers": fedBuffers, "convert_failures": convertFailures, "max_db": Double(maxDb),
                "last_db": Double(lastDb), "results": resultCount, "last_result": lastResultText, "last_range": lastResultRange,
                "input_format": inputFormatDesc, "listening": listening, "engine_running": engine.isRunning,
                "audio_time": audioTime, "vp": voiceProcessing, "active_channel": activeChannel,
                "channel_max_db": channelMaxDb.map { Double(Int($0)) }]
    }

    func resetStats() {
        statsLock.lock()
        maxDb = -120
        channelMaxDb = channelMaxDb.map { _ in -120 }
        statsLock.unlock()
    }

    func logChannelStats(_ why: String) {
        statsLock.lock()
        let dbs = channelMaxDb.map { Int($0) }
        let active = activeChannel
        let peak = Int(maxDb)
        statsLock.unlock()
        Log.info("voice: \(why) channels maxdB=\(dbs) active=\(active) peak=\(peak) results=\(resultCount)")
    }

    var onTranscript: ((_ text: String, _ isFinal: Bool, _ start: Double, _ end: Double, _ words: [TimedWord]) -> Void)?
    var onLevel: ((Float) -> Void)?
    var onStatus: ((String) -> Void)?

    var audioTime: Double {
        guard let f = analyzerFormat else { return 0 }
        return feedQueue.sync { Double(framesFed) / f.sampleRate }
    }

    static func micAuthorized() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: return true
        case .notDetermined: return await AVCaptureDevice.requestAccess(for: .audio)
        default: return false
        }
    }

    func prepare(vocabulary: [String]) async throws {
        if prepared { return }
        guard await Self.micAuthorized() else {
            throw HandsError("Microphone access is off. Allow Jarvis in System Settings → Privacy & Security → Microphone.")
        }
        let wanted = Locale.current
        var locale = Locale(identifier: "en-US")
        if let l = await SpeechTranscriber.supportedLocale(equivalentTo: wanted) {
            locale = l
        } else if let l = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: "en-US")) {
            locale = l
        }
        let t = SpeechTranscriber(locale: locale, transcriptionOptions: [], reportingOptions: [.volatileResults, .fastResults],
                                  attributeOptions: [.audioTimeRange])
        if let req = try await AssetInventory.assetInstallationRequest(supporting: [t]) {
            onStatus?("Downloading the on-device speech model…")
            try await req.downloadAndInstall()
        }
        let a = SpeechAnalyzer(modules: [t], options: .init(priority: .userInitiated, modelRetention: .processLifetime))
        let ctx = AnalysisContext()
        ctx.contextualStrings[.general] = Array(NSOrderedSet(array: vocabulary).array.compactMap { $0 as? String }.prefix(200))
        try? await a.setContext(ctx)
        guard let fmt = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [t]) else {
            throw HandsError("no audio format for speech analysis")
        }
        try await a.prepareToAnalyze(in: fmt)
        let (stream, cont) = AsyncStream<AnalyzerInput>.makeStream(bufferingPolicy: .unbounded)
        try await a.start(inputSequence: stream)
        transcriber = t
        analyzer = a
        analyzerFormat = fmt
        inputContinuation = cont
        resultsTask = Task { [weak self] in
            do {
                for try await r in t.results {
                    let text = String(r.text.characters)
                    let start = r.range.start.seconds.isFinite ? r.range.start.seconds : 0
                    let end = r.range.end.seconds.isFinite ? r.range.end.seconds : start
                    let final = r.isFinal
                    var words: [TimedWord] = []
                    for run in r.text.runs {
                        let piece = String(r.text[run.range].characters)
                        if let tr = run.audioTimeRange, tr.start.seconds.isFinite {
                            words.append(TimedWord(text: piece, start: tr.start.seconds))
                        } else {
                            words.append(TimedWord(text: piece, start: nil))
                        }
                    }
                    if let self {
                        self.statsLock.lock()
                        self.resultCount += 1
                        self.lastResultText = text
                        self.lastResultRange = String(format: "%.2f-%.2f%@", start, end, final ? " final" : "")
                        self.statsLock.unlock()
                    }
                    DispatchQueue.main.async { self?.onTranscript?(text, final, start, end, words) }
                }
            } catch {
                Log.info("voice: results ended \(error)")
            }
        }
        try setupGraph(voiceProcessing: Self.echoCancelPreferred)
        prepared = true
        Log.info("voice: ready locale=\(locale.identifier) format=\(fmt) vp=\(voiceProcessing)")
    }

    private var tapInstalled = false

    private func setupGraph(voiceProcessing wantVP: Bool = true) throws {
        let input = engine.inputNode
        if tapInstalled {
            input.removeTap(onBus: 0)
            tapInstalled = false
        }
        if engine.isRunning { engine.stop() }
        if wantVP {
            do {
                try input.setVoiceProcessingEnabled(true)
                input.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: ducking ? .max : .min)
                voiceProcessing = true
            } catch {
                voiceProcessing = false
                Log.info("voice: echo cancellation unavailable \(error)")
            }
        } else {
            try? input.setVoiceProcessingEnabled(false)
            voiceProcessing = false
        }
        if !engine.attachedNodes.contains(player) { engine.attach(player) }
        let outFmt = engine.outputNode.inputFormat(forBus: 0)
        if outFmt.sampleRate > 0 {
            engine.connect(engine.mainMixerNode, to: engine.outputNode, format: outFmt)
        }
        engine.connect(player, to: engine.mainMixerNode, format: playFormat)
        let inFmt = input.outputFormat(forBus: 0)
        inputFormatDesc = "\(inFmt)"
        Log.info("voice: mic format \(inFmt) vp=\(voiceProcessing)")
        guard inFmt.sampleRate > 0, let target = analyzerFormat,
              let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: inFmt.sampleRate, channels: 1, interleaved: false),
              let conv = AVAudioConverter(from: mono, to: target) else {
            throw HandsError("cannot convert microphone audio (\(inFmt))")
        }
        monoFormat = mono
        micConverter = conv
        let n = Int(inFmt.channelCount)
        statsLock.lock()
        channelEnergy = Array(repeating: 0, count: n)
        channelMaxDb = Array(repeating: -120, count: n)
        activeChannel = 0
        statsLock.unlock()
        input.installTap(onBus: 0, bufferSize: 1024, format: inFmt) { [weak self] buf, _ in
            self?.process(buf)
        }
        tapInstalled = true
        engine.prepare()
        graphReady = true
    }

    private func startEngine() throws {
        if engine.isRunning { return }
        do {
            try engine.start()
        } catch {
            guard voiceProcessing else { throw error }
            Log.info("voice: engine start failed with echo cancellation (\(error)); retrying without")
            try setupGraph(voiceProcessing: false)
            try engine.start()
        }
    }

    func startListening() throws {
        guard prepared else { throw HandsError("voice not prepared") }
        if !graphReady { try setupGraph(voiceProcessing: Self.echoCancelPreferred) }
        try startEngine()
        listening = true
    }

    func releaseAudio() {
        listening = false
        if isSpeaking { stopSpeaking() }
        guard graphReady else { return }
        if tapInstalled {
            engine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
        engine.stop()
        if voiceProcessing {
            try? engine.inputNode.setVoiceProcessingEnabled(false)
            voiceProcessing = false
        }
        engine.reset()
        graphReady = false
        Log.info("voice: audio released (mic back to normal)")
    }

    var audioHeld: Bool { graphReady }

    static func micBusyElsewhere() -> Bool {
        !MicUsage.otherRecorders().isEmpty
    }

    func finalizeNow() {
        guard let a = analyzer else { return }
        Task { try? await a.finalize(through: nil) }
    }

    func stopListening() {
        listening = false
        if !isSpeaking, engine.isRunning { engine.stop() }
    }

    private var injecting = false

    private func process(_ buf: AVAudioPCMBuffer, converter: AVAudioConverter? = nil) {
        if injecting && converter == nil { return }
        guard let ch = buf.floatChannelData, buf.frameLength > 0 else { return }
        let n = Int(buf.frameLength)
        let channels = Int(buf.format.channelCount)
        var source = buf
        var db: Float = -120
        if converter == nil && channels > 1 {
            statsLock.lock()
            if channelEnergy.count != channels {
                channelEnergy = Array(repeating: 0, count: channels)
                channelMaxDb = Array(repeating: -120, count: channels)
            }
            for c in 0..<channels {
                let p = ch[c]
                var sum: Float = 0
                for i in 0..<n { sum += p[i] * p[i] }
                let rms = sqrt(sum / Float(n))
                let cdb = 20 * log10(max(rms, 1e-7))
                channelEnergy[c] = channelEnergy[c] * 0.97 + rms * 0.03
                if cdb > channelMaxDb[c] { channelMaxDb[c] = cdb }
            }
            if let best = channelEnergy.indices.max(by: { channelEnergy[$0] < channelEnergy[$1] }),
               channelEnergy[best] > channelEnergy[activeChannel] * 1.6 {
                activeChannel = best
            }
            let pick = min(activeChannel, channels - 1)
            statsLock.unlock()
            guard let mono = monoFormat, let m = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: buf.frameLength),
                  let dst = m.floatChannelData else { return }
            m.frameLength = buf.frameLength
            dst[0].update(from: ch[pick], count: n)
            source = m
        } else if converter == nil, let mono = monoFormat, buf.format.channelCount == 1, buf.format.sampleRate != mono.sampleRate {
            source = buf
        }
        if let sch = source.floatChannelData {
            var sum: Float = 0
            let p = sch[0]
            for i in 0..<n { sum += p[i] * p[i] }
            db = 20 * log10(max(sqrt(sum / Float(n)), 1e-7))
        }
        statsLock.lock()
        tapBuffers += 1
        lastDb = db
        if db > maxDb { maxDb = db }
        statsLock.unlock()
        onLevel?(db)
        let buf = source
        guard listening, let conv = converter ?? micConverter, let outFmt = analyzerFormat, let cont = inputContinuation else { return }
        let ratio = outFmt.sampleRate / buf.format.sampleRate
        let cap = AVAudioFrameCount(Double(buf.frameLength) * ratio + 32)
        guard let out = AVAudioPCMBuffer(pcmFormat: outFmt, frameCapacity: cap) else { return }
        var consumed = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if consumed {
                status.pointee = .noDataNow
                return nil
            }
            consumed = true
            status.pointee = .haveData
            return buf
        }
        guard err == nil, out.frameLength > 0 else {
            statsLock.lock()
            convertFailures += 1
            statsLock.unlock()
            return
        }
        statsLock.lock()
        fedBuffers += 1
        statsLock.unlock()
        var startFrame: AVAudioFramePosition = 0
        feedQueue.sync {
            startFrame = framesFed
            framesFed += AVAudioFramePosition(out.frameLength)
        }
        VoiceID.shared.feed(out, frame: startFrame)
        cont.yield(AnalyzerInput(buffer: out))
    }

    static func bestVoice() -> AVSpeechSynthesisVoice? {
        if let id = UserDefaults.standard.string(forKey: "voiceIdentifier"), let v = AVSpeechSynthesisVoice(identifier: id) { return v }
        let all = AVSpeechSynthesisVoice.speechVoices().filter { $0.language.hasPrefix("en") }
        let region = Locale.current.language.region?.identifier ?? "US"
        func score(_ v: AVSpeechSynthesisVoice) -> Int {
            var s = 0
            switch v.quality {
            case .premium: s += 300
            case .enhanced: s += 200
            default: s += 0
            }
            if v.language == "en-\(region)" { s += 40 } else if v.language == "en-US" { s += 30 } else if v.language == "en-GB" { s += 20 }
            if v.voiceTraits.contains(.isNoveltyVoice) { s -= 1000 }
            return s
        }
        return all.max { score($0) < score($1) } ?? AVSpeechSynthesisVoice(language: "en-US")
    }

    func speak(_ text: String, completion: @escaping (Bool) -> Void) {
        stopSpeaking()
        let clean = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else {
            completion(true)
            return
        }
        speakGeneration += 1
        let gen = speakGeneration
        speakingText = clean
        speakCompletion = completion
        pendingBuffers = 0
        writeFinished = false
        let u = AVSpeechUtterance(string: clean)
        u.voice = Self.bestVoice()
        u.rate = UserDefaults.standard.object(forKey: "voiceRate") as? Float ?? 0.53
        u.prefersAssistiveTechnologySettings = false
        if !graphReady || !prepared {
            synth.delegate = self
            synth.speak(u)
            return
        }
        do {
            try startEngine()
        } catch {
            synth.delegate = self
            synth.speak(u)
            return
        }
        synth.write(u) { [weak self] buffer in
            guard let self else { return }
            DispatchQueue.main.async {
                guard gen == self.speakGeneration else { return }
                guard let pcm = buffer as? AVAudioPCMBuffer, pcm.frameLength > 0 else {
                    self.writeFinished = true
                    self.finishIfDone(gen)
                    return
                }
                guard let converted = self.convertForPlayback(pcm) else { return }
                self.pendingBuffers += 1
                self.player.scheduleBuffer(converted) { [weak self] in
                    DispatchQueue.main.async {
                        guard let self, gen == self.speakGeneration else { return }
                        self.pendingBuffers -= 1
                        self.finishIfDone(gen)
                    }
                }
                if !self.player.isPlaying { self.player.play() }
            }
        }
    }

    private func finishIfDone(_ gen: Int) {
        guard gen == speakGeneration, writeFinished, pendingBuffers <= 0 else { return }
        let cb = speakCompletion
        speakCompletion = nil
        speakingText = ""
        if !listening, engine.isRunning { engine.stop() }
        cb?(true)
    }

    private func convertForPlayback(_ pcm: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
        if pcm.format == playFormat { return pcm }
        let key = "\(pcm.format.sampleRate)-\(pcm.format.channelCount)-\(pcm.format.commonFormat.rawValue)-\(pcm.format.isInterleaved)"
        let conv: AVAudioConverter
        if let c = ttsConverters[key] {
            conv = c
        } else {
            guard let c = AVAudioConverter(from: pcm.format, to: playFormat) else { return nil }
            ttsConverters[key] = c
            conv = c
        }
        let cap = AVAudioFrameCount(Double(pcm.frameLength) * playFormat.sampleRate / pcm.format.sampleRate + 64)
        guard let out = AVAudioPCMBuffer(pcmFormat: playFormat, frameCapacity: cap) else { return nil }
        var consumed = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if consumed {
                status.pointee = .noDataNow
                return nil
            }
            consumed = true
            status.pointee = .haveData
            return pcm
        }
        return err == nil ? out : nil
    }

    func stopSpeaking() {
        guard isSpeaking || synth.isSpeaking else { return }
        speakGeneration += 1
        synth.stopSpeaking(at: .immediate)
        player.stop()
        pendingBuffers = 0
        let cb = speakCompletion
        speakCompletion = nil
        speakingText = ""
        cb?(false)
    }

    var echoCancelling: Bool { voiceProcessing }

    private(set) var ducking = false

    func setDucking(_ on: Bool) {
        guard on != ducking else { return }
        ducking = on
        guard voiceProcessing, graphReady else { return }
        engine.inputNode.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: on ? .max : .min)
    }

    static var echoCancelPreferred: Bool {
        get { UserDefaults.standard.object(forKey: "voiceEchoCancel") as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: "voiceEchoCancel") }
    }

    func applyEchoPreference() throws {
        guard prepared, graphReady, voiceProcessing != Self.echoCancelPreferred else { return }
        let wasListening = listening
        try setupGraph(voiceProcessing: Self.echoCancelPreferred)
        if wasListening { try startEngine() }
        Log.info("voice: echo cancellation now \(voiceProcessing)")
    }

    func inject(file url: URL) throws {
        let f = try AVAudioFile(forReading: url)
        let fmt = f.processingFormat
        guard let target = analyzerFormat, let conv = AVAudioConverter(from: fmt, to: target) else { throw HandsError("voice not ready") }
        injecting = true
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            defer { self.injecting = false }
            let chunk: AVAudioFrameCount = 1024
            while true {
                guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk) else { break }
                do { try f.read(into: buf, frameCount: chunk) } catch { break }
                if buf.frameLength == 0 { break }
                self.process(buf, converter: conv)
                usleep(useconds_t(Double(buf.frameLength) / fmt.sampleRate * 1_000_000))
            }
            guard let silence = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: chunk) else { return }
            silence.frameLength = chunk
            for _ in 0..<Int(2.0 * fmt.sampleRate / Double(chunk)) {
                self.process(silence, converter: conv)
                usleep(useconds_t(Double(chunk) / fmt.sampleRate * 1_000_000))
            }
        }
    }
}

extension VoiceEngine: AVSpeechSynthesizerDelegate {
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        DispatchQueue.main.async {
            let cb = self.speakCompletion
            self.speakCompletion = nil
            self.speakingText = ""
            cb?(true)
        }
    }
}
