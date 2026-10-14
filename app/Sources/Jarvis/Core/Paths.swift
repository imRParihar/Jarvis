import Foundation

enum Paths {
    static let support: URL = {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        let dir = base.appendingPathComponent("Jarvis", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        chmod(dir.path, 0o700)
        return dir
    }()

    static var logs: URL {
        let dir = support.appendingPathComponent("logs", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    static var handsSocket: String { support.appendingPathComponent("hands.sock").path }
    static var handsToken: URL { support.appendingPathComponent("hands.token") }

    static var brainDir: URL? {
        if let env = ProcessInfo.processInfo.environment["JARVIS_BRAIN_DIR"] {
            return URL(fileURLWithPath: env)
        }
        if let s = Bundle.main.object(forInfoDictionaryKey: "JarvisBrainDir") as? String, !s.isEmpty {
            return URL(fileURLWithPath: s)
        }
        return nil
    }
}

enum Log {
    private static let queue = DispatchQueue(label: "jarvis.log")
    private static let handle: FileHandle? = {
        let url = Paths.logs.appendingPathComponent("app.log")
        if !FileManager.default.fileExists(atPath: url.path) {
            FileManager.default.createFile(atPath: url.path, contents: nil)
        }
        let h = try? FileHandle(forWritingTo: url)
        h?.seekToEndOfFile()
        return h
    }()

    static func info(_ msg: String) {
        let line = "\(ISO8601DateFormatter().string(from: Date())) \(msg)\n"
        queue.async {
            if let d = line.data(using: .utf8) { handle?.write(d) }
        }
        #if DEBUG
        FileHandle.standardError.write(line.data(using: .utf8)!)
        #endif
    }
}
