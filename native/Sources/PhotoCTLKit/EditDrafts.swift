import Foundation
import PhotoCTLCore

/// What recent previews drew, so that the next preview or `apply` can start
/// from one by its id instead of sending every layer again. Kept in memory and
/// gone when the host quits, or once this many others were used since.
final class EditDrafts: @unchecked Sendable {
    static let shared = EditDrafts()
    private static let most = 400

    private struct Draft {
        let id: String
        let photo: String
        let version: EditVersion
        let ready: [ReadyLayer]
        let faces: [CGRect]
    }
    private let lock = NSLock()
    private var drafts: [Draft] = []
    /// The draft each photo was last drawn with, until an edit is saved.
    private var last: [String: String] = [:]

    func keep(_ version: EditVersion, ready: [ReadyLayer] = [], faces: [CGRect] = [], of photo: String) -> String {
        lock.lock()
        defer { lock.unlock() }
        if let same = drafts.lastIndex(where: { $0.photo == photo && $0.version == version }) {
            last[photo] = drafts[same].id
            return use(same).id
        }
        let id = String(UInt32.random(in: 0x1000_0000 ... .max), radix: 16)
        drafts = (drafts + [Draft(id: id, photo: photo, version: version, ready: ready, faces: faces)]).suffix(Self.most)
        last[photo] = id
        return id
    }

    /// The last one drawn of a photo, or nil when there is none to go on from.
    func latest(of photo: String) -> String? {
        lock.withLock { last[photo].flatMap { id in drafts.contains { $0.id == id } ? id : nil } }
    }

    /// The last one drawn of a photo when that is not what is saved. Looking at
    /// the photo afresh leaves it behind, and whoever drew it should know.
    func unsaved(of photo: String, saved: EditVersion) -> String? {
        lock.withLock { last[photo].flatMap { id in drafts.contains { $0.id == id && $0.version != saved } ? id : nil } }
    }

    func saved(_ photo: String) { lock.withLock { last[photo] = nil } }

    func draft(_ id: String, of photo: String) throws -> (version: EditVersion, ready: [ReadyLayer], faces: [CGRect]) {
        lock.lock()
        defer { lock.unlock() }
        guard let index = drafts.lastIndex(where: { $0.id == id && $0.photo == photo }) else {
            throw PhotoCTLError.invalidArgument("draft", "\(id) is not a recent preview of this photo; send the settings and layers again")
        }
        let draft = use(index)
        return (draft.version, draft.ready, draft.faces)
    }

    private func use(_ index: Int) -> Draft {
        let draft = drafts.remove(at: index)
        drafts.append(draft)
        return draft
    }
}
