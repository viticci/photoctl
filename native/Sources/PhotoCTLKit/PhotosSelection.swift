import AppKit
import CoreServices
import Foundation
import PhotoCTLCore

/// The items selected in the Photos app, read with Apple Events.
///
/// PhotoKit has no notion of a selection; only the app does. Reading it
/// needs the Automation grant (PhotoCTL Capability Host → Photos), a
/// separate permission from Photos library access. A normal read never
/// asks for it: `permission(ask: false)` only looks, and
/// `photoctl permissions automation` is the one command that asks.
public enum PhotosSelection {
    public static let bundleIdentifier = "com.apple.Photos"

    public enum Permission: String, Sendable {
        case granted
        case notDetermined
        case denied
        case photosNotRunning
        case unknown
    }

    private struct ScriptOutcome: Sendable {
        var identifiers: [String]
        var errorNumber: Int?
        var errorMessage: String?
    }

    public static func isRunning() -> Bool {
        !NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier).isEmpty
    }

    /// The Automation grant for Photos. With `ask`, macOS may show its
    /// prompt and this waits for the answer, so it must not run on the main
    /// thread. Photos has to be open either way.
    public static func permission(ask: Bool) -> Permission {
        guard isRunning() else { return .photosNotRunning }
        let target = NSAppleEventDescriptor(bundleIdentifier: bundleIdentifier)
        guard let address = target.aeDesc else { return .unknown }
        let status = AEDeterminePermissionToAutomateTarget(
            address,
            AEEventClass(typeWildCard),
            AEEventID(typeWildCard),
            ask
        )
        switch Int(status) {
        case Int(noErr): return .granted
        case Int(errAEEventWouldRequireUserConsent): return .notDetermined
        case Int(errAEEventNotPermitted): return .denied
        case Int(procNotFound): return .photosNotRunning
        default: return .unknown
        }
    }

    /// The Photos identifiers of the selected items, in the order Photos
    /// lists them.
    public static func identifiers() throws -> [String] {
        switch permission(ask: false) {
        case .granted:
            break
        case .unknown:
            throw PhotoCTLError.selectionUnavailable("Could not verify Automation access. Run photoctl permissions automation before reading the selection.")
        case .notDetermined:
            throw PhotoCTLError.automationNotDetermined
        case .denied:
            throw PhotoCTLError.automationDenied
        case .photosNotRunning:
            throw PhotoCTLError.photosNotRunning
        }
        // A hung Photos must not hold the single-flight host past the
        // caller's deadline.
        let seconds = Int(max(5, min(60, (HostDeadline.remaining() ?? 30) - 2)))
        func script(_ body: String) -> String {
            """
            with timeout of \(seconds) seconds
                tell application id "\(bundleIdentifier)"
            \(body)
                end tell
            end timeout
            """
        }
        // NSAppleScript is not thread-safe; the host's main thread runs its
        // run loop, so the script goes there, and only plain values return.
        let outcome: ScriptOutcome = DispatchQueue.main.sync {
            let direct = run(script("return selection"), read: identifiers(inSpecifiers:))
            if let direct { return direct }
            let each = """
            set found to {}
            repeat with selectedItem in (get selection)
                set end of found to (id of selectedItem)
            end repeat
            return found
            """
            return run(script(each)) { items($0).compactMap(\.stringValue) }
                ?? ScriptOutcome(identifiers: [], errorNumber: nil, errorMessage: nil)
        }
        guard let number = outcome.errorNumber else { return outcome.identifiers }
        switch number {
        case Int(errAEEventNotPermitted): throw PhotoCTLError.automationDenied
        case Int(errAEEventWouldRequireUserConsent): throw PhotoCTLError.automationNotDetermined
        case Int(procNotFound): throw PhotoCTLError.photosNotRunning
        default:
            let message = outcome.errorMessage ?? "error \(number)"
            throw PhotoCTLError.selectionUnavailable("Photos did not report its selection: \(message).")
        }
    }

    /// Nil when `read` cannot make sense of what the script returned.
    private static func run(_ source: String, read: (NSAppleEventDescriptor) -> [String]?) -> ScriptOutcome? {
        var errorInfo: NSDictionary?
        let result = NSAppleScript(source: source)?.executeAndReturnError(&errorInfo)
        if let errorInfo {
            return ScriptOutcome(
                identifiers: [],
                errorNumber: errorInfo[NSAppleScript.errorNumber] as? Int ?? 0,
                errorMessage: errorInfo[NSAppleScript.errorMessage] as? String
            )
        }
        guard let result else { return ScriptOutcome(identifiers: [], errorNumber: nil, errorMessage: nil) }
        return read(result).map { ScriptOutcome(identifiers: $0, errorNumber: nil, errorMessage: nil) }
    }

    private static func items(_ list: NSAppleEventDescriptor) -> [NSAppleEventDescriptor] {
        guard list.numberOfItems > 0 else { return [] }
        return (1...list.numberOfItems).compactMap { list.atIndex($0) }
    }

    /// `media item` in Photos' scripting dictionary: 'IPmi'.
    private static let mediaItemClass: OSType = 0x4950_6D69

    /// Photos answers `selection` with references of the form
    /// `media item id "UUID/L0/001"`, followed by `of album id "…"` inside an
    /// album, so each id is already in the answer.
    /// Asking Photos for each id again costs one Apple Event per item, about
    /// 25 seconds for 1,400 items, on every page. Nil when any reference has
    /// another form; the caller then asks for the ids one by one.
    public static func identifiers(inSpecifiers list: NSAppleEventDescriptor) -> [String]? {
        guard list.descriptorType == typeAEList else { return nil }
        var identifiers: [String] = []
        for item in items(list) {
            guard item.descriptorType == typeObjectSpecifier,
                  item.forKeyword(AEKeyword(keyAEDesiredClass))?.typeCodeValue == mediaItemClass,
                  item.forKeyword(AEKeyword(keyAEKeyForm))?.enumCodeValue == OSType(formUniqueID),
                  let id = item.forKeyword(AEKeyword(keyAEKeyData))?.stringValue, !id.isEmpty
            else { return nil }
            identifiers.append(id)
        }
        return identifiers
    }
}
