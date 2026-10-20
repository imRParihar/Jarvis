import Foundation
import Darwin

final class HandsServer {
    typealias Handler = (JSONObject) async throws -> Any

    enum PeerRole { case brain, developer }

    static weak var current: HandsServer?
    static let brainPrefixes = ["apps.", "ax.", "clipboard.", "context.", "input.", "media.", "permissions.", "screen.", "script.", "watch."]
    static var developerAccess: Bool { UserDefaults.standard.bool(forKey: "developerAccess") }

    static func brainAllowed(_ method: String) -> Bool {
        method == "ping" || brainPrefixes.contains { method.hasPrefix($0) }
    }

    private var devConnections: [Int32: Connection] = [:]
    private let connLock = NSLock()

    private var handlers: [String: Handler] = [:]
    private var listenFD: Int32 = -1
    private let path: String
    let token: String

    init(path: String) {
        self.path = path
        var bytes = [UInt8](repeating: 0, count: 32)
        _ = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        self.token = bytes.map { String(format: "%02x", $0) }.joined()
    }

    func register(_ method: String, _ handler: @escaping Handler) {
        handlers[method] = handler
    }

    var methods: [String] { handlers.keys.sorted() }

    func start() throws {
        unlink(path)
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw HandsError("socket() failed") }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let maxLen = MemoryLayout.size(ofValue: addr.sun_path)
        guard path.utf8.count < maxLen else { throw HandsError("socket path too long") }
        withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
            ptr.withMemoryRebound(to: CChar.self, capacity: maxLen) { p in
                _ = path.withCString { strncpy(p, $0, maxLen - 1) }
            }
        }
        let len = socklen_t(MemoryLayout<sockaddr_un>.size)
        let rc = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, len) }
        }
        guard rc == 0 else { throw HandsError("bind() failed: \(String(cString: strerror(errno)))") }
        chmod(path, 0o600)
        guard listen(fd, 16) == 0 else { throw HandsError("listen() failed") }
        listenFD = fd

        HandsServer.current = self
        UserDefaults.standard.set(false, forKey: "developerAccess")
        try? FileManager.default.removeItem(at: Paths.handsToken)

        let t = Thread { [weak self] in self?.acceptLoop() }
        t.name = "hands.accept"
        t.start()
        Log.info("hands: listening on \(path)")
    }

    private func writeToken() {
        try? token.write(to: Paths.handsToken, atomically: true, encoding: .utf8)
        chmod(Paths.handsToken.path, 0o600)
    }

    func setDeveloperAccess(_ on: Bool) {
        UserDefaults.standard.set(on, forKey: "developerAccess")
        if on {
            writeToken()
            Log.info("hands: developer access on")
            return
        }
        try? FileManager.default.removeItem(at: Paths.handsToken)
        connLock.lock()
        let open = Array(devConnections.keys)
        devConnections.removeAll()
        connLock.unlock()
        for fd in open { shutdown(fd, SHUT_RDWR) }
        Log.info("hands: developer access off; closed \(open.count) developer connection(s)")
    }

    static func peerPID(_ fd: Int32) -> pid_t {
        var pid: pid_t = 0
        var len = socklen_t(MemoryLayout<pid_t>.size)
        guard getsockopt(fd, SOL_LOCAL, LOCAL_PEERPID, &pid, &len) == 0 else { return 0 }
        return pid
    }

    static func parentPID(_ pid: pid_t) -> pid_t {
        var info = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.stride
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]
        guard sysctl(&mib, 4, &info, &size, nil, 0) == 0, size > 0 else { return 0 }
        return info.kp_eproc.e_ppid
    }

    static func isBrain(_ pid: pid_t) -> Bool {
        guard pid > 0, let brain = BrainProcess.shared.pid else { return false }
        if pid == brain { return true }
        return BrainProcess.shared.launchedViaUV && parentPID(pid) == brain
    }

    private func refuse(_ fd: Int32) {
        let msg = #"{"jsonrpc":"2.0","id":null,"error":{"code":-32003,"message":"Developer access is off. Turn it on in Jarvis Settings → General to control Jarvis from other programs."}}"# + "\n"
        _ = msg.withCString { write(fd, $0, strlen($0)) }
        close(fd)
    }

    fileprivate func closed(_ fd: Int32) {
        connLock.lock()
        devConnections.removeValue(forKey: fd)
        connLock.unlock()
    }

    private func acceptLoop() {
        while true {
            let client = accept(listenFD, nil, nil)
            if client < 0 {
                if errno == EINTR { continue }
                Log.info("hands: accept failed \(errno)")
                return
            }
            var on: Int32 = 1
            setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
            let pid = HandsServer.peerPID(client)
            let role: PeerRole = HandsServer.isBrain(pid) ? .brain : .developer
            if role == .developer && !HandsServer.developerAccess {
                Log.info("hands: refused connection from pid \(pid) (developer access is off)")
                refuse(client)
                continue
            }
            let conn = Connection(fd: client, server: self, role: role)
            if role == .developer {
                connLock.lock()
                devConnections[client] = conn
                connLock.unlock()
            }
            let t = Thread { conn.run() }
            t.name = "hands.conn.\(client)"
            t.start()
        }
    }

    fileprivate func dispatch(method: String, params: JSONObject) async throws -> Any {
        guard let h = handlers[method] else { throw HandsError("unknown method: \(method)") }
        return try await h(params)
    }

    fileprivate final class Connection {
        let fd: Int32
        unowned let server: HandsServer
        let role: PeerRole
        private let writeLock = NSLock()
        private var authed = false
        private let lines = LineBuffer()

        init(fd: Int32, server: HandsServer, role: PeerRole) {
            self.fd = fd
            self.server = server
            self.role = role
        }

        func run() {
            var buf = [UInt8](repeating: 0, count: 65536)
            while true {
                let n = read(fd, &buf, buf.count)
                if n <= 0 { break }
                for line in lines.append(Data(buf[0..<n])) {
                    handle(line)
                }
            }
            server.closed(fd)
            close(fd)
        }

        private func handle(_ line: Data) {
            guard let msg = JSON.decode(line) else { return }
            let id = msg["id"]
            let method = msg.str("method") ?? ""
            let params = msg["params"] as? JSONObject ?? [:]

            if method == "hello" {
                if params.str("token") == server.token {
                    authed = true
                    send(["jsonrpc": "2.0", "id": id ?? NSNull(), "result": ["ok": true, "methods": server.methods]])
                } else {
                    send(["jsonrpc": "2.0", "id": id ?? NSNull(), "error": ["code": -32001, "message": "bad token"]])
                }
                return
            }
            guard authed else {
                send(["jsonrpc": "2.0", "id": id ?? NSNull(), "error": ["code": -32001, "message": "not authenticated"]])
                return
            }
            if role == .brain && !HandsServer.brainAllowed(method) {
                send(["jsonrpc": "2.0", "id": id ?? NSNull(), "error": ["code": -32004, "message": "\(method) is only available to developer tools"]])
                return
            }
            Task.detached { [self] in
                do {
                    let result = try await server.dispatch(method: method, params: params)
                    send(["jsonrpc": "2.0", "id": id ?? NSNull(), "result": result])
                } catch {
                    let message = (error as? HandsError)?.message ?? "\(error)"
                    send(["jsonrpc": "2.0", "id": id ?? NSNull(), "error": ["code": -32000, "message": message]])
                }
            }
        }

        private func send(_ obj: JSONObject) {
            guard let data = JSON.encodeLine(obj) ?? JSON.encodeLine([
                "jsonrpc": "2.0", "id": obj["id"] ?? NSNull(),
                "error": ["code": -32603, "message": "unserializable result"],
            ]) else { return }
            writeLock.lock()
            defer { writeLock.unlock() }
            data.withUnsafeBytes { raw in
                var offset = 0
                while offset < data.count {
                    let n = write(fd, raw.baseAddress!.advanced(by: offset), data.count - offset)
                    if n <= 0 { break }
                    offset += n
                }
            }
        }
    }
}
