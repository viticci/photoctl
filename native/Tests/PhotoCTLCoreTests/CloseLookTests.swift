import CoreGraphics
import Foundation
@testable import PhotoCTLCore
@testable import PhotoCTLKit
import Testing

/// A part of a photo at full resolution, and small faces drawn larger.
@Suite struct CloseLookTests {
    @Test func zoomStaysInsideThePicture() throws {
        let frame = CGRect(x: 0, y: 0, width: 4000, height: 3000)
        #expect(try PreviewZoom.parse("0.5,0.25").area(in: frame, longestSide: 1000) == CGRect(x: 1500, y: 1875, width: 1000, height: 750))
        #expect(try PreviewZoom.parse("0,0").area(in: frame, longestSide: 1000) == CGRect(x: 0, y: 2250, width: 1000, height: 750))
        #expect(try PreviewZoom.parse("1,1").area(in: frame, longestSide: 1000) == CGRect(x: 3000, y: 0, width: 1000, height: 750))
        #expect(try PreviewZoom.parse("0.9,0.1").area(in: frame, longestSide: 9000) == frame)
        for bad in ["", "0.5", "0.5,", "0.5,0.5,0.5", "nan,0", "2,0"] {
            #expect(throws: PhotoCTLError.self) { try PreviewZoom.parse(bad) }
        }
    }

    @Test func onlySmallFacesOfTheSamePartyAreDrawnLarger() {
        let size = CGSize(width: 756, height: 567)
        let small = CGRect(x: 0.6, y: 0.5, width: 0.05, height: 0.08), other = CGRect(x: 0.2, y: 0.5, width: 0.05, height: 0.07)
        let stranger = CGRect(x: 0.9, y: 0.5, width: 0.01, height: 0.02), large = CGRect(x: 0.3, y: 0.3, width: 0.3, height: 0.4)
        #expect(CloseUps.chosen([small, stranger, other], in: size) == [other, small])
        #expect(CloseUps.chosen([small, large], in: size).isEmpty)
        #expect(CloseUps.chosen([], in: size).isEmpty)
        // The whole square stays inside the photo.
        let corner = CloseUps.around(CGRect(x: 0.97, y: 0.96, width: 0.03, height: 0.04), in: CGSize(width: 2048, height: 1536))
        #expect(CGRect(x: 0, y: 0, width: 2048, height: 1536).contains(corner))
    }

    /// A sea under a sky, `degrees` clockwise from level.
    static func sea(_ degrees: Double) throws -> CGImage {
        let (width, height) = (1200, 900)
        let context = try #require(CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ))
        context.setFillColor(red: 0.6, green: 0.8, blue: 1, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        context.translateBy(x: CGFloat(width) / 2, y: CGFloat(height) / 2)
        context.rotate(by: -degrees * .pi / 180)
        context.setFillColor(red: 0.05, green: 0.2, blue: 0.4, alpha: 1)
        context.fill(CGRect(x: -2000, y: -2000, width: 4000, height: 2000))
        return try #require(context.makeImage())
    }

    @Test func aTiltedHorizonIsPointedOut() throws {
        for degrees in [-2.0, 2] {
            let found = try #require(Horizon.straighten(try Self.sea(degrees)))
            #expect(abs(found + degrees) < 0.4)
        }
        // Level, and too steep to be a horizon.
        #expect(Horizon.straighten(try Self.sea(0)) == nil)
        #expect(Horizon.straighten(try Self.sea(8)) == nil)
    }

    @Test func aSmallPatchCountsAndGlintsDoNot() {
        let width = 100
        func largest(_ on: (Int, Int) -> Bool) -> Int { Highlights.largestPatch((0..<width * 80).map { on($0 % width, $0 / width) }, width) }
        #expect(largest { (20..<32).contains($0) && (30..<42).contains($1) } == 100)
        // As much in all, in dots and thin lines.
        #expect(largest { x, y in x % 3 == 0 && y % 3 == 0 } == 0)
        #expect(largest { x, _ in x % 4 < 2 } == 0)
        #expect(largest { _, _ in true } == 98 * 78)
    }

    @Test func pairsOfFacesTakeTwoToARow() throws {
        let photo = try Self.sea(0), face = CGRect(x: 0.4, y: 0.4, width: 0.05, height: 0.08)
        func size(_ faces: Int) throws -> [Int] {
            let picture = try CloseUps.below(photo, pairs: Array(repeating: (source: photo, face: face), count: faces * 2))
            return [picture.width, picture.height]
        }
        // A row is 295 high and the gap above it 6.
        #expect(try size(1) == [1200, 900 + 306])
        #expect(try size(2) == [1200, 900 + 301])
        #expect(try size(3) == [1200, 900 + 602])
        #expect(try size(4) == size(3))
    }

    @Test func facesWithoutRoomAreCounted() {
        let faces = (0..<6).map { CGRect(x: 0.1 + 0.12 * Double($0), y: 0.5, width: 0.04, height: 0.06) }, size = CGSize(width: 512, height: 384)
        #expect(CloseUps.chosen(faces, in: size, most: 4).count == 4)
        #expect(CloseUps.note(faces, in: size, most: 4) == "4 of 6 faces enlarged")
        #expect(CloseUps.note(Array(faces.prefix(4)), in: size, most: 4) == nil)
    }

    @Test func aLayerSaysHowMuchItCovers() throws {
        let half = EditLayer(name: "half", areas: [EditArea(.polygon, feather: 0, points: [[0, 0], [0.5, 0], [0.5, 1], [0, 1]])], amount: 30)
        #expect(abs(try EditRenderer.coverage(of: half, photo: try Self.sea(0)) - 0.5) < 0.02)
    }
}
