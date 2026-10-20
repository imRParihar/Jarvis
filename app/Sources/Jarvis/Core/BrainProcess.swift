import AppKit

final class BrainProcess {
    static let shared = BrainProcess()

    private var proc: Process?
    private var stdinHandle: FileHandle?
    private let lines = LineBuffer()
    private var pending: [Int: (JSONObject) -> Void] = [:]
    private var nextID = 1
    private let lock = NSLock()
    private var quitting = false
    private var restarts = 0
    var handsToken = ""
    private(set) var launchedViaUV = false

    var pid: pid_t? {
        lock.lock()
        defer { lock.unlock() }
        guard let p = proc, p.isRunning else { return nil }
        return p.processIdentifier
    }

    func start() {
        guard let dir = Paths.brainDir else {
            DispatchQueue.main.async {
                AppState.shared.handleBrainStatus(["ready": false, "message": "Brain directory not configured (JarvisBrainDir)."])
            }
            return
        }
        let venvPython = dir.appendingPathComponent(".venv/bin/python").path
        let p = Process()
        if FileManager.default.isExecutableFile(atPath: venvPython) {
            p.executableURL = URL(fileURLWithPath: venvPython)
            p.arguments = ["-m", "jarvis.server"]
            launchedViaUV = false
        } else {
            let uv = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/bin/uv").path
            p.executableURL = URL(fileURLWithPath: uv)
            launchedViaUV = true
            p.arguments = ["run", "--project", dir.path, "python", "-m", "jarvis.server"]
        }
        p.currentDirectoryURL = dir
        var env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:\(home)/.local/bin:" + (env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin")
        env["JARVIS_HANDS_SOCKET"] = Paths.handsSocket
        env["JARVIS_HANDS_TOKEN"] = handsToken
        env["JARVIS_HOME"] = Paths.support.path
        env["PYTHONUNBUFFERED"] = "1"
        env["JARVIS_EMBEDDED"] = "1"
        p.environment = env

        let inPipe = Pipe(), outPipe = Pipe(), errPipe = Pipe()
        p.standardInput = inPipe
        p.standardOutput = outPipe
        p.standardError = errPipe
        stdinHandle = inPipe.fileHandleForWriting

