import Foundation

public enum AssetFilter {
    public static func matches(_ snapshot: AssetSnapshot, query: AssetQuery) -> Bool {
        if let expected = query.mediaType.photosRawValue {
            let raw: Int
            switch snapshot.row.mediaType {
            case "photo", "image": raw = 1
            case "video": raw = 2
            case "audio": raw = 3
            default: raw = 0
            }
            if raw != expected { return false }
        }
        if let favorite = query.favorite, snapshot.row.favorite != favorite { return false }
        if query.hiddenOnly {
            if !snapshot.row.hidden { return false }
        } else if snapshot.row.hidden {
            return false
        }
        if let availability = query.availability {
            switch availability {
            case .cloud: if !snapshot.row.inCloud { return false }
            case .local: if !snapshot.row.locallyAvailable { return false }
            }
        }
        if let subtype = query.subtype {
            let names = Set(snapshot.row.mediaSubtypes.map { $0.lowercased() })
            if names.isDisjoint(with: subtype.assetSubtypeNames.map { $0.lowercased() }) { return false }
        }
        if query.unedited, snapshot.row.hasAdjustments { return false }
        if let start = query.createdAfter {
            guard let created = snapshot.creationDate, created >= start else { return false }
        }
        if let end = query.createdBefore {
            guard let created = snapshot.creationDate, created <= end else { return false }
        }
        if let start = query.addedAfter {
            guard let added = snapshot.addedDate, added >= start else { return false }
        }
        if let end = query.addedBefore {
            guard let added = snapshot.addedDate, added <= end else { return false }
        }
        return true
    }

    /// The part of `matches` a PhotoKit fetch predicate applies before any
    /// asset is read: media type, dates, favorite, hidden. A fake source
    /// filters with this so its walk spends budget the way a live one does.
    public static func matchesPredicate(_ snapshot: AssetSnapshot, query: AssetQuery) -> Bool {
        var predicateOnly = query
        predicateOnly.availability = nil
        predicateOnly.subtype = nil
        predicateOnly.unedited = false
        return matches(snapshot, query: predicateOnly)
    }

    /// An exact keyword, without regard to case. False when the keywords
    /// were not read; the caller refuses the filter where they cannot be.
    public static func hasKeyword(_ snapshot: AssetSnapshot, _ keyword: String) -> Bool {
        keywords(snapshot.keywords, include: keyword)
    }

    public static func keywords(_ keywords: [String]?, include keyword: String) -> Bool {
        guard let keywords else { return false }
        let wanted = keyword.trimmingCharacters(in: .whitespacesAndNewlines)
        return keywords.contains { $0.compare(wanted, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame }
    }

    /// Free text against one asset: its filenames, and nothing else.
    ///
    /// Identity is not matched here. A query that names one asset — the stable
    /// id, a local identifier, a cloud identifier — is a `SearchToken` the
    /// caller resolves by exact lookup before the scan. Comparing those
    /// identifiers as substrings returned unrelated assets, because they are
    /// UUIDs, and reading the cloud identifier in order to compare it cost a
    /// PhotoKit round trip for every asset scanned.
    ///
    /// Album titles are not matched here either. A snapshot cannot carry its
    /// album titles without one collection fetch per asset, so a browse leaves
    /// them empty; testing them here silently dropped every asset the caller
    /// had just collected from a matching album. The caller matches an album
    /// title once, per album, and takes that album's assets as they are.
    ///
    /// On macOS 27 the caption and keywords Photos stores are text too, and
    /// a browse that reads them passes them in the snapshot.
    public static func matchesSearch(_ snapshot: AssetSnapshot, text: String) -> Bool {
        let query = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if query.isEmpty { return true }
        if snapshot.resourceFilenames.contains(where: { SearchText.contains($0, query: query) }) { return true }
        if let caption = snapshot.caption, SearchText.contains(caption, query: query) { return true }
        if let keywords = snapshot.keywords, keywords.contains(where: { SearchText.contains($0, query: query) }) {
            return true
        }
        guard let filename = snapshot.row.originalFilename else { return false }
        return SearchText.contains(filename, query: query)
    }

    /// The date `sort` orders by.
    public static func sortDate(_ snapshot: AssetSnapshot, by sort: AssetSort) -> Date? {
        switch sort {
        case .date: return snapshot.creationDate
        case .modified: return snapshot.modificationDate
        case .added: return snapshot.addedDate
        }
    }
}
