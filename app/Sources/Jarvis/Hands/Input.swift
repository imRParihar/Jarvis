import AppKit
import CoreGraphics

enum Input {
    static let tag: Int64 = 0x4A52_5653
    private static let source = CGEventSource(stateID: .hidSystemState)

    static var tagEvents = true

    static func post(_ event: CGEvent) {
        if tagEvents { event.setIntegerValueField(.eventSourceUserData, value: tag) }
        event.post(tap: .cghidEventTap)
    }

    static var cursor: CGPoint { CGEvent(source: nil)?.location ?? .zero }

    static func flags(from text: String?) -> CGEventFlags {
        var f: CGEventFlags = []
        guard let text, !text.isEmpty else { return f }
        for raw in text.lowercased().split(whereSeparator: { $0 == "+" || $0 == " " }) {
            switch raw {
            case "shift": f.insert(.maskShift)
            case "ctrl", "control": f.insert(.maskControl)
            case "alt", "option", "opt": f.insert(.maskAlternate)
            case "cmd", "command", "super", "meta", "win", "windows": f.insert(.maskCommand)
            case "fn": f.insert(.maskSecondaryFn)
            default: break
            }
        }
        return f
    }

    static func move(to p: CGPoint) {
        if let e = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left) {
            post(e)
        }
    }

    private static func buttonTypes(_ button: String) -> (CGMouseButton, CGEventType, CGEventType, CGEventType) {
        switch button {
        case "right": return (.right, .rightMouseDown, .rightMouseUp, .rightMouseDragged)
        case "middle": return (.center, .otherMouseDown, .otherMouseUp, .otherMouseDragged)
        default: return (.left, .leftMouseDown, .leftMouseUp, .leftMouseDragged)
        }
    }

    static func click(at point: CGPoint?, button: String = "left", count: Int = 1, modifiers: String? = nil) {
        let p = point ?? cursor
        let (btn, downT, upT, _) = buttonTypes(button)
        let f = flags(from: modifiers)
        if point != nil {
            move(to: p)
            usleep(40_000)
        }
        for i in 1...max(1, min(count, 3)) {
            guard let down = CGEvent(mouseEventSource: source, mouseType: downT, mouseCursorPosition: p, mouseButton: btn),
                  let up = CGEvent(mouseEventSource: source, mouseType: upT, mouseCursorPosition: p, mouseButton: btn)
            else { continue }
            down.setIntegerValueField(.mouseEventClickState, value: Int64(i))
            up.setIntegerValueField(.mouseEventClickState, value: Int64(i))
            if !f.isEmpty { down.flags = f; up.flags = f }
            post(down)
            usleep(25_000)
            post(up)
            if i < count { usleep(60_000) }
        }
    }

    static func mouseButton(down: Bool, button: String = "left") {
        let (btn, downT, upT, _) = buttonTypes(button)
        if let e = CGEvent(mouseEventSource: source, mouseType: down ? downT : upT, mouseCursorPosition: cursor, mouseButton: btn) {
            post(e)
        }
    }

    static func drag(from start: CGPoint, to end: CGPoint, modifiers: String? = nil) {
        let f = flags(from: modifiers)
        move(to: start)
        usleep(50_000)
        guard let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: start, mouseButton: .left) else { return }
        if !f.isEmpty { down.flags = f }
        post(down)
        usleep(80_000)
        let steps = 20
        for i in 1...steps {
            let t = CGFloat(i) / CGFloat(steps)
            let p = CGPoint(x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t)
            if let d = CGEvent(mouseEventSource: source, mouseType: .leftMouseDragged, mouseCursorPosition: p, mouseButton: .left) {
                if !f.isEmpty { d.flags = f }
                post(d)
            }
            usleep(12_000)
        }
        usleep(60_000)
        if let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: end, mouseButton: .left) {
            if !f.isEmpty { up.flags = f }
            post(up)
        }
    }

    static func scroll(at point: CGPoint?, direction: String, amount: Int, modifiers: String? = nil) {
        if let point {
            move(to: point)
            usleep(40_000)
        }
        let n = max(1, min(amount, 50))
        var dy: Int32 = 0, dx: Int32 = 0
        switch direction {
        case "up": dy = 1
        case "down": dy = -1
        case "left": dx = 1
        case "right": dx = -1
        default: dy = -1
        }
        let f = flags(from: modifiers)
        for _ in 0..<n {
            if let e = CGEvent(scrollWheelEvent2Source: source, units: .line, wheelCount: 2, wheel1: dy * 3, wheel2: dx * 3, wheel3: 0) {
                if !f.isEmpty { e.flags = f }
                post(e)
            }
            usleep(15_000)
        }
    }

    private static func keyEvent(_ code: CGKeyCode, down: Bool, flags: CGEventFlags) {
        guard let e = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) else { return }
        e.flags = flags
        post(e)
    }

    private static let modifierKeys: [(CGEventFlags, CGKeyCode)] = [
        (.maskCommand, 55), (.maskShift, 56), (.maskAlternate, 58), (.maskControl, 59), (.maskSecondaryFn, 63),
    ]

    static func key(_ combo: String, repeatCount: Int = 1) throws {
        let parts = combo.split(separator: "+").map { String($0).trimmingCharacters(in: .whitespaces) }
        guard let keyName = parts.last, !keyName.isEmpty else { throw HandsError("empty key combo") }
        let mods = flags(from: parts.dropLast().joined(separator: "+"))
        let code: CGKeyCode
        if let c = KeyMap.code(for: keyName) {
            code = c
        } else if parts.count == 1 {
            type(keyName)
            return
        } else {
            throw HandsError("unknown key: \(keyName)")
        }
        for _ in 0..<max(1, min(repeatCount, 100)) {
            var held: CGEventFlags = []
            for (flag, kc) in modifierKeys where mods.contains(flag) {
                held.insert(flag)
                keyEvent(kc, down: true, flags: held)
            }
            keyEvent(code, down: true, flags: mods)
            usleep(12_000)
            keyEvent(code, down: false, flags: mods)
            for (flag, kc) in modifierKeys.reversed() where mods.contains(flag) {
                held.remove(flag)
                keyEvent(kc, down: false, flags: held)
            }
            usleep(20_000)
        }
    }

    static func holdKey(_ combo: String, seconds: Double) throws {
        let parts = combo.split(separator: "+").map { String($0) }
        guard let keyName = parts.last, let code = KeyMap.code(for: keyName) else { throw HandsError("unknown key: \(combo)") }
        let mods = flags(from: parts.dropLast().joined(separator: "+"))
        keyEvent(code, down: true, flags: mods)
        usleep(useconds_t(max(0, min(seconds, 30)) * 1_000_000))
        keyEvent(code, down: false, flags: mods)
    }

    static func type(_ text: String) {
        for ch in text {
            if ch == "\n" || ch == "\r" {
                keyEvent(36, down: true, flags: [])
                keyEvent(36, down: false, flags: [])
            } else if ch == "\t" {
                keyEvent(48, down: true, flags: [])
                keyEvent(48, down: false, flags: [])
            } else {
                let utf16 = Array(String(ch).utf16)
                guard let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true),
                      let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false) else { continue }
                down.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: utf16)
                up.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: utf16)
                post(down)
                post(up)
            }
            usleep(6_000)
        }
    }

    static func paste(_ text: String) {
        let pb = NSPasteboard.general
        let secret = pb.types?.contains(Clipboard.concealed) == true
        let saved: [NSPasteboardItem] = secret ? [] : (pb.pasteboardItems ?? []).map { item in
            let copy = NSPasteboardItem()
            for t in item.types {
                if let d = item.data(forType: t) { copy.setData(d, forType: t) }
            }
            return copy
        }
        pb.clearContents()
        let item = NSPasteboardItem()
        item.setString(text, forType: .string)
        item.setData(Data(), forType: Clipboard.transient)
        pb.writeObjects([item])
        usleep(60_000)
        try? key("cmd+v")
        usleep(250_000)
        pb.clearContents()
        if !saved.isEmpty { pb.writeObjects(saved) }
    }
}

