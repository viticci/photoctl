import Foundation
import Testing
import PhotoCTLCore
import PhotoCTLKit

/// `selection --cursor`: every selected item, once, however many there are.
struct SelectionPagingTests {
    private struct Page: Decodable {
        var items: [AssetRow]
        var count: Int
        var selected: Int
        var notInLibrary: [String]
        var truncated: Bool
        var nextCursor: String?
        var coverage: PageCoverage?
    }

    /// `count` selected items. Every `missingEvery`th one is from another library.
    private func library(selecting count: Int, missingEvery: Int = 0) -> FakePhotoLibrary {
        let library = FakeFixtures.holidayLibrary()
        let template = library.assets[0]
        library.assets = []
        var selected: [String] = []
        for index in 1...count {
            if missingEvery > 0, index % missingEvery == 0 {
                selected.append("OTHER-\(index)/L0/001")
                continue
            }
            var asset = template
            asset.row.id = index
            asset.row.localIdentifier = "asset/\(index)"
            library.assets.append(asset)
            selected.append(asset.row.localIdentifier)
        }
        library.selectedIdentifiers = selected
        return library
    }

    private func page(_ argv: [String], in library: FakePhotoLibrary) throws -> Page {
        try JSONDecoder().decode(Page.self, from: try HostedRunner.run(argv: ["selection"] + argv, library: library))
    }

    @Test func pagesReachEveryItemOfALargeSelectionOnce() throws {
        let library = library(selecting: 1400, missingEvery: 100)
        let plain = try page([], in: library)
        #expect(plain.count == 500 && plain.truncated && plain.nextCursor == nil && plain.coverage == nil)

        var cursor: String? = "start"
        var found: [String] = []
        var missing: [String] = []
        var sizes: [Int] = []
        while let next = cursor, sizes.count < 10 {
            let page = try page(["--cursor", next], in: library)
            let coverage = try #require(page.coverage)
            #expect(page.selected == 1400)
            #expect(coverage.scanned == page.items.count + page.notInLibrary.count)
            #expect(coverage.complete == (page.nextCursor == nil))
            #expect(page.truncated == !coverage.complete)
            #expect(coverage.stoppedBy == (coverage.complete ? "end" : "limit"))
            found += page.items.map(\.localIdentifier)
            missing += page.notInLibrary
            sizes.append(coverage.scanned)
            cursor = page.nextCursor
        }
        #expect(sizes == [500, 500, 400])
        #expect(found == library.assets.map(\.row.localIdentifier))
        #expect(missing == (1...14).map { "OTHER-\($0 * 100)/L0/001" })
    }

    @Test func aChangedSelectionRefusesTheCursor() throws {
        let library = library(selecting: 6)
        let original = try #require(library.selectedIdentifiers)
        let cursor = try #require(try page(["--cursor", "start", "--limit", "2"], in: library).nextCursor)
        // Only the page size may change.
        #expect(try page(["--cursor", cursor, "--limit", "3"], in: library).items.map(\.id) == [3, 4, 5])

        library.selectedIdentifiers = Array(original.dropFirst())
        #expect(errorCode(["selection", "--cursor", cursor], in: library) == "stale_cursor")
        library.selectedIdentifiers = original.reversed()
        #expect(errorCode(["selection", "--cursor", cursor], in: library) == "stale_cursor")
        library.selectedIdentifiers = []
        #expect(errorCode(["selection", "--cursor", cursor], in: library) == "stale_cursor")

        #expect(errorCode(["recent", "--cursor", cursor], in: library) == "invalid_cursor")
        #expect(errorCode(["selection", "--cursor", "garbage"], in: library) == "invalid_cursor")
    }

