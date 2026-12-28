/// PhotoKit authorization mapped without importing Photos.
/// Raw values match PHAuthorizationStatus.
public enum PhotosAuthorization: String, Sendable, Codable, Equatable {
    case notDetermined
    case restricted
    case denied
    case authorized
    case limited
    case unknown

    /// PHAuthorizationStatus raw values: 0 notDetermined, 1 restricted, 2 denied, 3 authorized, 4 limited.
    public static func from(statusRawValue: Int) -> PhotosAuthorization {
        switch statusRawValue {
        case 0: return .notDetermined
        case 1: return .restricted
        case 2: return .denied
        case 3: return .authorized
        case 4: return .limited
        default: return .unknown
        }
    }

    public var allowsRead: Bool {
        self == .authorized || self == .limited
    }

    public var isLimited: Bool {
        self == .limited
    }

}

/// PhotoKit only exposes addOnly (1) and readWrite (2). Reading the library
/// requires readWrite; only `edit` and `mark` write, and only when the user turned editing on.
public enum PhotosAccessLevel: String, Sendable, Codable, Equatable {
    case addOnly
    case readWrite
    case unknown

    public static func from(levelRawValue: Int) -> PhotosAccessLevel {
        switch levelRawValue {
        case 1: return .addOnly
        case 2: return .readWrite
        default: return .unknown
        }
    }
}

public struct AuthorizationSnapshot: Sendable, Equatable, Codable {
    public var status: PhotosAuthorization
    public var accessLevel: PhotosAccessLevel
    public var limited: Bool
    public var canRead: Bool

    public init(status: PhotosAuthorization, accessLevel: PhotosAccessLevel = .readWrite) {
        self.status = status
        self.accessLevel = accessLevel
        self.limited = status.isLimited
        self.canRead = status.allowsRead
    }

    public static func from(statusRawValue: Int, accessLevelRawValue: Int = 2) -> AuthorizationSnapshot {
        AuthorizationSnapshot(
            status: PhotosAuthorization.from(statusRawValue: statusRawValue),
            accessLevel: PhotosAccessLevel.from(levelRawValue: accessLevelRawValue)
        )
    }
}
