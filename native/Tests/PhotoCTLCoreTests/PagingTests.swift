import Foundation
import Testing
import PhotoCTLCore
import PhotoCTLKit

/// `--cursor`: a walk that goes on to the end of the library, one page at a
/// time, without repeating or dropping a row.
struct PagingTests {
    /// 5,000 assets. Every seventh shares its timestamp with the six before
    /// it, so pages end inside groups of equal dates. Three in five are
    /// panoramas, so a panorama walk has more than 500 matches and more
    /// than 2,000 candidates. The last 40 have no date at all.
    private func library(count: Int = 5_000, undated: Int = 40) -> FakePhotoLibrary {
        let newest = Date(timeIntervalSince1970: 1_700_000_000)
        var assets: [AssetSnapshot] = []
        for index in 0..<count {
            let created: Date? = index >= count - undated ? nil : newest.addingTimeInterval(-Double(index / 7) * 60)
            let panorama = index % 5 < 3
            assets.append(
                AssetSnapshot(
                    row: AssetRow(
                        id: index + 1,
                        localIdentifier: "asset/\(index)",
                        mediaType: "photo",
                        mediaSubtypes: panorama ? ["panorama"] : [],
                        pixelWidth: 100,
                        pixelHeight: 100,
                        creationDate: DateParser.isoString(created),
                        favorite: index % 11 == 0,
                        originalFilename: "IMG_\(index).JPG"
                    ),
                    creationDate: created,
                    modificationDate: created
                )
            )
        }
        return FakePhotoLibrary(assets: assets)
    }

    private func page(_ argv: [String], in library: FakePhotoLibrary) throws -> AssetPage {
        let data = try HostedRunner.run(argv: argv, library: library)
        return try JSONDecoder().decode(AssetPage.self, from: data)
    }

    /// Every page of `argv`, followed to the end.
    private func traverse(_ argv: [String], limit: Int, in library: FakePhotoLibrary) throws -> (ids: [Int], pages: [AssetPage]) {
        var cursor = PageCursor.start
        var ids: [Int] = []
        var pages: [AssetPage] = []
        while true {
            let current = try page(argv + ["--cursor", cursor, "--limit", String(limit)], in: library)
            pages.append(current)
            ids += current.items.map(\.id)
            guard let next = current.nextCursor else { break }
            #expect(!current.coverage.complete)
            cursor = next
            if pages.count > 1_000 { Issue.record("runaway walk"); break }
        }
        return (ids, pages)
    }

    /// What the walk should find, worked out without it: dated newest first,
    /// equal dates in the order the library holds them, undated last.
    private func expected(_ library: FakePhotoLibrary, _ keep: (AssetSnapshot) -> Bool) -> [Int] {
        let dated = library.assets.enumerated()
            .filter { $0.element.creationDate != nil && keep($0.element) }
            .sorted { lhs, rhs in
                if lhs.element.creationDate! != rhs.element.creationDate! {
                    return lhs.element.creationDate! > rhs.element.creationDate!
                }
                return lhs.offset < rhs.offset
            }
            .map(\.element.row.id)
        let undated = library.assets.filter { $0.creationDate == nil && keep($0) }.map(\.row.id)
        return dated + undated
    }

    @Test func aFilteredWalkReachesEveryMatchPastBothCaps() throws {
        let library = library()
        let truth = expected(library) { $0.row.mediaSubtypes.contains("panorama") }
        #expect(truth.count > AssetQuery.maxLimit)

        let walk = try traverse(["recent", "--subtype", "panorama"], limit: 500, in: library)

        #expect(walk.ids == truth)
        #expect(Set(walk.ids).count == walk.ids.count)
        #expect(walk.pages.last?.coverage.complete == true)
        #expect(walk.pages.last?.coverage.stoppedBy == "end")
        // A page read by budget, not by the page filling up, still says so.
        #expect(walk.pages.contains { $0.coverage.scanLimit == AssetQuery.maxScan })
    }

    @Test func pagesThatEndInsideEqualDatesNeitherRepeatNorSkip() throws {
        // Seven assets per timestamp, so most page sizes end inside a group.
        let library = library(count: 84, undated: 5)
        let truth = expected(library) { _ in true }
        for size in [1, 2, 3, 5, 6, 7, 8, 50] {
            #expect(try traverse(["recent"], limit: size, in: library).ids == truth, "pages of \(size)")
        }
    }

