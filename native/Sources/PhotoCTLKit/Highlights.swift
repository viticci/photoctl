import CoreGraphics
import PhotoCTLCore

/// Where an edit burnt out light that the photo still had detail in, such as a
/// pale dress. Easy to miss in a preview, and paper shows it as a blank patch.
struct Highlights {
    /// The longest side of what is compared: large enough for a dress in a
    /// group photo, too small for the glints that are meant to be white.
    static let side = 512
    /// Less than this much of the photo is not worth a word. This and the levels
    /// below left 19 of 26 finished edits alone, and found a pale dress in a group
    /// photo once it was a third of a stop too bright.
    static let least = 0.005
    /// A smaller patch counts when it is this many pixels without a gap, leaving
    /// out its edge: about 12 by 12. Glints on water and hair have no such middle.
    /// Of 30 finished edits this added one, a white sail.
    static let patch = 100
    /// Brightest and darkest of red, green, and blue, 0...255.
    private static let burnt: (bright: UInt8, dark: UInt8) = (253, 245)
    /// A place had detail when its darkest was this much lower, and not white.
    private static let detail = 12, white = 235

    /// How much of the photo, 0...1, and the middle of the part of it that lost most.
    static func lost(from before: CGImage, to after: CGImage) -> (coverage: Double, middle: [Double])? {
        let (width, height) = (after.width, after.height), cells = 8
        guard width >= cells, height >= cells, let old = pixels(before, width, height), let new = pixels(after, width, height) else { return nil }
        var counts = [Int](repeating: 0, count: cells * cells), total = 0
        var lost = [Bool](repeating: false, count: width * height)
        for index in 0..<width * height {
            let at = index * 4, now = new[at..<at + 3], was = old[at..<at + 3].min()!
            guard now.max()! >= burnt.bright, now.min()! >= burnt.dark, was <= white, Int(was) + detail <= Int(now.min()!) else { continue }
            total += 1
            lost[index] = true
            counts[index / width * cells / height * cells + index % width * cells / width] += 1
        }
        let coverage = Double(total) / Double(width * height)
        guard coverage >= least || largestPatch(lost, width) >= patch, let most = counts.indices.max(by: { counts[$0] < counts[$1] }) else { return nil }
        return (coverage, [most % cells, most / cells].map { (Double($0) + 0.5) / Double(cells) })
    }

    /// The pixels of the largest patch that have only others of it around them.
    static func largestPatch(_ lost: [Bool], _ width: Int) -> Int {
        let height = lost.count / width
        var left = lost.indices.map { index in
            let (x, y) = (index % width, index / width)
            guard lost[index], x > 0, y > 0, x < width - 1, y < height - 1 else { return false }
            return (-1...1).allSatisfy { down in (-1...1).allSatisfy { lost[index + down * width + $0] } }
        }
        var largest = 0
        for start in left.indices where left[start] {
            var open = [start], count = 0
            left[start] = false
            while let index = open.popLast() {
                count += 1
                // Its edge is never in it, so these stay inside the picture.
                for next in [index - 1, index + 1, index - width, index + width] where left[next] {
                    left[next] = false
                    open.append(next)
                }
            }
            largest = max(largest, count)
        }
        return largest
    }

    static func pixels(_ image: CGImage, _ width: Int, _ height: Int) -> [UInt8]? {
        var values = [UInt8](repeating: 0, count: width * height * 4)
        let drawn = values.withUnsafeMutableBytes { bytes -> Bool in
            guard let space = CGColorSpace(name: CGColorSpace.displayP3), let context = CGContext(
                data: bytes.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4, space: space,
                bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
            ) else { return false }
            context.interpolationQuality = .medium
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        return drawn ? values : nil
    }
}
