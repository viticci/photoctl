import Foundation
import Testing
import PhotoCTLCore

struct QueryFilterTests {
    private let beach = FakeFixtures.holidayLibrary().assets[0]
    private let clip = FakeFixtures.holidayLibrary().assets[1]

    @Test func typeAndFavoriteAndSubtype() {
        var query = AssetQuery(mediaType: .photo, favorite: true)
        #expect(AssetFilter.matches(beach, query: query))
        #expect(!AssetFilter.matches(clip, query: query))
        query = AssetQuery(subtype: .sloMo)
        #expect(AssetFilter.matches(clip, query: query))
        #expect(!AssetFilter.matches(beach, query: query))
    }

    @Test func uneditedLeavesOutWhatWasEdited() throws {
        guard case .search(let query) = try HostedInvocation.parse(["search", "--unedited", "--cursor", "start"]).command else {
            Issue.record("not a search")
            return
        }
        var edited = beach
        edited.row.hasAdjustments = true
        #expect(AssetFilter.matches(beach, query: query.asset))
        #expect(!AssetFilter.matches(edited, query: query.asset))
        // Tested after the fetch, so the walk must read past what it leaves out.
        #expect(AssetFilter.matchesPredicate(edited, query: query.asset))
        #expect(query.asset.usesPostFetchFilter)
        #expect(!query.fingerprint.isEmpty)
    }

    @Test func hiddenIsExcludedUnlessRequested() {
        var hidden = beach
        hidden.row.hidden = true
        #expect(!AssetFilter.matches(hidden, query: AssetQuery()))
        #expect(AssetFilter.matches(hidden, query: AssetQuery(hiddenOnly: true)))
    }

    @Test func searchMatchesFilenamesOnly() {
        #expect(AssetFilter.matchesSearch(beach, text: "IMG_1001"))
        #expect(!AssetFilter.matchesSearch(beach, text: "nope"))
        // The id, the local identifier and the cloud identifier are resolved
        // by exact lookup before the scan. See `SearchToken`.
        #expect(!AssetFilter.matchesSearch(beach, text: "asset/beach"))
        #expect(!AssetFilter.matchesSearch(beach, text: "cloud/beach"))
        // An album title is matched once, per album, by the caller. A browsed
        // snapshot carries none, so asserting it here proved a path
        // production never takes. See `SearchBrowseTests`.
        #expect(!AssetFilter.matchesSearch(beach, text: "Holiday"))
    }

    @Test func searchDoesNotMatchIdentifiersBySubstring() {
        let asset = AssetSnapshot(
            row: AssetRow(
                id: 769,
                localIdentifier: "0A1B2C3D-1111-4222-8333-444455556666/L0/001",
                cloudIdentifier: "0A1B2C3D-1111-4222-8333-444455556666:001:ExampleCloudIdentifier0000000",
                mediaType: "photo",
                pixelWidth: 4032,
                pixelHeight: 3024,
                favorite: false,
                originalFilename: "IMG_1234.JPG"
            )
        )
        #expect(AssetFilter.matchesSearch(asset, text: "IMG_1234"))
        #expect(!AssetFilter.matchesSearch(asset, text: "769"))
        #expect(!AssetFilter.matchesSearch(asset, text: "0A1B2C3D"))
        #expect(!AssetFilter.matchesSearch(asset, text: "ExampleCl"))
    }

    @Test func searchFoldsNarrowNoBreakSpaceInFilenames() {
        let nnbsp = "\u{202F}"
        let recording = AssetSnapshot(
            row: AssetRow(
                id: 900,
                localIdentifier: "asset/screen",
                mediaType: "video",
                pixelWidth: 1920,
                pixelHeight: 1080,
                favorite: false,
                originalFilename: "Screen Recording 2026-09-17 at 10:30\(nnbsp)AM.mov"
            ),
            resourceFilenames: ["Screen Recording 2026-09-17 at 10:30\(nnbsp)AM.mov"]
        )
        #expect(AssetFilter.matchesSearch(recording, text: "Screen Recording 2026-09-17 at 10:30 AM"))
        #expect(AssetFilter.matchesSearch(recording, text: "10:30 AM"))
        #expect(AssetFilter.matchesSearch(recording, text: "10:30\(nnbsp)AM"))
        #expect(!AssetFilter.matchesSearch(recording, text: "10:31 AM"))
    }

    @Test func haversineNearFilter() throws {
        let nyc = try Coordinate(latitude: 40.7, longitude: -74.0)
        #expect(Geo.contains(beach.location, near: nyc, radiusKilometers: 2))
        #expect(!Geo.contains(clip.location, near: nyc, radiusKilometers: 2))
    }
}
