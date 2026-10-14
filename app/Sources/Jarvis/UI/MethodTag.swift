import SwiftUI

enum StepMethod {
    static func label(_ via: String) -> String {
        switch via {
        case "page": return "Page control"
        case "page+mouse": return "Page + mouse"
        case "screenshot": return "Screenshot"
        case "mouse": return "Mouse & keys"
        case "screen": return "Screen"
        case "accessibility": return "Accessibility"
        case "applescript": return "AppleScript"
        case "shell": return "Shell"
        case "files": return "Files"
        case "apps": return "Apps"
        case "system": return "System"
        case "connector": return "Connector"
        case "web": return "Web search"
        case "claude_code": return "Claude Code"
        case "jarvis": return "Jarvis"
        default: return via.capitalized
        }
    }

    static func usesScreen(_ via: String) -> Bool {
        ["screenshot", "mouse", "page+mouse", "screen"].contains(via)
    }

    static func color(_ via: String) -> Color {
        usesScreen(via) ? .orange : (via == "page" ? .green : .secondary)
    }

    static func summary(_ methods: [String: Int]) -> String {
        methods.sorted { $0.value > $1.value }.map { "\(label($0.key)) ×\($0.value)" }.joined(separator: ", ")
    }
}

struct MethodTag: View {
    let via: String

    var body: some View {
        Text(StepMethod.label(via))
            .font(.system(size: 9, weight: .semibold))
            .padding(.horizontal, 5)
            .padding(.vertical, 1.5)
            .background(StepMethod.color(via).opacity(0.15), in: Capsule())
            .foregroundStyle(StepMethod.color(via))
            .help(StepMethod.usesScreen(via) ? "Used the screen (screenshot, mouse or keyboard)" : "Didn't use the screen")
    }
}
