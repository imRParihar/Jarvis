import AppKit
import ApplicationServices

final class Watcher {
    static let shared = Watcher()

    private(set) var active = false
    private var monitors: [Any] = []
    private var activation: NSObjectProtocol?
    private var dir: URL?
    private var started = Date()
    private var events: [JSONObject] = []
    private var finished: JSONObject?
    private let lock = NSLock()
    private var typingElement: AXUIElement?
    private var typingTarget: JSONObject?
    private var typingApp: JSONObject?
    private var shots = 0
    private var pasteCount = 0
    private var lastPid: pid_t?
    private var lastPoint: CGPoint?
    private var tap: CFMachPort?
    private var tapSource: CFRunLoopSource?
    private let me = ProcessInfo.processInfo.processIdentifier

    private static let named: [UInt16: String] = [
        36: "return", 76: "enter", 48: "tab", 53: "escape", 51: "delete", 117: "forwarddelete", 123: "left", 124: "right",
        125: "down", 126: "up", 115: "home", 119: "end", 116: "pageup", 121: "pagedown", 49: "space", 122: "f1", 120: "f2",
        99: "f3", 118: "f4", 96: "f5", 97: "f6", 98: "f7", 100: "f8", 101: "f9", 109: "f10", 103: "f11", 111: "f12",
    ]

