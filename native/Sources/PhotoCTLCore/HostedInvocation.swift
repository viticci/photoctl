import Foundation

public enum HostedCommand: Sendable, Equatable {
    case albums(AlbumListQuery)
    case folders(FolderQuery)
    case show(String)
    case recent(SearchQuery)
    case search(SearchQuery)
    case info(String)
    case resources(String)
    case favorites(SearchQuery)
    case stats
    case lookup([String])
    case duplicates(DuplicateQuery)
    case selection(SelectionQuery)
}

public struct HostedInvocation: Sendable, Equatable {
    public var command: HostedCommand
    public var json: Bool
    public var images: Bool
    public var imageWidth: Int
    public var iCloud: Bool

    public static let defaultImageWidth = 2048

    public init(
        command: HostedCommand,
        json: Bool = false,
        images: Bool = false,
        imageWidth: Int = HostedInvocation.defaultImageWidth,
        iCloud: Bool = false
    ) {
        self.command = command
        self.json = json
        self.images = images
        self.imageWidth = imageWidth
        self.iCloud = iCloud
    }

    public var wantsPreview: Bool { images && !json }

    public static func parse(_ arguments: [String]) throws -> HostedInvocation {
        var json = false
        var images = false
        var imageWidth = defaultImageWidth
        var iCloud = false
        var rest: [String] = []
        // Everything past the first `--` is the caller's own text: a
        // filename or an album title that starts with a dash is text,
        // not a flag this parser gets to read.
        var scanned = arguments
        var literals: [String] = []
        if let separator = arguments.firstIndex(of: "--") {
            scanned = Array(arguments[..<separator])
            literals = Array(arguments[arguments.index(after: separator)...])
        }
        scanned = splittingAttachedValues(scanned)
        var index = 0
        while index < scanned.count {
            let item = scanned[index]
            switch item {
            case "--json", "--format=json":
                json = true
            case "--format":
                guard index + 1 < scanned.count else { throw PhotoCTLError.missingArgument("--format") }
                index += 1
                guard scanned[index] == "json" else {
                    throw PhotoCTLError.invalidArgument("format", "expected json")
                }
                json = true
            case "--no-color":
                // The client colours its own output; accepted so an argv
                // that still carries it is not refused.
                break
            case "--images":
                images = true
            case "--image-width":
                guard index + 1 < scanned.count else { throw PhotoCTLError.missingArgument("--image-width") }
                index += 1
                imageWidth = try parseImageWidth(scanned[index])
            case "--image-mode":
                // The client's renderer reads this; the host only skips it.
                guard index + 1 < scanned.count else { throw PhotoCTLError.missingArgument("--image-mode") }
                index += 1
            case "--icloud":
                iCloud = true
            case "--help", "-h", "--version", "-V":
                throw PhotoCTLError.unknownCommand(item)
            default:
                rest.append(item)
                // A value flag owns the next word whatever it looks like:
                // an album can be titled "--json".
                if valueFlagNames.contains(item), index + 1 < scanned.count {
                    index += 1
                    rest.append(scanned[index])
                }
            }
            index += 1
        }

        guard let name = rest.first else {
            throw PhotoCTLError.missingArgument("command")
        }
        let args = Array(rest.dropFirst())
        if CapabilityPolicy.writeCommands.contains(name) {
            throw PhotoCTLError.refusedWrite
        }
        let command = try parseCommand(name, args: args, literals: literals)
        return HostedInvocation(
            command: command,
            json: json,
            images: images,
            imageWidth: imageWidth,
            iCloud: iCloud
        )
    }

    /// Every flag, on any hosted command, that takes a value.
    static let valueFlagNames: Set<String> = [
        "--format", "--image-width", "--image-mode",
        "--kind", "--type", "--limit", "--offset", "--since", "--until", "--days",
        "--album", "--album-id", "--near", "--radius", "--radius-km", "--subtype", "--sort",
        "--id", "--folder-id", "--name", "--folder",
        "--cursor", "--added-since", "--added-until", "--keyword", "--text-in-image", "--label",
    ]

    /// `--limit=5` is the same request as `--limit 5`. The client's parser
    /// takes both spellings and forwards the words as typed, so this one
    /// splits the attached form before it reads anything. Only a known
    /// value flag is split; anything else is left for the parser to refuse
    /// by its own name.
    static func splittingAttachedValues(_ tokens: [String]) -> [String] {
        var result: [String] = []
        result.reserveCapacity(tokens.count)
        for token in tokens {
            if token.hasPrefix("--"), let equals = token.firstIndex(of: "=") {
                let name = String(token[..<equals])
                if valueFlagNames.contains(name) {
                    result.append(name)
                    result.append(String(token[token.index(after: equals)...]))
                    continue
                }
            }
            result.append(token)
        }
        return result
    }

