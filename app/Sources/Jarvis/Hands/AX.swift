import AppKit
import ApplicationServices

enum AX {
    static var trusted: Bool { AXIsProcessTrusted() }

    static func requestTrust() {
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        _ = AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
    }

    private static let registryLock = NSLock()
    private static var registry: [Int: (AXUIElement, pid_t)] = [:]
    private static var nextID = 1
    private static var snapshotStarts: [Int] = []

    private static var meta: [Int: (role: String, name: String, frame: CGRect?)] = [:]

    static func register(_ el: AXUIElement, pid: pid_t, info i: Info? = nil) -> Int {
        let i = i ?? info(el)
        let l = label(i)
        registryLock.lock()
        defer { registryLock.unlock() }
        let id = nextID
        nextID += 1
        registry[id] = (el, pid)
        meta[id] = (i.role, l.isEmpty ? (i.value ?? "") : l, i.frame)
        return id
    }

    static func waitEnabled(_ el: AXUIElement, seconds: Double = 3) -> Bool {
        let deadline = Date().addingTimeInterval(seconds)
        while true {
            var v: CFTypeRef?
            let err = AXUIElementCopyAttributeValue(el, kAXEnabledAttribute as CFString, &v)
            if err != .success || (v as? Bool) != false { return true }
            if Date() > deadline { return false }
            usleep(200_000)
        }
    }

    static func live(_ id: Int) throws -> (AXUIElement, pid_t) {
        let (el, pid) = try element(id)
        var role: CFTypeRef?
        if AXUIElementCopyAttributeValue(el, kAXRoleAttribute as CFString, &role) != .invalidUIElement { return (el, pid) }
        registryLock.lock()
        let m = meta[id]
        registryLock.unlock()
        let gone = HandsError("element [\(id)] is gone — the app redrew its window; look again with ui view")
        guard let m, !m.role.isEmpty, let app = NSRunningApplication(processIdentifier: pid) else { throw gone }
        var best: (AXUIElement, CGFloat)?
        var visited = 0
        func walk(_ cur: AXUIElement, depth: Int) {
            if visited > 6000 || depth > 60 { return }
            visited += 1
            let i = info(cur)
            if i.role == m.role {
                let l = label(i)
                let name = l.isEmpty ? (i.value ?? "") : l
                if name == m.name {
                    var d: CGFloat = 0
                    if let a = m.frame, let b = i.frame { d = hypot(a.midX - b.midX, a.midY - b.midY) }
                    if m.name.isEmpty && d > 40 { return }
                    if best == nil || d < best!.1 { best = (cur, d) }
                }
            }
            for c in i.children { walk(c, depth: depth + 1) }
        }
        walk(windowRoot(app), depth: 0)
        guard let found = best?.0 else { throw gone }
        registryLock.lock()
        registry[id] = (found, pid)
        registryLock.unlock()
        return (found, pid)
    }

    static func beginSnapshot() {
        registryLock.lock()
        snapshotStarts.append(nextID)
        if snapshotStarts.count > 10 {
            let cutoff = snapshotStarts.removeFirst()
            _ = cutoff
            let keepFrom = snapshotStarts.first ?? nextID
            registry = registry.filter { $0.key >= keepFrom }
            meta = meta.filter { $0.key >= keepFrom }
        }
        registryLock.unlock()
    }

    static func element(_ id: Int) throws -> (AXUIElement, pid_t) {
        registryLock.lock()
        defer { registryLock.unlock() }
        guard let e = registry[id] else {
            throw HandsError("element [\(id)] is unknown or stale; take a new ui snapshot")
        }
        return e
    }

    static func attr(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
        var v: CFTypeRef?
        let err = AXUIElementCopyAttributeValue(el, name as CFString, &v)
        return err == .success ? v : nil
    }

    static func string(_ el: AXUIElement, _ name: String) -> String? {
        guard let v = attr(el, name) else { return nil }
        if let s = v as? String { return s }
        if let a = v as? NSAttributedString { return a.string }
        return nil
    }

