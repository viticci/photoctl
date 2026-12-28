public enum PhotoCTLError: Error, Equatable, Sendable {
    case unknownCommand(String)
    case missingArgument(String)
    case invalidArgument(String, String)
    case unexpectedArgument(String)
    case notFound(String)
    /// `noun` is what the title named: "Album", or "Folder" for `folders`.
    case ambiguousAlbum(query: String, candidates: [AlbumCandidate], noun: String = "Album")
    case authorizationDenied(String)
    case authorizationRestricted
    case authorizationNotDetermined
    case libraryUnavailable
    case hostUnavailable(String)
    case hostUnhealthy(String)
    case hostTimeout(String)
    case protocolMismatch
    case payloadTooLarge
    case invalidFrame
    case refusedWrite
    case previewUnavailable(String)
    case deadlineExceeded(String)
    /// This Mac's PhotoKit cannot answer the question, for example a
    /// macOS 27 field on macOS 26. Never an empty answer in disguise.
    case unsupported(String)
    case invalidCursor(String)
    case staleCursor(String)
    case photosNotRunning
    case automationNotDetermined
    case automationDenied
    case libraryMismatch(String)
    case selectionUnavailable(String)
    case resourceUnavailable(String)
    case cloudOnly(String)
    case exportFailed(String)
    case exportCancelled
    case editingOff
    case editedElsewhere
    case editFailed(String)

    public var code: String {
        switch self {
        case .unknownCommand: return "unknown_command"
        case .missingArgument: return "missing_argument"
        case .invalidArgument: return "invalid_argument"
        case .unexpectedArgument: return "invalid_argument"
        case .notFound: return "not_found"
        case .ambiguousAlbum: return "ambiguous_album"
        case .authorizationDenied: return "authorization_denied"
        case .authorizationRestricted: return "authorization_restricted"
        case .authorizationNotDetermined: return "authorization_not_determined"
        case .libraryUnavailable: return "library_unavailable"
        case .hostUnavailable: return "capability_host_unavailable"
        case .hostUnhealthy: return "capability_host_unhealthy"
        case .hostTimeout: return "capability_host_timeout"
        case .protocolMismatch: return "protocol_mismatch"
        case .payloadTooLarge: return "payload_too_large"
        case .invalidFrame: return "invalid_frame"
        case .refusedWrite: return "read_only"
        case .previewUnavailable: return "preview_unavailable"
        case .deadlineExceeded: return "deadline_exceeded"
        case .unsupported: return "unsupported"
        case .invalidCursor: return "invalid_cursor"
        case .staleCursor: return "stale_cursor"
        case .photosNotRunning: return "photos_not_running"
        case .automationNotDetermined: return "automation_not_determined"
        case .automationDenied: return "automation_denied"
        case .libraryMismatch: return "library_mismatch"
        case .selectionUnavailable: return "selection_unavailable"
        case .resourceUnavailable: return "resource_unavailable"
        case .cloudOnly: return "cloud_only"
        case .exportFailed: return "export_failed"
        case .exportCancelled: return "export_cancelled"
        case .editingOff: return "editing_off"
        case .editedElsewhere: return "edited_elsewhere"
        case .editFailed: return "edit_failed"
        }
    }

    public var message: String {
        switch self {
        case .unknownCommand(let name):
            return "Unknown command \(name). PhotoCTL does not delete, favorite, or import photos."
        case .missingArgument(let name):
            return "Missing \(name)."
        case .invalidArgument(let name, let detail):
            return "Invalid \(name): \(detail)."
        case .unexpectedArgument(let value):
            return "Unexpected argument \(value)."
        case .notFound(let detail):
            return detail
        case .ambiguousAlbum(let query, _, let noun):
            return "\(noun) name \(query) is ambiguous."
        case .authorizationDenied(let status):
            return "Photos access is \(status). Grant read access to PhotoCTL Capability Host in System Settings > Privacy & Security > Photos, then run `photoctl doctor --for-agent --json`."
        case .authorizationRestricted:
            return "Photos access is restricted on this Mac."
        case .authorizationNotDetermined:
            return "Photos access has not been requested. Run `photoctl onboard` or `photoctl permissions photos`."
        case .libraryUnavailable:
            return "Photos could not open your photo library. If it is on an external drive, connect the drive. Open Photos to check that the library loads, then try again."
        case .hostUnavailable(let detail):
            return "\(detail) Run `photoctl doctor --for-agent --json` and follow its fix."
        case .hostUnhealthy(let detail):
            return detail
        case .hostTimeout(let detail):
            return detail
        case .protocolMismatch:
            return "Capability Host protocol mismatch. Reinstall PhotoCTL, then rerun `photoctl doctor --for-agent --json`."
        case .payloadTooLarge:
            return "IPC payload exceeds its size limit."
        case .invalidFrame:
            return "Capability Host returned an invalid IPC frame."
        case .refusedWrite:
            return "PhotoCTL does not add, delete, or organize photos in the library."
        case .previewUnavailable(let detail):
            return detail
        case .deadlineExceeded(let detail):
            return detail
        case .unsupported(let detail):
            return detail
        case .invalidCursor(let detail):
            return "Invalid cursor: \(detail)"
        case .staleCursor(let detail):
            return "Stale cursor: \(detail) Start again with --cursor start."
        case .photosNotRunning:
            return "Photos is not open, so it has no selection. Open Photos and select the items first."
        case .automationNotDetermined:
            return "PhotoCTL Capability Host has not been allowed to read the selection in Photos. Open Photos, then run `photoctl permissions automation` and allow it."
        case .automationDenied:
            return "PhotoCTL Capability Host is not allowed to control Photos. Allow it in System Settings > Privacy & Security > Automation > PhotoCTL Capability Host > Photos."
        case .libraryMismatch(let detail):
            return detail
        case .selectionUnavailable(let detail):
            return detail
        case .resourceUnavailable(let detail):
            return detail
        case .cloudOnly(let detail):
            return detail
        case .exportFailed(let detail):
            return detail
        case .exportCancelled:
            return "The export was cancelled before it finished. Nothing was left at the destination."
        case .editingOff:
            return "Editing is off. The user can turn it on with `photoctl edit on`."
        case .editedElsewhere:
            return "This photo already has an edit PhotoCTL did not make. PhotoCTL never replaces or removes another app's edit. The user can revert it in Photos first, which deletes that edit."
        case .editFailed(let detail):
            return detail
        }
    }

    public var exitCode: Int32 {
        switch self {
        case .unknownCommand, .missingArgument, .invalidArgument, .unexpectedArgument, .invalidCursor:
            return 2
        default:
            return 1
        }
    }

    public func jsonObject() -> [String: String] {
        ["status": "error", "code": code, "message": message]
    }

    public func jsonDictionary() -> [String: Any] {
        var object: [String: Any] = ["status": "error", "code": code, "message": message]
        if case .ambiguousAlbum(_, let candidates, _) = self {
            object["candidates"] = candidates.map(\.jsonObject)
        }
        return object
    }
}
