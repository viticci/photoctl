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
        #expect(CloseUps.note([small, stranger, other], in: size) == nil)
        // A group has more faces than there is room for, and that is said.
        let group = (0..<9).map { CGRect(x: 0.05 + 0.1 * Double($0), y: 0.5, width: 0.05, height: 0.08) }
        #expect(CloseUps.note(group, in: size) == "4 of 9 faces enlarged")
        // The whole square stays inside the photo.
        let corner = CloseUps.around(CGRect(x: 0.97, y: 0.96, width: 0.03, height: 0.04), in: CGSize(width: 2048, height: 1536))
        #expect(CGRect(x: 0, y: 0, width: 2048, height: 1536).contains(corner))
    }
}
