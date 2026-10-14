import AppKit
import UserNotifications

final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    static let shared = Notifier()
    private var asked = false

    func setup() {
        UNUserNotificationCenter.current().delegate = self
    }

    func post(title: String, body: String, sessionID: String) {
        let center = UNUserNotificationCenter.current()
        let send = {
            let c = UNMutableNotificationContent()
            c.title = String(title.prefix(120))
            c.body = String(body.prefix(240))
            c.sound = .default
            c.userInfo = ["session_id": sessionID]
            center.add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
        }
        if asked {
            send()
            return
        }
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, _ in
            self?.asked = true
            if granted { send() } else { DispatchQueue.main.async { NSSound(named: "Glass")?.play() } }
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        let sid = response.notification.request.content.userInfo["session_id"] as? String
        DispatchQueue.main.async {
            if let sid { AppState.shared.switchTo(sid) }
            PanelController.shared.show(focus: true, captureContext: false)
        }
        done()
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .sound])
    }
}
