import Foundation
import Photos
import PhotoCTLCore
import UniformTypeIdentifiers

// Editing a photo in place, the way Photos' own editing extensions do: the
// original stays, the edit is drawn from it, and Revert to Original removes it.
// These and `mark` are the only calls in PhotoCTL that change the library.
extension LivePhotoLibrary {
    public func edit(token: String, command: EditCommand, cancelled: @escaping () -> Bool) throws -> EditPayload {
        try EditingSwitch.require()
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            let asset = try asset(for: token)
            try Self.requireEditable(asset)
            let row = try mappedSnapshot(asset, includeResources: false).row
            let (owner, stored) = try Self.owner(of: asset, allowNetwork: command.allowNetwork)
            func payload(_ owner: EditOwner, record: EditRecord?, saved: Bool = false) -> EditPayload {
                EditPayload(id: row.id, localIdentifier: row.localIdentifier, action: command.action, edit: owner.rawValue, record: record, saved: saved)
            }

            if owner == .other {
                if command.action == .status { return payload(.other, record: nil) }
                throw PhotoCTLError.editedElsewhere
            }
            if owner == .none {
                if command.action == .status { return payload(.none, record: nil) }
                if command.action == .undo || command.action == .revert {
                    throw PhotoCTLError.invalidArgument("edit", "PhotoCTL has not edited this photo")
                }
            }

            if command.action == .status { return payload(owner, record: stored) }

            // Photos removes an edit by itself, so this needs no original.
            if command.action == .undo || command.action == .revert, try command.outcome(from: stored) == nil {
                try Self.save(asset, owner: owner, stored: stored, allowNetwork: command.allowNetwork, cancelled: cancelled) { $0.revertAssetContentToOriginal() }
                return payload(.none, record: nil, saved: true)
            }

            let (input, current) = try Self.input(for: asset, allowNetwork: command.allowNetwork)
            guard current == stored else { throw PhotoCTLError.editedElsewhere }
            let draft = command.draft == EditCommand.latest ? EditDrafts.shared.latest(of: asset.localIdentifier) : command.draft
            let drafted = try draft.map { try EditDrafts.shared.draft($0, of: asset.localIdentifier) }
            var opened: (original: PhotoOriginal, finder: AreaFinder)?
            func open() throws -> (original: PhotoOriginal, finder: AreaFinder) {
                if let opened { return opened }
                guard let url = input.fullSizeImageURL else {
                    throw PhotoCTLError.editFailed("Photos did not give PhotoCTL the original.")
                }
                let original = try PhotoOriginal(url)
                let new = (original, AreaFinder(original))
                opened = new
                return new
            }
            var offered = drafted?.ready, faces = drafted?.faces ?? []
            func ready() throws -> [ReadyLayer] {
                if let offered { return offered }
                let found = try open().finder.ready()
                offered = found
                faces = try open().finder.faces
                return found
            }
            // Asked for nothing but the photo, so it is drawn as it is saved.
            let isLook = command.isLook
            var command = command, cutsArea = false
            if command.cropTo != nil || command.neutral != nil {
                // Both depend on the photo: the crop on its shape, once it is level.
                var version = EditVersion(settings: try command.base(from: current, drafted: drafted?.version).settings.merging(command.changes))
                if let box = command.cropTo {
                    let crop = try EditRenderer(try open().original, version: version).crop(to: box)
                    command.changes.merge(crop.changes) { $1 }
                    cutsArea = !crop.holdsAll && box != [0, 0, 1, 1]
                    version.settings = try version.settings.merging(crop.changes)
                }
                if let point = command.neutral {
                    command.changes.merge(try EditRenderer(try open().original, version: version).neutral(at: point, width: command.width)) { $1 }
                }
            }
            let next = try command.outcome(from: current, drafted: drafted?.version, ready: ready)
            guard var record = next else { throw PhotoCTLError.editFailed("There is no edit to save.") }
            if command.action == .apply, record == current {
                return payload(owner, record: current)
            }
            let (original, finder) = try open()
            if let name = command.highlight {
                command.highlight = ReadyLayer.name(name, among: try record.version.layers.map(\.name) + ready().map(\.name))
            }
            // A ready layer can be looked at before it is used.
            var looked: EditLayer?
            if let name = command.highlight, !record.version.layers.contains(where: { $0.name == name }),
               let match = try ready().first(where: { $0.name == name }) {
                looked = try finder.resolve(EditVersion(layers: [EditLayer(name: name, areas: match.areas)])).layers[0]
            }
            record.version = try finder.resolve(record.version)
            if command.action == .preview {
                let ready = try ready()
                let drawn = try Self.preview(command, version: record.version, looked: looked, original: original, finder: finder, faces: faces)
                let unsaved = isLook ? EditDrafts.shared.unsaved(of: asset.localIdentifier, saved: record.version) : nil
                let draft = EditDrafts.shared.keep(record.version, ready: ready, faces: faces, of: asset.localIdentifier)
                let used = Set(record.version.layers.map(\.name))
                let cropped = record.version.settings.trims ? try EditRenderer(original, version: record.version).cropped() : nil
                let whole = command.highlight == nil && command.zoom == nil
                let check = whole ? try EditRenderer(original, version: record.version, uncropped: command.uncropped).check(faces, width: command.width) : nil
                // The largest, when a whole group stands in the same light.
                let skin = zip(faces, check?.skin ?? []).sorted { $0.0.height > $1.0.height }.compactMap { face, found in
                    let middle = [face.midX, 1 - face.midY].map { (Double($0) * 1000).rounded() / 1000 }
                    return found.map { SkinNote(name: ReadyLayer.name(ofFaceAt: middle, among: ready), at: middle, looks: $0.look, add: $0.add) }
                }.prefix(4)
                // Only of areas given now: a mask that missed shows nothing in the picture.
                let given = Set(command.layers.filter { $0.areas != nil }.map(\.name))
                let covers = try given.isEmpty ? [:] : Dictionary(uniqueKeysWithValues: record.version.layers.filter { given.contains($0.name) }.map {
                    ($0.name, try EditRenderer.coverage(of: $0, photo: finder.smallImage()))
                })
                return EditPayload(
                    id: row.id, localIdentifier: row.localIdentifier, action: .preview, edit: owner.rawValue, record: record, saved: false,
                    preview: drawn.jpeg, draft: draft, unsavedDraft: unsaved, coverage: drawn.coverage, highlight: command.highlight,
                    cropped: cropped, cropCutsArea: cutsArea,
                    // Said once: going on from a draft, the caller knows.
                    ready: drafted == nil ? ready.filter { !used.contains($0.name) } : nil, burntOut: check?.burnt, skin: Array(skin),
                    straighten: drafted == nil && whole && record.version.settings["straighten"] == 0 ? finder.straighten() : nil, covers: covers, faces: drawn.faces
                )
            }
            let (kept, data) = try record.encoded()
            let renderer = EditRenderer(original, version: record.version)

            let output = PHContentEditingOutput(contentEditingInput: input)
            output.adjustmentData = PHAdjustmentData(
                formatIdentifier: EditRecord.formatIdentifier,
                formatVersion: EditRecord.formatVersion,
                data: data
            )
            // HEIC keeps HDR. Photos takes JPEG for every photo.
            if output.supportedRenderedContentTypes.contains(.heic) {
                try renderer.write(to: output.renderedContentURL(for: .heic), type: .heic)
            } else {
                try renderer.write(to: output.renderedContentURL, type: .jpeg)
            }
            try Self.save(asset, owner: owner, stored: stored, allowNetwork: command.allowNetwork, cancelled: cancelled) { $0.contentEditingOutput = output }
            return payload(.photoctl, record: kept, saved: true)
        }
    }

    private static func preview(_ command: EditCommand, version: EditVersion, looked: EditLayer?, original: PhotoOriginal, finder: AreaFinder, faces: [CGRect]) throws -> (jpeg: Data, coverage: Double?, faces: String?) {
        let renderer = EditRenderer(original, version: version, uncropped: command.uncropped)
        if command.compare {
            if let close = try renderer.comparison(faces, before: finder.smallImage(), width: command.width) { return (try PreviewJPEG.jpeg(close.picture), nil, close.note) }
            return (try PreviewJPEG.jpeg(try renderer.comparison(width: command.width)), nil, nil)
        }
        guard let name = command.highlight else {
            if command.zoom == nil, let close = try renderer.closeUps(faces, width: command.width) { return (try PreviewJPEG.jpeg(close.picture), nil, close.note) }
            return (try PreviewJPEG.jpeg(try renderer.picture(width: command.width, zoom: command.zoom)), nil, nil)
        }
        guard let layer = looked ?? version.layers.first(where: { $0.name == name }) else {
            throw PhotoCTLError.invalidArgument("highlight", "there is no layer called \(name)")
        }
        let (picture, coverage) = try renderer.highlight(layer, width: command.width, zoom: command.zoom)
        return (try PreviewJPEG.jpeg(picture), coverage, nil)
    }

    private enum EditOwner: String { case none, photoctl, other }

    private static func requireEditable(_ asset: PHAsset) throws {
        guard asset.mediaType == .image else {
            throw PhotoCTLError.unsupported("PhotoCTL edits photos, not videos or audio.")
        }
        guard !asset.mediaSubtypes.contains(.photoLive) else {
            throw PhotoCTLError.unsupported("PhotoCTL does not edit Live Photos: the edit would leave out the video.")
        }
        guard asset.playbackStyle != .imageAnimated else {
            throw PhotoCTLError.unsupported("PhotoCTL does not edit animated images: the edit would be a still picture.")
        }
        guard asset.canPerform(.content) else {
            throw PhotoCTLError.unsupported("Photos does not allow edits to this photo.")
        }
    }

    /// Whose edit the photo carries. Anything not plainly PhotoCTL's is `other`,
    /// but one that could not be read is nobody's: that throws.
    private static func owner(of asset: PHAsset, allowNetwork: Bool) throws -> (EditOwner, EditRecord?) {
        let resources = PHAssetResource.assetResources(for: asset)
        guard asset.hasAdjustments || resources.contains(where: { $0.type == .adjustmentData || $0.type == .fullSizePhoto }) else {
            return (.none, nil)
        }
        guard let item = resources.first(where: { $0.type == .adjustmentData }) else { return (.other, nil) }
        let box = Box<Data>(Data()), failure = Box<Error?>(nil)
        let gate = DispatchSemaphore(value: 0)
        let options = PHAssetResourceRequestOptions()
        options.isNetworkAccessAllowed = allowNetwork
        let request = PHAssetResourceManager.default().requestData(for: item, options: options, dataReceivedHandler: { chunk in
            box.update { $0.append(chunk) }
        }, completionHandler: { error in
            failure.update { $0 = error }
            gate.signal()
        })
        guard gate.wait(timeout: .now() + waitTime(20)) == .success else {
            PHAssetResourceManager.default().cancelDataRequest(request)
            throw PhotoCTLError.deadlineExceeded("Photos did not return this photo's edit in time, so PhotoCTL cannot tell whose it is. Try again.")
        }
        if let error = failure.value {
            let known = error as NSError
            if !allowNetwork, known.domain == PHPhotosErrorDomain, known.code == PHPhotosError.Code.networkAccessRequired.rawValue {
                throw PhotoCTLError.cloudOnly("This photo's edit is only in iCloud. Use --icloud to download it.")
            }
            throw PhotoCTLError.editFailed("PhotoCTL could not read this photo's edit, so it cannot tell whose it is: \(PreviewJPEG.reason(for: error, allowNetwork: allowNetwork))")
        }
        guard let plist = try? PropertyListSerialization.propertyList(from: box.value, format: nil) as? [String: Any],
              let record = EditRecord.decode(
                  plist["adjustmentData"] as? Data ?? Data(),
                  formatIdentifier: plist["adjustmentFormatIdentifier"] as? String ?? "",
                  formatVersion: plist["adjustmentFormatVersion"] as? String ?? ""
              )
        else { return (.other, nil) }
        return (.photoctl, record)
    }

    /// The original file, and PhotoCTL's record when the photo carries one.
    private static func input(for asset: PHAsset, allowNetwork: Bool) throws -> (PHContentEditingInput, EditRecord?) {
        let options = PHContentEditingInputRequestOptions()
        options.isNetworkAccessAllowed = allowNetwork
        // Answering true makes Photos hand over the original, not the edited picture.
        options.canHandleAdjustmentData = { data in
            EditRecord.decode(data.data, formatIdentifier: data.formatIdentifier, formatVersion: data.formatVersion) != nil
        }
        let box = Box<(PHContentEditingInput?, [AnyHashable: Any])>((nil, [:]))
        let gate = DispatchSemaphore(value: 0)
        let request = asset.requestContentEditingInput(with: options) { input, info in
            box.update { $0 = (input, info) }
            gate.signal()
        }
        guard gate.wait(timeout: .now() + waitTime(120)) == .success else {
            asset.cancelContentEditingInputRequest(request)
            throw PhotoCTLError.deadlineExceeded("Photos did not return the original in time.")
        }
        let (input, info) = box.value
        guard let input else {
            if info[PHContentEditingInputResultIsInCloudKey] as? Bool == true, !allowNetwork {
                throw PhotoCTLError.cloudOnly("The original is only in iCloud. Use --icloud to download it.")
            }
            let error = info[PHContentEditingInputErrorKey] as? Error
            throw PhotoCTLError.editFailed(error.map { PreviewJPEG.reason(for: $0, allowNetwork: allowNetwork) } ?? "Photos did not return the original.")
        }
        let record = input.adjustmentData.flatMap {
            EditRecord.decode($0.data, formatIdentifier: $0.formatIdentifier, formatVersion: $0.formatVersion)
        }
        return (input, record)
    }

    private static func save(
        _ asset: PHAsset,
        owner: EditOwner,
        stored: EditRecord?,
        allowNetwork: Bool,
        cancelled: () -> Bool,
        _ change: @escaping (PHAssetChangeRequest) -> Void
    ) throws {
        try HostDeadline.check()
        guard !cancelled() else { throw PhotoCTLError.editFailed("The edit was cancelled. The photo did not change.") }
        // Drawing takes seconds. Look again, so an edit made meanwhile in
        // Photos or on another device is not replaced.
        guard let fresh = PhotoKitExact.asset(forLocalIdentifier: asset.localIdentifier) else {
            throw PhotoCTLError.notFound("The photo is no longer in the library.")
        }
        guard fresh.modificationDate == asset.modificationDate, try Self.owner(of: fresh, allowNetwork: allowNetwork) == (owner, stored) else {
            throw PhotoCTLError.editFailed("The photo changed while PhotoCTL was drawing the edit. Nothing was saved; try again.")
        }
        do {
            try PHPhotoLibrary.shared().performChangesAndWait { change(PHAssetChangeRequest(for: fresh)) }
            EditDrafts.shared.saved(asset.localIdentifier)
        } catch {
            throw PhotoCTLError.editFailed("Photos did not save the edit: \(error.localizedDescription)")
        }
    }

    private static func waitTime(_ most: TimeInterval) -> TimeInterval {
        max(1, min(most, (HostDeadline.remaining() ?? most) - 1))
    }
}
