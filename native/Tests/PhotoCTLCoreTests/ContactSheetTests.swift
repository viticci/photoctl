import Foundation
import CoreGraphics
import Testing
@testable import PhotoCTLCore
@testable import PhotoCTLKit

@Suite struct ContactSheetTests {
    private func photo(_ width: Int, _ height: Int) -> CGImage {
        let context = CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        )!
        context.setFillColor(red: 1, green: 0, blue: 0, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        return context.makeImage()!
    }

    @Test func aRowIsAsTallAsItsTallestPhoto() throws {
        let cell = ContactSheet.cell(width: 1120, count: 5)
        #expect(cell == 274)
        let wide = ContactSheet.Tile(label: "1", image: photo(400, 200)), tall = ContactSheet.Tile(label: "2", image: photo(200, 400))
        let low = try ContactSheet.draw([wide, wide, wide, wide], width: 1120)
        let high = try ContactSheet.draw([wide, wide, wide, tall], width: 1120)
        #expect(low.width == 1120)
        #expect(high.height - low.height == 137)
        // A photo that could not be read still has its place and its label.
        #expect(try ContactSheet.draw([wide, wide, wide, wide, .init(label: "3", problem: "not found")], width: 1120).height > low.height)
    }

    @Test func aSmallCopyDrawnLargeIsNotTakenForAPhotoOutOfFocus() {
        #expect(ContactSheet.isSmall(photo(90, 120), for: 274))
        #expect(ContactSheet.isSmall(photo(270, 360), for: 512))
        #expect(!ContactSheet.isSmall(photo(206, 274), for: 274))
        #expect(!ContactSheet.isSmall(photo(384, 512), for: 512))
    }

    @Test func aSheetSaysWhatIsWrongWithEachPhoto() throws {
        let small = photo(300, 400), icon = photo(48, 64)
        let tiles = try ContactSheet.tiles(["1", nil, "3", "4"], side: 506, seconds: 5) { index, side, _ in
            #expect(side == CloseUps.sourceSide)
            switch index {
            case 0: return (small, 4000)
            case 2: return (icon, 64)
            default: throw PhotoCTLError.previewUnavailable("The original is in iCloud, not on this Mac. Use --icloud to download it.")
            }
        }
        // A photo that is that small itself is no copy.
        #expect(tiles.map(\.problem) == ["small copy", "not found", nil, "in iCloud"])
        #expect(tiles.map { $0.image != nil } == [true, false, true, false])
    }

    @Test func downloadsThatNeverEndLeaveTheOthers() throws {
        let good = photo(300, 400), start = Date()
        let tiles = try ContactSheet.tiles((0..<24).map(String.init), side: 274, seconds: 2) { index, _, end in
            guard index % 4 != 0 else { return (good, 400) }
            Thread.sleep(until: end)
            throw PhotoCTLError.previewUnavailable("The image request timed out after 1s.")
        }
        #expect(Date().timeIntervalSince(start) < 4)
        #expect(tiles.indices.filter { tiles[$0].image != nil } == (0..<24).filter { $0 % 4 == 0 })
        #expect(tiles[1].problem == "timed out")
    }

    @Test func aSheetIsNeverLongerThanAnAppTakes() throws {
        let sheet = try ContactSheet.draw((0..<24).map { .init(label: "\($0)", image: photo(300, 400)) }, width: 2048)
        #expect(max(sheet.width, sheet.height) <= ContactSheet.longest && sheet.height > 1900)
    }

    @Test func fewPhotosAreDrawnLarger() {
        #expect(ContactSheet.cell(width: 1120, count: 2) == 556)
        #expect(ContactSheet.cell(width: 1120, count: 24) == ContactSheet.cell(width: 1120, count: 4))
    }

    @Test func similarPhotosAreTakenCloseTogetherAndLookAlike() {
        let start = Date(timeIntervalSince1970: 0)
        let dates: [Date?] = [0, 5, 20, 5000, nil].map { $0.map(start.addingTimeInterval) }
        let alike: Set<[Int]> = [[0, 2], [2, 3], [3, 4]]
        #expect(Similar.groups(dates) { alike.contains([$0, $1]) ? 0.2 : 0.9 } == [[0, 2]])
        #expect(Similar.groups(dates) { _, _ in nil }.isEmpty)
        #expect(Similar.groups(dates) { _, _ in 0.1 } == [[0, 1, 2]])
    }
}
