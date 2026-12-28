import CryptoKit
import Foundation
import PhotoCTLCore
import PhotoCTLKit

final class FakePhotoLibrary: PhotoLibraryServing, @unchecked Sendable {
    var auth: AuthorizationSnapshot
    var albumRows: [AlbumRow]
    var folderRows: [FolderRow]
    var folderChildFolders: [String: [FolderRow]]
    var folderChildAlbums: [String: [AlbumRow]]
    var assets: [AssetSnapshot]
    var previews: [String: Data]
    /// Everything on by default, so tests reach every path; a test about an
    /// older Mac turns fields off.
    var support: MetadataSupport = {
        var support = MetadataSupport()
        support.addedDate = true
        support.addedDateSort = true
        support.addedDateFilter = true
        support.extendedMetadata = true
        support.rating = true
        return support
    }()
    /// What a cursor records as "which library". A test changes it to make
    /// a cursor stale.
    var anchor = "fake-library"
    /// Text Vision "reads" per local identifier. Missing means unreadable.
    var visionText: [String: String] = [:]
    var visionLabels: [String: [String]] = [:]
    /// The Photos app's selection. Nil means Photos is not open.
    var selectedIdentifiers: [String]?
    var automation: PhotosSelection.Permission = .granted
    /// Original bytes' digests for `duplicates --verify`; missing is unreadable.
    var digests: [String: String] = [:]
    /// Bytes `exportResource` writes, keyed `localIdentifier|role`.
    var exportBytes: [String: Data] = [:]

    init(
        auth: AuthorizationSnapshot = AuthorizationSnapshot(status: .authorized),
        albums: [AlbumRow] = [],
        folders: [FolderRow] = [],
        folderChildFolders: [String: [FolderRow]] = [:],
        folderChildAlbums: [String: [AlbumRow]] = [:],
        assets: [AssetSnapshot] = [],
        previews: [String: Data] = [:]
    ) {
        self.auth = auth
        self.albumRows = albums
        self.folderRows = folders
        self.folderChildFolders = folderChildFolders
        self.folderChildAlbums = folderChildAlbums
        self.assets = assets
        self.previews = previews
    }

    func albums(_ query: AlbumListQuery) throws -> AlbumListPayload {
        _ = try requireRead()
        let filtered = albumRows.filter { row in
            switch query.type {
            case .all: return true
            case .user: return row.type == "user"
            case .smart: return row.type == "smart"
            case .shared: return row.type == "shared"
            }
        }
        return AlbumListPayload(albums: limited(Array(filtered.dropFirst(query.offset)), limit: query.limit))
    }

    func folders(_ query: FolderQuery) throws -> FolderListPayload {
        _ = try requireRead()
        if let parent = query.parent {
            let row = try resolveFolder(parent)
            let children = folderChildFolders[row.localIdentifier] ?? []
            let albums = folderChildAlbums[row.localIdentifier] ?? []
            return FolderListPayload(
                folders: limited(children, limit: query.limit),
                albums: limited(albums, limit: remainingLimit(query.limit, used: children.count)),
                folder: row
            )
        }
        return FolderListPayload(folders: limited(folderRows, limit: query.limit))
    }

    func show(token: String) throws -> AssetShowPayload {
        let snapshot = try snapshot(for: token)
        return AssetShowPayload(asset: snapshot.row, albums: albums(for: snapshot))
    }

    func info(token: String) throws -> AssetDetail {
        let snapshot = try snapshot(for: token)
        return AssetDetail(
            row: snapshot.row,
            playbackStyle: snapshot.playbackStyle,
            location: snapshot.location,
            albums: albums(for: snapshot),
            resources: snapshot.resources,
            caption: support.extendedMetadata ? snapshot.caption : nil,
            keywords: support.extendedMetadata ? (snapshot.keywords ?? []) : nil,
            rating: support.rating ? 0 : nil,
            unsupported: support.unsupportedDetailFields
        )
    }

