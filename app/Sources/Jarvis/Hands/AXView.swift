import AppKit
import ApplicationServices

extension AX {
    struct Ranked {
        let el: AXUIElement
        let info: Info
        let score: Double
    }

    private static let fillerWords: Set<String> = ["a", "an", "the", "to", "of", "for", "on", "in", "my", "please"]
    private static let containers: Set<String> = ["AXRow", "AXCell", "AXButton", "AXLink", "AXMenuItem", "AXCheckBox", "AXRadioButton", "AXTab",
                                                  "AXPopUpButton", "AXMenuButton", "AXDisclosureTriangle"]

    static func words(_ s: String) -> [String] {
        s.lowercased().components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty && !fillerWords.contains($0) }
    }

    static func editDistance(_ a: String, _ b: String) -> Int {
        let x = Array(a), y = Array(b)
        if x.isEmpty { return y.count }
        if y.isEmpty { return x.count }
        var prev = Array(0...y.count)
        for i in 1...x.count {
            var cur = [i] + Array(repeating: 0, count: y.count)
            for j in 1...y.count {
                cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x[i - 1] == y[j - 1] ? 0 : 1))
            }
            prev = cur
        }
        return prev[y.count]
    }

    static func wordMatches(_ w: String, _ c: String) -> Bool {
        if w == c { return true }
        if w.count >= 3, c.hasPrefix(w) { return true }
        let tolerance = w.count >= 7 ? 2 : (w.count >= 4 ? 1 : 0)
        guard tolerance > 0, c.count >= w.count, c.count - w.count <= tolerance else { return false }
        return editDistance(w, c) <= tolerance
    }

    static func matchScore(_ want: String, _ candidate: String) -> Double {
        let a = want.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        let b = candidate.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        if a.isEmpty || b.isEmpty { return 0 }
        if a == b { return 1 }
        if a.count >= 3, b.contains(a) { return 0.85 }
        let ww = words(a), cw = words(b)
        if ww.isEmpty || cw.isEmpty { return 0 }
        if ww.allSatisfy({ cw.contains($0) }) { return 0.8 }
        let hits = ww.filter { w in cw.contains { wordMatches(w, $0) } }.count
        if hits == ww.count { return 0.7 }
        return 0.5 * Double(hits) / Double(ww.count)
    }

    static func ranked(root: AXUIElement, label want: String, role: String?, minScore: Double) -> [Ranked] {
        let wantRole = role.map { "ax" + $0.lowercased().replacingOccurrences(of: "ax", with: "").replacingOccurrences(of: " ", with: "") }
        let kindWord = want.lowercased().replacingOccurrences(of: " ", with: "").replacingOccurrences(of: "_", with: "")
        let kind = !kindWord.isEmpty && kindWord.count <= 16
        let bounds = frame(root)
        var found: [Ranked] = []
        var visited = 0
        func walk(_ el: AXUIElement, depth: Int, holder: (AXUIElement, Info)?) {
            if visited > 6000 || depth > 60 { return }
            visited += 1
            let i = info(el)
            let actionable = actionableRoles.contains(i.role) && i.role != "AXStaticText" && i.role != "AXImage"
            let names = [i.title, i.desc, i.value ?? "", i.placeholder, i.ident]
            var score = names.map { matchScore(want, $0) }.max() ?? 0
            if (kind && roleName(i).lowercased() == kindWord) || (wantRole != nil && want.trimmingCharacters(in: .whitespaces).isEmpty) {
                score = max(score, 0.75)
            }
            if score >= minScore {
                var target = (el, i)
                if !actionable, let h = holder { target = h }
                if wantRole == nil || target.1.role.lowercased() == wantRole {
                    var s = score
                    if let f = target.1.frame, let b = bounds, !b.intersects(f) { s -= 0.05 }
                    if !target.1.enabled { s -= 0.05 }
                    if actionableRoles.contains(target.1.role) && target.1.role != "AXStaticText" { s += 0.04 }
                    if ["AXWindow", "AXWebArea", "AXScrollArea", "AXGroup", "AXSplitGroup"].contains(target.1.role) { s -= 0.1 }
                    if words(label(target.1)).count > 8 { s -= 0.08 }
                    if !found.contains(where: { CFEqual($0.el, target.0) }) {
                        found.append(Ranked(el: target.0, info: target.1, score: s))
                    } else if let k = found.firstIndex(where: { CFEqual($0.el, target.0) }), found[k].score < s {
                        found[k] = Ranked(el: target.0, info: target.1, score: s)
                    }
                }
            }
            let next: (AXUIElement, Info)? = (actionable || containers.contains(i.role)) ? (el, i) : holder
            for c in i.children { walk(c, depth: depth + 1, holder: next) }
        }
        walk(root, depth: 0, holder: nil)
        return found.sorted { $0.score > $1.score }
    }

    private static func clipRect(_ i: Info, _ current: CGRect?) -> CGRect? {
        guard let f = i.frame, ["AXWindow", "AXScrollArea", "AXSheet", "AXDrawer"].contains(i.role) else { return current }
        return current.map { $0.intersection(f) } ?? f
    }

    private static func visible(_ i: Info, _ clip: CGRect?) -> Bool {
        guard let f = i.frame else { return true }
        if f.width < 1 || f.height < 1 { return i.role == "AXWindow" }
        guard let c = clip else { return true }
        return c.intersects(f)
    }

    private struct Entry {
        let el: AXUIElement
        let info: Info
        var indent: Int
        let text: String
        let list: Int?
        let item: Int
        let index: Int
    }

    static func rowText(_ el: AXUIElement) -> String {
        var parts: [String] = []
        var pictures: [String] = []
        var queue: [(AXUIElement, Int)] = [(el, 0)]
        var seen = 0
        while !queue.isEmpty && seen < 60 && parts.count < 4 {
            let (cur, depth) = queue.removeFirst()
            seen += 1
            let i = info(cur)
            if !CFEqual(cur, el), i.subrole != "AXSecureTextField" {
                let t = (["AXStaticText", "AXTextField", "AXTextArea"].contains(i.role) ? (i.value ?? label(i)) : label(i))
                    .replacingOccurrences(of: "\n", with: " ").trimmingCharacters(in: .whitespaces)
                if i.role == "AXImage" {
                    if !t.isEmpty { pictures.append(clip(t, 60)) }
                } else if !t.isEmpty, !parts.contains(t), !parts.contains(where: { $0.contains(t) }) {
                    parts.append(clip(t, 60))
                }
            }
            if depth < 4 { queue += i.children.map { ($0, depth + 1) } }
        }
        return clip((parts.isEmpty ? Array(pictures.prefix(1)) : parts).joined(separator: " · "), 110)
    }

    static func view(_ p: JSONObject) throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let maxLines = p.int("max_lines") ?? 80
        let numbered = p.bool("register") ?? true
        var root: AXUIElement
        var pid: pid_t
        var header: String
        if numbered { beginSnapshot() }
        if let rid = p.int("root") {
            (root, pid) = try live(rid)
            header = "inside [\(rid)]"
        } else {
            let app = try resolveApp(p)
            if let skip = p["skip_bundles"] as? [String], let b = app.bundleIdentifier, skip.contains(b) {
                return ["skipped": true, "bundle_id": b, "items": [], "count": 0, "outline": ""]
            }
            prepareApp(app)
            pid = app.processIdentifier
            root = windowRoot(app)
            let title = string(root, kAXTitleAttribute) ?? ""
            header = "\(app.localizedName ?? "app")" + (title.isEmpty ? "" : " — window “\(clip(title, 80))”")
        }
        let appEl = AXUIElementCreateApplication(pid)
        let focusedEl = attr(appEl, kAXFocusedUIElementAttribute).map { $0 as! AXUIElement }
        let itemRoles: Set<String> = ["AXRow", "AXCell", "AXListItem", "AXGroup", "AXLink", "AXButton", "AXRadioButton", "AXCheckBox", "AXMenuItem"]
        let passive: Set<String> = ["AXStaticText", "AXCell", "AXImage"]
        var entries: [Entry] = []
        var lists: [(el: AXUIElement, info: Info, entry: Int?)] = []
        var visited = 0

        func shown(_ i: Info, _ el: AXUIElement) -> (String, String)? {
            var lab = label(i)
            let value = i.value.map { clip($0.replacingOccurrences(of: "\n", with: " "), 100) } ?? ""
            if lab.isEmpty, ["AXRow", "AXCell", "AXListItem"].contains(i.role) || (i.role == "AXGroup" && !i.children.isEmpty && value.isEmpty) {
                if i.role != "AXGroup" { lab = rowText(el) }
            }
            if structural.contains(i.role) && lab.isEmpty { return nil }
            if i.role == "AXImage" && lab.isEmpty { return nil }
            if i.role == "AXStaticText" && value.isEmpty && lab.isEmpty { return nil }
            if ["AXRow", "AXCell"].contains(i.role) && lab.isEmpty { return nil }
            var line = roleName(i)
            if !lab.isEmpty { line += " “\(clip(lab, 110))”" }
            if i.role == "AXStaticText" {
                if lab.isEmpty || lab != i.value { line += " “\(value)”" }
            } else if !value.isEmpty, i.subrole != "AXSecureTextField", !["AXRow", "AXCell"].contains(i.role) {
                if i.role == "AXCheckBox" || i.role == "AXRadioButton" {
                    line += value == "1" ? " (on)" : " (off)"
                } else if i.role != "AXWindow" {
                    line += " = “\(value)”"
                }
            }
            if !i.enabled { line += " (disabled)" }
            if let f = focusedEl, CFEqual(f, el) { line += " (focused)" }
            if i.selected { line += " (selected)" }
            let display = (i.role == "AXStaticText" ? (lab.isEmpty ? value : lab) : (lab.isEmpty ? value : lab)).lowercased()
            return (line, display)
        }

        func walk(_ el: AXUIElement, depth: Int, indent: Int, clip: CGRect?, owner: String, parent: Int?, list: Int?, item: Int) {
            if visited > 9000 || depth > 50 { return }
            visited += 1
            let i = info(el)
            if !visible(i, clip) { return }
            let inner = clipRect(i, clip)
            var nextIndent = indent
            var nextOwner = owner
            var mine = parent
            if let (line, display) = shown(i, el) {
                let text = display.trimmingCharacters(in: .whitespaces)
                let echo = passive.contains(i.role) && text.count >= 2 && !owner.isEmpty && owner.contains(text)
                if !echo {
                    var at = indent
                    if let pe = parent, structural.contains(entries[pe].info.role), pe == entries.count - 1,
                       !label(i).isEmpty, label(entries[pe].info) == label(i) {
                        entries.removeLast()
                        at = max(0, indent - 1)
                    }
                    entries.append(Entry(el: el, info: i, indent: at, text: line, list: list, item: item, index: entries.count))
                    mine = entries.count - 1
                    nextIndent = at + 1
                    if !text.isEmpty { nextOwner = text }
                }
            }
            let kids = i.children
            var roleCount: [String: Int] = [:]
            for c in kids { roleCount[string(c, kAXRoleAttribute) ?? "", default: 0] += 1 }
            let common = roleCount.max { $0.value < $1.value }
            var listID: Int? = nil
            if let (r, n) = common, n >= 8, itemRoles.contains(r) {
                lists.append((el, i, mine))
                listID = lists.count - 1
            }
            var k = 0
            for c in kids {
                if let lid = listID, (string(c, kAXRoleAttribute) ?? "") == common?.key {
                    walk(c, depth: depth + 1, indent: nextIndent, clip: inner, owner: nextOwner, parent: mine, list: lid, item: k)
                    k += 1
                } else {
                    walk(c, depth: depth + 1, indent: nextIndent, clip: inner, owner: nextOwner, parent: mine, list: list, item: item)
                }
            }
        }

        walk(root, depth: 0, indent: 0, clip: nil, owner: "", parent: nil, list: nil, item: 0)
        if entries.count < 2, p.int("root") == nil {
            usleep(300_000)
            entries = []
            lists = []
            visited = 0
            walk(root, depth: 0, indent: 0, clip: nil, owner: "", parent: nil, list: nil, item: 0)
        }

        func keep(_ cap: Int) -> [Entry] { entries.filter { $0.list == nil || $0.item < cap } }
        var cap = Int.max
        var kept = entries
        for c in [25, 12, 6, 3] where kept.count + lists.count > maxLines {
            cap = c
            kept = keep(c)
        }
        var lines: [String] = []
        var keys: [JSONObject] = []
        var hiddenPerList: [Int: Int] = [:]
        if cap != Int.max {
            for lid in lists.indices {
                let more = Set(entries.filter { $0.list == lid && $0.item >= cap }.map(\.item)).count
                if more > 0 { hiddenPerList[lid] = more }
            }
        }
        var lastItem: [Int: Int] = [:]
        for (n, e) in kept.enumerated() where e.list != nil { lastItem[e.list!] = n }
        var idOf: [Int: Int] = [:]
        var full = false
        for (n, e) in kept.enumerated() {
            if lines.count >= maxLines {
                full = true
                break
            }
            let id = numbered ? register(e.el, pid: pid, info: e.info) : 0
            idOf[e.index] = id
            lines.append(String(repeating: " ", count: min(e.indent, 8)) + (numbered ? "[\(id)] " : "") + e.text)
            keys.append(["id": id, "key": e.text])
            if let lid = e.list, lastItem[lid] == n, let more = hiddenPerList[lid] {
                let open = lists[lid].entry.flatMap { idOf[$0] }.map { numbered ? " — ui view root=\($0) to see them" : "" } ?? ""
                lines.append(String(repeating: " ", count: min(e.indent, 8)) + "… and \(more) more\(open)")
            }
        }
        if full { lines.append("… more not shown — ui view with root=<id> to open one part, or ui find to look for something") }
        if p.int("root") == nil {
            if let mb = attr(appEl, kAXMenuBarAttribute) {
                let titles = children(mb as! AXUIElement).compactMap { string($0, kAXTitleAttribute) }.filter { !$0.isEmpty }
                if titles.count > 1 { lines.append("menus: " + titles.dropFirst().joined(separator: " | ")) }
            }
        }
        return ["outline": ([header] + lines).joined(separator: "\n"), "items": keys, "count": keys.count, "more": full || !hiddenPerList.isEmpty]
    }

    static func read(_ p: JSONObject) throws -> Any {
        guard trusted else { throw HandsError("Accessibility permission not granted") }
        let maxChars = p.int("max_chars") ?? 6000
        let everything = p.bool("all") ?? false
        var root: AXUIElement
        var header: String
        if let rid = p.int("root") {
            root = try live(rid).0
            header = "text inside [\(rid)]"
        } else {
            let app = try resolveApp(p)
            prepareApp(app)
            root = windowRoot(app)
            header = "\(app.localizedName ?? "app") — \(string(root, kAXTitleAttribute) ?? "window")"
        }
        var out: [String] = []
        var size = 0
        var visited = 0
        var cut = false
        func add(_ s: String) {
            let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !t.isEmpty, out.last != t else { return }
            if size + t.count > maxChars {
                cut = true
                return
            }
            out.append(t)
            size += t.count + 1
        }
        func walk(_ el: AXUIElement, depth: Int, clip: CGRect?) {
            if visited > 10000 || depth > 60 || cut { return }
            visited += 1
            let i = info(el)
            if !everything && !visible(i, clip) { return }
            let inner = clipRect(i, clip)
            switch i.role {
            case "AXStaticText":
                add(i.value ?? label(i))
            case "AXHeading":
                if i.children.isEmpty { add(label(i)) }
            case "AXTextArea", "AXTextField", "AXComboBox", "AXSearchField":
                if i.subrole != "AXSecureTextField", let v = i.value, !v.isEmpty {
                    let name = label(i)
                    add(name.isEmpty ? v : "\(name): \(v)")
                }
            case "AXLink", "AXButton":
                if i.children.isEmpty { add(label(i)) }
            case "AXImage":
                let l = label(i)
                if !l.isEmpty, l.count < 120 { add("[image: \(l)]") }
            default:
                break
            }
            for c in i.children { walk(c, depth: depth + 1, clip: inner) }
        }
        walk(root, depth: 0, clip: nil)
        return ["text": ([header] + out).joined(separator: "\n"), "chars": size, "truncated": cut]
    }
}
