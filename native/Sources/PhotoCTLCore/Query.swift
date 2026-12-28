import Foundation

public enum MediaTypeFilter: String, Sendable, Codable, Equatable {
    case all, photo, video, audio
    public var photosRawValue: Int? {
        switch self {
        case .all: return nil
        case .photo: return 1
        case .video: return 2
        case .audio: return 3
        }
    }
    public static func parse(_ raw: String) throws -> MediaTypeFilter {
        switch raw.lowercased() {
        case "all": return .all
        case "photo", "photos", "image", "images": return .photo
        case "video", "videos": return .video
        case "audio": return .audio
        default: throw PhotoCTLError.invalidArgument("type", "expected photo, video, audio, or all")
        }
    }
}

public enum AlbumTypeFilter: String, Sendable, Codable, Equatable {
    case user, smart, shared, all
    public static func parse(_ raw: String) throws -> AlbumTypeFilter {
        switch raw.lowercased() {
        case "user": return .user
        case "smart": return .smart
        case "shared": return .shared
        case "all": return .all
        default: throw PhotoCTLError.invalidArgument("type", "expected user, smart, shared, or all")
        }
    }
    public var includesUser: Bool { self == .user || self == .all }
    public var includesSmart: Bool { self == .smart || self == .all }
    public var includesShared: Bool { self == .shared || self == .all }
}

public struct AlbumListQuery: Sendable, Equatable {
    public var type: AlbumTypeFilter
    public var limit: Int?
    /// Albums skipped before the first row, so a list too long for one
    /// MCP result can be read in parts.
    public var offset: Int
    public init(type: AlbumTypeFilter = .all, limit: Int? = nil, offset: Int = 0) {
        self.type = type
        self.limit = limit
        self.offset = offset
    }
}

public struct FolderQuery: Sendable, Equatable {
    public var parent: AlbumSelector?
    public var limit: Int?
    public init(parent: AlbumSelector? = nil, limit: Int? = nil) {
        self.parent = parent
        self.limit = limit
    }
}

/// The order asset lists come back in, newest first either way.
///
/// `modified` is the date Photos last changed the asset, which an edit or a
/// new favorite moves forward. `added` is the date the asset joined the
/// library. PhotoKit publishes that only from macOS 26, so on an older Mac
/// `--sort added` is refused as unsupported instead of quietly meaning
/// `modified`, which is what it used to do.
public enum AssetSort: String, Sendable, Codable, Equatable {
    case date, modified, added
    public var photosKey: String {
        switch self {
        case .date: return "creationDate"
        case .modified: return "modificationDate"
        case .added: return "addedDate"
        }
    }
    public static func parse(_ raw: String) throws -> AssetSort {
        switch raw.lowercased() {
        case "date": return .date
        case "modified": return .modified
        case "added": return .added
        default: throw PhotoCTLError.invalidArgument("sort", "expected date, modified, or added")
        }
    }
}

public enum MediaSubtypeFilter: String, Sendable, Codable, Equatable {
    case screenshot, live, hdr, panorama, depth
    case sloMo = "slo-mo"
    case timelapse, cinematic, raw, spatial
    public var assetSubtypeNames: Set<String> {
        switch self {
        case .screenshot: return ["screenshot"]
        case .live: return ["live"]
        case .hdr: return ["hdr"]
        case .panorama: return ["panorama"]
        case .depth: return ["depth"]
        case .sloMo: return ["slo-mo"]
        case .timelapse: return ["timelapse"]
        case .cinematic: return ["cinematic"]
        case .raw: return ["raw", "RAW"]
        case .spatial: return ["spatial"]
        }
    }
    public static func parse(_ raw: String) throws -> MediaSubtypeFilter {
        switch raw.lowercased() {
        case "screenshot": return .screenshot
        case "live": return .live
        case "hdr": return .hdr
        case "panorama": return .panorama
        case "depth": return .depth
        case "slo-mo", "slomo", "slo_mo": return .sloMo
        case "timelapse": return .timelapse
        case "cinematic": return .cinematic
        case "raw": return .raw
        case "spatial": return .spatial
        default:
            throw PhotoCTLError.invalidArgument("subtype", "expected screenshot, live, hdr, panorama, depth, slo-mo, timelapse, cinematic, raw, or spatial")
        }
    }
}