    @Test func undatedAssetsComeLastAndOnce() throws {
        let library = library()
        let walk = try traverse(["favorites"], limit: 97, in: library)
        let truth = expected(library) { $0.row.favorite }
        #expect(walk.ids == truth)
        #expect(walk.ids.suffix(4).allSatisfy { library.assets[$0 - 1].creationDate == nil })
    }

    @Test func aCursorPageMatchesTheOffsetPageItContinues() throws {
        let library = library()
        let offset = try JSONDecoder().decode(
            [AssetRow].self,
            from: try HostedRunner.run(argv: ["recent", "--limit", "40"], library: library)
        ).map(\.id)
        let first = try page(["recent", "--cursor", "start", "--limit", "25"], in: library)
        let second = try page(["recent", "--cursor", first.nextCursor!, "--limit", "15"], in: library)
        #expect(first.items.map(\.id) + second.items.map(\.id) == offset)
    }

    /// Offset paging stays inside the first 500 rows, so `--offset 400
    /// --limit 200` returns the 100 rows left in that window, in order.
    @Test func anOffsetPageStaysInsideTheFirstFiveHundredRows() throws {
        let library = library()
        let whole = try JSONDecoder().decode(
            [AssetRow].self,
            from: try HostedRunner.run(argv: ["recent", "--limit", "500"], library: library)
        ).map(\.id)
        let page = try JSONDecoder().decode(
            [AssetRow].self,
            from: try HostedRunner.run(argv: ["recent", "--limit", "200", "--offset", "400"], library: library)
        ).map(\.id)
        #expect(whole.count == 500)
        #expect(page == Array(whole[400...]))
    }

    @Test func textSearchPagesKeepTheirGroupOrder() throws {
        let albums = [
            AlbumRow(id: 1, localIdentifier: "album/a", title: "Trip", type: "user", subtype: "regular", assetCount: 3),
            AlbumRow(id: 2, localIdentifier: "album/b", title: "Trip", type: "user", subtype: "regular", assetCount: 3),
        ]
        let base = Date(timeIntervalSince1970: 1_700_000_000)
        func asset(_ id: Int, _ name: String, _ albums: [String], _ minutes: Double) -> AssetSnapshot {
            let created = base.addingTimeInterval(-minutes * 60)
            return AssetSnapshot(
                row: AssetRow(id: id, localIdentifier: "id/\(id)", mediaType: "photo", pixelWidth: 1, pixelHeight: 1, favorite: false, originalFilename: name),
                albumLocalIdentifiers: albums,
                resourceFilenames: [name],
                creationDate: created,
                modificationDate: created
            )
        }
        let library = FakePhotoLibrary(
            albums: albums,
            assets: [
                asset(10, "a.jpg", ["album/a"], 5),
                asset(11, "b.jpg", ["album/b"], 5),
                asset(12, "c.jpg", ["album/a", "album/b"], 9),
                asset(13, "trip-notes.jpg", [], 1),
                asset(14, "trip-2.jpg", ["album/a"], 2),
                asset(15, "other.jpg", [], 3),
            ]
        )
        let whole = try JSONDecoder().decode(
            [AssetRow].self,
            from: try HostedRunner.run(argv: ["search", "Trip", "--limit", "50"], library: library)
        ).map(\.id)
        // Album members first, newest across both albums, then filenames;
        // an asset in both albums, or in an album and matching by name,
        // appears once, in its first group.
        #expect(whole == [14, 10, 11, 12, 13])
        for size in 1...4 {
            #expect(try traverse(["search", "Trip"], limit: size, in: library).ids == whole, "pages of \(size)")
        }
    }

    // MARK: - A cursor belongs to one query and one library

    private func firstCursor(_ argv: [String], in library: FakePhotoLibrary) throws -> String {
        try page(argv + ["--cursor", "start", "--limit", "5"], in: library).nextCursor!
    }

    @Test func aCursorFromOtherFiltersIsRefused() throws {
        let library = library()
        let cursor = try firstCursor(["recent", "--subtype", "panorama"], in: library)
        #expect(errorCode(["recent", "--cursor", cursor], in: library) == "invalid_cursor")
        #expect(errorCode(["recent", "--subtype", "hdr", "--cursor", cursor], in: library) == "invalid_cursor")
        #expect(errorCode(["favorites", "--subtype", "panorama", "--cursor", cursor], in: library) == "invalid_cursor")
        // Only the page size may change.
        #expect(errorCode(["recent", "--subtype", "panorama", "--limit", "9", "--cursor", cursor], in: library) == nil)
    }

