import AppKit
import SwiftUI

final class PermissionsModel: ObservableObject {
    @Published var accessibility = AX.trusted
    @Published var screen = Screen.hasPermission
    @Published var disk = Permissions.fullDiskAccess
    @Published var automation = Permissions.coreAutomationGranted()
    @Published var requestingAutomation = false
    private var timer: Timer?
    private var tick = 0

    func startPolling() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.accessibility = AX.trusted
            self.screen = Screen.hasPermission
            self.disk = Permissions.fullDiskAccess
            self.tick += 1
            if self.tick % 3 == 0 && !self.requestingAutomation {
                DispatchQueue.global().async {
                    let ok = Permissions.coreAutomationGranted()
                    DispatchQueue.main.async { self.automation = ok }
                }
            }
        }
    }

    func stopPolling() { timer?.invalidate() }
}

struct PermissionsView: View {
    @ObservedObject var model: PermissionsModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 10) {
                Circle().fill(LinearGradient(colors: [.cyan, .blue], startPoint: .topLeading, endPoint: .bottomTrailing))
                    .frame(width: 34, height: 34)
                    .overlay(Text("J").font(.system(size: 18, weight: .bold, design: .rounded)).foregroundStyle(.white))
                VStack(alignment: .leading) {
                    Text("Jarvis needs a few permissions").font(.title3.weight(.semibold))
                    Text("They stay on this Mac. Jarvis asks before anything risky.").font(.callout).foregroundStyle(.secondary)
                }
            }
            row(
                title: "Accessibility", granted: model.accessibility,
                why: "Read app interfaces and press buttons, type, and click like you do.",
                action: {
                    AX.requestTrust()
                    open("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
                }
            )
            row(
                title: "Screen Recording", granted: model.screen,
                why: "See the screen when an app can't be read any other way.",
                action: {
                    CGRequestScreenCaptureAccess()
                    open("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")
                }
            )
            row(
                title: "Automation: Finder & System Events", granted: model.automation,
                why: "Script Finder, system settings and keystrokes directly. Other apps ask the first time they're used.",
                action: {
                    model.requestingAutomation = true
                    Permissions.requestCoreAutomation {
                        model.requestingAutomation = false
                        model.automation = Permissions.coreAutomationGranted()
                    }
                }
            )
            row(
                title: "Full Disk Access (recommended)", granted: model.disk,
                why: "Search and organize files anywhere — Downloads, Desktop, Mail attachments — without repeated prompts.",
                action: { open("x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles") }
            )
            HStack {
                Button("Relaunch Jarvis") { relaunch() }
                    .help("Screen Recording takes effect after a relaunch")
                Spacer()
                Button("Done") { PermissionsWindow.shared.close() }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(22)
        .frame(width: 520)
    }

    private func row(title: String, granted: Bool, why: String, action: @escaping () -> Void) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: granted ? "checkmark.circle.fill" : "circle.dashed")
                .font(.system(size: 20))
                .foregroundStyle(granted ? .green : .orange)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.headline)
                Text(why).font(.callout).foregroundStyle(.secondary)
            }
            Spacer()
            if !granted {
                Button("Grant…", action: action)
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.primary.opacity(0.05)))
    }

    private func open(_ s: String) {
        if let u = URL(string: s) { NSWorkspace.shared.open(u) }
    }

    private func relaunch() {
        let path = Bundle.main.bundlePath
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", "sleep 1; exec /usr/bin/open \"$0\"", path]
        try? p.run()
        NSApp.terminate(nil)
    }
}

final class PermissionsWindow {
    static let shared = PermissionsWindow()
    private var window: NSWindow?
    private let model = PermissionsModel()

    var allGranted: Bool { AX.trusted && Screen.hasPermission }

    func show() {
        if window == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 520), styleMask: [.titled, .closable], backing: .buffered, defer: false)
            w.title = "Jarvis Permissions"
            w.isReleasedWhenClosed = false
            w.contentView = NSHostingView(rootView: PermissionsView(model: model))
            w.center()
            window = w
        }
        model.startPolling()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func close() {
        model.stopPolling()
        window?.orderOut(nil)
    }
}
