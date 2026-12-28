import Foundation
import Testing
import PhotoCTLCore
import PhotoCTLKit

struct HostedRunnerTests {
    /// A list too long for one MCP result is read in parts, so `albums`
    /// skips the rows an earlier call already returned.
    @Test func albumsSkipTheFirstOffsetRows() throws {
        let library = FakeFixtures.holidayLibrary()
        let all = try decode(AlbumListPayload.self, argv: ["albums"], library: library)
        let rest = try decode(AlbumListPayload.self, argv: ["albums", "--offset", "1", "--limit", "2"], library: library)
        #expect(rest.albums.map(\.id) == Array(all.albums.map(\.id).dropFirst(1).prefix(2)))
        #expect((try? HostedInvocation.parse(["albums", "--offset", "-1"])) == nil)
    }

    @Test func hostedVerbsUseFakeLibrary() throws {
        let library = FakeFixtures.holidayLibrary()
        let albums = try decode(AlbumListPayload.self, argv: ["albums", "--kind", "user"], library: library)
        #expect(albums.count == 2)
        #expect(albums.albums[0].title == "Holiday")

        let folders = try decode(FolderListPayload.self, argv: ["folders"], library: library)
        #expect(folders.count == 1)
        #expect(folders.folders[0].type == "folder")

        let children = try decode(FolderListPayload.self, argv: ["folders", "--name", "Travel"], library: library)
        #expect(children.folder?.title == "Travel")
        #expect(children.folders.map(\.title) == ["Cities"])
        #expect(children.albums.map(\.title) == ["Italy"])

        let shown = try decode(AssetShowPayload.self, argv: ["show", "1"], library: library)
        #expect(shown.asset.localIdentifier == "asset/beach")
        #expect(shown.albums.contains { $0.title == "Holiday" })

        let recent = try decode([AssetRow].self, argv: ["recent", "--limit", "5"], library: library)
        #expect(recent.first?.id == 1)

        let search = try decode([AssetRow].self, argv: ["search", "IMG_1001"], library: library)
        #expect(search.map(\.id) == [1])

        let info = try decode(AssetDetail.self, argv: ["info", "asset/beach"], library: library)
        #expect(info.originalFilename == "IMG_1001.HEIC")
        #expect(info.location?.lat == 40.7)
        #expect(!info.resources.isEmpty)

        let resources = try decode(ResourcesPayload.self, argv: ["resources", "cloud/beach"], library: library)
        #expect(resources.count == 1)
        #expect(resources.localIdentifier == "asset/beach")

        let favorites = try decode([AssetRow].self, argv: ["favorites"], library: library)
        #expect(favorites.map(\.id) == [1])

        let stats = try decode(StatsPayload.self, argv: ["stats"], library: library)
        #expect(stats.photos == 1)
        #expect(stats.videos == 1)
        #expect(stats.favorites == 1)
        #expect(stats.sharedAlbums == 1)
        #expect(stats.authorization == "authorized")
    }

    @Test func searchNearAndAlbumName() throws {
        let library = FakeFixtures.holidayLibrary()
        let near = try decode(
            [AssetRow].self,
            argv: ["search", "--near", "40.7,-74.0", "--radius-km", "2"],
            library: library
        )
        #expect(near.map(\.id) == [1])

        let inAlbum = try decode(
            [AssetRow].self,
            argv: ["search", "--album", "Vacances"],
            library: library
        )
        #expect(inAlbum.map(\.localIdentifier) == ["asset/clip"])
    }

    @Test func ambiguousAlbumFromRunner() {
        let library = FakeFixtures.holidayLibrary()
        library.albumRows.append(
            AlbumRow(id: 99, localIdentifier: "album/holiday-2", title: "Holiday", type: "user", subtype: "regular", assetCount: 0)
        )
        do {
            _ = try HostedRunner.run(argv: ["search", "--album", "Holiday"], library: library)
            Issue.record("expected ambiguous_album")
        } catch let error as PhotoCTLError {
            #expect(error.code == "ambiguous_album")
        } catch {
            Issue.record("unexpected \(error)")
        }
    }

    @Test func authorizationDenied() {
        let library = FakeFixtures.holidayLibrary()
        library.auth = AuthorizationSnapshot(status: .denied)
        do {
            _ = try HostedRunner.run(argv: ["stats"], library: library)
            Issue.record("expected authorization_denied")
        } catch let error as PhotoCTLError {
            #expect(error.code == "authorization_denied")
        } catch {
            Issue.record("unexpected \(error)")
        }
    }

    @Test func previewUsesHostBytes() throws {
        let library = FakeFixtures.holidayLibrary()
        let data = try library.requestPreview(token: "1", width: 512, zoom: nil, allowNetwork: false)
        #expect(data.starts(with: [0xFF, 0xD8, 0xFF]))
    }

    /// A folder called "2024" read as id 2024. With no folder at that id,
    /// `folders 2024` said not found, and only `--name 2024` reached it.
    @Test func aFolderTitledLikeAnIdIsFoundByItsTitle() throws {
        let library = FakeFixtures.holidayLibrary()
        let year = FolderRow(id: 30, localIdentifier: "folder/2024", title: "2024", type: "folder", childCount: 1)
        // A folder whose title is another folder's id: the id still wins.
        let eight = FolderRow(id: 31, localIdentifier: "folder/eight", title: "8", type: "folder", childCount: 0)
        library.folderRows += [year, eight]
        library.folderChildAlbums["folder/2024"] = [
            AlbumRow(id: 32, localIdentifier: "album/spring", title: "Spring", type: "user", subtype: "regular", assetCount: 0),
        ]

        let titled = try decode(FolderListPayload.self, argv: ["folders", "2024"], library: library)
        #expect(titled.folder?.title == "2024")
        #expect(titled.albums.map(\.title) == ["Spring"])

        let byID = try decode(FolderListPayload.self, argv: ["folders", "8"], library: library)
        #expect(byID.folder?.title == "Travel")

        do {
            _ = try HostedRunner.run(argv: ["folders", "999"], library: library)
            Issue.record("expected not_found")
        } catch let error as PhotoCTLError {
            #expect(error.code == "not_found")
            #expect(error.message == "Folder 999 was not found.")
        }
    }

    @Test func aMissingFolderIsCalledAFolder() throws {
        do {
            _ = try HostedRunner.run(argv: ["folders", "--name", "Nope"], library: FakeFixtures.holidayLibrary())
            Issue.record("expected not_found")
        } catch let error as PhotoCTLError {
            #expect(error.message == "Folder named Nope was not found.")
        }
    }

    private func decode<T: Decodable>(_ type: T.Type, argv: [String], library: FakePhotoLibrary) throws -> T {
        let data = try HostedRunner.run(argv: argv, library: library)
        return try JSONDecoder().decode(type, from: data)
    }
}
