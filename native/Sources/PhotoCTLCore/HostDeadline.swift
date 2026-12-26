import Foundation

/// Client `deadlineEpoch` for the current hosted request.
/// The host is single-flight, so one process-wide deadline is enough.
public enum HostDeadline {
    private final class Box: @unchecked Sendable {
        let lock = NSLock()
        var epoch: TimeInterval?
    }

    private static let box = Box()

    public static func set(_ value: TimeInterval?) {
        box.lock.lock()
        box.epoch = value
        box.lock.unlock()
    }

    public static func clear() {
        set(nil)
    }

    /// The deadline the request in flight carries, if it carries one.
    public static var epoch: TimeInterval? {
        box.lock.lock()
        defer { box.lock.unlock() }
        return box.epoch
    }

    /// Seconds left before that deadline, never negative, and nil when the
    /// request carries no deadline. Work that waits on something slow uses
    /// this to stop waiting when the caller has already given up.
    public static func remaining(now: TimeInterval = Date().timeIntervalSince1970) -> TimeInterval? {
        guard let value = epoch else { return nil }
        return max(0, value - now)
    }

    /// Stop when the deadline passed, or when nobody is waiting any more: a
    /// client that cancelled closes its socket, and the host answers one
    /// request at a time, so finishing for nobody would hold up the next.
    public static func check() throws {
        if HostRequestContext.clientHungUp() {
            throw PhotoCTLError.deadlineExceeded("The caller stopped waiting, so the command was stopped.")
        }
        guard let value = epoch else { return }
        if Date().timeIntervalSince1970 >= value {
            throw PhotoCTLError.deadlineExceeded(
                "The hosted command exceeded its client deadline and was stopped."
            )
        }
    }
}