    static func children(_ el: AXUIElement) -> [AXUIElement] {
        (attr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? []
    }

    static func frame(_ el: AXUIElement) -> CGRect? {
        guard let pv = attr(el, kAXPositionAttribute), let sv = attr(el, kAXSizeAttribute),
              CFGetTypeID(pv) == AXValueGetTypeID(), CFGetTypeID(sv) == AXValueGetTypeID() else { return nil }
        var p = CGPoint.zero, s = CGSize.zero
        AXValueGetValue(pv as! AXValue, .cgPoint, &p)
        AXValueGetValue(sv as! AXValue, .cgSize, &s)
        return CGRect(origin: p, size: s)
    }

    private static let batchNames: [String] = [
        kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute,
        kAXEnabledAttribute, kAXFocusedAttribute, kAXPositionAttribute, kAXSizeAttribute, kAXChildrenAttribute,
        kAXPlaceholderValueAttribute, kAXIdentifierAttribute, kAXSelectedAttribute, kAXHelpAttribute,
    ]

    struct Info {
        var role = "", subrole = "", title = "", desc = "", value: String?, placeholder = "", ident = "", help = ""
        var enabled = true, focused = false, selected = false
        var frame: CGRect?
        var children: [AXUIElement] = []
    }

    static func info(_ el: AXUIElement) -> Info {
        var out = Info()
        var values: CFArray?
        let err = AXUIElementCopyMultipleAttributeValues(el, batchNames as CFArray, AXCopyMultipleAttributeOptions(rawValue: 0), &values)
        guard err == .success, let arr = values as? [Any], arr.count == batchNames.count else { return out }
        func clean(_ v: Any) -> Any? {
            let cf = v as CFTypeRef
            if CFGetTypeID(cf) == AXValueGetTypeID(), AXValueGetType(cf as! AXValue) == .axError { return nil }
            return v
        }
        func s(_ v: Any?) -> String {
            guard let v else { return "" }
            if let x = v as? String { return x }
            if let x = v as? NSAttributedString { return x.string }
            return ""
        }
        let v = arr.map(clean)
        out.role = s(v[0]); out.subrole = s(v[1]); out.title = s(v[2]); out.desc = s(v[3])
        if let raw = v[4] {
            if let x = raw as? String { out.value = x }
            else if let x = raw as? NSAttributedString { out.value = x.string }
            else if let x = raw as? NSNumber { out.value = x.stringValue }
        }
        out.enabled = (v[5] as? Bool) ?? true
        out.focused = (v[6] as? Bool) ?? false
        if let pv = v[7], let sv = v[8] {
            var p = CGPoint.zero, sz = CGSize.zero
            AXValueGetValue(pv as! AXValue, .cgPoint, &p)
            AXValueGetValue(sv as! AXValue, .cgSize, &sz)
            out.frame = CGRect(origin: p, size: sz)
        }
        out.children = (v[9] as? [AXUIElement]) ?? []
        out.placeholder = s(v[10]); out.ident = s(v[11])
        out.selected = (v[12] as? Bool) ?? false
        out.help = s(v[13])
        return out
    }

    static let structural: Set<String> = [
        "AXGroup", "AXScrollArea", "AXSplitGroup", "AXLayoutArea", "AXLayoutItem", "AXUnknown", "AXSplitter",
        "AXGrowArea", "AXMatte", "AXRuler", "AXRulerMarker", "AXLevelIndicator", "AXBrowser", "AXGenericElement",
    ]

    static let chromium: Set<String> = [
        "com.google.Chrome", "com.google.Chrome.canary", "com.brave.Browser", "com.microsoft.edgemac",
        "company.thebrowser.Browser", "com.vivaldi.Vivaldi", "org.chromium.Chromium",
    ]

    static func prepareApp(_ app: NSRunningApplication) {
        let el = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(el, 1.0)
        let isElectron: Bool = {
            guard let url = app.bundleURL else { return false }
            return FileManager.default.fileExists(atPath: url.appendingPathComponent("Contents/Frameworks/Electron Framework.framework").path)
        }()
        if isElectron {
            AXUIElementSetAttributeValue(el, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        }
        if let b = app.bundleIdentifier, chromium.contains(b) {
            AXUIElementSetAttributeValue(el, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        }
    }

    static func resolveApp(_ p: JSONObject) throws -> NSRunningApplication {
        if let pid = p.int("pid"), let app = NSRunningApplication(processIdentifier: pid_t(pid)) { return app }
        if let b = p.str("bundle_id"), !b.isEmpty, let app = NSRunningApplication.runningApplications(withBundleIdentifier: b).first { return app }
        if let name = p.str("app"), !name.isEmpty, name.lowercased() != "frontmost" {
            if let app = Apps.findRunning(name) { return app }
            throw HandsError("app not running: \(name)")
        }
        guard let front = Apps.frontmost() else { throw HandsError("no frontmost app") }
        return front
    }

    static func roleName(_ info: Info) -> String {
        var r = info.role.hasPrefix("AX") ? String(info.role.dropFirst(2)) : info.role
        if info.role == "AXStaticText" { r = "text" }
        if info.role == "AXTextField" && info.subrole == "AXSearchField" { r = "searchfield" }
        if info.role == "AXTextField" && info.subrole == "AXSecureTextField" { r = "securefield" }
        if info.role == "AXButton", info.subrole == "AXCloseButton" { r = "closebutton" }
        return r.lowercased()
    }

    static func clip(_ s: String, _ n: Int) -> String {
        let t = s.replacingOccurrences(of: "\n", with: " ").trimmingCharacters(in: .whitespacesAndNewlines)
        return t.count > n ? String(t.prefix(n)) + "…" : t
    }

    static func label(_ i: Info) -> String {
        for c in [i.title, i.desc, i.placeholder, i.help] where !c.trimmingCharacters(in: .whitespaces).isEmpty {
            return c
        }
        return ""
    }

    static func snapshot(_ p: JSONObject) throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let maxNodes = p.int("max_nodes") ?? 300
        let maxDepth = p.int("max_depth") ?? 40
        var root: AXUIElement
        var pid: pid_t
        var header = ""

        beginSnapshot()
        if let rid = p.int("root") {
            (root, pid) = try live(rid)
            header = "subtree of [\(rid)]"
        } else {
            let app = try resolveApp(p)
            prepareApp(app)
            pid = app.processIdentifier
            let appEl = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(appEl, 1.0)
            header = "app: \(app.localizedName ?? "?") (\(app.bundleIdentifier ?? "?")) pid \(pid)"
            if let w = attr(appEl, kAXFocusedWindowAttribute) {
                root = w as! AXUIElement
            } else if let w = attr(appEl, kAXMainWindowAttribute) {
                root = w as! AXUIElement
            } else if let ws = attr(appEl, kAXWindowsAttribute) as? [AXUIElement], let w = ws.first {
                root = w
            } else {
                root = appEl
                header += " (no windows)"
            }
        }

        var lines: [String] = [header]
        var count = 0
        var truncated = false

        func walk(_ el: AXUIElement, depth: Int, indent: Int) {
            if count >= maxNodes { truncated = true; return }
            if depth > maxDepth { return }
            let i = info(el)
            if let f = i.frame, (f.width < 1 || f.height < 1), i.role != "AXWindow", i.role != "AXMenuBar" {
                return
            }
            let lab = label(i)
            let value = i.value.map { clip($0, 160) } ?? ""
            let isStructural = structural.contains(i.role) && lab.isEmpty
            let skipImage = i.role == "AXImage" && lab.isEmpty
            let skipText = i.role == "AXStaticText" && value.isEmpty && lab.isEmpty
            var nextIndent = indent
            if !(isStructural || skipImage || skipText) {
                let id = register(el, pid: pid)
                var line = String(repeating: " ", count: min(indent, 14)) + "[\(id)] " + roleName(i)
                if !lab.isEmpty { line += " \"\(clip(lab, 90))\"" }
                if i.role == "AXStaticText" {
                    if lab.isEmpty || lab != i.value { line += " \"\(value)\"" }
                } else if !value.isEmpty {
                    if i.role == "AXCheckBox" || i.role == "AXRadioButton" {
                        line += value == "1" ? " (on)" : " (off)"
                    } else if i.role != "AXWindow" {
                        line += " value=\"\(value)\""
                    }
                }
                if !i.enabled { line += " (disabled)" }
                if i.focused { line += " (focused)" }
                if i.selected { line += " (selected)" }
                lines.append(line)
                count += 1
                nextIndent = indent + 1
            }
            for c in i.children {
                if count >= maxNodes { truncated = true; break }
                walk(c, depth: depth + 1, indent: nextIndent)
            }
        }

        walk(root, depth: 0, indent: 0)
        if count < 3, p.int("root") == nil {
            usleep(350_000)
            lines = [header]
            count = 0
            walk(root, depth: 0, indent: 0)
        }

        if p.int("root") == nil, p.bool("include_menu") ?? true {
            let appEl = AXUIElementCreateApplication(pid)
            if let mb = attr(appEl, kAXMenuBarAttribute) {
                let titles = children(mb as! AXUIElement).compactMap { string($0, kAXTitleAttribute) }.filter { !$0.isEmpty }
                if !titles.isEmpty { lines.append("menubar: " + titles.joined(separator: " | ")) }
            }
        }
        if truncated { lines.append("… truncated at \(maxNodes) nodes; use root=<id> to expand a subtree or raise max_nodes") }
        return ["outline": lines.joined(separator: "\n"), "nodes": count, "pid": Int(pid)]
    }

    static func act(_ p: JSONObject) async throws -> Any {
        guard let id = p.int("id") else { throw HandsError("id required") }
        let (el, _) = try live(id)
        let op = p.str("op") ?? "press"
        if ["press", "click", "double_click", "pick", "confirm", "set_value", "type"].contains(op) { _ = waitEnabled(el) }
        let startFrame = frame(el)
        func perform(_ action: String) -> AXError { AXUIElementPerformAction(el, action as CFString) }
        var via = "ax"
        switch op {
        case "press", "click":
            let err = perform(kAXPressAction)
            if err != .success {
                guard let f = frame(el) else { throw HandsError("press failed (\(err.rawValue)) and element has no frame") }
                Input.click(at: CGPoint(x: f.midX, y: f.midY))
                via = "click"
            }
        case "double_click":
            guard let f = frame(el) else { throw HandsError("element has no frame") }
            Input.click(at: CGPoint(x: f.midX, y: f.midY), count: 2)
            via = "click"
        case "right_click", "show_menu":
            if perform(kAXShowMenuAction) != .success {
                guard let f = frame(el) else { throw HandsError("element has no frame") }
                Input.click(at: CGPoint(x: f.midX, y: f.midY), button: "right")
                via = "click"
            }
        case "focus":
            let err = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
            if err != .success {
                guard let f = frame(el) else { throw HandsError("focus failed (\(err.rawValue))") }
                Input.click(at: CGPoint(x: f.midX, y: f.midY))
                via = "click"
            }
        case "set_value", "type":
            let value = p.str("value") ?? ""
            _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
            let err = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, value as CFString)
            let readBack = string(el, kAXValueAttribute)
            if err != .success || (readBack != nil && readBack != value) {
                if let f = frame(el) { Input.click(at: CGPoint(x: f.midX, y: f.midY)) }
                usleep(80_000)
                try Input.key("cmd+a")
                if value.count > 80 { Input.paste(value) } else { Input.type(value) }
                via = "keyboard"
            }
        case "select":
            let err = AXUIElementSetAttributeValue(el, kAXSelectedAttribute as CFString, kCFBooleanTrue)
            if err != .success { throw HandsError("select failed (\(err.rawValue))") }
        case "raise":
            _ = perform(kAXRaiseAction)
        case "pick":
            _ = perform(kAXPickAction)
        case "confirm":
            _ = perform(kAXConfirmAction)
        case "cancel":
            _ = perform(kAXCancelAction)
        case "increment":
            _ = perform(kAXIncrementAction)
        case "decrement":
            _ = perform(kAXDecrementAction)
        case "scroll_into_view":
            _ = perform("AXScrollToVisible")
        default:
            throw HandsError("unknown op: \(op)")
        }
        usleep(120_000)
        let after = info(el)
        var result: JSONObject = ["ok": true, "via": via, "role": roleName(after)]
        if let f = startFrame { result["frame"] = [Int(f.minX), Int(f.minY), Int(f.width), Int(f.height)] }
        if let v = after.value { result["value"] = clip(v, 200) }
        result["focused"] = after.focused
        return result
    }

    static let actionableRoles: Set<String> = [
        "AXButton", "AXMenuItem", "AXMenuBarItem", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXLink",
        "AXTab", "AXDisclosureTriangle", "AXCell", "AXRow", "AXTextField", "AXTextArea", "AXComboBox", "AXSlider", "AXIncrementor",
        "AXSearchField", "AXStaticText", "AXImage",
    ]

    static func findByLabel(root: AXUIElement, pid: pid_t, label: String, role: String?, limit: Int = 5, minScore: Double = 0.8) -> [(AXUIElement, Info)] {
        ranked(root: root, label: label, role: role, minScore: minScore).prefix(limit).map { ($0.el, $0.info) }
    }

    static func windowRoot(_ app: NSRunningApplication) -> AXUIElement {
        let appEl = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(appEl, 1.0)
        if let w = attr(appEl, kAXFocusedWindowAttribute) { return w as! AXUIElement }
        if let w = attr(appEl, kAXMainWindowAttribute) { return w as! AXUIElement }
        return appEl
    }

    static func pressLabels(_ p: JSONObject) async throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let app = try resolveApp(p)
        prepareApp(app)
        let labels = (p["labels"] as? [String]) ?? (p.str("label").map { [$0] } ?? [])
        guard !labels.isEmpty else { throw HandsError("labels required") }
        let role = p.str("role")
        var pressed: [String] = []
        var frames: [[Int]] = []
        var via = "ax"
        for label in labels {
            let root = windowRoot(app)
            let hits = findByLabel(root: root, pid: app.processIdentifier, label: label, role: role, limit: 2)
            guard let (el, i) = hits.first else {
                let close = ranked(root: root, label: label, role: nil, minScore: 0.25).prefix(5).map { c -> String in
                    "[\(register(c.el, pid: app.processIdentifier))] \(roleName(c.info)) “\(clip(self.label(c.info).isEmpty ? (c.info.value ?? "") : self.label(c.info), 70))”"
                }
                throw HandsError("no control named “\(label)” in \(app.localizedName ?? "app")"
                                 + (pressed.isEmpty ? "" : " (pressed so far: \(pressed.joined(separator: " → ")))")
                                 + (close.isEmpty ? "" : ". Closest: " + close.joined(separator: "; ")))
            }
            if let f = i.frame { frames.append([Int(f.minX), Int(f.minY), Int(f.width), Int(f.height)]) }
            if !i.enabled, !waitEnabled(el) {
                throw HandsError("“\(label)” is disabled in \(app.localizedName ?? "the app") and didn't become available within 3 s"
                                 + (pressed.isEmpty ? "" : " (pressed so far: \(pressed.joined(separator: " → ")))"))
            }
            let err = AXUIElementPerformAction(el, kAXPressAction as CFString)
            via = "ax"
            if err != .success {
                guard let f = i.frame else { throw HandsError("could not press “\(label)” (\(err.rawValue))") }
                Input.click(at: CGPoint(x: f.midX, y: f.midY))
                via = "click"
            }
            pressed.append(label)
            usleep(60_000)
        }
        return ["ok": true, "pressed": pressed, "frames": frames, "via": via]
    }

