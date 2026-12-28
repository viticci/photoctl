import CoreImage
import Foundation
import PhotoCTLCore

/// A RAW file, decoded once. Decoding is most of the work of a preview, and an
/// edit is previewed several times over, so the last file stays decoded for a
/// minute after its last use. Core Image keeps the pixels in memory that macOS
/// takes back when it needs room.
final class RawDecoder: @unchecked Sendable {
    private let lock = NSLock()
    private let filter: CIRAWFilter
    private let camera: CameraPicture?
    /// The picture `AreaFinder` looks at, as shot.
    let areaPicture = Box<CGImage?>(nil)
    private let asShot: (exposure: Float, temperature: Float, tint: Float, noise: Float)

    private init?(_ url: URL) {
        guard let filter = CIRAWFilter(imageURL: url) else { return nil }
        self.filter = filter
        camera = CameraPicture(filter, url)
        asShot = (filter.exposure, filter.neutralTemperature, filter.neutralTint, filter.luminanceNoiseReductionAmount)
    }

    /// The picture, developed with `settings`, or without them the camera's own.
    /// Later calls leave it as it is.
    func develop(_ settings: EditSettings?, hdr: Bool, scale: CGFloat) -> CIImage? {
        lock.lock()
        defer { lock.unlock() }
        guard let camera else { return develop(settings ?? EditSettings(), hdr: hdr, at: scale) }
        guard let settings else { return camera.open(scale: scale) }
        guard let shot = develop(EditSettings(), hdr: false, at: scale) else { return nil }
        // Noise is taken out of the result, as the camera's picture has its own.
        let changes = (try? settings.merging(["noiseReduction": 0])) ?? settings
        guard let edited = hdr || PhotoOriginal.changes(changes) ? develop(changes, hdr: hdr, at: scale) : shot else { return nil }
        return PhotoOriginal.reduceNoise(camera.changed(from: shot, to: edited), settings: settings)
    }

    private func develop(_ settings: EditSettings, hdr: Bool, at scale: CGFloat) -> CIImage? {
        filter.scaleFactor = Float(scale)
        filter.exposure = asShot.exposure + Float(settings["exposure"])
        let temperature = asShot.temperature * Float(pow(2, settings["warmth"] / 100))
        let tint = asShot.tint + Float(settings["tint"])
        // Setting even the same white balance rounds it, so leave it when it stays.
        if filter.neutralTemperature != temperature { filter.neutralTemperature = temperature }
        if filter.neutralTint != tint { filter.neutralTint = tint }
        if filter.isLuminanceNoiseReductionSupported {
            filter.luminanceNoiseReductionAmount = max(asShot.noise, Float(settings["noiseReduction"] / 100))
        }
        filter.extendedDynamicRangeAmount = hdr ? 1 : 0
        return filter.outputImage
    }

    // MARK: The last file

    private struct Kept {
        let key: String
        let decoder: RawDecoder
        let use: Int
    }
    private static let keepSeconds = 60.0
    private static let kept = Box<Kept?>(nil)

    static func open(_ url: URL) -> RawDecoder? {
        let file = try? url.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
        let key = "\(url.path) \(file?.fileSize ?? 0) \(file?.contentModificationDate?.timeIntervalSince1970 ?? 0)"
        var found: Kept?
        kept.update { last in
            if last?.key != key { last = RawDecoder(url).map { Kept(key: key, decoder: $0, use: 0) } }
            last = last.map { Kept(key: key, decoder: $0.decoder, use: $0.use + 1) }
            found = last
        }
        if let use = found?.use {
            DispatchQueue.global().asyncAfter(deadline: .now() + keepSeconds) {
                if kept.value?.key == key, kept.value?.use == use { forget() }
            }
        }
        return found?.decoder
    }

    static func forget() {
        kept.update { $0 = nil }
        // The context holds the decoded picture too.
        Canvas.context.clearCaches()
    }
}