    func resources(token: String) throws -> ResourcesPayload {
        let snapshot = try snapshot(for: token)
        return ResourcesPayload(
            id: snapshot.row.id,
            localIdentifier: snapshot.row.localIdentifier,
            resources: snapshot.resources
        )
    }

    func page(_ query: SearchQuery, verb: String) throws -> AssetPage {
        _ = try requireRead()
        var query = query
        let start = try query.resumePosition(verb: verb, library: anchor)
        let run = try walk(query, start: start)
        return try Browse.page(
            run.result.rows.map(\.row),
            result: run.result,
            query: query,
            verb: verb,
            library: anchor,
            scan: Browse.scans(query, support: support),
            vision: query.usesVision ? (run.imagesRead, run.unreadable) : nil
        )
    }

    /// Runs the walk `LivePhotoLibrary` runs, over arrays: the asset a query
    /// names first, then the assets of every album whose title matches,
    /// newest first across all of them, then filename matches. A source is
    /// filtered the way a PhotoKit predicate would filter it, so budget is
    /// spent where production spends it.
    func list(_ query: SearchQuery) throws -> AssetListResult {
        _ = try requireRead()
        let run = try walk(query, start: nil)
        let rows = Browse.visible(run.result.rows, query: query)
        let scoped = try scopedAssets(query)
        return Browse.list(
            rows.map(\.row),
            result: run.result,
            query: query,
            unreadable: query.usesVision ? run.unreadable : nil
        ) {
            scoped.filter { AssetFilter.matchesPredicate($0, query: query.asset) }.count
        }
    }

    private typealias Candidate = BrowseCandidate<AssetSnapshot>

    private func walk(
        _ query: SearchQuery,
        start: PagePosition?
    ) throws -> (result: PagedWalkResult<AssetSnapshot>, imagesRead: Int, unreadable: Int) {
        try Browse.check(query, support: support)
        let scoped = try scopedAssets(query)
        let sort = query.asset.sort
        func items(_ list: [AssetSnapshot], textMatched: Bool) -> [WalkItem<Candidate>] {
            list.filter { AssetFilter.matchesPredicate($0, query: query.asset) }.map {
                WalkItem(
                    date: AssetFilter.sortDate($0, by: sort),
                    key: $0.row.localIdentifier,
                    element: Candidate(asset: $0, textMatched: textMatched)
                )
            }
        }
        var named: WalkItem<Candidate>?
        var albums: [WalkSource<Candidate>] = []
        var members = Set<String>()
        if query.usesTextScan, let text = query.text {
            if let hit = try? snapshot(for: text),
               scoped.contains(where: { $0.row.localIdentifier == hit.row.localIdentifier })
            {
                named = WalkItem(
                    date: AssetFilter.sortDate(hit, by: sort),
                    key: hit.row.localIdentifier,
                    element: Candidate(asset: hit, textMatched: true)
                )
            }
            if query.album == nil {
                for album in albumRows where AlbumNames.searchMatch(title: album.title, query: text) {
                    let inAlbum = assets.filter { $0.albumLocalIdentifiers.contains(album.localIdentifier) }
                    members.formUnion(inAlbum.map(\.row.localIdentifier))
                    albums.append(.array(items(inAlbum, textMatched: true)))
                }
            }
        }
        let phases = Browse.phases(
            query: query,
            named: named,
            albums: albums,
            library: .array(items(scoped, textMatched: false)),
            albumMembers: { members }
        )
        var imagesRead = 0
        var unreadable = 0
        let result = try Browse.walk(
            query: query,
            phases: phases,
            start: start,
            scan: Browse.scans(query, support: support),
            interrupt: {
                query.usesVision && imagesRead >= VisionReader.maxImagesPerCall ? .visionLimit : nil
            },
            admit: { candidate -> AssetSnapshot? in
                guard Browse.matches(candidate.asset, query: query, textMatched: candidate.textMatched) else { return nil }
                if query.usesVision {
                    imagesRead += 1
                    let key = candidate.asset.row.localIdentifier
                    guard let text = visionText[key] else {
                        unreadable += 1
                        return nil
                    }
                    let reading = VisionReader.Reading(text: text, labels: visionLabels[key] ?? [])
                    guard reading.matches(text: query.textInImage, label: query.label) else { return nil }
                }
                return candidate.asset
            }
        )
        return (result, imagesRead, unreadable)
    }

