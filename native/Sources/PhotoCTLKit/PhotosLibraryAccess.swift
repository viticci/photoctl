import Photos
import PhotoCTLCore
import PhotoCTLObjC

/// Live PhotoKit authorization. Library reads use `PHAccessLevel.readWrite`
/// because PhotoKit has no read-only level. Only
/// `edit` and `mark` write, and only when the user turned editing on.
public enum PhotosLibraryAccess {
    public static func snapshot() -> AuthorizationSnapshot {
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        return AuthorizationSnapshot.from(
            statusRawValue: status.rawValue,
            accessLevelRawValue: PHAccessLevel.readWrite.rawValue
        )
    }

    /// The longest PhotoCTL waits for a person to answer the Photos prompt.
    /// The host serves one request at a time, so a prompt nobody answers
    /// holds every later command behind it.
    public static let promptTimeout: TimeInterval = 90

    /// How long `requestRead` may wait: what is left of the client's deadline
    /// when the request carries one, and never more than `promptTimeout`.
    public static func promptWaitSeconds(
        remaining: TimeInterval? = HostDeadline.remaining()
    ) -> TimeInterval {
        guard let remaining else { return promptTimeout }
        return max(0, min(remaining, promptTimeout))
    }

    public static func requestRead() -> AuthorizationSnapshot {
        if snapshot().status != .notDetermined {
            return snapshot()
        }
        let gate = DispatchSemaphore(value: 0)
        PHPhotoLibrary.requestAuthorization(for: .readWrite) { _ in
            gate.signal()
        }
        // Both branches stop at the same bound. The main-thread loop used to
        // have none at all, so one unanswered prompt wedged the host for good.
        let budget = promptWaitSeconds()
        if Thread.isMainThread {
            let end = Date().addingTimeInterval(budget)
            while gate.wait(timeout: .now() + 0.05) == .timedOut {
                if Date() >= end { break }
                RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.05))
            }
        } else {
            _ = gate.wait(timeout: .now() + budget)
        }
        return snapshot()
    }

    /// Whether Photos can open the library.
    ///
    /// When it can't, for example because the library's drive is unplugged,
    /// every fetch waits about 20 seconds and comes back empty, with no error.
    /// Photos keeps one "Library" album in every library it opens, even an
    /// empty one, so that album tells the two apart. It is checked only when
    /// no item came back, so a library with photos is never turned away.
    public static func probeOpen() -> (opened: Bool, error: String?) {
        let options = PHFetchOptions()
        options.fetchLimit = 1
        let fetched = PhotoCTLPerformCatching {
            PHAsset.fetchAssets(with: options)
        }
        guard let items = fetched as? PHFetchResult<PHAsset> else {
            return (false, "Photos library fetch raised")
        }
        // Not known to hold with limited access, so it is not checked there.
        guard items.count == 0, snapshot().status == .authorized else { return (true, nil) }
        let library = PHAssetCollection.fetchAssetCollections(
            with: .smartAlbum, subtype: .smartAlbumUserLibrary, options: nil
        )
        return library.count > 0 ? (true, nil) : (false, PhotoCTLError.libraryUnavailable.message)
    }

    public static func requireRead() throws -> AuthorizationSnapshot {
        var current = snapshot()
        if current.status == .notDetermined {
            current = requestRead()
            if current.status == .notDetermined {
                // The wait above ended because the caller's deadline did, not
                // because anyone answered. Report the deadline, not the grant.
                try HostDeadline.check()
            }
        }
        switch current.status {
        case .authorized, .limited:
            guard probeOpen().opened else { throw PhotoCTLError.libraryUnavailable }
            return current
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
}
