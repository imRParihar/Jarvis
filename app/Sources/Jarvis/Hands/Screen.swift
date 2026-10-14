import AppKit
import ScreenCaptureKit
import UniformTypeIdentifiers
import Vision

enum Screen {
    private static var cachedContent: (SCShareableContent, Date)?
    private static let lock = NSLock()

    static func info() -> JSONObject {
        let main = NSScreen.screens.first
        let frame = main?.frame ?? .zero
        return [
            "width": Int(frame.width),
            "height": Int(frame.height),
            "scale": Double(main?.backingScaleFactor ?? 2),
            "displays": NSScreen.screens.count,
        ]
    }

    static var hasPermission: Bool { CGPreflightScreenCaptureAccess() }

    private static func cached() -> SCShareableContent? {
        lock.lock()
        defer { lock.unlock() }
        if let (c, t) = cachedContent, Date().timeIntervalSince(t) < 3 { return c }
        return nil
    }

    private static func store(_ c: SCShareableContent) {
        lock.lock()
        cachedContent = (c, Date())
        lock.unlock()
    }

    private static func content() async throws -> SCShareableContent {
        if let c = cached() { return c }
        let c = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        store(c)
        return c
    }

    static func captureImage(region: CGRect?, outWidth: Int, outHeight: Int, includeSelf: Bool = false, cursor: Bool = true) async throws -> CGImage {
        guard hasPermission else { throw HandsError("Screen Recording permission not granted") }
        let c = try await content()
        let mainID = CGMainDisplayID()
        guard let display = c.displays.first(where: { $0.displayID == mainID }) ?? c.displays.first else {
            throw HandsError("no display")
        }
        let me = includeSelf ? [] : c.applications.filter { $0.processID == ProcessInfo.processInfo.processIdentifier }
        let filter = SCContentFilter(display: display, excludingApplications: me, exceptingWindows: [])
        let config = SCStreamConfiguration()
        config.width = max(1, outWidth)
        config.height = max(1, outHeight)
        config.showsCursor = cursor
        config.captureResolution = .best
        if let region { config.sourceRect = region }
        return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
    }

    static func encode(_ image: CGImage, format: String, quality: Double) throws -> Data {
        let data = NSMutableData()
        let type = (format == "png" ? UTType.png : UTType.jpeg).identifier as CFString
        guard let dest = CGImageDestinationCreateWithData(data, type, 1, nil) else { throw HandsError("encoder failed") }
        let props: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: quality]
        CGImageDestinationAddImage(dest, image, props as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { throw HandsError("encode failed") }
        return data as Data
    }

    static func capture(_ p: JSONObject) async throws -> Any {
        let screen = info()
        let sw = Double(screen["width"] as! Int), sh = Double(screen["height"] as! Int)
        let region = p.rect("region")
        let srcW: Double = region.map { Double($0.width) } ?? sw
        let srcH: Double = region.map { Double($0.height) } ?? sh
        var outW: Int = p.int("width") ?? Int(srcW)
        let ratio: Double = srcH / srcW
        var outH: Int = p.int("height") ?? Int((Double(outW) * ratio).rounded())
        if p["width"] == nil, let h = p.int("height") {
            outH = h
            outW = Int((Double(h) / ratio).rounded())
        }
        let img = try await captureImage(region: region, outWidth: outW, outHeight: outH, includeSelf: p.bool("include_self") ?? false)
        let format = p.str("format") ?? "jpeg"
        let data = try encode(img, format: format, quality: p.double("quality") ?? 0.82)
        if let path = p.str("save_to") {
            try data.write(to: URL(fileURLWithPath: path))
        }
        var result: JSONObject = [
            "width": img.width, "height": img.height,
            "screen_width": Int(sw), "screen_height": Int(sh),
            "media_type": format == "png" ? "image/png" : "image/jpeg",
        ]
        if p.bool("omit_data") != true { result["data"] = data.base64EncodedString() }
        return result
    }

    static func signature(_ p: JSONObject) async throws -> Any {
        let w = max(16, min(256, p.int("width") ?? 96)), h = max(10, min(160, p.int("height") ?? 60))
        let img = try await captureImage(region: nil, outWidth: w, outHeight: h, cursor: false)
        var bytes = [UInt8](repeating: 0, count: w * h)
        let drawn = bytes.withUnsafeMutableBytes { buf -> Bool in
            guard let ctx = CGContext(data: buf.baseAddress, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                      space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
            ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))
            return true
        }
        guard drawn else { throw HandsError("couldn't read the screen") }
        return ["width": w, "height": h, "data": Data(bytes).base64EncodedString()]
    }

    static func findText(_ p: JSONObject) async throws -> Any {
        let screen = info()
        let sw = Double(screen["width"] as! Int), sh = Double(screen["height"] as! Int)
        let region = p.rect("region") ?? CGRect(x: 0, y: 0, width: sw, height: sh)
        let scale = 2.0
        let img = try await captureImage(region: region, outWidth: Int(region.width * scale), outHeight: Int(region.height * scale))
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        try VNImageRequestHandler(cgImage: img).perform([request])
        let query = p.str("query")?.lowercased()
        var items: [JSONObject] = []
        for obs in request.results ?? [] {
            guard let cand = obs.topCandidates(1).first else { continue }
            let text = cand.string
            if let query, !text.lowercased().contains(query) { continue }
            let b = obs.boundingBox
            let x = region.minX + b.minX * region.width
            let y = region.minY + (1 - b.maxY) * region.height
            let w = b.width * region.width, h = b.height * region.height
            items.append([
                "text": text,
                "center": [Int(x + w / 2), Int(y + h / 2)],
                "box": [Int(x), Int(y), Int(w), Int(h)],
                "confidence": Double(cand.confidence),
            ])
            if items.count >= (p.int("limit") ?? 200) { break }
        }
        return ["items": items, "count": items.count]
    }
}
