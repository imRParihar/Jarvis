import AppKit
import Carbon

enum Permissions {
    static var fullDiskAccess: Bool {
        let fd = open("/Library/Application Support/com.apple.TCC/TCC.db", O_RDONLY)
        if fd >= 0 {
            close(fd)
            return true
        }
        return false
    }

    enum AutomationState: String { case allowed, denied, notAsked = "not_asked", notRunning = "not_running", unknown }

    static func automation(_ bundleID: String, ask: Bool) -> AutomationState {
        var addr = AEAddressDesc()
        let bytes = Array(bundleID.utf8)
        let created = bytes.withUnsafeBytes { AECreateDesc(DescType(typeApplicationBundleID), $0.baseAddress, bytes.count, &addr) }
        guard created == noErr else { return .unknown }
        defer { AEDisposeDesc(&addr) }
        let status = AEDeterminePermissionToAutomateTarget(&addr, AEEventClass(typeWildCard), AEEventID(typeWildCard), ask)
        switch Int(status) {
        case Int(noErr): return .allowed
        case -1743: return .denied
        case -1744: return .notAsked
        case -600: return .notRunning
        default: return .unknown
        }
    }

    static let coreAutomationTargets = ["com.apple.finder", "com.apple.systemevents"]

    static func ensureSystemEventsRunning() {
        if NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.systemevents").isEmpty,
           let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.systemevents") {
            let cfg = NSWorkspace.OpenConfiguration()
            cfg.activates = false
            NSWorkspace.shared.openApplication(at: url, configuration: cfg) { _, _ in }
            usleep(600_000)
        }
    }

    static func coreAutomationGranted() -> Bool {
        coreAutomationTargets.allSatisfy { automation($0, ask: false) == .allowed }
    }

    static func requestCoreAutomation(completion: @escaping () -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            ensureSystemEventsRunning()
            for b in coreAutomationTargets { _ = automation(b, ask: true) }
            DispatchQueue.main.async { completion() }
        }
    }

    static func status(_ p: JSONObject) -> Any {
        var d: JSONObject = [
            "accessibility": AX.trusted,
            "screen_recording": Screen.hasPermission,
            "full_disk_access": fullDiskAccess,
        ]
        if let b = p.str("bundle_id") {
            d["automation"] = automation(b, ask: p.bool("ask") ?? false).rawValue
        }
        return d
    }
}