    func lookup(tokens: [String]) throws -> LookupPayload {
        _ = try requireRead()
        return try Lookup.run(tokens) { token in try self.info(token: token) }
    }

    func duplicates(_ query: DuplicateQuery) throws -> DuplicatesPayload {
        _ = try requireRead()
        var scope = SearchQuery()
        scope.album = query.album
        let scoped = try scopedAssets(scope).filter { snapshot in
            if snapshot.row.hidden { return false }
            if let raw = query.mediaType.photosRawValue {
                let kind = ["photo": 1, "image": 1, "video": 2, "audio": 3][snapshot.row.mediaType] ?? 0
                if kind != raw { return false }
            }
            if let start = query.createdAfter, (snapshot.creationDate ?? .distantPast) < start { return false }
            if let end = query.createdBefore, (snapshot.creationDate ?? .distantFuture) > end { return false }
            return true
        }
        let byKey = Dictionary(uniqueKeysWithValues: scoped.map { ($0.row.localIdentifier, $0) })
        let candidates = scoped.compactMap { snapshot -> DuplicateCandidate? in
            guard let created = snapshot.creationDate else { return nil }
            let original = snapshot.resources.first
            return DuplicateCandidate(
                key: snapshot.row.localIdentifier,
                captured: created,
                mediaType: snapshot.row.mediaType,
                pixelWidth: snapshot.row.pixelWidth,
                pixelHeight: snapshot.row.pixelHeight,
                duration: snapshot.row.duration,
                bytes: original?.fileSize,
                uti: original?.uti
            )
        }
        let groups = DuplicateGrouping.candidateGroups(candidates).flatMap(DuplicateGrouping.splitBySize)
        var output: [DuplicateGroup] = []
        for group in groups.dropFirst(query.offset).prefix(query.limit) {
            var members = group
            var exact: [[DuplicateCandidate]] = []
            var unverified: [DuplicateCandidate]? = group
            if query.verify {
                for index in members.indices {
                    if let digest = digests[members[index].key] {
                        members[index].sha256 = digest
                    } else {
                        members[index].unreadable = "in iCloud only; pass --icloud to read it"
                    }
                }
                (exact, unverified) = DuplicateGrouping.verify(members)
            }
            func member(_ candidate: DuplicateCandidate) -> DuplicateMember {
                DuplicateMember(row: byKey[candidate.key]!.row, candidate: candidate)
            }
            output += exact.map { DuplicateGroup(kind: "exact", members: $0.map(member)) }
            if let unverified {
                output.append(DuplicateGroup(kind: "unverified", members: unverified.map(member)))
            }
        }
        return DuplicatesPayload(
            groups: output,
            totalGroups: groups.count,
            scanned: scoped.count,
            complete: true,
            verified: query.verify,
            nextOffset: query.offset + query.limit < groups.count ? query.offset + query.limit : nil,
            notes: []
        )
    }

    func selection() throws -> SelectionPayload {
        let access = try requireRead()
        guard let selected = selectedIdentifiers else { throw PhotoCTLError.photosNotRunning }
        switch automation {
        case .notDetermined: throw PhotoCTLError.automationNotDetermined
        case .denied: throw PhotoCTLError.automationDenied
        case .photosNotRunning: throw PhotoCTLError.photosNotRunning
        case .granted, .unknown: break
        }
        var rows: [AssetRow] = []
        var missing: [String] = []
        for identifier in selected {
            if let match = assets.first(where: { $0.row.localIdentifier == identifier }) {
                rows.append(match.row)
            } else {
                missing.append(identifier)
            }
        }
        if !selected.isEmpty, rows.isEmpty {
            throw SelectionPayload.noneReadable(selected: selected.count, limited: access.limited)
        }
        return SelectionPayload(items: rows, selected: selected.count, notInLibrary: missing)
    }