    @Test func aDefaultWrittenOutIsTheSameQuery() throws {
        let library = library()
        let cursor = try firstCursor(["recent"], in: library)
        #expect(errorCode(["recent", "--type", "all", "--sort", "date", "--cursor", cursor], in: library) == nil)
        let photos = try firstCursor(["recent", "--type", "image"], in: library)
        #expect(errorCode(["recent", "--type", "photo", "--cursor", photos], in: library) == nil)
    }

    @Test func aRepeatedFlagFingerprintsAsItsLastValue() throws {
        let library = library()
        let byDate = try firstCursor(["recent"], in: library)
        // The query sorts by date: the last --sort wins.
        #expect(errorCode(["recent", "--sort", "modified", "--sort", "date", "--cursor", byDate], in: library) == nil)
        let modified = try firstCursor(["recent", "--sort", "modified"], in: library)
        #expect(errorCode(["recent", "--sort", "modified", "--sort", "date", "--cursor", modified], in: library) == "invalid_cursor")
        let notFavorite = try firstCursor(["recent", "--no-favorite"], in: library)
        #expect(errorCode(["recent", "--no-favorite", "--favorite", "--cursor", notFavorite], in: library) == "invalid_cursor")
    }

    @Test func manyUndatedAssetsPageWithoutGrowingTheCursor() throws {
        // 1,500 assets with no date: more than a cursor could list by name.
        let library = library(count: 1_600, undated: 1_500)
        let truth = expected(library) { _ in true }
        let walk = try traverse(["recent"], limit: 97, in: library)
        #expect(walk.ids == truth)
        let longest = walk.pages.compactMap(\.nextCursor).map(\.count).max() ?? 0
        #expect(longest < 1_000)
    }

    @Test func undatedAssetsInTwoAlbumsComeBackOnce() throws {
        let albums = [
            AlbumRow(id: 1, localIdentifier: "album/a", title: "Scan", type: "user", subtype: "regular", assetCount: 3),
            AlbumRow(id: 2, localIdentifier: "album/b", title: "Scan", type: "user", subtype: "regular", assetCount: 3),
        ]
        func undated(_ id: Int, _ albums: [String]) -> AssetSnapshot {
            AssetSnapshot(
                row: AssetRow(id: id, localIdentifier: "u/\(id)", mediaType: "photo", pixelWidth: 1, pixelHeight: 1, favorite: false, originalFilename: "x\(id).jpg"),
                albumLocalIdentifiers: albums,
                resourceFilenames: ["x\(id).jpg"]
            )
        }
        let library = FakePhotoLibrary(albums: albums, assets: [
            undated(1, ["album/a"]),
            undated(2, ["album/a", "album/b"]),
            undated(3, ["album/b"]),
            undated(4, ["album/b"]),
        ])
        for size in 1...3 {
            #expect(try traverse(["search", "Scan"], limit: size, in: library).ids == [1, 2, 3, 4], "pages of \(size)")
        }
    }

    @Test func aDamagedCursorIsRefused() throws {
        let library = library()
        let cursor = try firstCursor(["recent"], in: library)
        #expect(errorCode(["recent", "--cursor", String(cursor.dropLast(2)) + "00"], in: library) == "invalid_cursor")
        #expect(errorCode(["recent", "--cursor", "garbage"], in: library) == "invalid_cursor")
        #expect(PhotoCTLError.invalidCursor("x").exitCode == 2)
    }

    @Test func aCursorFromAnotherLibraryIsStale() throws {
        let library = library()
        let cursor = try firstCursor(["recent"], in: library)
        library.anchor = "another-library"
        #expect(errorCode(["recent", "--cursor", cursor], in: library) == "stale_cursor")
    }

    @Test func aCursorAndAnOffsetTogetherAreRefused() {
        #expect(errorCode(["recent", "--cursor", "start", "--offset", "3"], in: library()) == "invalid_argument")
    }

    @Test func aCursorPinsTheDateWindowItsFirstPageResolved() throws {
        var query = SearchQuery()
        query.fingerprint = "--days=7"
        query.asset.createdAfter = Date(timeIntervalSince1970: 1_000)
        query.asset.createdBefore = Date(timeIntervalSince1970: 2_000)
        let token = try query.cursor(verb: "recent", library: "lib", position: PagePosition(date: Date(timeIntervalSince1970: 1_500)))

        var later = SearchQuery()
        later.fingerprint = "--days=7"
        // A day later `--days 7` resolves to other dates; the cursor keeps
        // the ones the walk began with.
        later.asset.createdAfter = Date(timeIntervalSince1970: 87_400)
        later.asset.createdBefore = Date(timeIntervalSince1970: 88_400)
        later.asset.cursor = token
        let position = try later.resumePosition(verb: "recent", library: "lib")
        #expect(position?.date == Date(timeIntervalSince1970: 1_500))
        #expect(later.asset.createdAfter == Date(timeIntervalSince1970: 1_000))
        #expect(later.asset.createdBefore == Date(timeIntervalSince1970: 2_000))
    }

