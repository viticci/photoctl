import CoreImage
import Foundation
import ImageIO

/// The colors of a picture on a coarse grid, to tell whether a saved file shows
/// what its preview did. Core Image has drawn part of a large photo in the
/// wrong place without an error, and a photo library keeps what it is given.
struct PictureCheck {
    static let side = 1024
    /// How large to draw the edit to compare with. Smaller, a fine lattice blurs
    /// into one tone before it is edited, and comes out 50 lighter than in the file.
    static let drawnSide = 3072
    private static let cells = 32
    /// Out of 255. Fine detail, such as foam behind a fence, comes out up to 20
    /// apart when a smaller picture is edited; a part in the wrong place, over 100.
    private static let most = 45.0
    /// For a part of a photo and a small drawing of it, whose edges fall a little
    /// differently: of 440 right ones none was over 0.12, and a wrong one 0.42.
    private static let mostOnTheWhole = 0.2
    private let colors: [Double]

    init?(_ picture: CIImage) {
        guard let drawn = Canvas.context.createCGImage(picture, from: picture.extent, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!) else { return nil }
        self.init(drawn)
    }

    init?(_ file: URL) {
        guard let source = CGImageSourceCreateWithURL(file as CFURL, nil),
              let picture = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                  kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceThumbnailMaxPixelSize: Self.side,
              ] as CFDictionary) else { return nil }
        self.init(picture)
    }

    private init?(_ picture: CGImage) {
        let (width, height, cells) = (picture.width, picture.height, Self.cells)
        guard width >= cells, height >= cells, let bitmap = CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ), let data = bitmap.data else { return nil }
        bitmap.draw(picture, in: CGRect(x: 0, y: 0, width: width, height: height))
        let pixels = data.assumingMemoryBound(to: UInt8.self)
        var sums = [Double](repeating: 0, count: cells * cells * 3), counts = [Double](repeating: 0, count: cells * cells)
        for y in 0..<height {
            for x in 0..<width {
                let cell = y * cells / height * cells + x * cells / width
                counts[cell] += 1
                for color in 0..<3 { sums[cell * 3 + color] += Double(pixels[(y * width + x) * 4 + color]) }
            }
        }
        colors = sums.indices.map { sums[$0] / counts[$0 / 3] }
    }

    /// Whether two pictures have the same colors on the whole, for how light
    /// `other` is.
    func resembles(_ other: PictureCheck) -> Bool {
        let apart = zip(colors, other.colors).reduce(0) { $0 + abs($1.0 - $1.1) }
        return apart <= Self.mostOnTheWhole * max(other.colors.reduce(0, +), Double(colors.count))
    }

    func matches(_ other: PictureCheck) -> Bool { !zip(colors, other.colors).contains { abs($0 - $1) > Self.most } }
}
