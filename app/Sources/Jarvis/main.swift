import AppKit
import Carbon.HIToolbox

final class AppDelegate: NSObject, NSApplicationDelegate {
    private let hands = HandsServer(path: Paths.handsSocket)
    private var hotkey: HotKey?
    private var escTimes: [Date] = []
    private var monitors: [Any] = []

    func applicationDidFinishLaunching(_ note: Notification) {
        let me = Bundle.main.bundleIdentifier ?? "ai.jarvis.app"
        let others = NSRunningApplication.runningApplications(withBundleIdentifier: me)
            .filter { $0.processIdentifier != ProcessInfo.processInfo.processIdentifier }
        if !others.isEmpty {
            Log.info("another Jarvis is running; exiting")
            NSApp.terminate(nil)
            return
        }

        Apps.startTracking()
        HandsRoutes.install(on: hands)
        do {
            try hands.start()
        } catch {
            Log.info("hands failed: \(error)")
        }

        StatusBar.shared.install()
        Notifier.shared.setup()
        _ = PanelController.shared

        if let hk = HotKey(keyCode: UInt32(kVK_Space), modifiers: UInt32(optionKey), id: 1, handler: { PanelController.shared.hotkey(pressed: $0) }) {
            hotkey = hk
            StatusBar.shared.hotkeyLabel = "⌥Space"
        } else if let hk = HotKey(keyCode: UInt32(kVK_Space), modifiers: UInt32(optionKey | controlKey), id: 2, handler: { PanelController.shared.hotkey(pressed: $0) }) {
            hotkey = hk
            StatusBar.shared.hotkeyLabel = "⌃⌥Space"
        }
        StatusBar.shared.update()
        Log.info("hotkey: \(StatusBar.shared.hotkeyLabel)")

        BrainProcess.shared.handsToken = hands.token
        BrainProcess.shared.start()

        installMonitors()

        DispatchQueue.global(qos: .utility).async { _ = Apps.installed() }

        if !PermissionsWindow.shared.allGranted {
            PermissionsWindow.shared.show()
        } else if ProcessInfo.processInfo.environment["JARVIS_NO_PANEL_ON_LAUNCH"] == nil {
            PanelController.shared.show(focus: true, captureContext: true)
        }
    }

    func applicationWillTerminate(_ note: Notification) {
        BrainProcess.shared.stop()
        unlink(Paths.handsSocket)
    }

    private func isSynthetic(_ e: NSEvent) -> Bool {
        e.cgEvent?.getIntegerValueField(.eventSourceUserData) == Input.tag
    }

    private func noteEsc() {
        let now = Date()
        escTimes = escTimes.filter { now.timeIntervalSince($0) < 0.7 } + [now]
        if escTimes.count >= 2 {
            escTimes.removeAll()
            if AppState.shared.anyRunning {
                AppState.shared.cancelAll(reason: "Stopped with ⎋⎋")
                PanelController.shared.show(focus: false, captureContext: false)
            }
        }
    }

    private func installMonitors() {
        if let g = NSEvent.addGlobalMonitorForEvents(matching: [.keyDown, .leftMouseDown, .rightMouseDown], handler: { [weak self] e in
            guard let self, !self.isSynthetic(e) else { return }
            if e.type == .keyDown && e.keyCode == UInt16(kVK_Escape) {
                self.noteEsc()
                return
            }
            if Driving.active && AppState.shared.running {
                AppState.shared.cancel(reason: "Stopped: you took over the mouse/keyboard")
            }
        }) {
            monitors.append(g)
        }
        if let l = NSEvent.addLocalMonitorForEvents(matching: [.keyDown], handler: { [weak self] e in
            if e.keyCode == UInt16(kVK_Escape) { self?.noteEsc() }
            return e
        }) {
            monitors.append(l)
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
