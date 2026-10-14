import AppKit
import Carbon.HIToolbox

final class HotKey {
    private static var handlers: [UInt32: (Bool) -> Void] = [:]
    private static var installed = false
    private var ref: EventHotKeyRef?

    init?(keyCode: UInt32, modifiers: UInt32, id: UInt32, handler: @escaping (Bool) -> Void) {
        if !HotKey.installed {
            var specs = [
                EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
                EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased)),
            ]
            InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
                var hk = EventHotKeyID()
                GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                                  MemoryLayout<EventHotKeyID>.size, nil, &hk)
                let pressed = GetEventKind(event) == UInt32(kEventHotKeyPressed)
                let h = HotKey.handlers[hk.id]
                DispatchQueue.main.async { h?(pressed) }
                return noErr
            }, 2, &specs, nil, nil)
            HotKey.installed = true
        }
        let hkID = EventHotKeyID(signature: OSType(0x4A52_5653), id: id)
        let status = RegisterEventHotKey(keyCode, modifiers, hkID, GetApplicationEventTarget(), 0, &ref)
        guard status == noErr else { return nil }
        HotKey.handlers[id] = handler
    }
}

final class StatusBar: NSObject, NSMenuDelegate {
    static let shared = StatusBar()
    private var item: NSStatusItem?
    private var routinesPaused = false
    private var observer: NSObjectProtocol?
    var hotkeyLabel = "⌥Space"

    func install() {
        let it = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item = it
        update()
        let menu = NSMenu()
        menu.delegate = self
        observer = NotificationCenter.default.addObserver(forName: .jarvisRoutinesChanged, object: nil, queue: .main) { [weak self] _ in
            self?.refreshPaused()
        }
        menu.addItem(withTitle: "Open Jarvis", action: #selector(open), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Stop current task", action: #selector(stop), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Stop watching my steps", action: #selector(stopWatching), keyEquivalent: "").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Settings…", action: #selector(settings), keyEquivalent: ",").target = self
        menu.addItem(withTitle: "History & Memory…", action: #selector(history), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Pause all routines", action: #selector(togglePauseRoutines), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Voice (uses the microphone)", action: #selector(toggleVoiceAuto), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Echo cancellation (turn off while screen recording)", action: #selector(toggleEcho), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Permissions…", action: #selector(perms), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Restart brain", action: #selector(restartBrain), keyEquivalent: "").target = self
        menu.addItem(withTitle: "Open logs folder", action: #selector(logs), keyEquivalent: "").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Jarvis", action: #selector(quit), keyEquivalent: "q").target = self
        it.menu = menu
    }

    func update() {
        DispatchQueue.main.async {
            guard let button = self.item?.button else { return }
            let running = AppState.shared.anyRunning
            let watching = Watcher.shared.active
            if watching {
                let img = NSImage(systemSymbolName: "record.circle.fill", accessibilityDescription: "Jarvis is watching your steps")?
                    .withSymbolConfiguration(.init(paletteColors: [.systemRed]))
                img?.isTemplate = false
                button.image = img
                button.toolTip = "Jarvis is watching your steps — say “stop watching” when you're done"
            } else {
                let img = NSImage(systemSymbolName: running ? "sparkles" : "sparkle", accessibilityDescription: "Jarvis")
                img?.isTemplate = true
                button.image = img
                button.toolTip = "Jarvis — \(self.hotkeyLabel)"
            }
            self.item?.menu?.items.first(where: { $0.action == #selector(self.stopWatching) })?.isHidden = !watching
            if let first = self.item?.menu?.items.first { first.title = "Open Jarvis  (\(self.hotkeyLabel))" }
            self.item?.menu?.items.first(where: { $0.action == #selector(self.toggleVoiceAuto) })?.state = VoiceController.shared.autoOn ? .on : .off
            self.item?.menu?.items.first(where: { $0.action == #selector(self.toggleEcho) })?.state = VoiceEngine.echoCancelPreferred ? .on : .off
            self.item?.menu?.items.first(where: { $0.action == #selector(self.togglePauseRoutines) })?.state = self.routinesPaused ? .on : .off
        }
    }

    func debugInfo() -> JSONObject {
        guard let it = item else { return ["installed": false] }
        let b = it.button
        let w = b?.window
        return [
            "installed": true, "visible": it.isVisible, "length": Double(it.length),
            "has_image": b?.image != nil, "button_frame": b.map { "\($0.frame)" } ?? "",
            "window_frame": w.map { "\($0.frame)" } ?? "", "window_visible": w?.isVisible ?? false,
            "occluded": w.map { !$0.occlusionState.contains(.visible) } ?? true,
            "screen_width": Double(NSScreen.screens.first?.frame.width ?? 0),
            "safe_area_top": Double(NSScreen.screens.first?.safeAreaInsets.top ?? 0),
            "aux_left": NSScreen.screens.first?.auxiliaryTopLeftArea.map { "\($0)" } ?? "",
            "aux_right": NSScreen.screens.first?.auxiliaryTopRightArea.map { "\($0)" } ?? "",
        ]
    }

    @objc func open() {
        PanelController.shared.show(focus: true, captureContext: true)
        VoiceController.shared.panelOpened()
    }
    @objc func toggleEcho() {
        VoiceEngine.echoCancelPreferred.toggle()
        do {
            try VoiceEngine.shared.applyEchoPreference()
        } catch {
            Log.info("voice: echo toggle failed \(error)")
        }
        update()
    }

    @objc func toggleVoiceAuto() {
        VoiceController.shared.autoOn.toggle()
        if VoiceController.shared.autoOn { VoiceController.shared.start() } else { VoiceController.shared.stop() }
        update()
    }
    func menuWillOpen(_ menu: NSMenu) { refreshPaused() }

    private func refreshPaused() {
        BrainProcess.shared.request("settings.get", [:]) { resp in
            guard let paused = (resp["result"] as? JSONObject)?.bool("automations_paused") else { return }
            DispatchQueue.main.async {
                self.routinesPaused = paused
                self.update()
            }
        }
    }

    @objc func togglePauseRoutines() {
        routinesPaused.toggle()
        update()
        RoutinesModel.pauseAll(routinesPaused)
    }

    @objc func stop() { AppState.shared.cancel() }
    @objc func stopWatching() { MainActor.assumeIsolated { _ = Watcher.shared.finish() } }
    @objc func perms() { PermissionsWindow.shared.show() }
    @objc func history() { HistoryWindow.shared.show() }
    @objc func settings() { SettingsWindow.shared.show() }
    @objc func restartBrain() { BrainProcess.shared.restart() }
    @objc func logs() { NSWorkspace.shared.open(Paths.logs) }
    @objc func quit() { NSApp.terminate(nil) }
}
