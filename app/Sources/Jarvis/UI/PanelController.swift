import AppKit
import SwiftUI

final class CommandPanel: NSPanel {
    init() {
        super.init(
            contentRect: NSRect(x: 0, y: 0, width: PanelController.width, height: 80),
            styleMask: [.nonactivatingPanel, .borderless, .fullSizeContentView],
            backing: .buffered, defer: false
        )
        isFloatingPanel = true
        level = .floating
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]
        backgroundColor = .clear
        isOpaque = false
        hasShadow = true
        hidesOnDeactivate = false
        isMovableByWindowBackground = true
        animationBehavior = .utilityWindow
    }

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

final class PanelController {
    static let shared = PanelController()
    static let width: CGFloat = 520

    let panel = CommandPanel()
    private var contentHeight: CGFloat = 80
    private var hiddenForDriving = false
    private var topY: CGFloat?
    private var programmaticMove = false

    private init() {
        let host = NSHostingView(rootView: CommandView().environmentObject(AppState.shared))
        host.translatesAutoresizingMaskIntoConstraints = true
        host.autoresizingMask = [.width, .height]
        panel.contentView = host
        NotificationCenter.default.addObserver(forName: NSWindow.didMoveNotification, object: panel, queue: .main) { [weak self] _ in
            self?.userMoved()
        }
    }

    private func userMoved() {
        guard !programmaticMove, panel.isVisible else { return }
        let f = panel.frame
        topY = f.maxY
        UserDefaults.standard.set([Double(f.minX), Double(f.maxY)], forKey: "panelTopLeft")
    }

    private func setFrame(_ f: NSRect) {
        programmaticMove = true
        panel.setFrame(f, display: true, animate: false)
        programmaticMove = false
    }

    var isVisible: Bool { panel.isVisible }

    private var pressAt: Date?
    private var pressOpened = false
    private var voiceWasActiveAtPress = false
    static let holdThreshold: TimeInterval = 0.45

    func hotkey(pressed: Bool) {
        let voice = VoiceController.shared
        if pressed {
            guard pressAt == nil else { return }
            pressAt = Date()
            voiceWasActiveAtPress = voice.isActive
            pressOpened = !panel.isVisible
            if pressOpened {
                show(focus: true, captureContext: !AppState.shared.running)
            }
            voice.beginHold()
            return
        }
        guard let at = pressAt else { return }
        pressAt = nil
        let held = Date().timeIntervalSince(at) >= Self.holdThreshold
        voice.endHold(submit: held)
        guard !held, !pressOpened else { return }
        if voiceWasActiveAtPress || !voice.autoOn {
            hide()
        }
    }

    func toggle() {
        let voice = VoiceController.shared
        if panel.isVisible {
            if !voice.isActive && voice.autoOn && panel.isKeyWindow {
                voice.start()
                return
            }
            if panel.isKeyWindow || voice.isActive {
                hide()
                return
            }
        }
        show(focus: true, captureContext: !AppState.shared.running)
        voice.panelOpened()
    }

    private func screenForPanel() -> NSScreen {
        let mouse = NSEvent.mouseLocation
        return NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.screens.first!
    }

    func show(focus: Bool, captureContext: Bool) {
        hiddenForDriving = false
        if captureContext {
            let quick = Context.capture(includeScripted: false)
            AppState.shared.chip = ContextChip.from(quick)
            AppState.shared.useContext = true
            DispatchQueue.global(qos: .userInitiated).async {
                let full = Context.capture(includeScripted: true)
                DispatchQueue.main.async {
                    if let chip = ContextChip.from(full), AppState.shared.chip?.app == chip.app || AppState.shared.chip == nil {
                        AppState.shared.chip = chip
                    }
                }
            }
        }
        if !panel.isVisible {
            let s = screenForPanel()
            let vf = s.visibleFrame
            var x = vf.maxX - Self.width - 12
            var top = vf.maxY - 8
            if let saved = UserDefaults.standard.array(forKey: "panelTopLeft") as? [Double], saved.count == 2 {
                let sx = CGFloat(saved[0]), sy = CGFloat(saved[1])
                if NSScreen.screens.contains(where: { $0.visibleFrame.insetBy(dx: -4, dy: -4).contains(NSPoint(x: sx + 40, y: sy - 20)) }) {
                    x = sx
                    top = sy
                }
            }
            topY = top
            setFrame(NSRect(x: x, y: top - contentHeight, width: Self.width, height: contentHeight))
        }
        if focus {
            panel.makeKeyAndOrderFront(nil)
            AppState.shared.focusTick += 1
        } else {
            panel.orderFrontRegardless()
        }
    }

    func hide() {
        hiddenForDriving = false
        panel.orderOut(nil)
        if VoiceController.shared.isActive || VoiceController.shared.state == .idle {
            VoiceController.shared.stop()
        }
    }

    func hideKeepingVoice() {
        hiddenForDriving = false
        panel.orderOut(nil)
    }

    func hideForDriving() {
        guard panel.isVisible else { return }
        hiddenForDriving = true
        panel.orderOut(nil)
    }

    func restoreAfterTask() {
        if hiddenForDriving {
            hiddenForDriving = false
            show(focus: false, captureContext: false)
        }
    }

    func setHeight(_ h: CGFloat) {
        let height = max(56, ceil(h))
        guard abs(height - contentHeight) > 0.5 else { return }
        contentHeight = height
        var f = panel.frame
        let top = topY ?? f.maxY
        f.size.height = height
        f.origin.y = top - height
        setFrame(f)
    }

    func noteMoved() {
        topY = panel.frame.maxY
    }
}
