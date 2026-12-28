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
    func selection() throws -> SelectionPayload
    func stats() throws -> StatsPayload
    func requestPreview(token: String, width: Int, zoom: PreviewZoom?, allowNetwork: Bool) throws -> Data
    /// One picture of all of them, each with its id underneath.
    func requestSheet(_ items: [LookupItem], width: Int, allowNetwork: Bool) throws -> PhotoSheet
    /// Stream one resource into `descriptor`, which the caller owns.
    func exportResource(
        token: String,
        role: ExportRole,
        allowNetwork: Bool,
        descriptor: Int32,
        cancelled: @escaping () -> Bool
    ) throws -> ExportedResource
}

/// Several photos in one picture.
public struct PhotoSheet: Sendable {
    public var jpeg: Data
    /// Ids of the photos that look like one scene, a group each.
    public var similar: [[Int]]

    /// By the id asked for: why a photo is missing, or what to know about how
    /// it is shown.
    public var notes: [String: String]

    public init(jpeg: Data, similar: [[Int]] = [], notes: [String: String] = [:]) {
        self.jpeg = jpeg
        self.similar = similar
        self.notes = notes
    }
}
