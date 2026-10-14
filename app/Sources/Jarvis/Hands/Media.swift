import AVFoundation
import Foundation
import Vision

enum Media {
    static func videoText(_ p: JSONObject) async throws -> Any {
        guard let raw = p.str("path"), !raw.isEmpty else { throw HandsError("path is required") }
        let url = URL(fileURLWithPath: (raw as NSString).expandingTildeInPath)
        guard FileManager.default.fileExists(atPath: url.path) else { throw HandsError("no video at \(url.path)") }
        let asset = AVURLAsset(url: url)
        let duration = try await asset.load(.duration).seconds
        guard duration.isFinite, duration > 0 else { throw HandsError("couldn't read the video's length") }
        let maxFrames = max(1, min(400, p.int("max_frames") ?? 150))
        let every = max(p.double("every") ?? 2, 0.5, duration / Double(maxFrames))
        let generator = AVAssetImageGenerator(asset: asset)
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: 1920, height: 1200)
        let tolerance = CMTime(seconds: min(0.5, every / 4), preferredTimescale: 600)
        generator.requestedTimeToleranceBefore = tolerance
        generator.requestedTimeToleranceAfter = tolerance
        var frames: [JSONObject] = []
        var previous = Set<String>()
        var sampled = 0
        var t = 0.0
        while t < duration {
            sampled += 1
            if let image = try? await generator.image(at: CMTime(seconds: t, preferredTimescale: 600)).image {
                let lines = try recognize(image)
                let current = Set(lines)
                let union = current.union(previous).count
                let same = union == 0 ? 1.0 : Double(current.intersection(previous).count) / Double(union)
                if frames.isEmpty || same < 0.8 {
                    frames.append([
                        "t": (t * 10).rounded() / 10,
                        "lines": Array(lines.prefix(150)),
                        "new": Array(lines.filter { !previous.contains($0) }.prefix(80)),
                    ])
                    previous = current
                }
            }
            t += every
        }
        return ["duration": duration, "every": every, "sampled": sampled, "frames": frames]
    }

    private static func recognize(_ image: CGImage) throws -> [String] {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        try VNImageRequestHandler(cgImage: image).perform([request])
        let observations = (request.results ?? []).sorted { a, b in
            abs(a.boundingBox.maxY - b.boundingBox.maxY) > 0.01 ? a.boundingBox.maxY > b.boundingBox.maxY : a.boundingBox.minX < b.boundingBox.minX
        }
        return observations.compactMap { $0.topCandidates(1).first?.string }.filter { $0.count > 1 }
    }
}
