import AppKit
import CoreGraphics
import Foundation
import Photos
import PhotoCTLCore

/// A rendered image of an asset, as Photos draws it: the current edit, or
/// the frame Photos shows for a video. Never the original file.
enum ImageLoader {
    /// Nil when Photos had no image to give. Throws when it refused, was
    /// cancelled, or ran past `wait`.
    static func cgImage(
        for asset: PHAsset,
        maxPixelSize: Int,
        allowNetwork: Bool,
        wait: TimeInterval,
        fast: Bool = false
    ) throws -> CGImage? {
        let options = PHImageRequestOptions()
        options.version = .current
        options.deliveryMode = fast ? .fastFormat : .highQualityFormat
        options.resizeMode = .exact
        options.isNetworkAccessAllowed = allowNetwork
        options.isSynchronous = false

        let gate = DispatchSemaphore(value: 0)
        let lock = NSLock()
        var image: CGImage?
        var requestError: Error?
        var finished = false
        let manager = PHImageManager.default()
        let side = CGFloat(maxPixelSize)
        let requestID = manager.requestImage(
            for: asset,
            targetSize: CGSize(width: side, height: side),
            contentMode: .aspectFit,
            options: options
        ) { result, info in
            if !fast, let degraded = info?[PHImageResultIsDegradedKey] as? Bool, degraded {
                return
            }
            lock.lock()
            defer { lock.unlock() }
            // Photos can answer more than once; the first final answer wins.
            guard !finished else { return }
            finished = true
            if let cancelled = info?[PHImageCancelledKey] as? Bool, cancelled {
                requestError = PhotoCTLError.previewUnavailable("The image request was cancelled.")
            } else if let error = info?[PHImageErrorKey] as? Error {
                requestError = PhotoCTLError.previewUnavailable(PreviewJPEG.reason(for: error, allowNetwork: allowNetwork))
            } else {
                image = result?.cgImage(forProposedRect: nil, context: nil, hints: nil)
            }
            gate.signal()
        }

        if gate.wait(timeout: .now() + wait) == .timedOut {
            manager.cancelImageRequest(requestID)
            throw PhotoCTLError.previewUnavailable("The image request timed out after \(Int(wait))s.")
        }
        lock.lock()
        defer { lock.unlock() }
        if let requestError { throw requestError }
        return image
    }
}
