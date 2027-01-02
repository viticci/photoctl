import Foundation
import PhotoCTLCore

/// Read-only Photos surface used by the Capability Host.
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
    func selection(_ query: SelectionQuery) throws -> SelectionPayload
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
}
