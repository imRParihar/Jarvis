import AppKit

enum Apps {
    struct Installed {
        let name: String
        let bundleID: String
        let path: String
        let scriptable: Bool
        let electron: Bool
    }

    private static var installedCache: [Installed]?
    private static let cacheLock = NSLock()

    private static var lastExternal: NSRunningApplication?

    static func startTracking() {
        let me = ProcessInfo.processInfo.processIdentifier
        if let f = NSWorkspace.shared.frontmostApplication, f.processIdentifier != me { lastExternal = f }
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { note in
            if let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication, app.processIdentifier != me {
                lastExternal = app
            }
        }
    }

    static func frontmost() -> NSRunningApplication? {
        let me = ProcessInfo.processInfo.processIdentifier
        if let f = NSWorkspace.shared.frontmostApplication, f.processIdentifier != me { return f }
        if let l = lastExternal, !l.isTerminated { return l }
        return NSWorkspace.shared.runningApplications.first { $0.isActive && $0.processIdentifier != me }
    }

    static func running() -> [NSRunningApplication] {
        NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
    }

    static func findRunning(_ query: String) -> NSRunningApplication? {
        let q = query.lowercased()
        let apps = running()
        return apps.first { $0.bundleIdentifier?.lowercased() == q }
            ?? apps.first { $0.localizedName?.lowercased() == q }
            ?? apps.first { ($0.localizedName?.lowercased() ?? "").hasPrefix(q) }
            ?? apps.first { ($0.localizedName?.lowercased() ?? "").contains(q) }
    }

    static func installed(refresh: Bool = false) -> [Installed] {
        cacheLock.lock()
        defer { cacheLock.unlock() }
        if let c = installedCache, !refresh { return c }
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser.path
        let roots = ["/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
                     "\(home)/Applications", "/System/Library/CoreServices/Applications", "/System/Cryptexes/App/System/Applications"]
        var seen = Set<String>()
        var out: [Installed] = []
        for root in roots {
            guard let items = try? fm.contentsOfDirectory(atPath: root) else { continue }
            for item in items where item.hasSuffix(".app") {
                let path = "\(root)/\(item)"
                guard let b = Bundle(path: path), let bid = b.bundleIdentifier, !seen.contains(bid) else { continue }
                seen.insert(bid)
                let info = b.infoDictionary ?? [:]
                let name = (info["CFBundleDisplayName"] as? String) ?? (info["CFBundleName"] as? String) ?? String(item.dropLast(4))
                let scriptable = (info["NSAppleScriptEnabled"] as? Bool) == true
                    || (info["NSAppleScriptEnabled"] as? String) == "YES"
                    || info["OSAScriptingDefinition"] != nil
                let electron = fm.fileExists(atPath: "\(path)/Contents/Frameworks/Electron Framework.framework")
                out.append(Installed(name: name, bundleID: bid, path: path, scriptable: scriptable, electron: electron))
            }
        }
        out.append(Installed(name: "Finder", bundleID: "com.apple.finder", path: "/System/Library/CoreServices/Finder.app", scriptable: true, electron: false))
        installedCache = out.sorted { $0.name.lowercased() < $1.name.lowercased() }
        return installedCache!
    }

    static func findInstalled(_ query: String) -> Installed? {
        let q = query.lowercased().replacingOccurrences(of: ".app", with: "")
        let all = installed()
        return all.first { $0.bundleID.lowercased() == q }
            ?? all.first { $0.name.lowercased() == q }
            ?? all.first { URL(fileURLWithPath: $0.path).deletingPathExtension().lastPathComponent.lowercased() == q }
            ?? all.first { $0.name.lowercased().hasPrefix(q) }
            ?? all.first { $0.name.lowercased().contains(q) }
    }

    static func describe(_ a: NSRunningApplication) -> JSONObject {
        [
            "name": a.localizedName ?? "",
            "bundle_id": a.bundleIdentifier ?? "",
            "pid": Int(a.processIdentifier),
            "active": a.isActive,
            "hidden": a.isHidden,
        ]
    }

    static func list(_ p: JSONObject) -> Any {
        ["running": running().map(describe), "frontmost": frontmost().map(describe) ?? NSNull()]
    }

    static func installedList(_ p: JSONObject) -> Any {
        let q = p.str("query")?.lowercased()
        let items = installed(refresh: p.bool("refresh") ?? false).filter { q == nil || $0.name.lowercased().contains(q!) || $0.bundleID.lowercased().contains(q!) }
        return ["apps": items.map { ["name": $0.name, "bundle_id": $0.bundleID, "path": $0.path, "scriptable": $0.scriptable, "electron": $0.electron] }]
    }

    static func open(url: URL, activate: Bool) async throws -> NSRunningApplication {
        let cfg = NSWorkspace.OpenConfiguration()
        cfg.activates = activate
        return try await NSWorkspace.shared.openApplication(at: url, configuration: cfg)
    }

