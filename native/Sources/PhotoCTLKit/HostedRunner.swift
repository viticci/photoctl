import Foundation
import PhotoCTLCore

/// What one hosted command produced: the JSON payload for stdout, and the
/// scan report when the command was a walk that could stop early.
public struct HostedOutput: Sendable, Equatable {
    public var payload: Data
    public var scan: ScanReport?

    public init(payload: Data, scan: ScanReport? = nil) {
        self.payload = payload
        self.scan = scan
    }
}

/// Runs a hosted argv list against any `PhotoLibraryServing` backend.
public enum HostedRunner {
    public static func run(argv: [String], library: any PhotoLibraryServing) throws -> Data {
        try output(argv: argv, library: library).payload
    }

    public static func output(argv: [String], library: any PhotoLibraryServing) throws -> HostedOutput {
        let invocation = try HostedInvocation.parse(argv)
        return try execute(invocation, library: library)
    }

    public static func execute(_ invocation: HostedInvocation, library: any PhotoLibraryServing) throws -> HostedOutput {
        switch invocation.command {
        case .albums(let query):
            return HostedOutput(payload: try JSONCoding.encode(try library.albums(query)))
        case .folders(let query):
            return HostedOutput(payload: try JSONCoding.encode(try library.folders(query)))
        case .show(let token):
            return HostedOutput(payload: try JSONCoding.encode(try library.show(token: token)))
        case .recent(let query):
            return try assets(query, verb: "recent", iCloud: invocation.iCloud, library: library)
        case .search(let query):
            if let label = query.label { try VisionReader.requireKnownLabel(label) }
            return try assets(query, verb: "search", iCloud: invocation.iCloud, library: library)
        case .info(let token):
            return HostedOutput(payload: try JSONCoding.encode(try library.info(token: token)))
        case .resources(let token):
            return HostedOutput(payload: try JSONCoding.encode(try library.resources(token: token)))
        case .favorites(let query):
            return try assets(query, verb: "favorites", iCloud: invocation.iCloud, library: library)
        case .stats:
            return HostedOutput(payload: try JSONCoding.encode(try library.stats()))
        case .lookup(let tokens):
            return HostedOutput(payload: try JSONCoding.encode(try library.lookup(tokens: tokens)))
        case .duplicates(var query):
            query.allowNetwork = invocation.iCloud
            return HostedOutput(payload: try JSONCoding.encode(try library.duplicates(query)))
        case .selection(let query):
            return HostedOutput(payload: try JSONCoding.encode(try library.selection(query)))
        }
    }

    /// `recent`, `search`, and `favorites` are one walk with different
    /// filters, which the parser has already set. A cursor page is an
    /// object. An offset page stays a bare asset array, the documented
    /// shape; its scan report rides beside it and the host prints it on
    /// stderr.
    private static func assets(
        _ query: SearchQuery,
        verb: String,
        iCloud: Bool,
        library: any PhotoLibraryServing
    ) throws -> HostedOutput {
        var query = query
        query.allowNetwork = iCloud
        if query.asset.paged {
            return HostedOutput(payload: try JSONCoding.encode(try library.page(query, verb: verb)))
        }
        let result = try library.list(query)
        return HostedOutput(payload: try JSONCoding.encode(result.rows), scan: result.scan)
    }
}
