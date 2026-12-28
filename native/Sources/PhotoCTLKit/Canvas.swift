import CoreImage
import Foundation
import PhotoCTLCore

/// A picture held in memory, for painting layers onto. Left to itself, Core
/// Image works through every earlier layer again for each part it draws.
final class Canvas {
    /// The one context for edits. Each context keeps its own GPU memory.
    static let context = PreviewJPEG.context
    /// Pictures are drawn a strip at a time, because Core Image keeps scratch
    /// copies of what it draws: at 48 megapixels, twice as many rows took 600 MB
    /// more and saved a quarter of a second. A preview is small enough to draw
    /// at once, which is much faster over many layers.
    static func rows(width: CGFloat) -> CGFloat { width > 1536 ? 256 : 4096 }
    private static let linear = CGColorSpace(name: CGColorSpace.extendedLinearSRGB)!

    let frame: CGRect
    /// For masks, whose values are numbers and not colors.
    private let gray: Bool
    private let buffer: CVPixelBuffer

    init(_ image: CIImage, gray: Bool = false, rows: CGFloat? = nil) throws {
        frame = image.extent
        self.gray = gray
        buffer = try Self.buffer(frame.size, gray: gray)
        let rows = rows ?? Self.rows(width: frame.width)
        for bottom in stride(from: 0, to: frame.height, by: rows) {
            try render(image, CGRect(x: frame.minX, y: frame.minY + bottom, width: frame.width, height: min(rows, frame.height - bottom)), to: buffer, at: bottom)
        }
    }

    /// What the canvas shows now. Make a new one after painting.
    var image: CIImage {
        CIImage(cvPixelBuffer: buffer, options: [.colorSpace: gray ? NSNull() : Self.linear])
            .transformed(by: CGAffineTransform(translationX: frame.minX, y: frame.minY))
    }

    /// Replaces `region` with what `change` makes of the canvas. `reach` is how
    /// far around a pixel `change` looks, so a finished strip waits until no
    /// other strip needs what was there before.
    func paint(_ region: CGRect, reach: CGFloat, _ change: (CIImage) -> CIImage) throws {
        let height = max(Self.rows(width: region.width), reach.rounded(.up))
        var free = [CVPixelBuffer](), waiting: (strip: CGRect, pixels: CVPixelBuffer)?
        for bottom in stride(from: region.minY, to: region.maxY, by: height) {
            let strip = CGRect(x: region.minX, y: bottom, width: region.width, height: min(height, region.maxY - bottom))
            let pixels = try free.popLast() ?? Self.buffer(CGSize(width: region.width, height: min(height, region.height)), gray: gray)
            try render(change(image), strip, to: pixels, at: 0)
            if let last = waiting {
                copy(last.pixels, to: last.strip)
                free.append(last.pixels)
            }
            waiting = (strip, pixels)
        }
        if let last = waiting { copy(last.pixels, to: last.strip) }
    }

    /// The part of a mask that is not black.
    func marked() -> CGRect {
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard gray, let base = CVPixelBufferGetBaseAddress(buffer) else { return frame }
        let (width, height, stride) = (Int(frame.width), Int(frame.height), CVPixelBufferGetBytesPerRow(buffer))
        var (left, right, top, bottom) = (width, -1, height, -1)
        for y in 0..<height {
            let row = UnsafeBufferPointer(start: (base + y * stride).assumingMemoryBound(to: UInt16.self), count: width)
            // Half floats: anything from 0.001 up, and below the sign bit.
            guard let first = row.firstIndex(where: { (0x1419..<0x8000).contains($0) }),
                  let last = row.lastIndex(where: { (0x1419..<0x8000).contains($0) }) else { continue }
            (left, right, top, bottom) = (min(left, first), max(right, last), min(top, y), y)
        }
        guard right >= left else { return .null }
        return CGRect(x: frame.minX + CGFloat(left), y: frame.maxY - CGFloat(bottom + 1), width: CGFloat(right - left + 1), height: CGFloat(bottom - top + 1))
    }

    private func render(_ image: CIImage, _ part: CGRect, to pixels: CVPixelBuffer, at bottom: CGFloat) throws {
        try autoreleasepool {
            let place = CIRenderDestination(pixelBuffer: pixels)
            place.colorSpace = gray ? nil : Self.linear
            do {
                _ = try Self.context.startTask(toRender: image, from: part, to: place, at: CGPoint(x: 0, y: bottom)).waitUntilCompleted()
            } catch {
                throw PhotoCTLError.editFailed("The edit could not be drawn: \(error.localizedDescription)")
            }
        }
    }

    /// Rows go down in memory, while Core Image counts from the bottom.
    private func copy(_ pixels: CVPixelBuffer, to strip: CGRect) {
        CVPixelBufferLockBaseAddress(pixels, .readOnly)
        CVPixelBufferLockBaseAddress(buffer, [])
        defer {
            CVPixelBufferUnlockBaseAddress(buffer, [])
            CVPixelBufferUnlockBaseAddress(pixels, .readOnly)
        }
        guard let from = CVPixelBufferGetBaseAddress(pixels), let to = CVPixelBufferGetBaseAddress(buffer) else { return }
        let size = gray ? 2 : 8, count = Int(strip.height)
        let (fromRow, toRow) = (CVPixelBufferGetBytesPerRow(pixels), CVPixelBufferGetBytesPerRow(buffer))
        let first = CVPixelBufferGetHeight(pixels) - count, top = Int(frame.maxY - strip.maxY), left = Int(strip.minX - frame.minX) * size
        for row in 0..<count {
            memcpy(to + (top + row) * toRow + left, from + (first + row) * fromRow, Int(strip.width) * size)
        }
    }

    private static func buffer(_ size: CGSize, gray: Bool) throws -> CVPixelBuffer {
        var made: CVPixelBuffer?
        CVPixelBufferCreate(
            nil, Int(size.width), Int(size.height), gray ? kCVPixelFormatType_OneComponent16Half : kCVPixelFormatType_64RGBAHalf,
            [kCVPixelBufferIOSurfacePropertiesKey: [:], kCVPixelBufferMetalCompatibilityKey: true] as CFDictionary, &made
        )
        guard let made else { throw PhotoCTLError.editFailed("There was not enough memory to draw the edit.") }
        return made
    }
}
