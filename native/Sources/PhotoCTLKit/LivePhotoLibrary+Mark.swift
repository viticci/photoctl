import Foundation
import Photos
import PhotoCTLCore

// Collecting photos for the user in one of a few albums. Nothing here deletes
// one: they go into the album, or come out of it.
extension LivePhotoLibrary {
    public func mark(_ mark: MarkAlbum, tokens: [String], undo: Bool) throws -> MarkPayload {
        try EditingSwitch.require()
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            // Every id is looked up first, so a wrong one changes nothing.
            var seen = Set<String>()
            let assets = try tokens.map { try asset(for: $0) }.filter { seen.insert($0.localIdentifier).inserted }
            let kept = mark == .delete && !undo
            let favorites = kept ? assets.filter(\.isFavorite) : []
            let chosen = kept ? assets.filter { !$0.isFavorite } : assets
            let album = Self.album(mark)
            if !chosen.isEmpty, album != nil || !undo {
                try HostDeadline.check()
                do {
                    try PHPhotoLibrary.shared().performChangesAndWait {
                        let change = album.map { PHAssetCollectionChangeRequest(for: $0) }
                            ?? PHAssetCollectionChangeRequest.creationRequestForAssetCollection(withTitle: mark.title)
                        if undo {
                            change?.removeAssets(chosen as NSArray)
                        } else {
                            change?.addAssets(chosen as NSArray)
                        }
                    }
                } catch {
                    throw PhotoCTLError.editFailed("Photos did not change the album: \(error.localizedDescription)")
                }
            }
            // What the album holds now, not what was asked for.
            var held = Set<String>()
            if let album = Self.album(mark) {
                PHAsset.fetchAssets(in: album, options: nil).enumerateObjects { asset, _, _ in held.insert(asset.localIdentifier) }
            }
            guard chosen.allSatisfy({ held.contains($0.localIdentifier) != undo }) else {
                throw PhotoCTLError.editFailed("Photos did not change the album.")
            }
            func ids(_ assets: [PHAsset]) throws -> [Int] {
                try assets.map { try mappedSnapshot($0, includeResources: false).row.id }
            }
            return MarkPayload(mark, ids: try ids(chosen), favorites: try ids(favorites), undone: undo, count: held.count)
        }
    }

    /// The user's own album of that name, which may be one they made.
    private static func album(_ mark: MarkAlbum) -> PHAssetCollection? {
        var found: PHAssetCollection?
        PHAssetCollection.fetchAssetCollections(with: .album, subtype: .albumRegular, options: nil).enumerateObjects { album, _, stop in
            guard album.localizedTitle == mark.title, album.canPerform(.addContent), album.canPerform(.removeContent) else { return }
            found = album
            stop.pointee = true
        }
        return found
    }
}
