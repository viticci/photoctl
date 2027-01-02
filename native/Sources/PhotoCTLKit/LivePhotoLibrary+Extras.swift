import Foundation
import Photos
import PhotoCTLCore

// Reads that go past one asset or one list: duplicate groups, the Photos
// app's selection, and copying an asset's files out. None of them changes
// the library.
extension LivePhotoLibrary {
    public func duplicates(_ query: DuplicateQuery) throws -> DuplicatesPayload {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            try HostDeadline.check()
            let album = try resolveAlbum(query.album)

            let options = PHFetchOptions()
            options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
            options.wantsIncrementalChangeDetails = false
            var parts: [NSPredicate] = []
            if let media = query.mediaType.photosRawValue {
                parts.append(NSPredicate(format: "mediaType == %d", media))
            }
            if let start = query.createdAfter {
                parts.append(NSPredicate(format: "creationDate >= %@", start as NSDate))
            }
            if let end = query.createdBefore {
                parts.append(NSPredicate(format: "creationDate <= %@", end as NSDate))
            }
            if !parts.isEmpty {
                options.predicate = NSCompoundPredicate(andPredicateWithSubpredicates: parts)
            }
            let fetch = album.map { PHAsset.fetchAssets(in: $0, options: options) } ?? PHAsset.fetchAssets(with: options)

            // Step 1 reads metadata only. It stops, and says so, when the call is
            // about to run out of time rather than failing with nothing.
            var candidates: [DuplicateCandidate] = []
            var positions: [String: Int] = [:]
            var scanned = 0
            var complete = true
            for position in 0..<fetch.count {
                if position % 1_000 == 0, let remaining = HostDeadline.remaining(), remaining < 8 {
                    complete = false
                    break
                }
                let asset = fetch.object(at: position)
                scanned += 1
                guard let created = asset.creationDate else { continue }
                candidates.append(
                    DuplicateCandidate(
                        key: asset.localIdentifier,
                        captured: created,
                        mediaType: PhotoKitNames.mediaType(asset.mediaType),
                        pixelWidth: asset.pixelWidth,
                        pixelHeight: asset.pixelHeight,
                        duration: asset.mediaType == .image ? nil : asset.duration
                    )
                )
                positions[asset.localIdentifier] = position
            }

            // Step 2 reads each candidate's original resource: its size and format.
            var groups: [[DuplicateCandidate]] = []
            for group in DuplicateGrouping.candidateGroups(candidates) {
                try HostDeadline.check()
                let sized = group.map { member -> DuplicateCandidate in
                    var member = member
                    if let position = positions[member.key],
                       let resource = try? ResourceExport.resource(for: fetch.object(at: position), role: .original)
                    {
                        member.bytes = PhotoKitMappers.resourceByteSize(resource)
                        member.uti = resource.uniformTypeIdentifier
                    }
                    return member
                }
                groups += DuplicateGrouping.splitBySize(sized)
            }

            let total = groups.count
            let page = Array(groups.dropFirst(query.offset).prefix(query.limit))
            var verifyStopped = false
            var output: [DuplicateGroup] = []
            for group in page {
                try HostDeadline.check()
                var members = group
                var exact: [[DuplicateCandidate]] = []
                var unverified: [DuplicateCandidate]? = group
                if query.verify, !verifyStopped {
                    // Step 3 hashes the originals. Each file costs a read, so it
                    // stops early, leaving groups unverified, when time runs short.
                    for index in members.indices {
                        if let remaining = HostDeadline.remaining(), remaining < 8 {
                            verifyStopped = true
                            break
                        }
                        guard let position = positions[members[index].key],
                              let resource = try? ResourceExport.resource(for: fetch.object(at: position), role: .original)
                        else {
                            members[index].unreadable = "no original"
                            continue
                        }
                        do {
                            let written = try ResourceExport.write(
                                resource,
                                allowNetwork: query.allowNetwork,
                                to: nil,
                                reserve: 8,
                                cancelled: HostRequestContext.clientHungUp
                            )
                            members[index].sha256 = written.sha256
                        } catch let error as PhotoCTLError where error.code == "cloud_only" {
                            members[index].unreadable = "in iCloud only; pass --icloud to read it"
                        } catch let error as PhotoCTLError where error.code == "deadline_exceeded" || error.code == "export_cancelled" {
                            verifyStopped = true
                            break
                        } catch {
                            members[index].unreadable = (error as? PhotoCTLError)?.message ?? error.localizedDescription
                        }
                    }
                    if !verifyStopped {
                        (exact, unverified) = DuplicateGrouping.verify(members)
                    } else {
                        unverified = members
                    }
                }
                for set in exact {
                    output.append(DuplicateGroup(kind: "exact", members: try set.map(member(for:))))
                }
                if let unverified {
                    output.append(DuplicateGroup(kind: "unverified", members: try unverified.map(member(for:))))
                }
            }

            var notes = [
                "Exact means byte-identical originals, checked with SHA-256. Unverified groups share capture time, type, and dimensions, and either original size and format or a size that could not be read; pass --verify to compare their bytes.",
                "Resized or re-encoded copies differ in size and never group. Burst siblings are not compared: PhotoKit returns one photo per burst. An edited member shares its original with the others; its edited version differs.",
            ]
            if !complete {
                notes.append("The scan stopped after \(scanned) assets to answer in time. Narrow it with --since, --until, --type, or --album.")
            }
            if verifyStopped {
                notes.append("Verification stopped to answer in time; the groups it did not reach are unverified.")
            }
            return DuplicatesPayload(
                groups: output,
                totalGroups: total,
                scanned: scanned,
                complete: complete,
                verified: query.verify && !verifyStopped,
                nextOffset: query.offset + query.limit < total ? query.offset + query.limit : nil,
                notes: notes
            )
        }
    }

    private func member(for candidate: DuplicateCandidate) throws -> DuplicateMember {
        guard let asset = PhotoKitExact.asset(forLocalIdentifier: candidate.key) else {
            throw PhotoCTLError.notFound("Asset \(candidate.key) disappeared while it was read.")
        }
        let row = try mappedSnapshot(asset, includeResources: false).row
        return DuplicateMember(row: row, candidate: candidate)
    }

    public func selection(_ query: SelectionQuery) throws -> SelectionPayload {
        return try index.persisting {
            let access = try PhotosLibraryAccess.requireRead()
            return try Selection.read(
                try PhotosSelection.identifiers(),
                query: query,
                limited: access.limited,
                library: libraryAnchor,
                exists: { PhotoKitExact.asset(forLocalIdentifier: $0) != nil },
                resolve: { identifier in
                    try PhotoKitExact.asset(forLocalIdentifier: identifier).map {
                        try mappedSnapshot($0, includeResources: false).row
                    }
                }
            )
        }
    }

    public func exportResource(
        token: String,
        role: ExportRole,
        allowNetwork: Bool,
        descriptor: Int32,
        cancelled: @escaping () -> Bool
    ) throws -> ExportedResource {
        return try index.persisting {
            _ = try PhotosLibraryAccess.requireRead()
            let asset = try asset(for: token)
            let resource = try ResourceExport.resource(for: asset, role: role)
            let written = try ResourceExport.write(resource, allowNetwork: allowNetwork, to: descriptor, cancelled: cancelled)
            let row = try mappedSnapshot(asset, includeResources: false).row
            return ExportedResource(
                id: row.id,
                localIdentifier: row.localIdentifier,
                role: role.rawValue,
                type: PhotoKitNames.resourceType(resource.type),
                resourceFilename: resource.originalFilename,
                assetFilename: (try? ResourceExport.resource(for: asset, role: .original))?.originalFilename,
                uti: resource.uniformTypeIdentifier,
                bytes: written.bytes,
                sha256: written.sha256
            )
        }
    }
}