    public static func hostedArgv(from arguments: [String]) throws -> [String] {
        _ = try parse(arguments)
        if arguments.count > 128 {
            throw PhotoCTLError.payloadTooLarge
        }
        if arguments.joined().utf8.count > 48 * 1024 {
            throw PhotoCTLError.payloadTooLarge
        }
        return arguments
    }

    private static func parseCommand(
        _ name: String,
        args: [String],
        literals: [String]
    ) throws -> HostedCommand {
        switch name {
        case "albums":
            try rejectLiterals(literals)
            return .albums(try parseAlbums(args))
        case "folders":
            return .folders(try parseFolders(args, literals: literals))
        case "show":
            return .show(try requireToken(args, literals: literals, name: "id"))
        case "recent":
            return .recent(try parseSearch(args, literals: literals, allowSearchText: false))
        case "search":
            return .search(try parseSearch(args, literals: literals, allowSearchText: true))
        case "info":
            return .info(try requireToken(args, literals: literals, name: "id"))
        case "resources":
            return .resources(try requireToken(args, literals: literals, name: "id"))
        case "favorites":
            var query = try parseSearch(args, literals: literals, allowSearchText: false)
            if query.asset.favorite == false {
                throw PhotoCTLError.invalidArgument(
                    "favorite",
                    "favorites already implies favorite assets"
                )
            }
            query.asset.favorite = true
            return .favorites(query)
        case "stats":
            try rejectUnknown(args)
            try rejectLiterals(literals)
            return .stats
        case "lookup":
            return .lookup(try parseLookup(args, literals: literals))
        case "duplicates":
            try rejectLiterals(literals)
            return .duplicates(try parseDuplicates(args))
        case "selection":
            try rejectLiterals(literals)
            return .selection(try parseSelection(args))
        default:
            throw PhotoCTLError.unknownCommand(name)
        }
    }

    private static func parseAlbums(_ args: [String]) throws -> AlbumListQuery {
        var query = AlbumListQuery()
        var index = 0
        while index < args.count {
            let item = args[index]
            if item == "--kind" || item == "--type" {
                guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
                query.type = try AlbumTypeFilter.parse(args[index + 1])
                index += 2
                continue
            }
            if item == "--limit" {
                guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
                query.limit = try parseCatalogLimit(args[index + 1])
                index += 2
                continue
            }
            if item == "--offset" {
                guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
                guard let parsed = Int(args[index + 1]), parsed >= 0, parsed <= 10_000 else {
                    throw PhotoCTLError.invalidArgument("offset", "expected 0...10000")
                }
                query.offset = parsed
                index += 2
                continue
            }
            throw PhotoCTLError.unexpectedArgument(item)
        }
        return query
    }