        let logURL = Paths.logs.appendingPathComponent("brain.log")
        if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
        let logHandle = try? FileHandle(forWritingTo: logURL)
        logHandle?.seekToEndOfFile()
        errPipe.fileHandleForReading.readabilityHandler = { h in
            let d = h.availableData
            if !d.isEmpty { logHandle?.write(d) }
        }
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            guard let self, !d.isEmpty else { return }
            for line in self.lines.append(d) { self.handle(line) }
        }
        p.terminationHandler = { [weak self] proc in
            guard let self else { return }
            Log.info("brain exited status=\(proc.terminationStatus)")
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            self.failPending()
            DispatchQueue.main.async {
                let s = AppState.shared
                s.handleBrainStatus(["ready": false, "message": "Brain stopped — restarting…"])
                if s.running { s.handleEvent(["type": "done", "task_id": s.taskID ?? "", "footer": "brain crashed"]) }
            }
            guard !self.quitting else { return }
            self.restarts += 1
            let delay = min(30.0, pow(2.0, Double(min(self.restarts, 5))))
            DispatchQueue.global().asyncAfter(deadline: .now() + delay) { self.start() }
        }
        do {
            try p.run()
            proc = p
            Log.info("brain started pid=\(p.processIdentifier)")
            DispatchQueue.global().asyncAfter(deadline: .now() + 20) { [weak self] in
                if self?.proc?.isRunning == true { self?.restarts = 0 }
            }
        } catch {
            Log.info("brain failed to start: \(error)")
            DispatchQueue.main.async {
                AppState.shared.handleBrainStatus(["ready": false, "message": "Brain failed to start: \(error.localizedDescription)"])
            }
        }
    }

    func stop() {
        quitting = true
        proc?.terminate()
    }

    func restart() {
        restarts = 0
        if let p = proc, p.isRunning {
            p.terminate()
        } else {
            start()
        }
    }

    private func failPending() {
        lock.lock()
        let cbs = pending
        pending.removeAll()
        lock.unlock()
        for (_, cb) in cbs { cb(["error": ["message": "brain exited"]]) }
    }

    private func write(_ obj: JSONObject) {
        guard let data = JSON.encodeLine(obj) else { return }
        lock.lock()
        defer { lock.unlock() }
        stdinHandle?.write(data)
    }

    func request(_ method: String, _ params: JSONObject, completion: @escaping (JSONObject) -> Void) {
        lock.lock()
        let id = nextID
        nextID += 1
        pending[id] = completion
        lock.unlock()
        write(["jsonrpc": "2.0", "id": id, "method": method, "params": params])
    }

    func notify(_ method: String, _ params: JSONObject) {
        write(["jsonrpc": "2.0", "method": method, "params": params])
    }

    func respond(id: Any, result: Any) {
        write(["jsonrpc": "2.0", "id": id, "result": result])
    }

    private func handle(_ line: Data) {
        guard let msg = JSON.decode(line) else { return }
        if let method = msg.str("method") {
            let params = msg["params"] as? JSONObject ?? [:]
            if let id = msg["id"] {
                DispatchQueue.main.async { self.handleRequest(id: id, method: method, params: params) }
            } else {
                DispatchQueue.main.async { self.handleNotification(method: method, params: params) }
            }
        } else if let id = msg.int("id") {
            lock.lock()
            let cb = pending.removeValue(forKey: id)
            lock.unlock()
            cb?(msg)
        }
    }

    private func handleNotification(method: String, params: JSONObject) {
        switch method {
        case "task.event": AppState.shared.handleEvent(params)
        case "brain.status": AppState.shared.handleBrainStatus(params)
        case "connectors.changed": NotificationCenter.default.post(name: .jarvisConnectorsChanged, object: nil)
        case "routines.changed": NotificationCenter.default.post(name: .jarvisRoutinesChanged, object: nil)
        case "memory.learned":
            AppState.shared.noteLearned(params)
            NotificationCenter.default.post(name: .jarvisMemoryChanged, object: nil)
        case "routine.started":
            AppState.shared.adoptBackground(taskID: params.str("task_id") ?? UUID().uuidString, sessionID: params.str("session_id") ?? UUID().uuidString,
                                            title: params.str("name") ?? "Routine")
        case "routine.alert":
            AppState.shared.addAlert(sessionID: params.str("session_id") ?? UUID().uuidString, title: params.str("name") ?? "Routine",
                                     text: params.str("text") ?? "")
        default: break
        }
    }

    private func handleRequest(id: Any, method: String, params: JSONObject) {
        let state = AppState.shared
        switch method {
        case "ui.approve":
            let key = "\(id)"
            state.ask(ApprovalRequest(
                id: key,
                title: params.str("title") ?? "Allow this action?",
                detail: params.str("detail") ?? "",
                risk: params.str("risk") ?? "",
                allowAlways: params.bool("allow_always") ?? false,
                touchID: params.bool("touch_id") ?? false,
                allowTask: params.bool("allow_task") ?? false,
                taskID: params.str("task_id"),
                reply: { [weak self] decision in
                    self?.respond(id: id, result: ["decision": decision])
                    DispatchQueue.main.async { AppState.shared.answered(key) }
                }
            ))
            guard state.approval?.id == key else { break }
            PanelController.shared.show(focus: !VoiceController.shared.isActive, captureContext: false)
            if VoiceController.shared.isActive {
                VoiceController.shared.approvalRequested(title: params.str("title") ?? "Allow this action?")
            } else {
                NSSound(named: "Tink")?.play()
            }
        case "ui.ask":
            state.focusTask(params.str("task_id"))
            state.question = QuestionRequest(
                id: "\(id)",
                question: params.str("question") ?? "",
                reply: { [weak self] answer in
                    self?.respond(id: id, result: ["answer": answer])
                    DispatchQueue.main.async { AppState.shared.question = nil }
                }
            )
            PanelController.shared.show(focus: !VoiceController.shared.isActive, captureContext: false)
            if VoiceController.shared.isActive {
                VoiceController.shared.questionAsked(params.str("question") ?? "")
            } else {
                NSSound(named: "Tink")?.play()
            }
        default:
            respond(id: id, result: ["error": "unknown method \(method)"])
        }
    }
}
