import Foundation
import LocalAuthentication

enum ApprovalGate {
    private static var inFlight = false

    static var touchIDForHighRisk: Bool {
        UserDefaults.standard.object(forKey: "touchIDForHighRisk") as? Bool ?? true
    }

    static func needsAuth(_ a: ApprovalRequest) -> Bool {
        touchIDForHighRisk && a.touchID
    }

    static func approve(_ a: ApprovalRequest, decision: String = "approve") {
        guard needsAuth(a) else {
            a.reply(decision)
            return
        }
        guard !inFlight else { return }
        inFlight = true
        let ctx = LAContext()
        ctx.localizedCancelTitle = "Don't approve"
        ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "approve “\(a.title)”") { ok, _ in
            DispatchQueue.main.async {
                inFlight = false
                if ok, AppState.shared.approval?.id == a.id { a.reply(decision) }
            }
        }
    }
}
