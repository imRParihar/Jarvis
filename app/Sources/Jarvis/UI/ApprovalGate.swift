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

    static func confirmOwner(_ reason: String, _ done: @escaping (Bool) -> Void) {
        let ctx = LAContext()
        ctx.localizedCancelTitle = "Keep it as it is"
        ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { ok, _ in
            DispatchQueue.main.async { done(ok) }
        }
    }

    static func armed(_ a: ApprovalRequest) -> Bool {
        Date().timeIntervalSince(a.shown) >= 0.8
    }

    static func approve(_ a: ApprovalRequest, decision: String = "approve") {
        guard armed(a) else { return }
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