    private static func parseFolders(_ args: [String], literals: [String]) throws -> FolderQuery {
        var query = FolderQuery()
        var index = 0
        while index < args.count {
            let item = args[index]
            if item == "--id" || item == "--folder-id" {
                guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
                if query.parent != nil {
                    throw PhotoCTLError.invalidArgument("folder", "use one folder selector")
                }
                query.parent = .identifier(args[index + 1])
                index += 2
                continue
            }
            if item == "--name" || item == "--folder" {
                guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
                if query.parent != nil {
                    throw PhotoCTLError.invalidArgument("folder", "use one folder selector")
                }
                query.parent = .name(args[index + 1])
                index += 2
                continue
            }
            if item == "--limit" {
                guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
                query.limit = try parseCatalogLimit(args[index + 1])
                index += 2
                continue
            }
            if item.hasPrefix("-") {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            if query.parent != nil {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            query.parent = folderSelector(item)
            index += 1
        }
        for item in literals {
            if query.parent != nil {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            query.parent = folderSelector(item)
        }
        return query
    }

    private static func folderSelector(_ item: String) -> AlbumSelector {
        if Int(item) != nil || PhotoKitIdentifiers.looksLikeLocalIdentifier(item) {
            return .identifier(item)
        }
        return .name(item)
    }

    private static func parseSearch(
        _ args: [String],
        literals: [String],
        allowSearchText: Bool
    ) throws -> SearchQuery {
        var query = SearchQuery()
        var searchParts: [String] = []
        var radiusGiven = false
        var index = 0
        var valueFlags: Set<String> = [
            "--type", "--limit", "--offset", "--since", "--until", "--days",
            "--album", "--album-id", "--near", "--radius", "--radius-km",
            "--subtype", "--sort", "--cursor", "--added-since", "--added-until",
        ]
        if allowSearchText {
            valueFlags.formUnion(["--keyword", "--text-in-image", "--label"])
        }
        let bareFlags: Set<String> = [
            "--favorite", "--favorites", "--no-favorite", "--no-favorites",
            "--hidden", "--include-hidden", "--in-cloud", "--local",
        ]
        // Keyed by what a flag sets, the last value winning, the way the
        // query itself is built: `--sort modified --sort date` must not
        // fingerprint as `--sort modified`.
        var fingerprint: [String: String] = [:]
        while index < args.count {
            let item = args[index]
            if valueFlags.contains(item) {
                guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
                try applyValueFlag(item, value: args[index + 1], to: &query)
                if item == "--radius" || item == "--radius-km" { radiusGiven = true }
                if !pagingFlags.contains(item) {
                    fingerprint[canonicalFlag(item)] = fingerprintEntry(item, value: args[index + 1])
                }
                index += 2
                continue
            }
            if bareFlags.contains(item) {
                try applyBareFlag(item, to: &query)
                fingerprint[fingerprintKey(item)] = canonicalFlag(item)
                index += 1
                continue
            }
            if item.hasPrefix("-") {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            if allowSearchText {
                searchParts.append(item)
                index += 1
                continue
            }
            throw PhotoCTLError.unexpectedArgument(item)
        }
        for item in literals {
            guard allowSearchText else { throw PhotoCTLError.unexpectedArgument(item) }
            searchParts.append(item)
        }
        if allowSearchText {
            let text = searchParts.joined(separator: " ").trimmingCharacters(in: .whitespacesAndNewlines)
            query.text = text.isEmpty ? nil : text
            if let text = query.text { fingerprint["text"] = "text=\(text)" }
        }
        try refuseDaysWithDates(Set(fingerprint.keys))
        query.fingerprint = fingerprint.values.sorted().joined(separator: "\u{1F}")
        try validate(query, radiusGiven: radiusGiven)
        return query
    }

    /// Flags that choose a page, not what is on it. A cursor stays valid
    /// when only these change.
    private static let pagingFlags: Set<String> = ["--limit", "--offset", "--cursor"]

    /// How a value flag enters the query fingerprint: nil for a default,
    /// which is the same query as leaving the flag out, and one spelling for
    /// values with several (`--type image` is `--type photo`).
    private static func fingerprintEntry(_ flag: String, value: String) -> String? {
        switch flag {
        case "--type":
            guard let type = try? MediaTypeFilter.parse(value), type != .all else { return nil }
            return "--type=\(type.rawValue)"
        case "--sort":
            guard let sort = try? AssetSort.parse(value), sort != .date else { return nil }
            return "--sort=\(sort.rawValue)"
        case "--subtype":
            return (try? MediaSubtypeFilter.parse(value)).map { "--subtype=\($0.rawValue)" }
        default:
            return "\(canonicalFlag(flag))=\(value)"
        }
    }

    /// Bare flags that set the same field share a key, so the later one
    /// replaces the earlier, as it does in the query.
    private static func fingerprintKey(_ flag: String) -> String {
        switch canonicalFlag(flag) {
        case "--favorite", "--no-favorite": return "favorite"
        case "--in-cloud", "--local": return "availability"
        default: return canonicalFlag(flag)
        }
    }

    /// One spelling per flag, so `--favorites` and `--favorite` make the
    /// same query.
    private static func canonicalFlag(_ flag: String) -> String {
        switch flag {
        case "--favorites": return "--favorite"
        case "--no-favorites": return "--no-favorite"
        case "--include-hidden": return "--hidden"
        case "--radius": return "--radius-km"
        default: return flag
        }
    }

    private static func applyValueFlag(_ name: String, value: String, to query: inout SearchQuery) throws {
        switch name {
        case "--type":
            query.asset.mediaType = try MediaTypeFilter.parse(value)
        case "--limit":
            query.asset.limit = try parseLimit(value)
        case "--offset":
            guard let parsed = Int(value), parsed >= 0, parsed < AssetQuery.maxLimit else {
                throw PhotoCTLError.invalidArgument("offset", "expected 0...\(AssetQuery.maxLimit - 1)")
            }
            query.asset.offset = parsed
        case "--since":
            query.asset.createdAfter = try DateParser.parse(value, bound: .start)
        case "--until":
            query.asset.createdBefore = try DateParser.parse(value, bound: .end)
        case "--days":
            guard let days = Int(value) else {
                throw PhotoCTLError.invalidArgument("days", "expected an integer")
            }
            let range = try DateParser.rangeFromDays(days)
            query.asset.createdAfter = range.0
            query.asset.createdBefore = range.1
        case "--album", "--album-id":
            if query.album != nil {
                throw PhotoCTLError.invalidArgument("album", "use --album or --album-id, not both")
            }
            query.album = name == "--album" ? .name(value) : .identifier(value)
        case "--near":
            query.near = try Coordinate.parse(value)
        case "--radius", "--radius-km":
            guard let parsed = Double(value), parsed >= 0.001, parsed <= 1000 else {
                throw PhotoCTLError.invalidArgument("radius-km", "expected 0.001...1000")
            }
            query.radiusKilometers = parsed
        case "--subtype":
            query.asset.subtype = try MediaSubtypeFilter.parse(value)
        case "--sort":
            query.asset.sort = try AssetSort.parse(value)
        case "--cursor":
            query.asset.cursor = try parseCursor(value)
        case "--added-since":
            query.asset.addedAfter = try DateParser.parse(value, bound: .start)
        case "--added-until":
            query.asset.addedBefore = try DateParser.parse(value, bound: .end)
        case "--keyword":
            query.keyword = try nonEmpty(value, name: "keyword")
        case "--text-in-image":
            query.textInImage = try nonEmpty(value, name: "text-in-image")
        case "--label":
            query.label = try nonEmpty(value, name: "label")
        default:
            throw PhotoCTLError.unexpectedArgument(name)
        }
    }

    private static func parseLimit(_ value: String) throws -> Int {
        guard let parsed = Int(value), parsed >= 1, parsed <= AssetQuery.maxLimit else {
            throw PhotoCTLError.invalidArgument("limit", "expected 1...\(AssetQuery.maxLimit)")
        }
        return parsed
    }

    private static func parseCursor(_ value: String) throws -> String {
        let token = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty, token.utf8.count <= 40 * 1024 else {
            throw PhotoCTLError.invalidArgument("cursor", "expected start or a nextCursor")
        }
        return token
    }

    /// `selection` has no other way to page, so `--limit` alone asks for
    /// the first page.
    private static func parseSelection(_ args: [String]) throws -> SelectionQuery {
        var query = SelectionQuery()
        var index = 0
        while index < args.count {
            let item = args[index]
            guard item == "--limit" || item == "--cursor" else { throw PhotoCTLError.unexpectedArgument(item) }
            guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
            if item == "--limit" {
                query.limit = try parseLimit(args[index + 1])
                query.cursor = query.cursor ?? PageCursor.start
            } else {
                query.cursor = try parseCursor(args[index + 1])
            }
            index += 2
        }
        return query
    }

    private static func nonEmpty(_ value: String, name: String) throws -> String {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.count <= 512 else {
            throw PhotoCTLError.invalidArgument(name, "expected 1...512 characters")
        }
        return trimmed
    }

    private static func applyBareFlag(_ name: String, to query: inout SearchQuery) throws {
        switch name {
        case "--favorite", "--favorites":
            query.asset.favorite = true
        case "--no-favorite", "--no-favorites":
            query.asset.favorite = false
        case "--hidden", "--include-hidden":
            query.asset.hiddenOnly = true
        case "--in-cloud":
            query.asset.availability = .cloud
        case "--local":
            query.asset.availability = .local
        default:
            throw PhotoCTLError.unexpectedArgument(name)
        }
    }

    private static func validate(_ query: SearchQuery, radiusGiven: Bool) throws {
        // Asked whether a radius was given, not whether it differs from the
        // default: `--radius-km 1` without `--near` was accepted and ignored
        // while `--radius-km 2` was refused.
        if radiusGiven, query.near == nil {
            throw PhotoCTLError.invalidArgument("radius-km", "--radius-km requires --near")
        }
        // A range that ends before it starts matches nothing, and an empty
        // list reads as "no photos then", not as a typo in the dates.
        if let start = query.asset.createdAfter, let end = query.asset.createdBefore, start > end {
            throw PhotoCTLError.invalidArgument("date range", "--since is after --until")
        }
        if let start = query.asset.addedAfter, let end = query.asset.addedBefore, start > end {
            throw PhotoCTLError.invalidArgument("date range", "--added-since is after --added-until")
        }
        // A cursor already says where the page starts. An offset on top of
        // it would skip rows nobody could account for.
        if query.asset.cursor != nil, query.asset.offset > 0 {
            throw PhotoCTLError.invalidArgument("cursor", "use --cursor or --offset, not both")
        }
    }

    private static func parseLookup(_ args: [String], literals: [String]) throws -> [String] {
        var tokens: [String] = []
        for item in args {
            if item.hasPrefix("-") {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            tokens.append(item)
        }
        tokens += literals
        guard !tokens.isEmpty else { throw PhotoCTLError.missingArgument("id") }
        guard tokens.count <= Lookup.maxIDs else {
            throw PhotoCTLError.invalidArgument("id", "expected at most \(Lookup.maxIDs) ids per lookup")
        }
        return tokens
    }

    /// `--days` sets both ends of the range, so the later of the two would
    /// silently replace the other.
    private static func refuseDaysWithDates(_ flags: Set<String>) throws {
        if flags.contains("--days"), !flags.isDisjoint(with: ["--since", "--until"]) {
            throw PhotoCTLError.invalidArgument("days", "use --days, or --since and --until, not both")
        }
    }

    private static func parseDuplicates(_ args: [String]) throws -> DuplicateQuery {
        var query = DuplicateQuery()
        var given: Set<String> = []
        var index = 0
        while index < args.count {
            let item = args[index]
            if item == "--verify" {
                query.verify = true
                index += 1
                continue
            }
            guard ["--type", "--since", "--until", "--days", "--album", "--album-id", "--limit", "--offset"].contains(item) else {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            guard index + 1 < args.count else { throw PhotoCTLError.missingArgument(item) }
            let value = args[index + 1]
            switch item {
            case "--type":
                query.mediaType = try MediaTypeFilter.parse(value)
            case "--since":
                query.createdAfter = try DateParser.parse(value, bound: .start)
            case "--until":
                query.createdBefore = try DateParser.parse(value, bound: .end)
            case "--days":
                guard let days = Int(value) else {
                    throw PhotoCTLError.invalidArgument("days", "expected an integer")
                }
                let range = try DateParser.rangeFromDays(days)
                query.createdAfter = range.0
                query.createdBefore = range.1
            case "--album", "--album-id":
                if query.album != nil {
                    throw PhotoCTLError.invalidArgument("album", "use --album or --album-id, not both")
                }
                query.album = item == "--album" ? .name(value) : .identifier(value)
            case "--limit":
                guard let parsed = Int(value), parsed >= 1, parsed <= DuplicateQuery.maxLimit else {
                    throw PhotoCTLError.invalidArgument("limit", "expected 1...\(DuplicateQuery.maxLimit)")
                }
                query.limit = parsed
            default:
                guard let parsed = Int(value), parsed >= 0, parsed <= 1_000_000 else {
                    throw PhotoCTLError.invalidArgument("offset", "expected 0...1000000")
                }
                query.offset = parsed
            }
            given.insert(item)
            index += 2
        }
        try refuseDaysWithDates(given)
        if let start = query.createdAfter, let end = query.createdBefore, start > end {
            throw PhotoCTLError.invalidArgument("date range", "--since is after --until")
        }
        return query
    }

    private static func requireToken(
        _ args: [String],
        literals: [String],
        name: String
    ) throws -> String {
        var token: String?
        for item in args {
            if item.hasPrefix("-") {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            if token != nil {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            token = item
        }
        for item in literals {
            if token != nil {
                throw PhotoCTLError.unexpectedArgument(item)
            }
            token = item
        }
        guard let token else { throw PhotoCTLError.missingArgument(name) }
        return token
    }

    private static func rejectUnknown(_ args: [String]) throws {
        if let first = args.first {
            throw PhotoCTLError.unexpectedArgument(first)
        }
    }

    /// A verb with no positional of its own cannot take text after `--`.
    private static func rejectLiterals(_ literals: [String]) throws {
        if let first = literals.first {
            throw PhotoCTLError.unexpectedArgument(first)
        }
    }

    private static func parseCatalogLimit(_ raw: String) throws -> Int {
        guard let parsed = Int(raw), parsed >= 1, parsed <= 10_000 else {
            throw PhotoCTLError.invalidArgument("limit", "expected 1...10000")
        }
        return parsed
    }

    private static func parseImageWidth(_ raw: String) throws -> Int {
        guard let parsed = Int(raw), parsed >= 1, parsed <= defaultImageWidth else {
            throw PhotoCTLError.invalidArgument("image-width", "expected 1...\(defaultImageWidth)")
        }
        return parsed
    }
}