    // MARK: - Fields a Mac cannot read are refused, not faked

    @Test func sortingByDateAddedNeedsAMacThatHasIt() {
        let library = library()
        library.support.addedDate = false
        library.support.addedDateSort = false
        #expect(errorCode(["recent", "--sort", "added"], in: library) == "unsupported")
        #expect(errorCode(["recent", "--added-since", "2026-01-01"], in: library) == "unsupported")
        #expect(errorCode(["search", "--keyword", "x"], in: library) == nil)
        library.support.extendedMetadata = false
        #expect(errorCode(["search", "--keyword", "x"], in: library) == "unsupported")
    }

    @Test func importsSortAndFilterByTheDateAdded() throws {
        let base = Date(timeIntervalSince1970: 1_800_000_000)
        func asset(_ id: Int, takenDaysAgo: Double, addedDaysAgo: Double) -> AssetSnapshot {
            let taken = base.addingTimeInterval(-takenDaysAgo * 86_400)
            let added = base.addingTimeInterval(-addedDaysAgo * 86_400)
            return AssetSnapshot(
                row: AssetRow(id: id, localIdentifier: "a/\(id)", mediaType: "photo", pixelWidth: 1, pixelHeight: 1, favorite: false),
                creationDate: taken,
                modificationDate: taken,
                addedDate: added
            )
        }
        // An old photo imported yesterday, a new one imported a month ago.
        let library = FakePhotoLibrary(assets: [
            asset(1, takenDaysAgo: 3_000, addedDaysAgo: 1),
            asset(2, takenDaysAgo: 2, addedDaysAgo: 30),
            asset(3, takenDaysAgo: 5, addedDaysAgo: 5),
        ])
        let byAdded = try page(["recent", "--sort", "added", "--cursor", "start"], in: library)
        #expect(byAdded.items.map(\.id) == [1, 3, 2])
        let since = DateParser.isoString(base.addingTimeInterval(-10 * 86_400))!
        let lastTen = try page(["recent", "--sort", "added", "--added-since", since, "--cursor", "start"], in: library)
        #expect(lastTen.items.map(\.id) == [1, 3])
    }

    // MARK: - Vision

    @Test func unreadableImagesAreCountedNotMissed() throws {
        let library = library()
        library.visionText = ["asset/0": "Invoice 2026", "asset/1": "Receipt", "asset/2": "invoice copy"]
        let page = try page(["search", "--subtype", "panorama", "--text-in-image", "invoice", "--cursor", "start", "--limit", "10"], in: library)
        #expect(page.items.map(\.id) == [1, 3])
        #expect(page.coverage.imagesRead == VisionReader.maxImagesPerCall)
        #expect(page.coverage.unreadable == VisionReader.maxImagesPerCall - 3)
        #expect(page.coverage.stoppedBy == "visionLimit")
        #expect(page.coverage.note?.contains("--icloud") == true)
        #expect(page.nextCursor != nil)
    }

    @Test func aLabelMatchesWhatVisionNamed() throws {
        let library = library()
        library.visionText = ["asset/0": "", "asset/5": ""]
        library.visionLabels = ["asset/0": ["ice_cream", "dessert"], "asset/5": ["dog"]]
        let page = try page(["search", "--label", "ice cream", "--cursor", "start", "--limit", "5"], in: library)
        #expect(page.items.map(\.id) == [1])
    }

    /// `--label sunset` read every image and answered 0 rows, complete: Vision calls it `sunset_sunrise`.
    @Test(arguments: [("sunset", "Close ones: sun, sunset_sunrise."), ("Dogs", "Close ones: dog, prairie_dog."), ("person", "such as people, animal, food, or document.")])
    func aLabelVisionDoesNotHaveIsRefused(label: String, hint: String) throws {
        let error = try #require(throws: PhotoCTLError.self) { try page(["search", "--label", label], in: library()) }
        #expect(error.code == "invalid_argument")
        #expect(error.message.hasSuffix(hint))
    }
}
