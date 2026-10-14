import Foundation

enum NameMatch {
    static let lead: Set<String> = ["hey", "hi", "hello", "ok", "okay", "yo", "so", "oh", "uh", "um", "and", "hay"]
    static let threshold = 0.65
    static let strong = 0.8
    static let sure = 0.9

    private static let groups: [Set<Character>] = [
        ["j", "C", "d", "g"], ["b", "p"], ["d", "t"], ["g", "k"], ["f", "v"], ["s", "z", "S"], ["C", "S"], ["m", "n"], ["l", "r"], ["v", "w"],
    ]

    static func key(_ word: String) -> [Character] {
        var s = word.lowercased().filter { $0.isLetter }
        for (a, b) in [("ph", "f"), ("ck", "k"), ("qu", "kw"), ("sh", "S"), ("ch", "C"), ("th", "T"), ("gh", "g"), ("x", "ks"), ("z", "s")] {
            s = s.replacingOccurrences(of: a, with: b)
        }
        let chars = Array(s)
        var out: [Character] = []
        for (i, c) in chars.enumerated() {
            let next: Character? = i + 1 < chars.count ? chars[i + 1] : nil
            var p: Character = c
            switch c {
            case "a", "e", "i", "o", "u": p = "a"
            case "y": p = i == 0 ? "y" : "a"
            case "c": p = next.map { "eiy".contains($0) } == true ? "s" : "k"
            case "g": p = next.map { "eiy".contains($0) } == true && i == 0 ? "j" : "g"
            case "h": continue
            default: break
            }
            if let last = out.last, last == p { continue }
            out.append(p)
        }
        return out
    }

    private static func close(_ a: Character, _ b: Character) -> Bool {
        a == b || groups.contains { $0.contains(a) && $0.contains(b) }
    }

    private static func cost(_ a: Character, _ b: Character) -> Double {
        if a == b { return 0 }
        if a == "a" || b == "a" { return 1 }
        return close(a, b) ? 0.5 : 1
    }

    static func similarity(_ word: String, to name: String) -> Double {
        let a = key(word), b = key(name)
        guard !a.isEmpty, !b.isEmpty else { return 0 }
        if let fa = a.first, let fb = b.first, fb != "a", !close(fa, fb) { return 0 }
        var d = Array(repeating: Array(repeating: 0.0, count: b.count + 1), count: a.count + 1)
        for i in 0...a.count { d[i][0] = a[..<i].reduce(0) { $0 + ($1 == "a" ? 0.5 : 1) } }
        for j in 0...b.count { d[0][j] = b[..<j].reduce(0) { $0 + ($1 == "a" ? 0.5 : 1) } }
        for i in 1...a.count {
            for j in 1...b.count {
                d[i][j] = min(d[i - 1][j] + (a[i - 1] == "a" ? 0.5 : 1),
                              d[i][j - 1] + (b[j - 1] == "a" ? 0.5 : 1),
                              d[i - 1][j - 1] + cost(a[i - 1], b[j - 1]))
            }
        }
        return 1 - d[a.count][b.count] / Double(max(a.count, b.count))
    }

    private static func norm(_ w: String) -> String {
        w.lowercased().trimmingCharacters(in: CharacterSet.alphanumerics.inverted)
    }

    static func find(_ text: String, name: String) -> (first: Int, last: Int)? {
        let words = text.split(separator: " ").map(String.init)
        let n = words.map(norm)
        guard !n.isEmpty, !name.isEmpty else { return nil }
        func pause(_ i: Int) -> Bool { i == n.count - 1 || words[i].last.map { ",.!?;:".contains($0) } == true }
        func hit(_ i: Int, led: Bool) -> (Int, Int)? {
            guard i < n.count, !n[i].isEmpty else { return nil }
            let need = { (j: Int) in led || pause(j) ? threshold : strong }
            if similarity(n[i], to: name) >= need(i) { return (i, i) }
            if i + 1 < n.count, n[i].count <= 4, similarity(n[i] + n[i + 1], to: name) >= need(i + 1) { return (i, i + 1) }
            return nil
        }
        var i = 0
        while i < n.count && i < 3 {
            if let h = hit(i, led: i > 0) { return h }
            guard lead.contains(n[i]) else { break }
            i += 1
        }
        let last = n.count - 1
        guard last >= 1 else { return nil }
        let after = { (j: Int) in j >= 1 && words[j - 1].hasSuffix(",") ? threshold : sure }
        if similarity(n[last], to: name) >= after(last) { return (last, last) }
        if last >= 2, n[last - 1].count <= 4, similarity(n[last - 1] + n[last], to: name) >= after(last - 1) { return (last - 1, last) }
        return nil
    }

    static func command(_ text: String, name: String) -> String? {
        guard let (i, j) = find(text, name: name) else { return nil }
        let words = text.split(separator: " ").map(String.init)
        var after = Array(words[(j + 1)...])
        while let f = after.first, f.trimmingCharacters(in: .punctuationCharacters).isEmpty { after.removeFirst() }
        var cmd = after.joined(separator: " ")
        if cmd.trimmingCharacters(in: .punctuationCharacters.union(.whitespaces)).isEmpty, i > 0 {
            let before = words[..<i].filter { !lead.contains(norm($0)) }
            if before.count >= 2 { cmd = before.joined(separator: " ") }
        }
        var s = cmd.trimmingCharacters(in: .whitespacesAndNewlines)
        while let f = s.first, ".,;:!?-–— ".contains(f) { s.removeFirst() }
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func isName(_ word: String, name: String) -> Bool {
        similarity(norm(word), to: name) >= threshold
    }
}
