import Foundation
import PhotoCTLCore
import PhotoCTLKit

enum HostCommands {
    struct Output {
        var stdout: Data
        var stderr: Data
        var preview: Data?
        var previewError: HostPreviewError?
        var similar: [[Int]]?
        var notes: [String: String]?

        init(stdout: Data, stderr: Data = Data(), preview: Data? = nil, previewError: HostPreviewError? = nil, sheet: PhotoSheet? = nil) {
            self.stdout = stdout
            self.stderr = stderr
            self.preview = preview
            self.previewError = previewError
            similar = sheet.flatMap { $0.similar.isEmpty ? nil : $0.similar }
            notes = sheet.flatMap { $0.notes.isEmpty ? nil : $0.notes }
        }
    }

    static func validateArgv(_ argv: [String]) throws {
        _ = try HostedInvocation.hostedArgv(from: argv)
    }

    /// Runs a hosted argv list against PhotoCTLKit. Returns JSON or a human
    /// table as stdout bytes. Returns optional preview JPEG bytes when
    /// `--images` is set and `--json` is not.
    static func run(_ argv: [String], library: any PhotoLibraryServing) throws -> Output {
        let invocation = try HostedInvocation.parse(argv)
        let output = try HostedRunner.execute(invocation, library: library)
        let data = output.payload
        let stdout: Data
        if invocation.json {
            if data.last == 0x0A {
                stdout = data
            } else {
                stdout = data + Data([0x0A])
            }
        } else {
            stdout = try humanData(invocation, data: data)
        }
        var stderr = scanNotice(output.scan, json: invocation.json)
        // An empty selection printed nothing at all, which read as a failure.
        if case .selection = invocation.command, !invocation.json, stdout.isEmpty {
            stderr += Data("Nothing is selected in Photos.\n".utf8)
        }
        var sheet: [LookupItem]?
        if case .lookup = invocation.command { sheet = try JSONDecoder().decode(LookupPayload.self, from: data).items }
        let token = previewToken(invocation, payload: data)
        guard invocation.wantsPreview, sheet != nil || token != nil else {
            return Output(stdout: stdout, stderr: stderr, preview: nil)
        }
        // The command succeeded, so a preview that cannot be made does not
        // fail it. The reason goes back with the result: dropping it made
        // every failure read "use --icloud", even with --icloud given.
        do {
            if let sheet {
                let preview = try library.requestSheet(sheet, width: invocation.imageWidth, allowNetwork: invocation.iCloud)
                return Output(stdout: stdout, stderr: stderr, preview: preview.jpeg, sheet: preview)
            }
            let preview = try library.requestPreview(
                token: token ?? "",
                width: invocation.imageWidth,
                zoom: invocation.zoom,
                allowNetwork: invocation.iCloud
            )
            return Output(stdout: stdout, stderr: stderr, preview: preview)
        } catch {
            let failure = error as? PhotoCTLError ?? .previewUnavailable(error.localizedDescription)
            return Output(stdout: stdout, stderr: stderr, previewError: HostPreviewError(failure))
        }
    }

    /// A walk that stopped at the scan cap answered with a slice of the
    /// library, and one whose Vision filter could not read some images left
    /// them unknown. Say so on stderr, in the mode the caller asked for, so
    /// an empty answer is never read as a real miss. stdout keeps the shape
    /// it has always had, so nothing parsing it has to change.
    private static func scanNotice(_ scan: ScanReport?, json: Bool) -> Data {
        guard let scan, !scan.humanNotice.isEmpty else { return Data() }
        let line: String
        if json {
            line = (try? JSONSupport.encodeObject(scan.jsonDictionary(), pretty: false))
                ?? scan.humanNotice
        } else {
            line = scan.humanNotice
        }
        return Data((line + "\n").utf8)
    }

    private static func previewToken(_ invocation: HostedInvocation, payload: Data) -> String? {
        switch invocation.command {
        case .show(let token), .info(let token), .resources(let token):
            return token
        case .recent, .search, .favorites:
            let rows = (try? JSONDecoder().decode([AssetRow].self, from: payload))
                ?? (try? JSONDecoder().decode(AssetPage.self, from: payload))?.items
                ?? []
            return rows.first.map { String($0.id) }
        case .selection:
            let rows = (try? JSONDecoder().decode(SelectionPayload.self, from: payload))?.items ?? []
            return rows.first.map { String($0.id) }
        case .albums, .folders, .stats, .lookup, .duplicates:
            return nil
        }
    }

    private static func humanData(_ invocation: HostedInvocation, data: Data) throws -> Data {
        let text = try printHuman(invocation, data: data)
        return Data((text.hasSuffix("\n") || text.isEmpty ? text : text + "\n").utf8)
    }

