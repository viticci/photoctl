import CoreImage
import Foundation
import ImageIO
import PhotoCTLCore
import UniformTypeIdentifiers

/// The original file of a photo, opened as large as it is needed. A RAW file is
/// developed by Apple's RAW engine, an iPhone's starting from `CameraPicture`.
struct PhotoOriginal {
    let url: URL
    let source: CGImageSource
    let isRAW: Bool
    let size: CGSize

    init(_ url: URL) throws {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else {
            throw PhotoCTLError.editFailed("The original could not be read as an image.")
        }
        self.url = url
        self.source = source
        isRAW = (CGImageSourceGetType(source) as String?).flatMap { UTType($0) }?.conforms(to: .rawImage) ?? false
        let all = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any] ?? [:]
        size = CGSize(width: all[kCGImagePropertyPixelWidth] as? Int ?? 0, height: all[kCGImagePropertyPixelHeight] as? Int ?? 0)
        guard all[kCGImagePropertyHasAlpha] as? Bool != true || !Self.isSeeThrough(url) else {
            throw PhotoCTLError.unsupported("PhotoCTL does not edit pictures with transparent parts: the edit would fill them in.")
        }
    }

    /// Whether any part of the picture is transparent. Many pictures have room
    /// for transparency and use none.
    private static func isSeeThrough(_ url: URL) -> Bool {
        guard let picture = CIImage(contentsOf: url) else { return false }
        let least = picture.applyingFilter("CIAreaMinimumAlpha", parameters: [kCIInputExtentKey: CIVector(cgRect: picture.extent)])
        var pixel = [UInt8](repeating: 255, count: 4)
        Canvas.context.render(least, toBitmap: &pixel, rowBytes: 4, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBA8, colorSpace: nil)
        return pixel[3] < 250
    }

    /// The upright picture, from (0, 0). `side` draws it smaller, much faster.
    /// Give `settings`, even empty ones, for a picture to edit: a RAW file then
    /// has all its light. Without, it is the camera's own picture, and faster.
    func open(_ settings: EditSettings? = nil, hdr: Bool = false, side: Int? = nil) throws -> CIImage {
        let scale = side.map { min(1, CGFloat($0) / max(size.width, size.height, 1)) } ?? 1
        guard let image = isRAW ? RawDecoder.open(url)?.develop(settings, hdr: hdr, scale: scale) : read(settings ?? EditSettings(), hdr: hdr, scale: scale) else {
            throw PhotoCTLError.editFailed("The original could not be read as an image.")
        }
        return image.transformed(by: CGAffineTransform(translationX: -image.extent.minX, y: -image.extent.minY))
    }

    /// Whether `open` draws a different picture with these settings.
    static func changes(_ settings: EditSettings) -> Bool {
        ["exposure", "warmth", "tint", "noiseReduction"].contains { settings[$0] != 0 }
    }

    private func read(_ settings: EditSettings, hdr: Bool, scale: CGFloat) -> CIImage? {
        guard var image = CIImage(contentsOf: url, options: [.applyOrientationProperty: true, .expandToHDR: hdr]) else { return nil }
        if scale < 1 {
            let size = CGSize(width: (image.extent.width * scale).rounded(), height: (image.extent.height * scale).rounded())
            image = image.clampedToExtent()
                .applyingFilter("CILanczosScaleTransform", parameters: ["inputScale": scale])
                .cropped(to: CGRect(origin: .zero, size: size))
        }
        return Self.expose(image, settings: settings)
    }

    /// What a RAW file gets while it is developed, for a picture that already is.
    static func expose(_ picture: CIImage, settings: EditSettings) -> CIImage {
        var image = picture
        if settings["exposure"] != 0 {
            image = image.applyingFilter("CIExposureAdjust", parameters: ["inputEV": settings["exposure"]])
        }
        if settings["warmth"] != 0 || settings["tint"] != 0 {
            image = image.applyingFilter("CITemperatureAndTint", parameters: [
                "inputNeutral": CIVector(x: 6500 * pow(2, settings["warmth"] / 100), y: settings["tint"]),
                "inputTargetNeutral": CIVector(x: 6500, y: 0),
            ])
        }
        return reduceNoise(image, settings: settings)
    }

    static func reduceNoise(_ image: CIImage, settings: EditSettings) -> CIImage {
        guard settings["noiseReduction"] > 0 else { return image }
        return image.applyingFilter("CINoiseReduction", parameters: [
            "inputNoiseLevel": settings["noiseReduction"] / 100 * 0.05,
            "inputSharpness": 0.4,
        ])
    }

    /// What the edited file keeps: when, where, and with what it was taken.
    var metadata: [String: Any] {
        let all = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [String: Any] ?? [:]
        var kept: [String: Any] = [:]
        for key in [kCGImagePropertyExifDictionary, kCGImagePropertyExifAuxDictionary, kCGImagePropertyGPSDictionary, kCGImagePropertyTIFFDictionary, kCGImagePropertyIPTCDictionary] {
            kept[key as String] = all[key as String]
        }
        // The pixels are drawn upright, and a crop changes their number.
        kept[kCGImagePropertyOrientation as String] = 1
        if var tiff = kept[kCGImagePropertyTIFFDictionary as String] as? [String: Any] {
            tiff[kCGImagePropertyTIFFOrientation as String] = 1
            kept[kCGImagePropertyTIFFDictionary as String] = tiff
        }
        if var exif = kept[kCGImagePropertyExifDictionary as String] as? [String: Any] {
            exif[kCGImagePropertyExifPixelXDimension as String] = nil
            exif[kCGImagePropertyExifPixelYDimension as String] = nil
            kept[kCGImagePropertyExifDictionary as String] = exif
        }
        return kept
    }

    var hasGainMap: Bool {
        var kinds = [kCGImageAuxiliaryDataTypeHDRGainMap]
        if #available(macOS 15, *) { kinds.append(kCGImageAuxiliaryDataTypeISOGainMap) }
        return kinds.contains { CGImageSourceCopyAuxiliaryDataInfoAtIndex(source, 0, $0) != nil }
    }
}
