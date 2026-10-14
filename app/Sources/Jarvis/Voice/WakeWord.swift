import AVFoundation

final class WakeWord {
    static let shared = WakeWord()

    var onWake: ((_ time: Double, _ score: Double) -> Void)?
    private(set) var ready = false

    private let queue = DispatchQueue(label: "jarvis.wakeword")
    private let lines = LineBuffer()
    private var proc: Process?
    private var input: FileHandle?
    private var firstFrame: Int64 = -1
    private var launches = 0

    func start() {
        queue.async { self.launch() }
    }

    private func launch() {
        guard proc == nil, launches < 6, let dir = Paths.brainDir else { return }
        let python = dir.appendingPathComponent(".venv/bin/python").path
        guard FileManager.default.isExecutableFile(atPath: python) else {
            Log.info("wake word: brain environment not found, using the speech transcript only")
            return
        }
        launches += 1
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-m", "jarvis.wakeword"]
        p.currentDirectoryURL = dir
        var env = ProcessInfo.processInfo.environment
        env["JARVIS_HOME"] = Paths.support.path
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        let inPipe = Pipe(), outPipe = Pipe()
        p.standardInput = inPipe
        p.standardOutput = outPipe
        let logURL = Paths.logs.appendingPathComponent("wakeword.log")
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
                Log.info("wake word: detector exited (\(proc.terminationStatus))")
                self.proc = nil
                self.input = nil
                self.ready = false
                self.queue.asyncAfter(deadline: .now() + 3) { self.launch() }
            }
        }
        do {
            try p.run()
        } catch {
            Log.info("wake word: couldn't start the detector: \(error)")
            return
        }
        proc = p
        input = inPipe.fileHandleForWriting
        firstFrame = -1
    }

    private func handle(_ line: Data) {
        guard let o = try? JSONSerialization.jsonObject(with: line) as? JSONObject else { return }
        if o.bool("ready") == true {
            ready = true
            Log.info("wake word: listening for “\(o.str("phrase") ?? "hey jarvis")”")
        } else if let score = o["wake"] as? Double, let sample = o.int("sample"), firstFrame >= 0 {
            let time = Double(firstFrame + Int64(sample)) / 16000
            DispatchQueue.main.async { self.onWake?(time, score) }
        } else if let err = o.str("error") {
            Log.info("wake word: \(err)")
        }
    }

    func feed(_ buf: AVAudioPCMBuffer, frame: Int64) {
        guard buf.format.commonFormat == .pcmFormatInt16, buf.format.sampleRate == 16000, buf.format.channelCount == 1,
              let ch = buf.int16ChannelData, buf.frameLength > 0 else { return }
        let data = Data(bytes: ch[0], count: Int(buf.frameLength) * 2)
        queue.async {
            guard self.ready, let input = self.input else { return }
            if self.firstFrame < 0 { self.firstFrame = frame }
            do {
                try input.write(contentsOf: data)
            } catch {
                self.ready = false
            }
        }
    }
}