    @MainActor
    func start(_ p: JSONObject) throws -> JSONObject {
        guard AX.trusted else { throw HandsError("Accessibility permission is needed to watch your steps") }
        if active { _ = finish() }
        guard let path = p.str("dir") else { throw HandsError("dir required") }
        let d = URL(fileURLWithPath: path)
        try FileManager.default.createDirectory(at: d.appendingPathComponent("shots"), withIntermediateDirectories: true)
        lock.lock()
        dir = d
        events = []
        lock.unlock()
        finished = nil
        shots = 0
        pasteCount = NSPasteboard.general.changeCount
        started = Date()
        typingElement = nil
        active = true
        if !installTap(), let m = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown], handler: { [weak self] e in
            guard let cg = e.cgEvent else { return }
            self?.mouse(cg, right: e.type == .rightMouseDown)
        }) {
            monitors.append(m)
        }
        if let m = NSEvent.addGlobalMonitorForEvents(matching: [.keyDown], handler: { [weak self] e in self?.key(e) }) {
            monitors.append(m)
        }
        activation = NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil,
                                                                       queue: .main) { [weak self] n in
            guard let app = n.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication else { return }
            self?.switched(to: app)
        }
        if let front = Apps.frontmost(), !Apps.isSelf(front) {
            switched(to: front)
            if let b = front.bundleIdentifier { captureURL(0, bundle: b) }
        }
        StatusBar.shared.update()
        Log.info("watch: started in \(d.path)")
        return ["ok": true, "dir": d.path]
    }

    @MainActor
    func finish() -> JSONObject {
        if active {
            flushTyping()
            checkClipboard()
            for m in monitors { NSEvent.removeMonitor(m) }
            monitors = []
            if let t = tap { CGEvent.tapEnable(tap: t, enable: false) }
            if let src = tapSource { CFRunLoopRemoveSource(CFRunLoopGetMain(), src, .commonModes) }
            tap = nil
            tapSource = nil
            if let a = activation { NSWorkspace.shared.notificationCenter.removeObserver(a) }
            activation = nil
            active = false
            lock.lock()
            let evs = events
            lock.unlock()
            let result: JSONObject = ["events": evs, "count": evs.count, "seconds": elapsed(), "dir": dir?.path ?? ""]
            if let d = dir, let data = try? JSONSerialization.data(withJSONObject: result, options: [.prettyPrinted]) {
                try? data.write(to: d.appendingPathComponent("events.json"))
            }
            finished = result
            StatusBar.shared.update()
            Log.info("watch: stopped with \(evs.count) events")
        }
        return finished ?? ["events": [], "count": 0, "seconds": 0, "dir": ""]
    }

    @MainActor
    func mark() throws -> JSONObject {
        guard active else { throw HandsError("not watching") }
        let pt = Input.cursor
        guard let owner = ownerOfWindow(at: pt), owner != me, let app = NSRunningApplication(processIdentifier: owner) else {
            throw HandsError("there's no app under the pointer")
        }
        let appEl = AXUIElementCreateApplication(owner)
        AXUIElementSetMessagingTimeout(appEl, 0.8)
        guard let el = element(at: pt, in: appEl, owner: owner) else {
            throw HandsError("nothing under the pointer can be identified")
        }
        flushTyping()
        checkClipboard()
        var target = AX.locator(of: el).1
        if let f = frameRect(target), f.width > 0, f.height > 0 {
            target["offset"] = [Int(pt.x - f.minX), Int(pt.y - f.minY)]
        }
        var ev: JSONObject = ["kind": "click", "app": appInfo(app), "target": target, "marked": true, "point": [Int(pt.x), Int(pt.y)]]
        if let w = AX.attr(appEl, kAXFocusedWindowAttribute) ?? AX.attr(appEl, kAXMainWindowAttribute) {
            let form = AX.formFields(in: w as! AXUIElement)
            if !form.isEmpty { ev["form"] = form }
        }
        let idx = append(ev)
        if idx >= 0 {
            shoot(idx, around: frameRect(target) ?? CGRect(x: pt.x - 40, y: pt.y - 20, width: 80, height: 40))
            if let b = app.bundleIdentifier { captureURL(idx, bundle: b) }
        }
        return ["ok": true, "target": target, "app": appInfo(app)]
    }

    private func element(at pt: CGPoint, in appEl: AXUIElement, owner: pid_t) -> AXUIElement? {
        var hit: AXUIElement?
        let found = AXUIElementCopyElementAtPosition(appEl, Float(pt.x), Float(pt.y), &hit) == .success ? hit : nil
        if let el = found, !["AXSheet", "AXWindow", "AXDrawer", "AXApplication"].contains(AX.info(el).role) { return el }
        let sys = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(sys, 0.6)
        var deep: AXUIElement?
        if AXUIElementCopyElementAtPosition(sys, Float(pt.x), Float(pt.y), &deep) == .success, let el = deep {
            var pid: pid_t = 0
            AXUIElementGetPid(el, &pid)
            if pid == owner { return el }
        }
        return found
    }

    func status() -> JSONObject {
        lock.lock()
        defer { lock.unlock() }
        return ["active": active, "count": events.count, "seconds": active ? elapsed() : 0, "dir": dir?.path ?? ""]
    }

    private func elapsed() -> Double { (Date().timeIntervalSince(started) * 100).rounded() / 100 }

    func note(_ text: String, from: Date? = nil, to: Date? = nil) {
        guard active else { return }
        func at(_ d: Date?) -> Double { max(0, ((d ?? Date()).timeIntervalSince(started) * 100).rounded() / 100) }
        var ev: JSONObject = ["kind": "say", "text": text, "end": at(to)]
        if let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier != me { ev["app"] = appInfo(app) }
        let idx = append(ev)
        patch(idx, ["t": at(from)])
    }

    private func appInfo(_ app: NSRunningApplication) -> JSONObject {
        ["name": app.localizedName ?? "", "bundle_id": app.bundleIdentifier ?? ""]
    }

    private func append(_ e: JSONObject) -> Int {
        lock.lock()
        defer { lock.unlock() }
        guard events.count < 3000 else { return -1 }
        var e = e
        e["t"] = elapsed()
        events.append(e)
        return events.count - 1
    }

    private func patch(_ idx: Int, _ values: JSONObject) {
        lock.lock()
        defer { lock.unlock() }
        guard idx >= 0, idx < events.count else { return }
        for (k, v) in values { events[idx][k] = v }
    }

    private func synthetic(_ e: NSEvent) -> Bool {
        e.cgEvent?.getIntegerValueField(.eventSourceUserData) == Input.tag
    }

    private func installTap() -> Bool {
        let mask = (1 << CGEventType.leftMouseDown.rawValue) | (1 << CGEventType.rightMouseDown.rawValue)
        let callback: CGEventTapCallBack = { _, type, event, refcon in
            guard let refcon else { return Unmanaged.passUnretained(event) }
            let w = Unmanaged<Watcher>.fromOpaque(refcon).takeUnretainedValue()
            if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
                if let t = w.tap { CGEvent.tapEnable(tap: t, enable: true) }
            } else if type == .leftMouseDown || type == .rightMouseDown {
                w.mouse(event, right: type == .rightMouseDown)
            }
            return Unmanaged.passUnretained(event)
        }
        guard let t = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .defaultTap,
                                        eventsOfInterest: CGEventMask(mask), callback: callback,
                                        userInfo: Unmanaged.passUnretained(self).toOpaque()) else {
            Log.info("watch: event tap unavailable, using the slower monitor")
            return false
        }
        let src = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, t, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), src, .commonModes)
        CGEvent.tapEnable(tap: t, enable: true)
        tap = t
        tapSource = src
        return true
    }

    private func checkClipboard() {
        let pb = NSPasteboard.general
        guard pb.changeCount != pasteCount else { return }
        pasteCount = pb.changeCount
        let types = Set((pb.types ?? []).map(\.rawValue))
        if types.contains("org.nspasteboard.ConcealedType") || types.contains("org.nspasteboard.TransientType") { return }
        guard let s = pb.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty, s.count <= 2000 else { return }
        var ev: JSONObject = ["kind": "clipboard", "text": s]
        if s.count <= 200, let pid = lastPid {
            let appEl = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(appEl, 0.8)
            if let w = AX.attr(appEl, kAXFocusedWindowAttribute) ?? AX.attr(appEl, kAXMainWindowAttribute),
               let el = AX.showing(s, in: w as! AXUIElement, around: lastPoint) {
                ev["source"] = AX.locator(of: el).1
            }
        }
        if let app = Apps.frontmost(), !Apps.isSelf(app) { ev["app"] = appInfo(app) }
        _ = append(ev)
    }

    private func switched(to app: NSRunningApplication) {
        guard active, !Apps.isSelf(app) else { return }
        flushTyping()
        checkClipboard()
        AX.prepareApp(app)
        lock.lock()
        let last = events.last
        lock.unlock()
        if last?.str("kind") == "app", (last?["app"] as? JSONObject)?.str("bundle_id") == app.bundleIdentifier { return }
        _ = append(["kind": "app", "app": appInfo(app)])
    }

    private func frameRect(_ target: JSONObject) -> CGRect? {
        guard let f = target["frame"] as? [Int], f.count == 4 else { return nil }
        return CGRect(x: f[0], y: f[1], width: f[2], height: f[3])
    }

    private func mouse(_ cg: CGEvent, right: Bool) {
        guard active, cg.getIntegerValueField(.eventSourceUserData) != Input.tag else { return }
        flushTyping()
        checkClipboard()
        let pt = cg.location
        var ev: JSONObject = ["kind": "click", "point": [Int(pt.x), Int(pt.y)]]
        guard let owner = ownerOfWindow(at: pt) else { return }
        if owner == me { return }
        let app = NSRunningApplication(processIdentifier: owner) ?? Apps.frontmost()
        if let b = app?.bundleIdentifier, Self.terminals.contains(b) { return }
        lastPid = owner
        lastPoint = pt
        var target: JSONObject = [:]
        var pressed: AXUIElement?
        let appEl = AXUIElementCreateApplication(owner)
        AXUIElementSetMessagingTimeout(appEl, 0.6)
        if let el = element(at: pt, in: appEl, owner: owner) {
            (pressed, target) = AX.locator(of: el)
        }
        guard let app, !Apps.isSelf(app) else { return }
        if let wf = target["window_frame"] as? [Int], wf.count == 4 {
            target["rel"] = [Int(pt.x) - wf[0], Int(pt.y) - wf[1]]
        }
        if let f = frameRect(target), f.width > 0, f.height > 0 {
            target["offset"] = [Int(pt.x - f.minX), Int(pt.y - f.minY)]
        }
        ev["app"] = appInfo(app)
        ev["target"] = target
        if !right, (target["role"] as? String) == "AXButton", let el = pressed,
           let w = AX.attr(el, kAXWindowAttribute) ?? AX.attr(appEl, kAXFocusedWindowAttribute) {
            let form = AX.formFields(in: w as! AXUIElement, budget: 0.25)
            if !form.isEmpty { ev["form"] = form }
        }
        if right { ev["button"] = "right" }
        let clicks = Int(cg.getIntegerValueField(.mouseEventClickState))
        if clicks > 1 { ev["count"] = clicks }
        let idx = append(ev)
        guard idx >= 0 else { return }
        shoot(idx, around: frameRect(target) ?? CGRect(x: pt.x - 40, y: pt.y - 20, width: 80, height: 40))
        if let b = app.bundleIdentifier { captureURL(idx, bundle: b) }
    }

    private func ownerOfWindow(at pt: CGPoint) -> pid_t? {
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            return Apps.frontmost()?.processIdentifier
        }
        for w in list {
            guard let pid = w[kCGWindowOwnerPID as String] as? pid_t, pid != me,
                  let b = w[kCGWindowBounds as String] as? [String: CGFloat],
                  ((w[kCGWindowAlpha as String] as? Double) ?? 1) > 0.05 else { continue }
            let r = CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0)
            let layer = (w[kCGWindowLayer as String] as? Int) ?? 0
            if layer > 0, let screen = NSScreen.screens.first?.frame, r.width >= screen.width, r.height >= screen.height { continue }
            if r.contains(pt) {
                if (w[kCGWindowOwnerName as String] as? String) == "Window Server" { return Apps.frontmost()?.processIdentifier }
                return pid
            }
        }
        return Apps.frontmost()?.processIdentifier
    }

    private func focusedElement() -> AXUIElement? {
        let sys = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(sys, 0.5)
        guard let f = AX.attr(sys, kAXFocusedUIElementAttribute), CFGetTypeID(f) == AXUIElementGetTypeID() else { return nil }
        return (f as! AXUIElement)
    }

    private func isTextInput(_ el: AXUIElement) -> Bool {
        let role = AX.string(el, kAXRoleAttribute) ?? ""
        return AX.textRoles.contains(role) || role == "AXSecureTextField"
    }

    static let terminals: Set<String> = ["com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "com.mitchellh.ghostty",
                                         "net.kovidgoyal.kitty", "io.alacritty", "com.github.wez.wezterm"]

    private func key(_ e: NSEvent) {
        guard active, !synthetic(e), !e.isARepeat else { return }
        if let front = NSWorkspace.shared.frontmostApplication, Apps.isSelf(front) { return }
        if let b = NSWorkspace.shared.frontmostApplication?.bundleIdentifier, Self.terminals.contains(b) {
            flushTyping()
            return
        }
        checkClipboard()
        let flags = e.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags.contains(.option), e.keyCode == 49 { return }
        let name = Self.named[e.keyCode]
        let char = (e.charactersIgnoringModifiers ?? "").lowercased()
        let focused = focusedElement()
        let inText = focused.map(isTextInput) ?? false
        if flags.contains(.command) || flags.contains(.control) {
            if flags.contains(.command), !flags.contains(.control), ["v", "x", "z"].contains(char), inText, let f = focused {
                typing(f)
                return
            }
            flushTyping()
            var parts: [String] = []
            if flags.contains(.command) { parts.append("cmd") }
            if flags.contains(.control) { parts.append("ctrl") }
            if flags.contains(.option) { parts.append("option") }
            if flags.contains(.shift) { parts.append("shift") }
            parts.append(name ?? char)
            emitKey(parts.joined(separator: "+"))
            return
        }
        if let n = name {
            if ["return", "enter", "tab", "escape"].contains(n) {
                flushTyping()
                emitKey(flags.contains(.shift) ? "shift+\(n)" : n)
            } else if inText, let f = focused {
                typing(f)
            } else {
                emitKey(n)
            }
            return
        }
        if inText, let f = focused {
            typing(f)
        } else if !char.isEmpty {
            emitKey(char)
        }
    }

    private func emitKey(_ combo: String) {
        lock.lock()
        if let last = events.last, last.str("kind") == "key", last.str("combo") == combo,
           elapsed() - ((last["t"] as? Double) ?? 0) < 1.5 {
            events[events.count - 1]["repeat"] = ((last["repeat"] as? Int) ?? 1) + 1
            events[events.count - 1]["t"] = elapsed()
            lock.unlock()
            return
        }
        lock.unlock()
        var ev: JSONObject = ["kind": "key", "combo": combo]
        if let app = Apps.frontmost(), !Apps.isSelf(app) { ev["app"] = appInfo(app) }
        _ = append(ev)
    }

    private func typing(_ el: AXUIElement) {
        if let cur = typingElement, CFEqual(cur, el) { return }
        flushTyping()
        typingElement = el
        typingTarget = AX.locator(of: el).1
        var pid: pid_t = 0
        AXUIElementGetPid(el, &pid)
        lastPid = pid
        typingApp = NSRunningApplication(processIdentifier: pid).map(appInfo)
    }

    private func flushTyping() {
        guard let el = typingElement, let target = typingTarget else { return }
        typingElement = nil
        typingTarget = nil
        let i = AX.info(el)
        var ev: JSONObject = ["kind": "type", "app": typingApp ?? [:], "target": target]
        if i.subrole == "AXSecureTextField" || i.role == "AXSecureTextField" {
            ev["secret"] = true
        } else {
            let v = i.value ?? ""
            if v.isEmpty { return }
            ev["text"] = String(v.prefix(4000))
        }
        let idx = append(ev)
        guard idx >= 0 else { return }
        if let r = frameRect(target) { shoot(idx, around: r) }
        if let b = typingApp?.str("bundle_id") { captureURL(idx, bundle: b) }
    }

    private func shoot(_ idx: Int, around r: CGRect) {
        guard let d = dir, let screen = NSScreen.screens.first?.frame else { return }
        var region = r.insetBy(dx: -180, dy: -110)
        if region.width < 420 { region = region.insetBy(dx: -(420 - region.width) / 2, dy: 0) }
        if region.height < 240 { region = region.insetBy(dx: 0, dy: -(240 - region.height) / 2) }
        region = region.intersection(CGRect(origin: .zero, size: screen.size)).integral
        guard region.width > 40, region.height > 40 else { return }
        shots += 1
        let name = String(format: "step-%03d.jpg", shots)
        let url = d.appendingPathComponent("shots").appendingPathComponent(name)
        patch(idx, ["shot": "shots/\(name)"])
        Task.detached {
            if let img = try? await Screen.captureImage(region: region, outWidth: Int(region.width), outHeight: Int(region.height), cursor: false),
               let data = try? Screen.encode(img, format: "jpeg", quality: 0.7) {
                try? data.write(to: url)
            }
        }
    }

    private func captureURL(_ idx: Int, bundle: String) {
        let script: String
        if AX.chromium.contains(bundle) {
            script = "tell application id \"\(bundle)\" to get {URL, title} of active tab of front window"
        } else if bundle == "com.apple.Safari" {
            script = "tell application id \"com.apple.Safari\" to get {URL, name} of front document"
        } else {
            return
        }
        DispatchQueue.global(qos: .utility).async { [weak self] in
            let r = Script.osascript(script, timeout: 1.5)
            let parts = r.stdout.trimmingCharacters(in: .newlines).components(separatedBy: ", ")
            guard r.status == 0, let url = parts.first, url.hasPrefix("http") || url.hasPrefix("file") else { return }
            self?.patch(idx, ["url": url, "page_title": parts.dropFirst().joined(separator: ", ")])
        }
    }
}
