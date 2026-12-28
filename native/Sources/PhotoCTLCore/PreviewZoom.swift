import CoreGraphics
import Foundation

/// The middle of the part to show at full resolution, in fractions of the
/// picture from its top left. The preview's width says how much fits.
public struct PreviewZoom: Sendable, Equatable {
    public let x: Double
    public let y: Double

    public init(_ values: [Double]) throws {
        guard values.count == 2, values.allSatisfy({ (0...1).contains($0) }) else {
            throw PhotoCTLError.invalidArgument("zoom", "expected X,Y from 0 to 1, for example 0.5,0.3")
        }
        x = values[0]
        y = values[1]
    }

    public static func parse(_ raw: String) throws -> PreviewZoom {
        try PreviewZoom(raw.split(separator: ",", omittingEmptySubsequences: false).map { Double($0) ?? .nan })
    }

    /// The rectangle to show, in whole pixels counted from the bottom left as
    /// Core Image does. It has the picture's shape and stays inside it.
    public func area(in frame: CGRect, longestSide: Int) -> CGRect {
        let scale = min(1, CGFloat(longestSide) / max(frame.width, frame.height, 1))
        let width = max(1, (frame.width * scale).rounded()), height = max(1, (frame.height * scale).rounded())
        let left = (frame.width * x - width / 2).rounded(), bottom = (frame.height * (1 - y) - height / 2).rounded()
        return CGRect(
            x: frame.minX + min(max(0, left), frame.width - width),
            y: frame.minY + min(max(0, bottom), frame.height - height),
            width: width, height: height
        )
    }
}