    func exportResource(
        token: String,
        role: ExportRole,
        allowNetwork: Bool,
        descriptor: Int32,
        cancelled: @escaping () -> Bool
    ) throws -> ExportedResource {
        let snapshot = try snapshot(for: token)
        guard let data = exportBytes["\(snapshot.row.localIdentifier)|\(role.rawValue)"] else {
            throw PhotoCTLError.resourceUnavailable("No \(role.rawValue) file for \(token).")
        }
        let written = data.withUnsafeBytes { Darwin.write(descriptor, $0.baseAddress, data.count) }
        guard written == data.count else { throw PhotoCTLError.exportFailed("short write") }
        return ExportedResource(
            id: snapshot.row.id,
            localIdentifier: snapshot.row.localIdentifier,
            role: role.rawValue,
            type: role == .live ? "pairedVideo" : "photo",
            resourceFilename: snapshot.row.originalFilename ?? "file",
            assetFilename: snapshot.row.originalFilename,
            uti: snapshot.row.uti ?? "public.data",
            bytes: data.count,
            sha256: SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        )
    }

    func stats() throws -> StatsPayload {
        let current = try requireRead()
        func count(_ predicate: (AssetSnapshot) -> Bool) -> Int {
            assets.filter(predicate).count
        }
        return StatsPayload(
            photos: count { $0.row.mediaType == "photo" || $0.row.mediaType == "image" },
            videos: count { $0.row.mediaType == "video" },
            audio: count { $0.row.mediaType == "audio" },
            favorites: count { $0.row.favorite },
            hidden: count { $0.row.hidden },
            screenshots: count { $0.row.mediaSubtypes.contains("screenshot") },
            selfies: count { $0.albumTitles.contains(where: { $0.lowercased().contains("selfie") }) },
            panoramas: count { $0.row.mediaSubtypes.contains("panorama") },
            livePhotos: count { $0.row.mediaSubtypes.contains("live") },
            bursts: count { $0.row.representsBurst },
            userAlbums: albumRows.filter { $0.type == "user" }.count,
            smartAlbums: albumRows.filter { $0.type == "smart" }.count,
            sharedAlbums: albumRows.filter { $0.type == "shared" }.count,
            limitedLibrary: current.limited,
            authorization: current.status.rawValue
        )
    }

    /// Edits this fake has saved, keyed by `localIdentifier`.
    var edits: [String: EditRecord] = [:]

    func edit(token: String, command: EditCommand, cancelled: @escaping () -> Bool) throws -> EditPayload {
        let row = try snapshot(for: token).row
        let next = try command.outcome(from: edits[row.localIdentifier])
        if command.action.saves { edits[row.localIdentifier] = next }
        return EditPayload(id: row.id, localIdentifier: row.localIdentifier, action: command.action, edit: next == nil ? "none" : "photoctl", record: next, saved: command.action.saves)
    }

    var marked: [MarkAlbum: Set<Int>] = [:]

    func mark(_ mark: MarkAlbum, tokens: [String], undo: Bool) throws -> MarkPayload {
        let rows = try tokens.map { try snapshot(for: $0).row }
        if undo { marked[mark, default: []].subtract(rows.map(\.id)) } else { marked[mark, default: []].formUnion(rows.map(\.id)) }
        return MarkPayload(mark, ids: rows.map(\.id), undone: undo, count: marked[mark, default: []].count)
    }

