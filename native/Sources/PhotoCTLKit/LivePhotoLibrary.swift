import Foundation
import Photos
import PhotoCTLCore
import PhotoCTLObjC

/// Live PHPhotoLibrary backend. Read-only: never mutates the library.
public final class LivePhotoLibrary: PhotoLibraryServing, @unchecked Sendable {
    let index: IDIndex
    let photoLibrary: PHPhotoLibrary

    public init(index: IDIndex? = nil, photoLibrary: PHPhotoLibrary = .shared()) throws {
        self.index = try index ?? IDIndex()
        self.photoLibrary = photoLibrary
    }

    public func albums(_ query: AlbumListQuery) throws -> AlbumListPayload {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            try HostDeadline.check()
            var rows: [AlbumRow] = []
            if query.type.includesUser || query.type.includesShared {
                rows += fetchAlbums(collectionType: .album).filter { row in
                    if row.type == "user" { return query.type.includesUser }
                    if row.type == "shared" { return query.type.includesShared }
                    return false
                }
            }
            if query.type.includesSmart {
                rows += fetchAlbums(collectionType: .smartAlbum)
            }
            return AlbumListPayload(albums: limited(Array(rows.dropFirst(query.offset)), limit: query.limit))
        }
    }

    public func folders(_ query: FolderQuery) throws -> FolderListPayload {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            try HostDeadline.check()
            if let parent = query.parent {
                return try folderChildren(parent, limit: query.limit)
            }
            var rows: [FolderRow] = []
            var seen = Set<String>()
            let top = PHCollectionList.fetchTopLevelUserCollections(with: nil)
            top.enumerateObjects { collection, _, _ in
                guard let list = collection as? PHCollectionList else { return }
                guard seen.insert(list.localIdentifier).inserted else { return }
                if let row = try? self.mappedFolder(list) {
                    rows.append(row)
                }
            }
            let smart = PHCollectionList.fetchCollectionLists(with: .smartFolder, subtype: .any, options: nil)
            smart.enumerateObjects { list, _, _ in
                guard seen.insert(list.localIdentifier).inserted else { return }
                if let row = try? self.mappedFolder(list) {
                    rows.append(row)
                }
            }
            return FolderListPayload(folders: limited(rows, limit: query.limit))
        }
    }

    public func show(token: String) throws -> AssetShowPayload {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            let asset = try asset(for: token)
            let snapshot = try mappedSnapshot(asset, includeResources: false)
            return AssetShowPayload(asset: snapshot.row, albums: albumsContaining(asset))
        }
    }

    public func info(token: String) throws -> AssetDetail {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            return try detail(for: try asset(for: token))
        }
    }

    /// The `info` record: the row, where the asset sits, its files, and the
    /// metadata this Mac's PhotoKit can read.
    func detail(for asset: PHAsset) throws -> AssetDetail {
        let snapshot = try mappedSnapshot(asset, includeResources: true)
        let albums = albumsContaining(asset)
        let metadata = PhotoKitMappers.extendedMetadata(of: asset)
        return AssetDetail(
            row: snapshot.row,
            playbackStyle: snapshot.playbackStyle,
            location: snapshot.location,
            albums: albums,
            resources: snapshot.resources,
            caption: metadata?.caption,
            keywords: metadata?.keywords,
            rating: PhotoKitMappers.rating(of: asset),
            unsupported: PhotoKitFeatures.current().unsupportedDetailFields
        )
    }

    public func resources(token: String) throws -> ResourcesPayload {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            let snapshot = try mappedSnapshot(try asset(for: token), includeResources: true)
            return ResourcesPayload(
                id: snapshot.row.id,
                localIdentifier: snapshot.row.localIdentifier,
                resources: snapshot.resources
            )
        }
    }

    public func page(_ query: SearchQuery, verb: String) throws -> AssetPage {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            try HostDeadline.check()
            var query = query
            let library = libraryAnchor()
            let start = try query.resumePosition(verb: verb, library: library)
            let run = try walk(query, start: start)
            var rows = try snapshots(run.result.rows)
            try identify(&rows)
            return try Browse.page(
                rows.map(\.row),
                result: run.result,
                query: query,
                verb: verb,
                library: library,
                scan: run.scan,
                vision: query.usesVision ? (run.imagesRead, run.unreadable) : nil
            )
        }
    }

    public func lookup(tokens: [String]) throws -> LookupPayload {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            return try Lookup.run(tokens) { token in
                try self.detail(for: try self.asset(for: token))
            }
        }
    }

    public func stats() throws -> StatsPayload {
        let auth = try PhotosLibraryAccess.requireRead()
        try HostDeadline.check()
        return StatsPayload(
            photos: count(mediaType: .image),
            videos: count(mediaType: .video),
            audio: count(mediaType: .audio),
            favorites: count(predicate: NSPredicate(format: "isFavorite == YES"), includeHidden: false),
            hidden: count(predicate: NSPredicate(format: "isHidden == YES"), includeHidden: true),
            screenshots: smartAlbumCount(.smartAlbumScreenshots),
            selfies: smartAlbumCount(.smartAlbumSelfPortraits),
            panoramas: smartAlbumCount(.smartAlbumPanoramas),
            livePhotos: smartAlbumCount(.smartAlbumLivePhotos),
            bursts: smartAlbumCount(.smartAlbumBursts),
            userAlbums: PHAssetCollection.fetchAssetCollections(with: .album, subtype: .albumRegular, options: nil).count,
            smartAlbums: PHAssetCollection.fetchAssetCollections(with: .smartAlbum, subtype: .any, options: nil).count,
            sharedAlbums: PHAssetCollection.fetchAssetCollections(with: .album, subtype: .albumCloudShared, options: nil).count,
            limitedLibrary: auth.limited,
            authorization: auth.status.rawValue
        )
    }

    public func requestPreview(token: String, width: Int, zoom: PreviewZoom?, allowNetwork: Bool) throws -> Data {
        _ = try PhotosLibraryAccess.requireRead()
        let asset = try asset(for: token)
        return try PreviewJPEG.request(for: asset, maxPixelSize: width, zoom: zoom, allowNetwork: allowNetwork)
    }

    public func requestSheet(_ items: [LookupItem], width: Int, allowNetwork: Bool) throws -> PhotoSheet {
        _ = try PhotosLibraryAccess.requireRead()
        guard items.count <= ContactSheet.maxPhotos else {
            throw PhotoCTLError.invalidArgument("id", "expected at most \(ContactSheet.maxPhotos) photos in one picture")
        }
        guard items.contains(where: { $0.asset != nil }) else {
            throw PhotoCTLError.notFound(items.count == 1 ? "No photo has that id." : "No photo has any of those ids.")
        }
        let photos = try items.map { item -> (label: String?, asset: PHAsset?) in
            // A repeated id is drawn again, so the rows stay in the order given.
            guard let detail = item.asset ?? item.sameAs.flatMap({ items[$0].asset }) else { return (nil, nil) }
            let asset = try asset(for: detail.localIdentifier)
            // Shown as edited, which is no fair match for one as it was taken.
            let note = detail.mediaType == "video" ? " video" : asset.hasAdjustments ? " edited" : ""
            return ("\(detail.id)" + note, asset)
        }
        let width = min(max(width, 64), PreviewJPEG.maxPixelSize)
        let assets = photos.map(\.asset)
        // The seconds kept back are for drawing the sheet.
        var tiles = try ContactSheet.tiles(
            photos.map(\.label), side: ContactSheet.cell(width: width, count: photos.count), seconds: max(1, PreviewJPEG.waitTime() - 6)
        ) { index, side, end in
            let asset = assets[index]!
            return (try ContactSheet.image(of: asset, side: side, allowNetwork: allowNetwork, until: end), max(asset.pixelWidth, asset.pixelHeight))
        }
        for index in tiles.indices where photos[index].label == nil { tiles[index].label = items[index].input }
        let notes = Dictionary(zip(items, tiles).compactMap { item, tile in tile.problem.map { (item.input, $0) } }, uniquingKeysWith: { first, _ in first })
        let jpeg = try PreviewJPEG.jpeg(ContactSheet.draw(tiles, width: width))
        // Whoever compares a few photos has grouped them already.
        guard photos.count > ContactSheet.compared else { return PhotoSheet(jpeg: jpeg, notes: notes) }
        let ids = items.map { $0.asset?.id }
        let groups = Similar.groups(photos.indices.map { ids[$0] == nil ? nil : photos[$0].asset?.creationDate }) { one, other in
            guard let first = tiles[one].look, let second = tiles[other].look else { return nil }
            var distance: Float = 0
            return (try? first.computeDistance(&distance, to: second)) == nil ? nil : distance
        }
        return PhotoSheet(jpeg: jpeg, similar: groups.map { $0.compactMap { ids[$0] } }, notes: notes)
    }

    /// An offset page: the first `offset + limit` rows of the walk, less the
    /// first `offset`, with the report that says whether it was cut.
    public func list(_ query: SearchQuery) throws -> AssetListResult {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            try HostDeadline.check()
            let run = try walk(query, start: nil)
            var rows = try snapshots(Browse.visible(run.result.rows, query: query))
            try identify(&rows)
            return Browse.list(
                rows.map(\.row),
                result: run.result,
                query: query,
                unreadable: query.usesVision ? run.unreadable : nil
            ) {
                self.candidateAssetCount(query.asset, album: run.scopedAlbum)
            }
        }
    }

    /// An asset the walk kept. Building its snapshot reads the asset's files
    /// from Photos, which is most of what a row costs. A walk that tests
    /// nothing keeps assets by position alone, so their snapshots wait until
    /// the page knows which rows it returns: an offset page drops its first
    /// `offset` rows, and used to build every one of them first.
    private struct Admitted {
        let asset: PHAsset
        var snapshot: AssetSnapshot?
    }

    private func snapshots(_ rows: [Admitted]) throws -> [AssetSnapshot] {
        try rows.map { row in
            if let snapshot = row.snapshot { return snapshot }
            try HostDeadline.check()
            // Cloud identifiers and ids are added together in `identify`.
            return PhotoKitMappers.snapshot(for: row.asset, id: 0, cloudIdentifier: nil, includeResources: false)
        }
    }

    /// What one walk produced, and what it cost.
    private struct WalkRun {
        var result: PagedWalkResult<Admitted>
        var scan: Bool
        var imagesRead: Int
        var unreadable: Int
        var scopedAlbum: PHAssetCollection?
    }

    private typealias Candidate = BrowseCandidate<PHAsset>

    /// Set when PhotoKit raised on a fetch the walk needed. An empty source
    /// there would end the walk as `complete` with rows still unread.
    private final class FetchFailure: @unchecked Sendable {
        var raised = false
    }

    /// Seconds kept back from the deadline so a page can still be answered.
    /// Reading images with Vision takes longer per asset, so it keeps more.
    private static let answerReserve: TimeInterval = 3
    private static let visionReserve: TimeInterval = 6

    private func walk(_ query: SearchQuery, start: PagePosition?) throws -> WalkRun {
        let support = PhotoKitFeatures.current()
        try Browse.check(query, support: support)
        let scopedAlbum = try resolveAlbum(query.album)
        let scan = Browse.scans(query, support: support)
        let extended = query.usesExtendedMetadata && support.extendedMetadata
        let sort = query.asset.sort
        let text = query.usesTextScan ? query.text : nil

        let base = PhotoKitMappers.fetchOptions(for: query.asset, support: support)
        if extended, #available(macOS 27, *) {
            base.prefetchAssetExtendedMetadata = true
        }
        // A walk that tests nothing reads exactly the rows it returns, so its
        // one source never needs more than a page, the assets a cursor
        // already read at its date, and one to look ahead. That holds only
        // while `Browse.scans` is true for every filter the fetch predicate
        // does not apply: a new post-fetch filter must make it scan.
        let window = query.asset.paged
            ? query.asset.limit
            : min(AssetQuery.maxLimit, query.asset.offset + query.asset.limit)
        let fetchLimit = scan ? 0 : window + (start?.ties.count ?? 0) + 1
        let failure = FetchFailure()

        func source(textMatched: Bool, fetch: @escaping (PHFetchOptions) -> PHFetchResult<PHAsset>) -> WalkSource<Candidate> {
            WalkSource(
                dated: { bound in
                    let options = base.copy() as! PHFetchOptions
                    options.fetchLimit = fetchLimit
                    if let bound {
                        options.predicate = Self.and(
                            options.predicate,
                            NSPredicate(format: "%K <= %@", sort.photosKey, bound as NSDate)
                        )
                    }
                    return Self.items(fetch(options), sort: sort, textMatched: textMatched, failure: failure)
                },
                undated: {
                    let options = base.copy() as! PHFetchOptions
                    options.predicate = Self.and(options.predicate, NSPredicate(format: "%K == nil", sort.photosKey))
                    return Self.items(fetch(options), sort: sort, textMatched: textMatched, failure: failure)
                }
            )
        }

        let library = source(textMatched: false) { options in
            if let scopedAlbum {
                return PHAsset.fetchAssets(in: scopedAlbum, options: options)
            }
            return PHAsset.fetchAssets(with: options)
        }
        var named: WalkItem<Candidate>?
        var matchingAlbums: [PHAssetCollection] = []
        if let text {
            if let asset = namedAsset(text), isMember(asset, of: scopedAlbum) {
                named = WalkItem(
                    date: PhotoKitMappers.sortDate(of: asset, by: sort),
                    key: asset.localIdentifier,
                    element: Candidate(asset: asset, textMatched: true)
                )
            }
            if scopedAlbum == nil {
                matchingAlbums = albumsMatching(text)
            }
        }
        let albumSources = matchingAlbums.map { collection in
            source(textMatched: true) { PHAsset.fetchAssets(in: collection, options: $0) }
        }
        let phases = Browse.phases(
            query: query,
            named: named,
            albums: albumSources,
            library: library,
            albumMembers: {
                // The same hidden-asset rule as the album phase, or a hidden
                // member it returned would come back in the filename scan.
                let options = PHFetchOptions()
                options.includeHiddenAssets = query.asset.includeHidden
                options.wantsIncrementalChangeDetails = false
                var keys = Set<String>()
                for collection in matchingAlbums {
                    PHAsset.fetchAssets(in: collection, options: options).enumerateObjects { asset, _, _ in
                        keys.insert(asset.localIdentifier)
                    }
                }
                return keys
            }
        )

        var imagesRead = 0
        var unreadable = 0
        let reserve = query.usesVision ? Self.visionReserve : Self.answerReserve
        let result = try Browse.walk(
            query: query,
            phases: phases,
            start: start,
            scan: scan,
            interrupt: {
                if query.usesVision, imagesRead >= VisionReader.maxImagesPerCall { return .visionLimit }
                if let remaining = HostDeadline.remaining(), remaining < reserve { return .time }
                return nil
            },
            admit: { candidate in
                try HostDeadline.check()
                // Nothing to test: the fetch predicate already chose this
                // asset, so it is a row. See `Admitted`.
                guard scan else { return Admitted(asset: candidate.asset, snapshot: nil) }
                // Location is on the asset. Reject distant candidates before
                // reading resource metadata for photos we will not return.
                if query.near != nil,
                   !Geo.contains(PhotoKitMappers.location(of: candidate.asset), near: query.near,
                                 radiusKilometers: query.radiusKilometers) {
                    return nil
                }
                // A subtype other than RAW is on the asset itself. Testing it
                // first skips the resource read a snapshot costs, which is
                // most of a walk's time when the subtype is rare.
                if let subtype = query.asset.subtype, subtype != .raw {
                    let names = PhotoKitNames.mediaSubtypes(candidate.asset.mediaSubtypes)
                    if Set(names.map { $0.lowercased() }).isDisjoint(with: subtype.assetSubtypeNames) { return nil }
                }
                if query.asset.unedited, candidate.asset.hasAdjustments { return nil }
                if let keyword = query.keyword,
                   !AssetFilter.keywords(PhotoKitMappers.extendedMetadata(of: candidate.asset)?.keywords, include: keyword)
                {
                    return nil
                }
                // Only returned rows need cloud identifiers. Resolve them
                // together after the walk instead of looking up discarded rows.
                let snapshot = PhotoKitMappers.snapshot(
                    for: candidate.asset,
                    id: 0,
                    cloudIdentifier: nil,
                    includeResources: text != nil && !candidate.textMatched,
                    extended: extended
                )
                guard Browse.matches(snapshot, query: query, textMatched: candidate.textMatched) else { return nil }
                if query.usesVision {
                    imagesRead += 1
                    guard let reading = VisionReader.read(
                        candidate.asset,
                        text: query.textInImage != nil,
                        labels: query.label != nil,
                        allowNetwork: query.allowNetwork
                    ) else {
                        unreadable += 1
                        return nil
                    }
                    guard reading.matches(text: query.textInImage, label: query.label) else { return nil }
                }
                return Admitted(asset: candidate.asset, snapshot: snapshot)
            }
        )
        if failure.raised {
            throw PhotoCTLError.unsupported(
                "PhotoKit on this Mac refused a fetch this walk needs (sorted by \(sort.rawValue)), so the answer would be incomplete. Try another --sort."
            )
        }
        return WalkRun(result: result, scan: scan, imagesRead: imagesRead, unreadable: unreadable, scopedAlbum: scopedAlbum)
    }

    /// A fetch result as walk items. A predicate PhotoKit cannot evaluate
    /// raises when the fetch is first read; that is recorded in `failure`,
    /// and the source reads as empty until the walk reports it.
    private static func items(
        _ result: PHFetchResult<PHAsset>,
        sort: AssetSort,
        textMatched: Bool,
        failure: FetchFailure
    ) -> AnyIterator<WalkItem<Candidate>> {
        let counted = PhotoCTLPerformCatching { NSNumber(value: result.count) } as? NSNumber
        if counted == nil { failure.raised = true }
        let count = counted?.intValue ?? 0
        var position = 0
        return AnyIterator {
            guard position < count else { return nil }
            let asset = result.object(at: position)
            position += 1
            return WalkItem(
                date: PhotoKitMappers.sortDate(of: asset, by: sort),
                key: asset.localIdentifier,
                element: Candidate(asset: asset, textMatched: textMatched)
            )
        }
    }

    private static func and(_ first: NSPredicate?, _ second: NSPredicate) -> NSPredicate {
        guard let first else { return second }
        return NSCompoundPredicate(andPredicateWithSubpredicates: [first, second])
    }

    /// A fingerprint of which library this is: its oldest asset. A cursor
    /// carries it, so a cursor from another library, or from before that
    /// asset was deleted, is refused as stale instead of resuming somewhere
    /// else.
    func libraryAnchor() -> String {
        let options = PHFetchOptions()
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]
        options.includeHiddenAssets = true
        options.fetchLimit = 1
        options.wantsIncrementalChangeDetails = false
        let oldest = PHAsset.fetchAssets(with: options).firstObject
        return PageCursor.hash(oldest?.localIdentifier ?? "empty-library")
    }

    /// How many assets the walk had to choose from: everything the fetch
    /// predicate selects, before any post-fetch filter. `recent` with no
    /// `--type` covers photos and videos, so this is larger than the photo
    /// count in `stats`; `--type photo` narrows it. Run only when a walk
    /// stopped early, so the extra fetch is paid on a cut answer and never
    /// on a complete one.
    private func candidateAssetCount(_ query: AssetQuery, album: PHAssetCollection?) -> Int {
        let options = PhotoKitMappers.fetchOptions(for: query)
        if let album {
            return PHAsset.fetchAssets(in: album, options: options).count
        }
        return PHAsset.fetchAssets(with: options).count
    }

    /// Resolve a search query that names one asset, the way `show` does: the
    /// stable numeric id, a Photos local identifier, or a cloud identifier.
    /// One lookup before the scan, never a substring test per asset.
    func namedAsset(_ text: String) -> PHAsset? {
        let token = SearchToken.classify(text)
        switch token {
        case .numericID, .localIdentifier:
            return try? asset(for: token.lookupToken)
        case .text(let value):
            // `show` reads the index first: a cloud identifier PhotoCTL has
            // printed is there, and needs no PhotoKit round trip.
            if let mapped = index.resolveIfMapped(value),
               let asset = PhotoKitExact.asset(forLocalIdentifier: mapped)
            {
                return asset
            }
            guard let local = CloudIdentifiers.localIdentifier(forCloud: value, library: photoLibrary) else {
                return nil
            }
            return PhotoKitExact.asset(forLocalIdentifier: local)
        }
    }

    /// `--album` scopes a search. The named-asset lookup does not come out of
    /// the album's own fetch, so its membership is checked here.
    func isMember(_ asset: PHAsset, of album: PHAssetCollection?) -> Bool {
        guard let album else { return true }
        let groups = [
            PHAssetCollection.fetchAssetCollectionsContaining(asset, with: .album, options: nil),
            PHAssetCollection.fetchAssetCollectionsContaining(asset, with: .smartAlbum, options: nil),
        ]
        for group in groups {
            var found = false
            group.enumerateObjects { collection, _, stop in
                if collection.localIdentifier == album.localIdentifier {
                    found = true
                    stop.pointee = true
                }
            }
            if found { return true }
        }
        return false
    }

    /// Resolve the page's cloud identifiers together, then assign stable ids.
    private func identify(_ snapshots: inout [AssetSnapshot]) throws {
        try HostDeadline.check()
        let clouds = CloudIdentifiers.strings(for: snapshots.map(\.row.localIdentifier), library: photoLibrary)
        for position in snapshots.indices {
            try HostDeadline.check()
            let local = snapshots[position].row.localIdentifier
            let cloud = clouds[local]
            snapshots[position].row.cloudIdentifier = cloud
            snapshots[position].row.id = try index.assign(local, cloudIdentifier: cloud)
        }
    }

    func mappedSnapshot(_ asset: PHAsset, includeResources: Bool) throws -> AssetSnapshot {
        let cloud = CloudIdentifiers.string(for: asset.localIdentifier, library: photoLibrary)
        let id = try index.assign(asset.localIdentifier, cloudIdentifier: cloud)
        return PhotoKitMappers.snapshot(
            for: asset,
            id: id,
            cloudIdentifier: cloud,
            includeResources: includeResources
        )
    }

    /// Album rows with their ids. The cloud identifiers are asked for
    /// together: one PhotoKit round trip for the list, not one per album.
    private func mappedAlbums(_ collections: [PHAssetCollection]) -> [AlbumRow] {
        let clouds = CloudIdentifiers.strings(for: collections.map(\.localIdentifier), library: photoLibrary)
        return collections.compactMap { collection in
            let cloud = clouds[collection.localIdentifier]
            guard let id = try? index.assign(collection.localIdentifier, cloudIdentifier: cloud) else { return nil }
            return PhotoKitMappers.albumRow(collection, id: id, cloudIdentifier: cloud)
        }
    }

    private func mappedFolder(_ list: PHCollectionList) throws -> FolderRow {
        let id = try index.assign(list.localIdentifier)
        return PhotoKitMappers.folderRow(list, id: id)
    }

    private func fetchAlbums(collectionType: PHAssetCollectionType) -> [AlbumRow] {
        var collections: [PHAssetCollection] = []
        PHAssetCollection.fetchAssetCollections(with: collectionType, subtype: .any, options: nil)
            .enumerateObjects { collection, _, _ in collections.append(collection) }
        return mappedAlbums(collections)
    }

    func albumsContaining(_ asset: PHAsset) -> [AlbumRow] {
        var collections: [PHAssetCollection] = []
        for type in [PHAssetCollectionType.album, .smartAlbum] {
            PHAssetCollection.fetchAssetCollectionsContaining(asset, with: type, options: nil)
                .enumerateObjects { collection, _, _ in collections.append(collection) }
        }
        return mappedAlbums(collections)
    }

    func albumsMatching(_ query: String) -> [PHAssetCollection] {
        var matches: [PHAssetCollection] = []
        let groups = [
            PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil),
            PHAssetCollection.fetchAssetCollections(with: .smartAlbum, subtype: .any, options: nil),
        ]
        for group in groups {
            group.enumerateObjects { collection, _, _ in
                if AlbumNames.searchMatch(title: collection.localizedTitle ?? "", query: query) {
                    matches.append(collection)
                }
            }
        }
        return matches
    }

    private func folderChildren(_ selector: AlbumSelector, limit: Int?) throws -> FolderListPayload {
        let list = try resolveFolder(selector)
        let parent = try mappedFolder(list)
        var folders: [FolderRow] = []
        var albums: [PHAssetCollection] = []
        PHCollection.fetchCollections(in: list, options: nil).enumerateObjects { collection, _, _ in
            if let nested = collection as? PHCollectionList, let row = try? self.mappedFolder(nested) {
                folders.append(row)
            } else if let album = collection as? PHAssetCollection {
                albums.append(album)
            }
        }
        return FolderListPayload(
            folders: limited(folders, limit: limit),
            albums: limited(mappedAlbums(albums), limit: remainingLimit(limit, used: folders.count)),
            folder: parent
        )
    }

    private func resolveFolder(_ selector: AlbumSelector) throws -> PHCollectionList {
        switch selector {
        case .identifier(let token):
            let local = (try? index.resolve(token)) ?? token
            if let list = PhotoKitExact.folder(forLocalIdentifier: local) {
                return list
            }
            if let mapped = CloudIdentifiers.localIdentifier(forCloud: token, library: photoLibrary),
               let list = PhotoKitExact.folder(forLocalIdentifier: mapped)
            {
                return list
            }
            // `folders 2024` reads as an id. When no folder has that id, the
            // folder titled "2024" is what was meant, and it was reachable
            // only through --name.
            if Int(token) != nil {
                do {
                    return try resolveFolder(.name(token))
                } catch let error as PhotoCTLError where error.code == "not_found" {
                    // Neither an id nor a title: report the miss as asked.
                }
            }
            throw PhotoCTLError.notFound("Folder \(token) was not found.")
        case .name(let name):
            // Every folder, nested ones included: the top-level fetch alone
            // never offered a folder inside another. A folder reached twice
            // is one folder, not an ambiguous title.
            var items: [PHCollectionList] = []
            var seen = Set<String>()
            func add(_ list: PHCollectionList) {
                if seen.insert(list.localIdentifier).inserted { items.append(list) }
            }
            let top = PHCollectionList.fetchTopLevelUserCollections(with: nil)
            top.enumerateObjects { collection, _, _ in
                if let list = collection as? PHCollectionList { add(list) }
            }
            PHCollectionList.fetchCollectionLists(with: .folder, subtype: .any, options: nil)
                .enumerateObjects { list, _, _ in add(list) }
            PHCollectionList.fetchCollectionLists(with: .smartFolder, subtype: .any, options: nil)
                .enumerateObjects { list, _, _ in add(list) }
            return try AlbumNames.resolve(
                query: name,
                items: items,
                title: { $0.localizedTitle ?? "" },
                candidate: { list in
                    let id = (try? index.assign(list.localIdentifier)) ?? 0
                    return AlbumCandidate(
                        id: id,
                        localIdentifier: list.localIdentifier,
                        title: list.localizedTitle ?? "",
                        type: PhotoKitNames.folderType(of: list)
                    )
                },
                noun: "Folder"
            )
        }
    }

    private func remainingLimit(_ limit: Int?, used: Int) -> Int? {
        guard let limit else { return nil }
        return max(0, limit - used)
    }

    private func limited<T>(_ items: [T], limit: Int?) -> [T] {
        guard let limit else { return items }
        return Array(items.prefix(limit))
    }

    func resolveAlbum(_ selector: AlbumSelector?) throws -> PHAssetCollection? {
        guard let selector else { return nil }
        switch selector {
        case .identifier(let token):
            let local = (try? index.resolve(token)) ?? token
            if let collection = PhotoKitExact.album(forLocalIdentifier: local) {
                return collection
            }
            if let mapped = CloudIdentifiers.localIdentifier(forCloud: token, library: photoLibrary),
               let collection = PhotoKitExact.album(forLocalIdentifier: mapped)
            {
                return collection
            }
            throw PhotoCTLError.notFound("Album \(token) was not found.")
        case .name(let name):
            let user = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil)
            let smart = PHAssetCollection.fetchAssetCollections(with: .smartAlbum, subtype: .any, options: nil)
            var items: [PHAssetCollection] = []
            user.enumerateObjects { collection, _, _ in items.append(collection) }
            smart.enumerateObjects { collection, _, _ in items.append(collection) }
            return try AlbumNames.resolve(
                query: name,
                items: items,
                title: { $0.localizedTitle ?? "" },
                candidate: { collection in
                    let id = (try? index.assign(collection.localIdentifier)) ?? 0
                    return AlbumCandidate(
                        id: id,
                        localIdentifier: collection.localIdentifier,
                        title: collection.localizedTitle ?? "",
                        type: PhotoKitNames.albumType(of: collection)
                    )
                }
            )
        }
    }

    func asset(for token: String) throws -> PHAsset {
        try HostDeadline.check()
        if let mapped = index.resolveIfMapped(token),
           let asset = PhotoKitExact.asset(forLocalIdentifier: mapped)
        {
            return asset
        }
        if Int(token) != nil {
            throw PhotoCTLError.notFound("Unknown numeric id \(token).")
        }
        if let asset = PhotoKitExact.asset(forLocalIdentifier: token) {
            return asset
        }
        if let local = CloudIdentifiers.localIdentifier(forCloud: token, library: photoLibrary),
           let asset = PhotoKitExact.asset(forLocalIdentifier: local)
        {
            return asset
        }
        throw PhotoCTLError.notFound("Asset \(token) was not found.")
    }

    private func count(mediaType: PHAssetMediaType) -> Int {
        let options = PHFetchOptions()
        options.predicate = NSPredicate(format: "mediaType == %d", mediaType.rawValue)
        return PHAsset.fetchAssets(with: options).count
    }

    private func count(predicate: NSPredicate, includeHidden: Bool) -> Int {
        let options = PHFetchOptions()
        options.predicate = predicate
        options.includeHiddenAssets = includeHidden
        return PHAsset.fetchAssets(with: options).count
    }

    private func smartAlbumCount(_ subtype: PHAssetCollectionSubtype) -> Int {
        let albums = PHAssetCollection.fetchAssetCollections(with: .smartAlbum, subtype: subtype, options: nil)
        guard let album = albums.firstObject else { return 0 }
        return PHAsset.fetchAssets(in: album, options: nil).count
    }
}
