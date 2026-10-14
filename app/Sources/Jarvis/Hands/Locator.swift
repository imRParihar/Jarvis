import AppKit
import ApplicationServices

extension AX {
    static let targetRoles: Set<String> = [
        "AXButton", "AXLink", "AXMenuItem", "AXMenuBarItem", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton",
        "AXTab", "AXDisclosureTriangle", "AXCell", "AXRow", "AXTextField", "AXTextArea", "AXComboBox", "AXSearchField",
        "AXSlider", "AXIncrementor", "AXColorWell",
    ]
    static let textRoles: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"]
    private static let roleGroups: [Set<String>] = [
        ["AXButton", "AXMenuButton", "AXPopUpButton", "AXLink"], ["AXCell", "AXRow", "AXStaticText"],
        ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"], ["AXRadioButton", "AXTab", "AXCheckBox"],
    ]

    static func parent(_ el: AXUIElement) -> AXUIElement? {
        guard let p = attr(el, kAXParentAttribute), CFGetTypeID(p) == AXUIElementGetTypeID() else { return nil }
        return (p as! AXUIElement)
    }

    static func fold(_ s: String) -> String {
        s.lowercased().components(separatedBy: .whitespacesAndNewlines).filter { !$0.isEmpty }.joined(separator: " ")
    }

    static func innerText(_ el: AXUIElement) -> String {
        var queue: [(AXUIElement, Int)] = [(el, 0)]
        var seen = 0
        while !queue.isEmpty && seen < 40 {
            let (cur, depth) = queue.removeFirst()
            seen += 1
            let i = info(cur)
            if !CFEqual(cur, el) {
                let l = label(i)
                if !l.isEmpty { return l }
                if i.role == "AXStaticText", let v = i.value, !v.trimmingCharacters(in: .whitespaces).isEmpty { return v }
            }
            if depth < 3 { queue += i.children.map { ($0, depth + 1) } }
        }
        return ""
    }

    private static func ownText(_ el: AXUIElement) -> String {
        let i = info(el)
        let l = label(i)
        if !l.isEmpty { return l }
        if i.role == "AXStaticText", let v = i.value { return v.trimmingCharacters(in: .whitespacesAndNewlines) }
        return ""
    }

    static func nearText(_ el: AXUIElement) -> String {
        if let tu = attr(el, kAXTitleUIElementAttribute), CFGetTypeID(tu) == AXUIElementGetTypeID() {
            let t = ownText(tu as! AXUIElement)
            if !t.isEmpty { return t }
        }
        var cur = el
        for _ in 0..<3 {
            guard let p = parent(cur) else { break }
            let role = string(p, kAXRoleAttribute) ?? ""
            if ["AXWindow", "AXApplication"].contains(role) { break }
            let kids = children(p)
            if let idx = kids.firstIndex(where: { CFEqual($0, cur) }) {
                for k in kids[..<idx].reversed().prefix(4) {
                    var t = ownText(k)
                    if t.isEmpty { t = innerText(k) }
                    t = t.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !t.isEmpty && t.count <= 60 { return t }
                }
            }
            if role == "AXWebArea" { break }
            cur = p
        }
        return ""
    }

