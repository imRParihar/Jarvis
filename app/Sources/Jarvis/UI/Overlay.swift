import AppKit
import SwiftUI

final class OverlayModel: ObservableObject {
    @Published var label = ""
}

struct OverlayView: View {
    @ObservedObject var model: OverlayModel

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 20.0)) { ctx in
            let pulse = (sin(ctx.date.timeIntervalSinceReferenceDate * 3.5) + 1) / 2
            content(pulse: pulse)
        }
    }

    private func content(pulse: Double) -> some View {
        ZStack(alignment: .top) {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(
                    LinearGradient(colors: [.cyan, .blue, .purple, .cyan], startPoint: .topLeading, endPoint: .bottomTrailing),
                    lineWidth: 4
                )
                .opacity(0.55 + 0.4 * pulse)
                .blur(radius: 1.5)
                .padding(2)
            HStack(spacing: 8) {
                Image(systemName: "cursorarrow.motionlines")
                    .foregroundStyle(.cyan)
                Text("Jarvis is driving")
                    .font(.system(size: 12, weight: .semibold))
                if !model.label.isEmpty {
                    Text("· \(model.label)")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                Text("⎋⎋ to stop")
                    .font(.system(size: 11, weight: .medium, design: .monospaced))
                    .padding(.horizontal, 6).padding(.vertical, 2)
                    .background(Capsule().fill(Color.white.opacity(0.12)))
            }
            .padding(.horizontal, 14).padding(.vertical, 7)
            .frame(maxWidth: 620)
            .background(Capsule().fill(.ultraThinMaterial))
            .overlay(Capsule().stroke(Color.cyan.opacity(0.5), lineWidth: 1))
            .padding(.top, 38)
        }
    }
}

enum Driving {
    private static var window: NSWindow?
    private static let model = OverlayModel()
    private static var idleItem: DispatchWorkItem?
    static private(set) var active = false

    @MainActor
    private static func ensureWindow() -> NSWindow {
        if let w = window { return w }
        let screen = NSScreen.screens.first!
        let w = NSWindow(contentRect: screen.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        w.level = .statusBar
        w.isOpaque = false
        w.backgroundColor = .clear
        w.ignoresMouseEvents = true
        w.hasShadow = false
        w.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        w.contentView = NSHostingView(rootView: OverlayView(model: model))
        window = w
        return w
    }

    static func begin() async {
        let hid: Bool = await MainActor.run {
            let wasVisible = PanelController.shared.isVisible
            PanelController.shared.hideForDriving()
            let w = ensureWindow()
            if let s = NSScreen.screens.first { w.setFrame(s.frame, display: false) }
            w.orderFrontRegardless()
            active = true
            scheduleIdle()
            return wasVisible
        }
        if hid { try? await Task.sleep(nanoseconds: 180_000_000) }
    }

    @MainActor
    private static func scheduleIdle() {
        idleItem?.cancel()
        let item = DispatchWorkItem { end() }
        idleItem = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 4, execute: item)
    }

    static func setLabel(_ s: String) {
        DispatchQueue.main.async { model.label = s }
    }

    static func end() {
        DispatchQueue.main.async {
            idleItem?.cancel()
            active = false
            window?.orderOut(nil)
        }
    }
}