    static func launch(_ p: JSONObject) async throws -> Any {
        let query = p.str("name") ?? p.str("bundle_id") ?? p.str("app") ?? ""
        let url: URL
        if let path = p.str("path") {
            url = URL(fileURLWithPath: path)
        } else if let found = findInstalled(query) {
            url = URL(fileURLWithPath: found.path)
        } else if let u = NSWorkspace.shared.urlForApplication(withBundleIdentifier: query) {
            url = u
        } else {
            throw HandsError("no installed app matches \"\(query)\"")
        }
        let app = try await open(url: url, activate: p.bool("activate") ?? true)
        for _ in 0..<30 {
            if app.isFinishedLaunching { break }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        return describe(app)
    }

    static func activate(_ p: JSONObject) async throws -> Any {
        let query = p.str("name") ?? p.str("bundle_id") ?? p.str("app") ?? ""
        if let app = findRunning(query), let url = app.bundleURL {
            _ = try await open(url: url, activate: true)
            return describe(app)
        }
        return try await launch(p)
    }

    static func isSelf(_ app: NSRunningApplication) -> Bool {
        app.processIdentifier == ProcessInfo.processInfo.processIdentifier || app.bundleIdentifier == Bundle.main.bundleIdentifier
    }

    static func quit(_ p: JSONObject) throws -> Any {
        let query = p.str("name") ?? p.str("bundle_id") ?? p.str("app") ?? ""
        guard let app = findRunning(query) else { throw HandsError("not running: \(query)") }
        if isSelf(app) { throw HandsError("That's Jarvis itself — it won't quit itself. Close something else, or the user can say “that's all”.") }
        let ok = (p.bool("force") ?? false) ? app.forceTerminate() : app.terminate()
        return ["ok": ok, "app": app.localizedName ?? query]
    }

    static func hide(_ p: JSONObject) throws -> Any {
        let query = p.str("name") ?? p.str("app") ?? ""
        guard let app = findRunning(query) else { throw HandsError("not running: \(query)") }
        if isSelf(app) { throw HandsError("That's Jarvis itself — it won't hide itself.") }
        return ["ok": app.hide()]
    }

    static func windows(_ p: JSONObject) -> Any {
        let opts: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        let list = (CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]]) ?? []
        let me = ProcessInfo.processInfo.processIdentifier
        var out: [JSONObject] = []
        for w in list {
            guard (w[kCGWindowLayer as String] as? Int) == 0,
                  let pid = w[kCGWindowOwnerPID as String] as? Int, pid != me,
                  let b = w[kCGWindowBounds as String] as? [String: Any] else { continue }
            let rect = CGRect(x: b["X"] as? Double ?? 0, y: b["Y"] as? Double ?? 0, width: b["Width"] as? Double ?? 0, height: b["Height"] as? Double ?? 0)
            if rect.width < 40 || rect.height < 40 { continue }
            out.append([
                "app": w[kCGWindowOwnerName as String] as? String ?? "",
                "pid": pid,
                "title": w[kCGWindowName as String] as? String ?? "",
                "frame": [Int(rect.minX), Int(rect.minY), Int(rect.width), Int(rect.height)],
            ])
        }
        return ["windows": out]
    }

    static func openURL(_ p: JSONObject) async throws -> Any {
        guard let s = p.str("url"), let url = URL(string: s) else { throw HandsError("url required") }
        let cfg = NSWorkspace.OpenConfiguration()
        cfg.activates = true
        if let appQuery = p.str("app"), let app = findInstalled(appQuery) {
            try await NSWorkspace.shared.open([url], withApplicationAt: URL(fileURLWithPath: app.path), configuration: cfg)
        } else {
            try await NSWorkspace.shared.open(url, configuration: cfg)
        }
        return ["ok": true]
    }

    static func openFile(_ p: JSONObject) async throws -> Any {
        guard let path = p.str("path") else { throw HandsError("path required") }
        let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
        guard FileManager.default.fileExists(atPath: url.path) else { throw HandsError("no such file: \(path)") }
        if p.bool("reveal") == true {
            NSWorkspace.shared.activateFileViewerSelecting([url])
            return ["ok": true, "revealed": url.path]
        }
        let cfg = NSWorkspace.OpenConfiguration()
        cfg.activates = true
        if let appQuery = p.str("app"), let app = findInstalled(appQuery) {
            try await NSWorkspace.shared.open([url], withApplicationAt: URL(fileURLWithPath: app.path), configuration: cfg)
        } else {
            try await NSWorkspace.shared.open(url, configuration: cfg)
        }
        return ["ok": true, "opened": url.path]
    }
}

enum Clipboard {
    static let concealed = NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType")
    static let transient = NSPasteboard.PasteboardType("org.nspasteboard.TransientType")

    static func get(_ p: JSONObject) -> Any {
        let pb = NSPasteboard.general
        if pb.types?.contains(concealed) == true { return ["text": "", "concealed": true] }
        var d: JSONObject = ["text": pb.string(forType: .string) ?? ""]
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !urls.isEmpty {
            d["files"] = urls.map { $0.path }
        }
        return d
    }

    static func set(_ p: JSONObject) -> Any {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(p.str("text") ?? "", forType: .string)
        return ["ok": true]
    }
}
