import Foundation

/// What is selected in the Photos app, resolved against the library
/// PhotoKit reads.
public struct SelectionPayload: Sendable, Equatable, Codable {
    public var items: [AssetRow]
    public var count: Int
    /// How many items Photos reports as selected.
    public var selected: Int
    /// Photos identifiers PhotoKit's library does not hold. Photos can have
    /// a library open other than the System Photo Library PhotoCTL reads,
    /// and PhotoCTL does not guess which library these belong to.
    public var notInLibrary: [String]
    /// True when more selected items follow the ones this answer read.
    public var truncated: Bool
    /// Cursor pages only: pass back as `--cursor` for the next page.
    /// Absent on the last page.
    public var nextCursor: String?
    /// Cursor pages only.
    public var coverage: PageCoverage?

    public static let maxItems = 500

    public init(
        items: [AssetRow],
        selected: Int,
        notInLibrary: [String],
        truncated: Bool = false,
        nextCursor: String? = nil,
        coverage: PageCoverage? = nil
    ) {
        self.items = items
        self.count = items.count
        self.selected = selected
        self.notInLibrary = notInLibrary
        self.truncated = truncated
        self.nextCursor = nextCursor
        self.coverage = coverage
    }

    /// One line for a person whose answer stopped early without a cursor.
    public var truncatedNotice: String? {
        guard truncated, coverage == nil else { return nil }
        let read = ScanReport.grouped(count + notInLibrary.count)
        return "incomplete: read \(read) of \(ScanReport.grouped(selected)) selected items and stopped there. "
            + "Use --cursor start to page through all of them."
    }

    /// The error when Photos has items selected and PhotoKit reads none of
    /// them. With limited Photos access they may be photos PhotoCTL was not
    /// given, so the message does not blame another library alone.
    public static func noneReadable(selected: Int, limited: Bool) -> PhotoCTLError {
        if limited {
            return .libraryMismatch(
                "Photos has \(selected) item(s) selected, and PhotoCTL can read none of them. "
                    + "Its Photos access is limited, so they may be outside the photos it was given. "
                    + "Photos may also have a library open other than the System Photo Library."
            )
        }
        return .libraryMismatch(
            "Photos has \(selected) item(s) selected, and none is in the library PhotoCTL reads. "
                + "Photos may have a library open other than the System Photo Library."
        )
    }
}

/// `selection [--cursor CURSOR] [--limit N]`. Without either flag it is the
/// one answer `selection` has always given.
public struct SelectionQuery: Sendable, Equatable {
    /// Selected items per page, counting the ones in `notInLibrary`.
    public var limit: Int
    /// `PageCursor.start`, or a page's `nextCursor`. Nil reads without paging.
    public var cursor: String?

    public init(limit: Int = SelectionPayload.maxItems, cursor: String? = nil) {
        self.limit = limit
        self.cursor = cursor
    }
}

/// Resolves the identifiers Photos reports as selected. `LivePhotoLibrary`
/// and the test fake both read through here.
public enum Selection {
    static let verb = "selection"
    /// Seconds kept back from the deadline so a page can still be answered.
    static let answerReserve: TimeInterval = 3

    /// `resolve` returns the row for an identifier, or nil when the library
    /// does not hold it. `exists` answers the same question without a row.
    public static func read(
        _ identifiers: [String],
        query: SelectionQuery,
        limited: Bool,
        library: () -> String,
        outOfTime: () -> Bool = Selection.nearDeadline,
        exists: (String) -> Bool,
        resolve: (String) throws -> AssetRow?
    ) throws -> SelectionPayload {
        var rows: [AssetRow] = []
        var missing: [String] = []
        func take(_ identifier: String) throws {
            try HostDeadline.check()
            if let row = try resolve(identifier) {
                rows.append(row)
            } else {
                missing.append(identifier)
            }
        }
        let none = SelectionPayload.noneReadable(selected: identifiers.count, limited: limited)

        guard let token = query.cursor else {
            for identifier in identifiers {
                if rows.count >= SelectionPayload.maxItems { break }
                try take(identifier)
            }
            if !identifiers.isEmpty, rows.isEmpty { throw none }
            return SelectionPayload(
                items: rows,
                selected: identifiers.count,
                notInLibrary: missing,
                truncated: rows.count + missing.count < identifiers.count
            )
        }

        // A position in the list means the same item only while the list is
        // the same, in the same order. Any change makes the cursor stale.
        let fingerprint = PageCursor.hash(identifiers.joined(separator: "\u{1F}"))
        let anchor = library()
        var start = 0
        if token != PageCursor.start {
            let cursor = try PageCursor.decode(token)
            try cursor.check(verb: verb, fingerprint: cursor.fingerprint, library: anchor)
            guard cursor.fingerprint == fingerprint else {
                throw PhotoCTLError.staleCursor("The selection in Photos changed since the first page.")
            }
            start = min(cursor.position.consumed, identifiers.count)
        }

        var end = start
        var stop = PageStop.end
        while end < identifiers.count {
            if end - start >= query.limit {
                stop = .limit
                break
            }
            // The first item is always read, so every page moves on.
            if end > start, outOfTime() {
                stop = .time
                break
            }
            try take(identifiers[end])
            end += 1
        }

        // One page without a readable item says nothing about the others, so
        // the first page looks past itself before it calls this a mismatch.
        // A later page exists only because that look found something.
        if start == 0, !identifiers.isEmpty, rows.isEmpty {
            var readable = false
            for identifier in identifiers[end...] {
                try HostDeadline.check()
                if exists(identifier) {
                    readable = true
                    break
                }
            }
            if !readable { throw none }
        }

        let next = stop == .end ? nil : try PageCursor(
            verb: verb,
            fingerprint: fingerprint,
            library: anchor,
            position: PagePosition(region: .undated, consumed: end),
            window: [nil, nil, nil, nil]
        ).encoded()
        return SelectionPayload(
            items: rows,
            selected: identifiers.count,
            notInLibrary: missing,
            truncated: next != nil,
            nextCursor: next,
            coverage: PageCoverage(scanned: end - start, stoppedBy: stop.rawValue, complete: next == nil)
        )
    }

    public static func nearDeadline() -> Bool {
        guard let remaining = HostDeadline.remaining() else { return false }
        return remaining < answerReserve
    }
}
