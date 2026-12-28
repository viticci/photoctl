import Foundation
import PhotoCTLCore

/// Photos surface used by the Capability Host. Everything reads, except `edit` and `mark`.
/// Tests supply a fake; the signed host uses `LivePhotoLibrary`.
public protocol PhotoLibraryServing: AnyObject, Sendable {
    func albums(_ query: AlbumListQuery) throws -> AlbumListPayload
    func folders(_ query: FolderQuery) throws -> FolderListPayload
    func show(token: String) throws -> AssetShowPayload
    func info(token: String) throws -> AssetDetail
    func resources(token: String) throws -> ResourcesPayload
    /// `recent`, `search`, or `favorites` read with `--offset`. The result
    /// carries a `ScanReport` because a filtered walk can stop before it has
    /// read the library. The rows alone cannot say that.
    func list(_ query: SearchQuery) throws -> AssetListResult
    /// One page of `recent`, `search`, or `favorites` read with `--cursor`.
    func page(_ query: SearchQuery, verb: String) throws -> AssetPage
    func lookup(tokens: [String]) throws -> LookupPayload
    func duplicates(_ query: DuplicateQuery) throws -> DuplicatesPayload
    func selection() throws -> SelectionPayload
    func stats() throws -> StatsPayload
    func requestPreview(token: String, width: Int, allowNetwork: Bool) throws -> Data
    /// Stream one resource into `descriptor`, which the caller owns.
    func exportResource(
        token: String,
        role: ExportRole,
        allowNetwork: Bool,
        descriptor: Int32,
        cancelled: @escaping () -> Bool
    ) throws -> ExportedResource
    /// Preview, save, or undo an edit of one photo. The original never changes.
    func edit(token: String, command: EditCommand, cancelled: @escaping () -> Bool) throws -> EditPayload
    /// Put photos in one of the marking albums, or take them out. Deletes nothing.
    func mark(_ mark: MarkAlbum, tokens: [String], undo: Bool) throws -> MarkPayload
}