    static func find(_ p: JSONObject) throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let app = try resolveApp(p)
        prepareApp(app)
        guard let query = p.str("label") else { throw HandsError("label required") }
        let root = windowRoot(app)
        let all = ranked(root: root, label: query, role: p.str("role"), minScore: 0.25)
        func row(_ c: Ranked) -> JSONObject {
            let id = register(c.el, pid: app.processIdentifier)
            let l = label(c.info)
            var d: JSONObject = ["id": id, "role": roleName(c.info), "label": clip(l.isEmpty ? (c.info.value ?? "") : l, 90),
                                 "score": (c.score * 100).rounded() / 100]
            if let v = c.info.value, !l.isEmpty { d["value"] = clip(v, 90) }
            if let f = c.info.frame { d["center"] = [Int(f.midX), Int(f.midY)] }
            return d
        }
        let good = all.filter { $0.score >= 0.7 }
        return ["matches": good.prefix(p.int("limit") ?? 8).map(row), "close": good.isEmpty ? all.prefix(5).map(row) : []]
    }

    static func describe(_ el: AXUIElement) -> JSONObject {
        let i = info(el)
        var d: JSONObject = ["role": roleName(i), "label": clip(label(i), 120)]
        if let v = i.value { d["value"] = clip(v, 120) }
        return d
    }

    static func elementAt(_ p: JSONObject) throws -> Any {
        guard let pt = p.point("point") else { throw HandsError("point required") }
        let sys = AXUIElementCreateSystemWide()
        var el: AXUIElement?
        let err = AXUIElementCopyElementAtPosition(sys, Float(pt.x), Float(pt.y), &el)
        guard err == .success, var cur = el else { return ["found": false] }
        var chain: [JSONObject] = []
        for _ in 0..<4 {
            chain.append(describe(cur))
            guard let parent = attr(cur, kAXParentAttribute) else { break }
            cur = parent as! AXUIElement
        }
        var pid: pid_t = 0
        AXUIElementGetPid(el!, &pid)
        let app = NSRunningApplication(processIdentifier: pid)
        return ["found": true, "chain": chain, "app": app?.localizedName ?? "", "bundle_id": app?.bundleIdentifier ?? ""]
    }

    static func focused() -> JSONObject {
        let sys = AXUIElementCreateSystemWide()
        guard let f = attr(sys, kAXFocusedUIElementAttribute) else { return [:] }
        let el = f as! AXUIElement
        var d = describe(el)
        if let sel = string(el, kAXSelectedTextAttribute), !sel.isEmpty {
            d["selected_text"] = String(sel.prefix(6000))
        }
        return d
    }

    private static func norm(_ s: String) -> String {
        s.lowercased().replacingOccurrences(of: "…", with: "").replacingOccurrences(of: "...", with: "")
            .trimmingCharacters(in: .whitespaces)
    }

    private static func menuChildren(_ el: AXUIElement) -> [AXUIElement] {
        var out: [AXUIElement] = []
        for c in children(el) {
            if string(c, kAXRoleAttribute) == "AXMenu" { out.append(contentsOf: children(c)) } else { out.append(c) }
        }
        return out
    }

    static func menu(_ p: JSONObject) throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let app = try resolveApp(p)
        let appEl = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(appEl, 1.5)
        guard let mbRef = attr(appEl, kAXMenuBarAttribute) else { throw HandsError("no menu bar") }
        let path = (p["path"] as? [String]) ?? []
        var level: [AXUIElement] = children(mbRef as! AXUIElement)
        var matched: [String] = []
        for (idx, want) in path.enumerated() {
            let w = norm(want)
            let candidates = level.map { ($0, string($0, kAXTitleAttribute) ?? "") }.filter { !$0.1.isEmpty }
            guard let hit = candidates.first(where: { norm($0.1) == w }) ?? candidates.first(where: { norm($0.1).hasPrefix(w) }) else {
                let options = candidates.map { $0.1 }.prefix(60).joined(separator: " | ")
                throw HandsError("menu item \"\(want)\" not found under \(matched.joined(separator: " > ")). Options: \(options)")
            }
            matched.append(hit.1)
            if idx == path.count - 1, p.bool("list") != true {
                if (attr(hit.0, kAXEnabledAttribute) as? Bool) == false {
                    throw HandsError("menu item \(matched.joined(separator: " > ")) is disabled")
                }
                let err = AXUIElementPerformAction(hit.0, kAXPressAction as CFString)
                if err != .success { throw HandsError("press failed (\(err.rawValue))") }
                return ["ok": true, "pressed": matched]
            }
            level = menuChildren(hit.0)
        }
        let items: [String] = level.compactMap { el in
            guard let t = string(el, kAXTitleAttribute), !t.isEmpty else { return nil }
            var s = t
            if let ch = string(el, kAXMenuItemCmdCharAttribute), !ch.isEmpty {
                let mods = (attr(el, kAXMenuItemCmdModifiersAttribute) as? Int) ?? 0
                var m = ""
                if mods & 4 != 0 { m += "⌃" }
                if mods & 2 != 0 { m += "⌥" }
                if mods & 1 != 0 { m += "⇧" }
                if mods & 8 == 0 { m += "⌘" }
                s += "  \(m)\(ch)"
            }
            if (attr(el, kAXEnabledAttribute) as? Bool) == false { s += "  (disabled)" }
            if !menuChildren(el).isEmpty && !path.isEmpty { s += "  ▸" }
            return s
        }
        return ["path": matched, "items": items]
    }

    static func setWindowFrame(_ p: JSONObject) throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let app = try resolveApp(p)
        let appEl = AXUIElementCreateApplication(app.processIdentifier)
        guard let wRef = attr(appEl, kAXFocusedWindowAttribute) ?? attr(appEl, kAXMainWindowAttribute) else {
            throw HandsError("\(app.localizedName ?? "app") has no window")
        }
        let win = wRef as! AXUIElement
        let screen = NSScreen.screens.first!
        let full = screen.frame
        let vf = screen.visibleFrame
        let top = full.height - (vf.origin.y + vf.height)
        let area = CGRect(x: vf.origin.x, y: top, width: vf.width, height: vf.height)
        var target: CGRect
        switch p.str("preset") ?? "" {
        case "left", "left-half", "left_half": target = CGRect(x: area.minX, y: area.minY, width: area.width / 2, height: area.height)
        case "right", "right-half", "right_half": target = CGRect(x: area.midX, y: area.minY, width: area.width / 2, height: area.height)
        case "top", "top-half": target = CGRect(x: area.minX, y: area.minY, width: area.width, height: area.height / 2)
        case "bottom", "bottom-half": target = CGRect(x: area.minX, y: area.midY, width: area.width, height: area.height / 2)
        case "maximize", "max", "full": target = area
        case "center":
            let cur = frame(win) ?? area
            target = CGRect(x: area.midX - cur.width / 2, y: area.midY - cur.height / 2, width: cur.width, height: cur.height)
        default:
            guard let r = p.rect("frame") else { throw HandsError("preset or frame [x,y,w,h] required") }
            target = r
        }
        var pos = target.origin, size = target.size
        if let pv = AXValueCreate(.cgPoint, &pos) { AXUIElementSetAttributeValue(win, kAXPositionAttribute as CFString, pv) }
        if let sv = AXValueCreate(.cgSize, &size) { AXUIElementSetAttributeValue(win, kAXSizeAttribute as CFString, sv) }
        if let pv = AXValueCreate(.cgPoint, &pos) { AXUIElementSetAttributeValue(win, kAXPositionAttribute as CFString, pv) }
        let f = frame(win) ?? target
        return ["ok": true, "frame": [Int(f.minX), Int(f.minY), Int(f.width), Int(f.height)]]
    }
}