    func requestPreview(token: String, width: Int, allowNetwork: Bool) throws -> Data {
        _ = try requireRead()
        let snapshot = try snapshot(for: token)
        if let data = previews[snapshot.row.localIdentifier] ?? previews[String(snapshot.row.id)] {
            _ = width
            _ = allowNetwork
            return data
        }
        throw PhotoCTLError.previewUnavailable("No preview bytes for \(token).")
    }

    private func requireRead() throws -> AuthorizationSnapshot {
        switch auth.status {
        case .authorized, .limited:
            return auth
        case .denied:
            throw PhotoCTLError.authorizationDenied("denied")
        case .restricted:
            throw PhotoCTLError.authorizationRestricted
        case .notDetermined:
            throw PhotoCTLError.authorizationNotDetermined
        case .unknown:
            throw PhotoCTLError.authorizationDenied("unknown")
        }
    }

    private func snapshot(for token: String) throws -> AssetSnapshot {
        _ = try requireRead()
        if let match = assets.first(where: {
            String($0.row.id) == token
                || $0.row.localIdentifier == token
                || $0.row.cloudIdentifier == token
        }) {
            return match
        }
        if Int(token) != nil {
            throw PhotoCTLError.notFound("Unknown numeric id \(token).")
        }
        throw PhotoCTLError.notFound("Asset \(token) was not found.")
    }

    private func albums(for snapshot: AssetSnapshot) -> [AlbumRow] {
        albumRows.filter { album in
            snapshot.albumLocalIdentifiers.contains(album.localIdentifier)
                || snapshot.albumTitles.contains(album.title)
        }
    }

    private func limited<T>(_ items: [T], limit: Int?) -> [T] {
        guard let limit else { return items }
        return Array(items.prefix(limit))
    }

    private func remainingLimit(_ limit: Int?, used: Int) -> Int? {
        guard let limit else { return nil }
        return max(0, limit - used)
    }

    private func resolveFolder(_ selector: AlbumSelector) throws -> FolderRow {
        switch selector {
        case .identifier(let token):
            if let row = folderRows.first(where: { String($0.id) == token || $0.localIdentifier == token }) {
                return row
            }
            // Mirrors the live lookup: a number no folder has as its id may
            // be a folder's title.
            if Int(token) != nil {
                do {
                    return try resolveFolder(.name(token))
                } catch let error as PhotoCTLError where error.code == "not_found" {}
            }
            throw PhotoCTLError.notFound("Folder \(token) was not found.")
        case .name(let name):
            return try AlbumNames.resolve(
                query: name,
                items: folderRows,
                title: \.title,
                candidate: { row in
                    AlbumCandidate(id: row.id, localIdentifier: row.localIdentifier, title: row.title, type: row.type)
                },
                noun: "Folder"
            )
        }
    }

    private func scopedAssets(_ query: SearchQuery) throws -> [AssetSnapshot] {
        guard let album = query.album else { return assets }
        switch album {
        case .identifier(let token):
            guard let row = albumRows.first(where: {
                String($0.id) == token || $0.localIdentifier == token || $0.cloudIdentifier == token
            }) else {
                throw PhotoCTLError.notFound("Album \(token) was not found.")
            }
            return assets.filter { $0.albumLocalIdentifiers.contains(row.localIdentifier) }
        case .name(let name):
            let chosen = try AlbumNames.resolve(
                query: name,
                items: albumRows,
                title: \.title,
                candidate: \.candidate
            )
            return assets.filter { $0.albumLocalIdentifiers.contains(chosen.localIdentifier) }
        }
    }
}

