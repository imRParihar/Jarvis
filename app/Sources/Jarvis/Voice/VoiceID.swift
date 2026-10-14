import AVFoundation

final class VoiceID: ObservableObject {
    static let shared = VoiceID()

    @Published private(set) var enrolled = false
    @Published private(set) var ready = false

    private let queue = DispatchQueue(label: "jarvis.voiceid")
    private let lines = LineBuffer()
    private var proc: Process?
    private var input: FileHandle?
    private var launches = 0
    private var nextID = 1
    private var pending: [Int: (JSONObject?) -> Void] = [:]
    private var live = false
    private var wantModel = false

    static let rate = 16000.0

    func start() {
        queue.async { self.launch() }
    }

    private func launch() {
        guard proc == nil, launches < 6, let dir = Paths.brainDir else { return }
        let python = dir.appendingPathComponent(".venv/bin/python").path
        guard FileManager.default.isExecutableFile(atPath: python) else {
            Log.info("voice id: brain environment not found, so everyone's speech is treated alike")
            return
        }
        launches += 1
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-m", "jarvis.voiceid"]
        p.currentDirectoryURL = dir
        var env = ProcessInfo.processInfo.environment
        env["JARVIS_HOME"] = Paths.support.path
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        let inPipe = Pipe(), outPipe = Pipe()
        p.standardInput = inPipe
        p.standardOutput = outPipe
        let logURL = Paths.logs.appendingPathComponent("voiceid.log")
        if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
        if let log = try? FileHandle(forWritingTo: logURL) {
            log.seekToEndOfFile()
            p.standardError = log
        }
        _ = fcntl(inPipe.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            guard let self, !d.isEmpty else { return }
            let got = self.lines.append(d)
            self.queue.async { got.forEach(self.handle) }
        }
        p.terminationHandler = { [weak self] proc in
            outPipe.fileHandleForReading.readabilityHandler = nil
            guard let self else { return }
            self.queue.async {
                Log.info("voice id: process exited (\(proc.terminationStatus))")
                self.proc = nil
                self.input = nil
                self.live = false
                let waiting = self.pending
                self.pending.removeAll()
                DispatchQueue.main.async {
                    self.ready = false
                    waiting.values.forEach { $0(nil) }
                }
                self.queue.asyncAfter(deadline: .now() + 3) { self.launch() }
            }
        }
        do {
            try p.run()
        } catch {
            Log.info("voice id: couldn't start: \(error)")
            return
        }
        proc = p
        input = inPipe.fileHandleForWriting
    }

    private func handle(_ line: Data) {
        guard let o = try? JSONSerialization.jsonObject(with: line) as? JSONObject else { return }
        if o.bool("ready") == true {
            live = true
            if wantModel { ask(["op": "prepare"], timeout: 180) { _ in } }
            let on = o.bool("enrolled") == true
            Log.info("voice id: ready, \(on ? "your voice is set up" : "no voice set up yet")")
            DispatchQueue.main.async {
                self.ready = true
                self.enrolled = on
            }
        } else if let id = o.int("id"), let done = pending.removeValue(forKey: id) {
            DispatchQueue.main.async { done(o) }
        } else if let err = o.str("error") {
            Log.info("voice id: \(err)")
        }
    }

    private func send(_ kind: UInt8, _ payload: Data) {
        guard live, let input else { return }
        var frame = Data([kind])
        var size = UInt32(payload.count).littleEndian
        frame.append(Data(bytes: &size, count: 4))
        frame.append(payload)
        do {
            try input.write(contentsOf: frame)
        } catch {
            live = false
        }
    }

    func feed(_ buf: AVAudioPCMBuffer, frame: Int64) {
        guard buf.format.commonFormat == .pcmFormatInt16, buf.format.sampleRate == Self.rate, buf.format.channelCount == 1,
              let ch = buf.int16ChannelData, buf.frameLength > 0 else { return }
        var start = frame.littleEndian
        var payload = Data(bytes: &start, count: 8)
        payload.append(Data(bytes: ch[0], count: Int(buf.frameLength) * 2))
        queue.async { self.send(UInt8(ascii: "A"), payload) }
    }

    private func ask(_ query: JSONObject, timeout: Double, done: @escaping (JSONObject?) -> Void) {
        queue.async {
            guard self.live else {
                DispatchQueue.main.async { done(nil) }
                return
            }
            let id = self.nextID
            self.nextID += 1
            self.pending[id] = done
            var q = query
            q["id"] = id
            guard let body = try? JSONSerialization.data(withJSONObject: q) else { return }
            self.send(UInt8(ascii: "Q"), body)
            self.queue.asyncAfter(deadline: .now() + timeout) {
                if let late = self.pending.removeValue(forKey: id) { DispatchQueue.main.async { late(nil) } }
            }
        }
    }

    private static func frames(_ t: Double) -> Int { Int((t * rate).rounded()) }

    func verify(from: Double, to: Double, done: @escaping (_ you: Bool?, _ reply: JSONObject?) -> Void) {
        guard enrolled, ready, to > from else {
            done(nil, nil)
            return
        }
        ask(["op": "verify", "from": Self.frames(from), "to": Self.frames(to)], timeout: 0.8) { r in
            done(r?["match"] as? Bool, r)
        }
    }

    func enroll(spans: [(Double, Double)], done: @escaping (JSONObject?) -> Void) {
        ask(["op": "enroll", "spans": spans.map { [Self.frames($0.0), Self.frames($0.1)] }], timeout: 15) { r in
            if r?.bool("ok") == true { self.enrolled = true }
            done(r)
        }
    }

    func prepare() {
        queue.async {
            self.wantModel = true
            if self.live { self.ask(["op": "prepare"], timeout: 180) { _ in } }
        }
        start()
    }

    func forget() {
        try? FileManager.default.removeItem(at: Paths.support.appendingPathComponent("voiceid/voiceprint.json"))
        enrolled = false
        ask(["op": "status"], timeout: 5) { _ in }
    }
}