    @Test func aPageOfUnreadableItemsIsNotAMismatch() throws {
        let library = library(selecting: 3)
        library.selectedIdentifiers = ["OTHER-1/L0/001", "asset/1", "OTHER-2/L0/001"]
        let first = try page(["--limit", "1"], in: library)
        #expect(first.items.isEmpty && first.notInLibrary == ["OTHER-1/L0/001"])
        let second = try page(["--cursor", try #require(first.nextCursor), "--limit", "1"], in: library)
        #expect(second.items.map(\.id) == [1])
        let last = try page(["--cursor", try #require(second.nextCursor)], in: library)
        #expect(last.notInLibrary == ["OTHER-2/L0/001"] && last.coverage?.complete == true)

        library.selectedIdentifiers = ["OTHER-1/L0/001", "OTHER-2/L0/001"]
        #expect(errorCode(["selection", "--cursor", "start", "--limit", "1"], in: library) == "library_mismatch")
    }

    @Test func aPageEndsEarlyNearTheDeadline() throws {
        let library = library(selecting: 3)
        let rows = Dictionary(uniqueKeysWithValues: library.assets.map { ($0.row.localIdentifier, $0.row) })
        let page = try Selection.read(
            library.selectedIdentifiers ?? [],
            query: SelectionQuery(cursor: "start"),
            limited: false,
            library: { library.anchor },
            outOfTime: { true },
            exists: { rows[$0] != nil },
            resolve: { rows[$0] }
        )
        #expect(page.items.map(\.id) == [1])
        #expect(page.coverage?.stoppedBy == "time" && page.coverage?.complete == false)
        let rest = try self.page(["--cursor", try #require(page.nextCursor)], in: library)
        #expect(rest.items.map(\.id) == [2, 3])
    }
}

/// The ids Photos puts in its answer to `selection`.
struct SelectionSpecifierTests {
    private func reference(
        _ form: String,
        _ key: NSAppleEventDescriptor,
        of kind: String = "IPmi",
        in container: NSAppleEventDescriptor = .null()
    ) -> NSAppleEventDescriptor {
        func code(_ text: String) -> FourCharCode { text.utf8.reduce(0) { $0 << 8 | FourCharCode($1) } }
        let record = NSAppleEventDescriptor.record()
        record.setDescriptor(NSAppleEventDescriptor(typeCode: code(kind)), forKeyword: code("want"))
        record.setDescriptor(NSAppleEventDescriptor(enumCode: code(form)), forKeyword: code("form"))
        record.setDescriptor(key, forKeyword: code("seld"))
        record.setDescriptor(container, forKeyword: code("from"))
        return record.coerce(toDescriptorType: code("obj "))!
    }

    private func list(_ items: [NSAppleEventDescriptor]) -> NSAppleEventDescriptor {
        let list = NSAppleEventDescriptor.list()
        for item in items { list.insert(item, at: 0) }
        return list
    }

    @Test func idsAreReadFromTheReferencesPhotosReturns() {
        let byID = reference("ID  ", NSAppleEventDescriptor(string: "A/L0/001"))
        let other = reference("ID  ", NSAppleEventDescriptor(string: "B/L0/001"))
        #expect(PhotosSelection.identifiers(inSpecifiers: list([byID, other])) == ["A/L0/001", "B/L0/001"])
        #expect(PhotosSelection.identifiers(inSpecifiers: list([])) == [])
        // Inside an album each reference also names the album.
        let album = reference("ID  ", NSAppleEventDescriptor(string: "C/L0/040"), of: "IPal")
        let inAlbum = reference("ID  ", NSAppleEventDescriptor(string: "A/L0/001"), in: album)
        #expect(PhotosSelection.identifiers(inSpecifiers: list([inAlbum])) == ["A/L0/001"])
        #expect(PhotosSelection.identifiers(inSpecifiers: list([album])) == nil)
        // A reference by position has no id in it, so Photos must be asked.
        let byIndex = reference("indx", NSAppleEventDescriptor(int32: 3))
        #expect(PhotosSelection.identifiers(inSpecifiers: list([byID, byIndex])) == nil)
    }
}
