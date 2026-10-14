import AppKit
import ApplicationServices

enum Context {
    private static let chromiumScript: [String: String] = [
        "com.google.Chrome": "Google Chrome",
        "com.brave.Browser": "Brave Browser",
        "com.microsoft.edgemac": "Microsoft Edge",
        "company.thebrowser.Browser": "Arc",
        "com.vivaldi.Vivaldi": "Vivaldi",
    ]

    static func capture(includeScripted: Bool = true) -> JSONObject {
        var ctx: JSONObject = [:]
        guard let app = Apps.frontmost() else { return ctx }
        let bid = app.bundleIdentifier ?? ""
        ctx["app"] = app.localizedName ?? ""
        ctx["bundle_id"] = bid
        ctx["pid"] = Int(app.processIdentifier)

        if AX.trusted {
            let appEl = AXUIElementCreateApplication(app.processIdentifier)
            AXUIElementSetMessagingTimeout(appEl, 0.8)
            if let w = AX.attr(appEl, kAXFocusedWindowAttribute) {
                if let t = AX.string(w as! AXUIElement, kAXTitleAttribute), !t.isEmpty { ctx["window"] = t }
            }
            if let f = AX.attr(appEl, kAXFocusedUIElementAttribute) {
                let el = f as! AXUIElement
                if let sel = AX.string(el, kAXSelectedTextAttribute), !sel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    ctx["selected_text"] = String(sel.prefix(6000))
                }
                let role = AX.string(el, kAXRoleAttribute) ?? ""
                if ["AXTextField", "AXTextArea", "AXComboBox"].contains(role) { ctx["focused_input"] = true }
            }
        }

        guard includeScripted else { return ctx }
        if let name = chromiumScript[bid] {
            let r = Script.osascript("tell application \"\(name)\" to get {URL, title} of active tab of front window", timeout: 1.5)
            let parts = r.stdout.trimmingCharacters(in: .newlines).components(separatedBy: ", ")
            if r.status == 0, let url = parts.first, url.hasPrefix("http") || url.hasPrefix("file") {
                ctx["url"] = url
                ctx["page_title"] = parts.dropFirst().joined(separator: ", ")
            }
        } else if bid == "com.apple.Safari" {
            let r = Script.osascript("tell application \"Safari\" to get {URL, name} of front document", timeout: 1.5)
            let parts = r.stdout.trimmingCharacters(in: .newlines).components(separatedBy: ", ")
            if r.status == 0, let url = parts.first, !url.isEmpty {
                ctx["url"] = url
                ctx["page_title"] = parts.dropFirst().joined(separator: ", ")
            }
        } else if bid == "com.apple.finder" {
            let src = """
            tell application "Finder"
                set out to ""
                try
                    set out to "DIR:" & POSIX path of (target of front Finder window as alias) & linefeed
                end try
                repeat with f in (selection as alias list)
                    set out to out & POSIX path of f & linefeed
                end repeat
                return out
            end tell
            """
            let r = Script.osascript(src, timeout: 1.5)
            if r.status == 0 {
                var files: [String] = []
                for line in r.stdout.split(separator: "\n").map(String.init) {
                    if line.hasPrefix("DIR:") { ctx["finder_folder"] = String(line.dropFirst(4)) } else if !line.isEmpty { files.append(line) }
                }
                if !files.isEmpty { ctx["finder_selection"] = Array(files.prefix(50)) }
            }
        }
        return ctx
    }
}