enum FakeFixtures {
    static func holidayLibrary() -> FakePhotoLibrary {
        let holiday = AlbumRow(
            id: 10,
            localIdentifier: "album/holiday",
            cloudIdentifier: nil,
            title: "Holiday",
            type: "user",
            subtype: "regular",
            assetCount: 2
        )
        let vacances = AlbumRow(
            id: 11,
            localIdentifier: "album/vacances",
            title: "Vacances",
            type: "user",
            subtype: "regular",
            assetCount: 1
        )
        let favorites = AlbumRow(
            id: 12,
            localIdentifier: "album/favorites",
            title: "Favorites",
            type: "smart",
            subtype: "favorites",
            assetCount: 1
        )
        let shared = AlbumRow(
            id: 13,
            localIdentifier: "album/shared",
            title: "Family Shared",
            type: "shared",
            subtype: "cloudShared",
            assetCount: 1
        )
        let italy = AlbumRow(
            id: 14,
            localIdentifier: "folder/travel/album/italy",
            title: "Italy",
            type: "user",
            subtype: "regular",
            assetCount: 1
        )
        let travel = FolderRow(
            id: 8,
            localIdentifier: "folder/travel",
            title: "Travel",
            type: "folder",
            childCount: 2
        )
        let cities = FolderRow(
            id: 9,
            localIdentifier: "folder/travel/folder/cities",
            title: "Cities",
            type: "folder",
            childCount: 0
        )
        let created = Date(timeIntervalSince1970: 1_700_000_000)
        let older = Date(timeIntervalSince1970: 1_600_000_000)
        let beach = AssetSnapshot(
            row: AssetRow(
                id: 1,
                localIdentifier: "asset/beach",
                cloudIdentifier: "cloud/beach",
                mediaType: "photo",
                mediaSubtypes: ["screenshot"],
                pixelWidth: 4032,
                pixelHeight: 3024,
                creationDate: DateParser.isoString(created),
                modificationDate: DateParser.isoString(created),
                favorite: true,
                originalFilename: "IMG_1001.HEIC",
                uti: "public.heic"
            ),
            location: LocationDTO(lat: 40.7, lon: -74.0),
            playbackStyle: "image",
            albumTitles: ["Holiday"],
            albumLocalIdentifiers: ["album/holiday"],
            resourceFilenames: ["IMG_1001.HEIC"],
            resources: [
                ResourceRow(type: "photo", originalFilename: "IMG_1001.HEIC", uti: "public.heic", fileSize: 2_048_000),
            ],
            creationDate: created,
            modificationDate: created
        )
        let clip = AssetSnapshot(
            row: AssetRow(
                id: 2,
                localIdentifier: "asset/clip",
                mediaType: "video",
                mediaSubtypes: ["slo-mo"],
                pixelWidth: 1920,
                pixelHeight: 1080,
                duration: 12.5,
                creationDate: DateParser.isoString(older),
                modificationDate: DateParser.isoString(created),
                favorite: false,
                inCloud: true,
                locallyAvailable: false,
                originalFilename: "IMG_2002.MOV"
            ),
            location: LocationDTO(lat: 48.85, lon: 2.35),
            playbackStyle: "video",
            albumTitles: ["Holiday", "Vacances"],
            albumLocalIdentifiers: ["album/holiday", "album/vacances"],
            resourceFilenames: ["IMG_2002.MOV"],
            resources: [
                ResourceRow(type: "video", originalFilename: "IMG_2002.MOV", uti: "com.apple.quicktime-movie", inCloud: true),
            ],
            creationDate: older,
            modificationDate: created
        )
        return FakePhotoLibrary(
            albums: [holiday, vacances, favorites, shared],
            folders: [travel],
            folderChildFolders: ["folder/travel": [cities]],
            folderChildAlbums: ["folder/travel": [italy]],
            assets: [beach, clip],
            previews: ["asset/beach": Data([0xFF, 0xD8, 0xFF])]
        )
    }
}

/// The error code a command answers with, or nil when it succeeds.
func errorCode(_ argv: [String], in library: FakePhotoLibrary) -> String? {
    do {
        _ = try HostedRunner.run(argv: argv, library: library)
        return nil
    } catch let error as PhotoCTLError {
        return error.code
    } catch {
        return "other"
    }
}
