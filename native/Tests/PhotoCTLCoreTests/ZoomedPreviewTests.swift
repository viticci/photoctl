import CoreImage
import Foundation
import ImageIO
@testable import PhotoCTLCore
@testable import PhotoCTLKit
import Testing

@Suite struct ZoomedPreviewTests {
    @Test func aZoomedOriginalIsUprightAndFullSize() throws {
        let dark = CIImage(color: CIColor(red: 0.15, green: 0.15, blue: 0.15)).cropped(to: CGRect(x: 0, y: 0, width: 134, height: 300))
        let light = CIImage(color: CIColor(red: 0.8, green: 0.8, blue: 0.8)).cropped(to: CGRect(x: 0, y: 0, width: 400, height: 300))
        let image = dark.composited(over: light).settingProperties([kCGImagePropertyOrientation as String: 6])
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).jpg")
        try CIContext().writeJPEGRepresentation(of: image, to: url, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!)
        defer { try? FileManager.default.removeItem(at: url) }
        // Turned a quarter clockwise, the dark band on the left is at the top.
        for (point, isDark) in [("0.5,0", true), ("0.5,1", false)] {
            let data = try PreviewJPEG.encode(Data(contentsOf: url), zoom: .parse(point), maxPixelSize: 100)
            let part = try #require(CIImage(data: data))
            #expect(part.extent.size == CGSize(width: 75, height: 100))
            let mean = part.applyingFilter("CIAreaAverage", parameters: ["inputExtent": CIVector(cgRect: part.extent)])
            var pixel = [UInt8](repeating: 0, count: 4)
            CIContext().render(mean, toBitmap: &pixel, rowBytes: 4, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!)
            #expect((pixel[1] < 100) == isDark)
        }
    }
}