    private static func printHuman(_ invocation: HostedInvocation, data: Data) throws -> String {
        let decoder = JSONDecoder()
        var lines: [String] = []
        switch invocation.command {
        case .albums:
            let payload = try decoder.decode(AlbumListPayload.self, from: data)
            lines = albumLines(payload.albums)
        case .folders:
            let payload = try decoder.decode(FolderListPayload.self, from: data)
            if let parent = payload.folder {
                lines.append("folder\t\(parent.id)\t\(parent.title)")
            }
            lines += payload.folders.map { "\($0.id)\t\($0.type)\t\($0.childCount)\t\($0.title)" }
            lines += payload.albums.map { "album\t\($0.id)\t\($0.type)\t\($0.assetCount)\t\($0.title)" }
        case .show:
            let payload = try decoder.decode(AssetShowPayload.self, from: data)
            lines = assetLines([payload.asset])
            lines += payload.albums.map { "album\t\($0.id)\t\($0.title)" }
        case .recent(let query), .search(let query), .favorites(let query):
            if query.asset.paged {
                let page = try decoder.decode(AssetPage.self, from: data)
                lines = assetLines(page.items)
                lines.append(pageLine(page))
                if let note = page.coverage.note { lines.append(note) }
            } else {
                lines = assetLines(try decoder.decode([AssetRow].self, from: data))
            }
        case .lookup:
            let payload = try decoder.decode(LookupPayload.self, from: data)
            for item in payload.items {
                if let asset = item.asset {
                    lines += assetLines([asset.row])
                } else if let earlier = item.sameAs {
                    lines.append("\(item.input)\tduplicate of input \(earlier + 1)")
                } else {
                    lines.append("\(item.input)\t\(item.status)")
                }
            }
        case .duplicates:
            let payload = try decoder.decode(DuplicatesPayload.self, from: data)
            for (number, group) in payload.groups.enumerated() {
                lines.append("group \(number + 1)\t\(group.kind)\t\(group.members.count) copies")
                lines += group.members.map { member in
                    let size = member.bytes.map(String.init) ?? "?"
                    return "  \(member.id)\t\(member.originalFilename ?? "")\t\(size) bytes\(member.edited ? "\tedited" : "")"
                }
            }
            lines.append("\(payload.count) of \(payload.totalGroups) groups; \(payload.scanned) assets read\(payload.complete ? "" : " (incomplete)")")
        case .selection:
            let payload = try decoder.decode(SelectionPayload.self, from: data)
            lines = assetLines(payload.items)
            if !payload.notInLibrary.isEmpty {
                lines.append("\(payload.notInLibrary.count) selected item(s) are not in the library PhotoCTL reads")
            }
        case .info:
            let info = try decoder.decode(AssetDetail.self, from: data)
            lines = assetLines([info.row])
            if let caption = info.caption { lines.append("caption\t\(caption)") }
            if let keywords = info.keywords, !keywords.isEmpty {
                lines.append("keywords\t\(keywords.joined(separator: ", "))")
            }
            lines += info.albums.map { "album\t\($0.id)\t\($0.title)" }
            lines += info.resources.map { "resource\t\($0.type)\t\($0.originalFilename)" }
        case .resources:
            let payload = try decoder.decode(ResourcesPayload.self, from: data)
            lines = payload.resources.map { item in
                // `inCloud` alone is true for a synced file that is also here.
                let place = (item.locallyAvailable ?? !item.inCloud) ? "local" : "icloud"
                return "\(item.type)\t\(item.originalFilename)\t\(place)"
            }
        case .stats:
            let stats = try decoder.decode(StatsPayload.self, from: data)
            lines = [
                "photos \(stats.photos)  videos \(stats.videos)  favorites \(stats.favorites)  albums \(stats.userAlbums)"
            ]
        }
        return lines.map(TerminalText.safe).joined(separator: "\n")
    }

    /// Where a cursor page ended, and how to go on.
    private static func pageLine(_ page: AssetPage) -> String {
        let coverage = page.coverage
        let through = coverage.through.map { " back to \($0)" } ?? ""
        guard let next = page.nextCursor else {
            return "end: read \(coverage.scanned) assets\(through); nothing more to read"
        }
        return "more: read \(coverage.scanned) assets\(through), stopped by \(coverage.stoppedBy). Next page: --cursor \(next)"
    }

    private static func assetLines(_ items: [AssetRow]) -> [String] {
        items.map { item in
            let date = item.creationDate ?? ""
            // A person recognizes the file name, and with it a row fits in
            // 80 columns. The identifiers are in `--json`.
            let name = item.originalFilename ?? item.localIdentifier
            return "\(item.id)\t\(item.mediaType)\t\(item.pixelWidth)x\(item.pixelHeight)\t\(date)\t\(name)"
        }
    }

    private static func albumLines(_ items: [AlbumRow]) -> [String] {
        items.map { "\($0.id)\t\($0.type)\t\($0.assetCount)\t\($0.title)" }
    }
}

enum HostLibrary {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var cached: LivePhotoLibrary?

    static func live() throws -> LivePhotoLibrary {
        lock.lock()
        defer { lock.unlock() }
        if let cached { return cached }
        let created = try LivePhotoLibrary()
        cached = created
        return created
    }
}
