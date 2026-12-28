import AppKit
import CoreImage
import CoreGraphics
import Foundation
import ImageIO
import Photos
import PhotoCTLCore
import UniformTypeIdentifiers

/// JPEG previews via PHImageManager + ImageIO. Does not export original files.
public enum PreviewJPEG {
    public static let maxPixelSize = 2048
    /// The wait when the request carries no deadline of its own.
    public static let timeout: TimeInterval = 15

    public static func request(
        for asset: PHAsset,
        maxPixelSize: Int = PreviewJPEG.maxPixelSize,
        allowNetwork: Bool
    ) throws -> Data {
        let pixelSize = min(max(maxPixelSize, 1), Self.maxPixelSize)
        if asset.mediaType == .video {
            return try videoStill(for: asset, maxPixelSize: pixelSize, allowNetwork: allowNetwork)
        }
        let options = PHImageRequestOptions()
        options.version = .current
        options.deliveryMode = .highQualityFormat
        options.resizeMode = .fast
        options.isNetworkAccessAllowed = allowNetwork
        options.isSynchronous = false

        let gate = DispatchSemaphore(value: 0)
        let lock = NSLock()
        var finished = false
        var payload: Data?
        var requestError: Error?
        let manager = PHImageManager.default()
        let requestID = manager.requestImageDataAndOrientation(for: asset, options: options) { data, _, _, info in
            if info?[PHImageResultIsDegradedKey] as? Bool == true { return }
            lock.lock()
            defer { lock.unlock() }
            guard !finished else { return }
            finished = true
            if let cancelled = info?[PHImageCancelledKey] as? Bool, cancelled {
                requestError = PhotoCTLError.previewUnavailable("Preview request was cancelled.")
                gate.signal()
                return
            }
            if let error = info?[PHImageErrorKey] as? Error {
                requestError = PhotoCTLError.previewUnavailable(Self.reason(for: error, allowNetwork: allowNetwork))
                gate.signal()
                return
            }
            payload = data
            gate.signal()
        }

        let wait = waitTime()
        if gate.wait(timeout: .now() + wait) == .timedOut {
            manager.cancelImageRequest(requestID)
            throw PhotoCTLError.previewUnavailable("Preview timed out after \(Int(wait))s.")
        }
        lock.lock()
        defer { lock.unlock() }
        if let requestError { throw requestError }
        guard let payload else {
            throw PhotoCTLError.previewUnavailable(
                allowNetwork
                    ? "Photos did not return image data."
                    : "Photos did not return image data. Use --icloud if the original is only in iCloud."
            )
        }
        return try encode(payload, maxPixelSize: pixelSize)
    }

    /// A video has no image data to ask for: that request came back empty
    /// for a video stored on this Mac unless the network was allowed. Photos
    /// renders a still for any video it can play, so ask for that instead.
    private static func videoStill(for asset: PHAsset, maxPixelSize: Int, allowNetwork: Bool) throws -> Data {
        guard let still = try ImageLoader.cgImage(
            for: asset,
            maxPixelSize: maxPixelSize,
            allowNetwork: allowNetwork,
            wait: waitTime()
        ) else {
            throw PhotoCTLError.previewUnavailable(
                allowNetwork
                    ? "Photos did not return a still for this video."
                    : "Photos did not return a still for this video. Use --icloud if the video is only in iCloud."
            )
        }
        return try jpeg(still)
    }

    /// Why Photos refused, in words the caller can act on. PhotoKit's own
    /// text for its most common refusal, an original that is only in
    /// iCloud, is "The operation couldn't be completed.
    /// (PHPhotosErrorDomain error 3164.)", which never says to use --icloud.
    public static func reason(for error: Error, allowNetwork: Bool) -> String {
        let error = error as NSError
        guard error.domain == PHPhotosErrorDomain else { return error.localizedDescription }
        switch error.code {
        case PHPhotosError.Code.networkAccessRequired.rawValue:
            return allowNetwork
                ? "The original is in iCloud and Photos did not download it."
                : "The original is in iCloud, not on this Mac. Use --icloud to download it."
        case PHPhotosError.Code.networkError.rawValue:
            return "Photos could not reach iCloud to download the original."
        default:
            return error.localizedDescription
        }
    }

    private static func waitTime() -> TimeInterval {
        waitSeconds(remaining: HostDeadline.remaining())
    }

    /// As long as the caller is still waiting, less a second to answer in,
    /// and never under a second. A fixed 15 seconds cut off iCloud
    /// downloads the caller had given 90 seconds to.
    public static func waitSeconds(remaining: TimeInterval?) -> TimeInterval {
        guard let remaining else { return timeout }
        return max(1, remaining - 1)
    }

    public static func encode(_ data: Data, maxPixelSize: Int) throws -> Data {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else {
            throw PhotoCTLError.previewUnavailable("Could not decode image data.")
        }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixelSize,
            kCGImageSourceShouldCacheImmediately: true,
        ]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else {
            throw PhotoCTLError.previewUnavailable("Could not downsample image.")
        }
        return try jpeg(image)
    }

    /// The one Core Image context. Each keeps its own GPU memory.
    static let context = CIContext(options: [.cacheIntermediates: false, .workingFormat: CIFormat.RGBAh])

    static func jpeg(_ image: CIImage) throws -> Data {
        guard let space = CGColorSpace(name: CGColorSpace.displayP3),
              let part = context.createCGImage(image, from: image.extent, format: .RGBA8, colorSpace: space)
        else { throw PhotoCTLError.previewUnavailable("Could not draw the photo.") }
        return try jpeg(part)
    }

    static func jpeg(_ image: CGImage) throws -> Data {
        let output = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(
            output,
            UTType.jpeg.identifier as CFString,
            1,
            nil
        ) else {
            throw PhotoCTLError.previewUnavailable("Could not encode JPEG.")
        }
        let properties: [CFString: Any] = [
            kCGImageDestinationLossyCompressionQuality: 0.82,
        ]
        CGImageDestinationAddImage(destination, image, properties as CFDictionary)
        guard CGImageDestinationFinalize(destination) else {
            throw PhotoCTLError.previewUnavailable("Could not finalize JPEG.")
        }
        return output as Data
    }
}