public enum AvailabilityFilter: String, Sendable, Codable, Equatable {
    case cloud, local
}

public enum AlbumSelector: Sendable, Equatable {
    case name(String)
    case identifier(String)
}

public struct AssetQuery: Sendable, Equatable {
    public var mediaType: MediaTypeFilter
    public var favorite: Bool?
    public var hiddenOnly: Bool
    public var availability: AvailabilityFilter?
    public var subtype: MediaSubtypeFilter?
    /// Only assets nobody has edited, in Photos or another app.
    public var unedited = false
    public var sort: AssetSort
    public var limit: Int
    public var createdAfter: Date?
    public var createdBefore: Date?
    public var offset: Int
    /// When the asset joined the library. Needs macOS 26.
    public var addedAfter: Date?
    public var addedBefore: Date?
    /// `start` for a first page, or the `nextCursor` a page returned. Nil
    /// keeps the old offset paging inside the first `maxLimit` matches.
    public var cursor: String?
    public static let defaultLimit = 25
    public static let maxLimit = 500
    public static let maxScan = 2000
    public static let defaultRadiusKilometers = 1.0
    public init(mediaType: MediaTypeFilter = .all, favorite: Bool? = nil, hiddenOnly: Bool = false, availability: AvailabilityFilter? = nil, subtype: MediaSubtypeFilter? = nil, sort: AssetSort = .date, limit: Int = AssetQuery.defaultLimit, createdAfter: Date? = nil, createdBefore: Date? = nil, offset: Int = 0) {
        self.mediaType = mediaType
        self.favorite = favorite
        self.hiddenOnly = hiddenOnly
        self.availability = availability
        self.subtype = subtype
        self.sort = sort
        self.limit = limit
        self.createdAfter = createdAfter
        self.createdBefore = createdBefore
        self.offset = offset
    }
    public var includeHidden: Bool { hiddenOnly }
    public var usesPostFetchFilter: Bool { availability != nil || subtype != nil || unedited }
    public var usesAddedRange: Bool { addedAfter != nil || addedBefore != nil }
    /// True when the answer is a page of a resumable walk, not an offset
    /// into the first `maxLimit` matches.
    public var paged: Bool { cursor != nil }
}

public struct SearchQuery: Sendable, Equatable {
    public var asset: AssetQuery
    public var text: String?
    public var near: Coordinate?
    public var radiusKilometers: Double
    public var album: AlbumSelector?
    /// An exact keyword (macOS 27), matched without regard to case.
    public var keyword: String?
    /// Text Vision must read in the image, computed on this Mac.
    public var textInImage: String?
    /// A label Vision's classifier must give the image, computed on this Mac.
    public var label: String?
    /// The filters as typed, minus paging and output flags. A cursor carries
    /// it, so a cursor from one query is refused by another.
    public var fingerprint: String
    /// `--icloud`: Vision may download an original that is only in iCloud.
    public var allowNetwork = false
    public init(asset: AssetQuery = AssetQuery(), text: String? = nil, near: Coordinate? = nil, radiusKilometers: Double = AssetQuery.defaultRadiusKilometers, album: AlbumSelector? = nil, keyword: String? = nil, textInImage: String? = nil, label: String? = nil, fingerprint: String = "") {
        self.asset = asset
        self.text = text
        self.near = near
        self.radiusKilometers = radiusKilometers
        self.album = album
        self.keyword = keyword
        self.textInImage = textInImage
        self.label = label
        self.fingerprint = fingerprint
    }
    public var usesLocationFilter: Bool { near != nil }
    public var usesVision: Bool { textInImage != nil || label != nil }
    public var usesExtendedMetadata: Bool { keyword != nil || usesTextScan }
    public var usesTextScan: Bool { if let text, !text.isEmpty { return true }; return false }
}