    static func shape(_ s: String) -> String {
        fold(s).replacingOccurrences(of: #"\d+"#, with: "0", options: .regularExpression)
    }

    static func looksDynamic(_ s: String) -> Bool {
        s.range(of: #"\d{2,}|\d+:\d+"#, options: .regularExpression) != nil
    }

    static func showing(_ text: String, in root: AXUIElement, around point: CGPoint?) -> AXUIElement? {
        let want = fold(text)
        let screen = CGRect(origin: .zero, size: NSScreen.screens.first?.frame.size ?? .zero)
        var found: [(AXUIElement, Int, CGRect?)] = []
        var visited = 0
        func walk(_ el: AXUIElement, depth: Int) {
            if visited > 12000 || depth > 80 || found.count >= 40 { return }
            visited += 1
            let i = info(el)
            if [i.value ?? "", label(i)].map(fold).contains(want) {
                found.append((el, i.role == "AXStaticText" ? 0 : textRoles.contains(i.role) ? 1 : 2, i.frame))
            }
            for c in i.children { walk(c, depth: depth + 1) }
        }
        walk(root, depth: 0)
        func visible(_ f: CGRect?) -> Bool {
            guard let f, f.width >= 1, f.height >= 1 else { return false }
            return screen.contains(CGPoint(x: f.midX, y: f.midY))
        }
        func distance(_ f: CGRect?) -> CGFloat {
            guard let f, let p = point else { return 0 }
            return hypot(f.midX - p.x, f.midY - p.y)
        }
        return found.min { a, b in
            let va = visible(a.2), vb = visible(b.2)
            if va != vb { return va }
            let da = distance(a.2), db = distance(b.2)
            if abs(da - db) > 40 { return da < db }
            return a.1 < b.1
        }?.0
    }

    static func formFields(in root: AXUIElement, budget: TimeInterval = 1.0) -> [JSONObject] {
        let roles: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox", "AXCheckBox", "AXPopUpButton"]
        var fields: [JSONObject] = []
        var web: [JSONObject] = []
        var visited = 0
        let deadline = Date().addingTimeInterval(budget)
        func walk(_ el: AXUIElement, depth: Int, inWeb: Bool) {
            if visited > 5000 || depth > 60 || fields.count + web.count >= 60 { return }
            if visited % 50 == 0, Date() > deadline { return }
            visited += 1
            let i = info(el)
            let nowWeb = inWeb || i.role == "AXWebArea"
            if roles.contains(i.role), i.subrole != "AXSecureTextField", let v = i.value?.trimmingCharacters(in: .whitespacesAndNewlines),
               !v.isEmpty, v.count <= 200 {
                var d: JSONObject = ["role": i.role, "value": v]
                let l = label(i)
                if !l.isEmpty { d["label"] = clip(l, 80) }
                let n = nearText(el)
                if !n.isEmpty { d["near"] = clip(n, 80) }
                if nowWeb { web.append(d) } else { fields.append(d) }
            }
            for c in i.children { walk(c, depth: depth + 1, inWeb: nowWeb) }
        }
        walk(root, depth: 0, inWeb: false)
        return web.isEmpty ? fields : web
    }

    static func shapeKey(_ s: String) -> String {
        s.split(separator: " ").prefix(2).joined(separator: " ")
    }

    static func items(in root: AXUIElement, role: String, shape want: String) -> [AXUIElement] {
        var out: [AXUIElement] = []
        var visited = 0
        let key = shapeKey(want)
        let loose = want.split(separator: " ").count > 2 && key.contains("0")
        func walk(_ el: AXUIElement, depth: Int) {
            if visited > 6000 || depth > 60 { return }
            visited += 1
            let i = info(el)
            let hidden = i.frame.map { $0.width < 1 || $0.height < 1 } ?? false
            if i.role == role, !hidden {
                let l = label(i).isEmpty ? (i.value ?? "") : label(i)
                if !l.isEmpty {
                    let sl = shape(l)
                    if sl == want || (loose && shapeKey(sl) == key) { out.append(el) }
                }
            }
            for c in i.children { walk(c, depth: depth + 1) }
        }
        walk(root, depth: 0)
        return out
    }

    private static func generatedID(_ s: String) -> Bool {
        s.hasPrefix("_NS:") || s.range(of: #"\d{5,}"#, options: .regularExpression) != nil
    }

    static func locator(of clicked: AXUIElement) -> (AXUIElement, JSONObject) {
        var el = clicked
        var i = info(el)
        var text = ""
        if !targetRoles.contains(i.role) {
            text = label(i).isEmpty ? (i.value ?? "") : label(i)
            var cur = el
            for _ in 0..<4 {
                guard let p = parent(cur) else { break }
                let pi = info(p)
                if ["AXWindow", "AXApplication", "AXWebArea"].contains(pi.role) { break }
                if targetRoles.contains(pi.role) {
                    el = p
                    i = pi
                    break
                }
                cur = p
            }
        }
        var d: JSONObject = ["role": i.role]
        if !i.subrole.isEmpty { d["subrole"] = i.subrole }
        let lab = label(i)
        if !lab.isEmpty { d["label"] = clip(lab, 120) }
        if !i.ident.isEmpty, !generatedID(i.ident) { d["id"] = i.ident }
        if text.isEmpty, lab.isEmpty, !textRoles.contains(i.role) { text = innerText(el) }
        if !text.isEmpty, fold(text) != fold(lab) { d["text"] = clip(text, 120) }
        if lab.isEmpty || i.role == "AXStaticText" || textRoles.contains(i.role) {
            let n = nearText(el)
            if !n.isEmpty, fold(n) != fold(lab), fold(n) != fold(text) { d["near"] = clip(n, 80) }
        }
        if let f = i.frame { d["frame"] = [Int(f.minX), Int(f.minY), Int(f.width), Int(f.height)] }
        var probe: AXUIElement? = clicked
        for _ in 0..<4 {
            guard let pr = probe, info(pr).role != "AXWebArea" else { break }
            if let u = attr(pr, kAXURLAttribute), CFGetTypeID(u) == CFURLGetTypeID(), let url = (u as! NSURL) as URL?, url.isFileURL {
                d["file"] = url.path
                break
            }
            probe = parent(pr)
        }
        var path: [String] = []
        var cur = el
        var window: AXUIElement?
        for _ in 0..<40 {
            guard let p = parent(cur) else { break }
            let pi = info(p)
            if pi.role == "AXApplication" { break }
            let pl = label(pi)
            if pi.role == "AXWebArea", d["page"] == nil, let u = attr(p, kAXURLAttribute), CFGetTypeID(u) == CFURLGetTypeID() {
                d["page"] = (u as! NSURL).absoluteString
            }
            if pi.role == "AXWindow" {
                window = p
                d["window"] = clip(pl, 120)
                if let wf = pi.frame { d["window_frame"] = [Int(wf.minX), Int(wf.minY), Int(wf.width), Int(wf.height)] }
                break
            }
            if !pl.isEmpty || ["AXMenu", "AXMenuBarItem", "AXSheet", "AXWebArea"].contains(pi.role) {
                path.insert(pl.isEmpty ? pi.role : "\(pi.role):\(clip(pl, 60))", at: 0)
            }
            cur = p
        }
        if !path.isEmpty { d["path"] = Array(path.suffix(6)) }
        let shown = lab.isEmpty ? text : lab
        if let w = window, !shown.isEmpty, looksDynamic(shown) {
            let sh = shape(shown)
            let list = items(in: w, role: i.role, shape: sh)
            let counter = shown.range(of: #"#\d+|\b\d{1,2}:\d{2}\b|\b\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}\b|\bago\b"#,
                                      options: [.regularExpression, .caseInsensitive]) != nil
            if list.count > 1 || counter, let n = list.firstIndex(where: { CFEqual($0, el) }) {
                d["shape"] = sh
                d["nth"] = n
            }
        }
        return (el, d)
    }

    private static func roleScore(_ want: String, _ have: String) -> Double {
        if want.isEmpty || want == have { return 3 }
        return roleGroups.contains { $0.contains(want) && $0.contains(have) } ? 1 : -1
    }

    static var lastSearch: JSONObject = [:]

    private static func bestMatch(_ app: NSRunningApplication, _ t: JSONObject) -> (AXUIElement, Info, Double, Bool)? {
        let appEl = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(appEl, 1.0)
        let role = t.str("role") ?? ""
        var roots: [AXUIElement] = []
        func add(_ r: AXUIElement) { if !roots.contains(where: { CFEqual($0, r) }) { roots.append(r) } }
        if let w = attr(appEl, kAXFocusedWindowAttribute) { add(w as! AXUIElement) }
        for w in (attr(appEl, kAXWindowsAttribute) as? [AXUIElement]) ?? [] { add(w) }
        if role == "AXMenuItem" || role == "AXMenuBarItem" {
            for c in children(appEl) where string(c, kAXRoleAttribute) == "AXMenu" { add(c) }
            if let mb = attr(appEl, kAXMenuBarAttribute) { add(mb as! AXUIElement) }
        }
        let wantLabel = fold(t.str("label") ?? ""), wantText = fold(t.str("text") ?? ""), wantID = t.str("id") ?? ""
        let wantWindow = fold(t.str("window") ?? "")
        let wantNear = fold(t.str("near") ?? "")
        var anchors: [AXUIElement] = []
        let wantFrame = (t["frame"] as? [Any])?.compactMap { ($0 as? NSNumber)?.doubleValue }
        var best: (AXUIElement, Info, Double)?
        var bestExact: (AXUIElement, Info, Double)?
        var candidates: [String] = []
        var visited = 0

        func walk(_ el: AXUIElement, depth: Int, bonus: Double) {
            if visited > 9000 || depth > 60 { return }
            visited += 1
            let i = info(el)
            let hidden = (i.frame.map { $0.width < 1 || $0.height < 1 } ?? false)
                && !["AXWindow", "AXMenu", "AXMenuBar", "AXMenuItem", "AXMenuBarItem"].contains(i.role)
            if !hidden, !wantNear.isEmpty, anchors.count < 6, fold(ownText(el)) == wantNear { anchors.append(el) }
            let rs = roleScore(role, i.role)
            if rs >= 0 {
                var s = rs + bonus - (hidden ? 0.5 : 0)
                var matched = false
                if !wantID.isEmpty, i.ident == wantID {
                    s += 6
                    matched = true
                }
                let lab = fold(label(i))
                if !wantLabel.isEmpty, !lab.isEmpty {
                    if lab == wantLabel {
                        s += 5
                        matched = true
                    } else if wantLabel.count >= 3, lab.count >= 3, lab.contains(wantLabel) || wantLabel.contains(lab) {
                        s += 2
                        matched = true
                    }
                }
                if !wantText.isEmpty {
                    let v = fold(i.value ?? "")
                    if lab == wantText || v == wantText {
                        s += 4
                        matched = true
                    } else if lab.isEmpty, !textRoles.contains(i.role) {
                        let inner = fold(innerText(el))
                        if inner == wantText {
                            s += 4
                            matched = true
                        } else if wantText.count >= 3, inner.contains(wantText) {
                            s += 1.5
                            matched = true
                        }
                    }
                }
                if !wantNear.isEmpty, i.role != "AXStaticText", matched || lab.isEmpty {
                    let near = fold(nearText(el))
                    if near == wantNear {
                        s += 3
                        matched = true
                    } else if wantNear.count >= 3, near.count >= 3, near.contains(wantNear) {
                        s += 1.5
                        matched = true
                    }
                }
                if matched {
                    if let wf = wantFrame, wf.count == 4, let f = i.frame {
                        let d = hypot(f.midX - (wf[0] + wf[2] / 2), f.midY - (wf[1] + wf[3] / 2))
                        s -= min(1, d / 1500)
                    }
                    if !i.enabled { s -= 0.5 }
                    if best == nil || s > best!.2 { best = (el, i, s) }
                    if (role.isEmpty || i.role == role), bestExact == nil || s > bestExact!.2 { bestExact = (el, i, s) }
                    if candidates.count < 12 { candidates.append("\(i.role):\(clip(label(i), 30)):\(Int(s * 10)):d\(depth)") }
                }
            }
            for c in i.children { walk(c, depth: depth + 1, bonus: bonus) }
        }

        for r in roots {
            let title = fold(string(r, kAXTitleAttribute) ?? "")
            walk(r, depth: 0, bonus: !wantWindow.isEmpty && title == wantWindow ? 1 : 0)
        }
        if (best == nil || best!.2 < 5), !anchors.isEmpty {
            for a in anchors {
                var scope = a
                for _ in 0..<3 {
                    guard let p = parent(scope) else { break }
                    scope = p
                    var queue: [AXUIElement] = [p]
                    var seen = 0
                    while !queue.isEmpty && seen < 300 {
                        let el = queue.removeFirst()
                        seen += 1
                        let i = info(el)
                        if !CFEqual(el, a), roleScore(role, i.role) >= 0, fold(nearText(el)) == wantNear,
                           wantText.isEmpty || fold(ownText(el)) == wantText || fold(i.value ?? "") == wantText {
                            let s = roleScore(role, i.role) + 4
                            if best == nil || s > best!.2 { best = (el, i, s) }
                            if (role.isEmpty || i.role == role), bestExact == nil || s > bestExact!.2 { bestExact = (el, i, s) }
                        }
                        queue += i.children
                    }
                    if best != nil, best!.2 >= 5 { break }
                }
                if best != nil, best!.2 >= 5 { break }
            }
        }
        lastSearch = ["visited": visited, "roots": roots.count, "candidates": candidates]
        if let e = bestExact, e.2 >= 5 { return (e.0, e.1, e.2, true) }
        guard let b = best, b.2 >= 5 else { return nil }
        return (b.0, b.1, b.2, false)
    }

    static func describeTarget(_ t: JSONObject) -> String {
        let role = (t.str("role") ?? "element").replacingOccurrences(of: "AX", with: "").lowercased()
        if let l = t.str("label"), !l.isEmpty { return "\(role) “\(l)”" }
        if let x = t.str("text"), !x.isEmpty { return "\(role) “\(x)”" }
        if let n = t.str("near"), !n.isEmpty { return "\(role) next to “\(n)”" }
        if let id = t.str("id"), !id.isEmpty { return "\(role) #\(id)" }
        return role
    }

    static func locate(_ p: JSONObject) async throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let t = (p["target"] as? JSONObject) ?? [:]
        let semantic = [t.str("label"), t.str("text"), t.str("id"), t.str("near")].contains { !($0 ?? "").isEmpty }
        if !semantic, let rel = (t["rel"] as? [Any])?.compactMap({ ($0 as? NSNumber)?.doubleValue }), rel.count == 2 {
            let app = try resolveApp(p)
            let appEl = AXUIElementCreateApplication(app.processIdentifier)
            guard let w = attr(appEl, kAXFocusedWindowAttribute) ?? attr(appEl, kAXMainWindowAttribute), let wf = frame(w as! AXUIElement) else {
                throw HandsError("\(app.localizedName ?? "the app") has no window")
            }
            return ["point": [wf.minX + rel[0], wf.minY + rel[1]], "by": "position"]
        }
        let started = Date()
        let deadline = started.addingTimeInterval(min(max(p.double("timeout") ?? 6, 0), 30))
        var reason = ""
        func found(_ el: AXUIElement, _ i: Info, _ pid: pid_t, by: String, score: Double) -> JSONObject {
            let id = register(el, pid: pid)
            var out: JSONObject = ["id": id, "role": roleName(i), "label": clip(label(i).isEmpty ? (i.value ?? "") : label(i), 90),
                                   "score": score, "by": by]
            if let f = i.frame { out["frame"] = [Int(f.minX), Int(f.minY), Int(f.width), Int(f.height)] }
            if p.bool("debug") == true { out["search"] = lastSearch }
            return out
        }
        let positionFirst = t.str("by") == "position"
        while true {
            if let app = try? resolveApp(p) {
                prepareApp(app)
                if positionFirst, let sh = t.str("shape"), let n = t.int("nth") {
                    let appEl = AXUIElementCreateApplication(app.processIdentifier)
                    if let w = attr(appEl, kAXFocusedWindowAttribute) ?? attr(appEl, kAXMainWindowAttribute) {
                        let list = items(in: w as! AXUIElement, role: t.str("role") ?? "", shape: sh)
                        if n < list.count {
                            return found(list[n], info(list[n]), app.processIdentifier, by: "position", score: 0)
                        }
                    }
                }
                if !positionFirst, let (el, i, score, exact) = bestMatch(app, t), exact || Date().timeIntervalSince(started) > 3 {
                    return found(el, i, app.processIdentifier, by: exact ? "accessibility" : "similar role", score: score)
                }
                if let sh = t.str("shape"), let n = t.int("nth"), Date().timeIntervalSince(started) > 2.5 {
                    let appEl = AXUIElementCreateApplication(app.processIdentifier)
                    if let w = attr(appEl, kAXFocusedWindowAttribute) ?? attr(appEl, kAXMainWindowAttribute) {
                        let list = items(in: w as! AXUIElement, role: t.str("role") ?? "", shape: sh)
                        if n < list.count {
                            return found(list[n], info(list[n]), app.processIdentifier, by: "position", score: 0)
                        }
                    }
                }
                reason = "it isn't in \(app.localizedName ?? "the app") right now"
            } else {
                reason = "the app isn't running"
            }
            if Date() >= deadline { break }
            try await Task.sleep(nanoseconds: 400_000_000)
        }
        throw HandsError("couldn't find the \(describeTarget(t)): \(reason)")
    }
}