enum KeyMap {
    private static let table: [String: CGKeyCode] = {
        var m: [String: CGKeyCode] = [
            "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
            "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
            "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
            "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
            ".": 47, "`": 50,
            "return": 36, "enter": 36, "kp_enter": 76, "tab": 48, "space": 49, " ": 49,
            "backspace": 51, "delete": 51, "forwarddelete": 117, "forward_delete": 117, "del": 117,
            "escape": 53, "esc": 53,
            "left": 123, "right": 124, "down": 125, "up": 126,
            "home": 115, "end": 119, "pageup": 116, "page_up": 116, "prior": 116,
            "pagedown": 121, "page_down": 121, "next": 121, "help": 114, "insert": 114,
            "capslock": 57, "caps_lock": 57,
            "minus": 27, "equal": 24, "bracketleft": 33, "bracketright": 30, "semicolon": 41,
            "apostrophe": 39, "quote": 39, "grave": 50, "backslash": 42, "comma": 43, "period": 47, "slash": 44,
            "volumeup": 72, "volumedown": 73, "mute": 74,
            "cmd": 55, "command": 55, "super": 55, "shift": 56, "alt": 58, "option": 58, "ctrl": 59, "control": 59,
            "fn": 63,
        ]
        let fkeys: [CGKeyCode] = [122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90]
        for (i, c) in fkeys.enumerated() { m["f\(i + 1)"] = c }
        return m
    }()

    static func code(for name: String) -> CGKeyCode? {
        if name == "Delete" { return 117 }
        return table[name.lowercased()]
    }
}
