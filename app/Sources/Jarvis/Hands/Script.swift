import AppKit

enum Script {
    struct Result {
        let stdout: String
        let stderr: String
        let status: Int32
        let timedOut: Bool
    }

    static func runProcess(_ exe: String, _ args: [String], stdin: String? = nil, timeout: Double = 30) -> Result {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: exe)
        proc.arguments = args
        let outPipe = Pipe(), errPipe = Pipe(), inPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        proc.standardInput = inPipe
        var outData = Data(), errData = Data()
        let group = DispatchGroup()
        group.enter()
        DispatchQueue.global().async {
            outData = outPipe.fileHandleForReading.readDataToEndOfFile()
            group.leave()
        }
        group.enter()
        DispatchQueue.global().async {
            errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            group.leave()
        }
        do {
            try proc.run()
        } catch {
            return Result(stdout: "", stderr: "failed to launch \(exe): \(error)", status: -1, timedOut: false)
        }
        if let stdin, let d = stdin.data(using: .utf8) {
            inPipe.fileHandleForWriting.write(d)
        }
        try? inPipe.fileHandleForWriting.close()
        var timedOut = false
        let deadline = Date().addingTimeInterval(timeout)
        while proc.isRunning {
            if Date() > deadline {
                timedOut = true
                proc.terminate()
                break
            }
            usleep(20_000)
        }
        proc.waitUntilExit()
        group.wait()
        return Result(
            stdout: String(data: outData, encoding: .utf8) ?? "",
            stderr: String(data: errData, encoding: .utf8) ?? "",
            status: proc.terminationStatus,
            timedOut: timedOut
        )
    }

    static func osascript(_ source: String, language: String = "AppleScript", timeout: Double = 30) -> Result {
        let lang = language.lowercased().hasPrefix("j") ? "JavaScript" : "AppleScript"
        return runProcess("/usr/bin/osascript", ["-l", lang, "-"], stdin: source, timeout: timeout)
    }

    static func run(_ p: JSONObject) async throws -> Any {
        guard let source = p.str("source"), !source.isEmpty else { throw HandsError("source required") }
        let r = osascript(source, language: p.str("language") ?? "applescript", timeout: p.double("timeout") ?? 30)
        var stderr = String(r.stderr.trimmingCharacters(in: .newlines).prefix(4000))
        if r.timedOut {
            stderr += " (timed out — macOS may be showing a permission prompt asking to let Jarvis control an app; the user needs to click Allow)"
        }
        return [
            "stdout": String(r.stdout.trimmingCharacters(in: .newlines).prefix(min(max(p.int("max_output") ?? 20000, 1000), 400_000))),
            "stderr": stderr,
            "status": Int(r.status),
            "timed_out": r.timedOut,
        ]
    }

    static func shortcut(_ p: JSONObject) async throws -> Any {
        if p.bool("list") == true {
            let r = runProcess("/usr/bin/shortcuts", ["list"], timeout: 15)
            return ["shortcuts": r.stdout.split(separator: "\n").map(String.init)]
        }
        guard let name = p.str("name") else { throw HandsError("name required") }
        var args = ["run", name]
        var tmp: URL?
        if let input = p.str("input") {
            let url = FileManager.default.temporaryDirectory.appendingPathComponent("jarvis-shortcut-\(UUID().uuidString).txt")
            try input.write(to: url, atomically: true, encoding: .utf8)
            args += ["--input-path", url.path]
            tmp = url
        }
        let outURL = FileManager.default.temporaryDirectory.appendingPathComponent("jarvis-shortcut-out-\(UUID().uuidString)")
        args += ["--output-path", outURL.path]
        let r = runProcess("/usr/bin/shortcuts", args, timeout: p.double("timeout") ?? 60)
        if let tmp { try? FileManager.default.removeItem(at: tmp) }
        let output = (try? String(contentsOf: outURL, encoding: .utf8)) ?? ""
        try? FileManager.default.removeItem(at: outURL)
        return ["status": Int(r.status), "output": String(output.prefix(20000)), "stderr": String(r.stderr.prefix(2000))]
    }
}
