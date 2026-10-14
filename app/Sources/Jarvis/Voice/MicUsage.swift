import AppKit
import CoreAudio
import Darwin

enum MicUsage {
    private static let ignored: [String] = ["corespeechd", "siri", "assistantd", "localspeechrecognition", "speechrecognitiond",
                                             "dictation", "voicebankingd", "heard", "audioaccessoryd", "coreaudiod", "jarvis"]

    private static func prop<T>(_ obj: AudioObjectID, _ selector: AudioObjectPropertySelector, _ value: inout T) -> Bool {
        var addr = AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                              mElement: kAudioObjectPropertyElementMain)
        var size = UInt32(MemoryLayout<T>.size)
        return AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &value) == noErr
    }

    private static func name(of pid: pid_t) -> String {
        if let app = NSRunningApplication(processIdentifier: pid), let n = app.localizedName { return n }
        var buf = [CChar](repeating: 0, count: 256)
        proc_name(pid, &buf, UInt32(buf.count))
        return String(cString: buf)
    }

    static func otherRecorders() -> [String] {
        processes(running: kAudioProcessPropertyIsRunningInput).filter { n in !ignored.contains(where: { n.lowercased().contains($0) }) }
    }

    static func otherPlayers() -> [String] {
        processes(running: kAudioProcessPropertyIsRunningOutput).filter { n in !["coreaudiod", "jarvis"].contains(where: { n.lowercased().contains($0) }) }
    }

    private static func processes(running selector: AudioObjectPropertySelector) -> [String] {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList, mScope: kAudioObjectPropertyScopeGlobal,
                                              mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        let sys = AudioObjectID(kAudioObjectSystemObject)
        guard AudioObjectGetPropertyDataSize(sys, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
        var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(sys, &addr, 0, nil, &size, &ids) == noErr else { return [] }
        let me = ProcessInfo.processInfo.processIdentifier
        var out: [String] = []
        for id in ids {
            var pid: pid_t = 0
            var running: UInt32 = 0
            guard prop(id, kAudioProcessPropertyPID, &pid), prop(id, selector, &running),
                  running != 0, pid != me, pid > 0 else { continue }
            out.append(name(of: pid))
        }
        return out
    }
}
