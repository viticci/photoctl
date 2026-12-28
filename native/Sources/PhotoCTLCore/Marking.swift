/// `mark`: photos collected in an album, for the user to go through. These few
/// and no others, so that nothing here can fill an album the user made.
public enum MarkAlbum: String, Sendable, Codable, CaseIterable {
    /// The user may want to delete these. PhotoCTL never does.
    case delete
    /// The best of a day or a trip.
    case best
    /// Good, but for something only a retouching app can take out.
    case retouch

    /// The album in Photos.
    public var title: String {
        switch self {
        case .delete: "To Delete"
        case .best: "Best Photos"
        case .retouch: "To Retouch"
        }
    }

    /// Photos in one request.
    public static let maxPhotos = 100

    public static func parse(_ raw: String) throws -> MarkAlbum {
        guard let album = MarkAlbum(rawValue: raw) else {
            throw PhotoCTLError.invalidArgument("mark", "expected \(allCases.map(\.rawValue).joined(separator: ", "))")
        }
        return album
    }
}

public struct MarkPayload: Sendable, Equatable, Codable {
    public var album: String
    /// In the album now, or no longer in it after an undo.
    public var ids: [Int]
    /// Not marked to delete: the user made these favorites.
    public var favorites: [Int]
    public var undone: Bool
    /// How many photos the album holds now.
    public var count: Int

    public init(_ album: MarkAlbum, ids: [Int], favorites: [Int] = [], undone: Bool, count: Int) {
        self.album = album.title
        self.ids = ids
        self.favorites = favorites
        self.undone = undone
        self.count = count
    }
}
