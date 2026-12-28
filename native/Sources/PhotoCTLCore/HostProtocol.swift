import Foundation

public enum HostOperation: String, Sendable {
    case ping
    case status
    case permissionStatus
    case requestPermission
    case run
    /// Stream one resource of one asset into the file descriptor the client
    /// sent with the request. The host never opens a path of its own.
    case export
}

/// The permissions a client may ask the host to request.
public enum HostPermission: String, Sendable {
    case photos
    /// Apple Events to Photos, to read its selection.
    case automation
}

public struct HostRequest: Sendable, Equatable, Codable {
    public var protocolVersion: Int
    public var operation: String
    public var argv: [String]?
    public var permission: String?
    public var deadlineEpoch: Double?
    /// `export`: the asset, the resource role, and whether iCloud may be used.
    public var asset: String?
    public var resource: String?
    public var allowNetwork: Bool?

    public init(
        protocolVersion: Int = PhotoCTLInfo.protocolVersion,
        operation: String,
        argv: [String]? = nil,
        permission: String? = nil,
        deadlineEpoch: Double? = nil,
        asset: String? = nil,
        resource: String? = nil,
        allowNetwork: Bool? = nil
    ) {
        self.protocolVersion = protocolVersion
        self.operation = operation
        self.argv = argv
        self.permission = permission
        self.deadlineEpoch = deadlineEpoch
        self.asset = asset
        self.resource = resource
        self.allowNetwork = allowNetwork
    }

    public static func ping() -> HostRequest {
        HostRequest(operation: HostOperation.ping.rawValue)
    }

    public static func requestPermission(_ permission: String = "photos") -> HostRequest {
        HostRequest(operation: HostOperation.requestPermission.rawValue, permission: permission)
    }

    public static func run(_ argv: [String], timeout: TimeInterval = 120) -> HostRequest {
        HostRequest(
            operation: HostOperation.run.rawValue,
            argv: argv,
            deadlineEpoch: Date().timeIntervalSince1970 + timeout
        )
    }

    public func validate() throws {
        if protocolVersion != PhotoCTLInfo.protocolVersion {
            throw PhotoCTLError.protocolMismatch
        }
        guard let operation = HostOperation(rawValue: operation) else {
            throw PhotoCTLError.invalidArgument("operation", "unknown host operation")
        }
        let exportFields = asset != nil || resource != nil || allowNetwork != nil
        switch operation {
        case .ping, .status, .permissionStatus:
            if argv != nil || permission != nil || deadlineEpoch != nil || exportFields {
                throw PhotoCTLError.invalidArgument("request", "unexpected fields")
            }
        case .requestPermission:
            guard let permission, HostPermission(rawValue: permission) != nil, !exportFields else {
                throw PhotoCTLError.invalidArgument("permission", "expected photos or automation")
            }
        case .export:
            guard argv == nil, permission == nil else {
                throw PhotoCTLError.invalidArgument("request", "unexpected fields")
            }
            guard let asset, !asset.isEmpty, asset.utf8.count <= 512, !asset.contains("\0") else {
                throw PhotoCTLError.missingArgument("asset")
            }
            _ = try ExportRole.parse(resource ?? "")
        case .run:
            if exportFields {
                throw PhotoCTLError.invalidArgument("request", "unexpected fields")
            }
            guard let argv, !argv.isEmpty, argv.count <= 128 else {
                throw PhotoCTLError.invalidArgument("argv", "hosted argv must contain between 1 and 128 arguments")
            }
            if argv.contains(where: { $0.contains("\0") }) {
                throw PhotoCTLError.invalidArgument("argv", "NUL byte")
            }
            _ = try HostedInvocation.hostedArgv(from: argv)
        }
    }
}

/// Why a preview the caller asked for was not made. The command itself
/// still succeeded, so this rides beside its output instead of failing it.
public struct HostPreviewError: Sendable, Equatable, Codable {
    public var code: String
    public var message: String

    public init(_ error: PhotoCTLError) {
        code = error.code
        message = error.message
    }
}

public struct HostRunResult: Sendable, Equatable, Codable {
    public var status: String
    public var protocolVersion: Int
    public var dispatched: Bool
    public var indeterminate: Bool
    public var exitCode: Int
    public var stdoutBase64: String
    public var stderrBase64: String
    public var stderrRelayed: Bool
    public var previewBase64: String
    /// Set when a preview was asked for and could not be made. Absent from
    /// the frame otherwise, so older clients read the result unchanged.
    public var previewError: HostPreviewError?
    /// Ids of photos in the preview that look like one scene, a group each.
    public var previewSimilar: [[Int]]?
    /// By the id asked for: why a photo is missing from the preview, or what to
    /// know about how it is shown.
    public var previewNotes: [String: String]?

    public init(
        exitCode: Int,
        stdout: Data,
        stderr: Data,
        preview: Data? = nil,
        previewError: HostPreviewError? = nil,
        previewSimilar: [[Int]]? = nil,
        previewNotes: [String: String]? = nil
    ) {
        status = "completed"
        protocolVersion = PhotoCTLInfo.protocolVersion
        dispatched = true
        indeterminate = false
        self.exitCode = exitCode
        stdoutBase64 = stdout.base64EncodedString()
        stderrBase64 = stderr.base64EncodedString()
        stderrRelayed = false
        previewBase64 = preview?.base64EncodedString() ?? ""
        self.previewError = previewError
        self.previewSimilar = previewSimilar
        self.previewNotes = previewNotes
    }
}

public struct HostErrorResult: Sendable, Equatable, Codable {
    public var status: String
    public var protocolVersion: Int
    public var code: String
    public var message: String
    public var dispatched: Bool
    public var indeterminate: Bool

    public init(_ error: PhotoCTLError, dispatched: Bool = false, indeterminate: Bool = false) {
        status = "error"
        protocolVersion = PhotoCTLInfo.protocolVersion
        code = error.code
        message = error.message
        self.dispatched = dispatched
        self.indeterminate = indeterminate
    }
}

public enum HostFrame {
    public static let maxRequestBytes = 12 * 1024 * 1024
    public static let maxResponseBytes = 16 * 1024 * 1024

    public static func encode(_ object: some Encodable) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let body = try encoder.encode(object)
        if body.count > maxRequestBytes {
            throw PhotoCTLError.payloadTooLarge
        }
        var header = Data(count: 4)
        var length = UInt32(body.count).bigEndian
        header.replaceSubrange(0..<4, with: Data(bytes: &length, count: 4))
        return header + body
    }

    public static func encodeObject(_ object: [String: Any]) throws -> Data {
        let body = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
        if body.count > maxResponseBytes {
            throw PhotoCTLError.payloadTooLarge
        }
        var header = Data(count: 4)
        var length = UInt32(body.count).bigEndian
        header.replaceSubrange(0..<4, with: Data(bytes: &length, count: 4))
        return header + body
    }

    public static func decode(body: Data) throws -> [String: Any] {
        try JSONSupport.decodeObject(body)
    }

    public static func readUInt32(_ data: Data) -> UInt32 {
        var value: UInt32 = 0
        Swift.withUnsafeMutableBytes(of: &value) { dest in
            data.prefix(4).withUnsafeBytes { src in
                dest.copyBytes(from: src)
            }
        }
        return UInt32(bigEndian: value)
    }
}

public enum Paths {
    public static func socketPath(
        override: String? = ProcessInfo.processInfo.environment["PHOTOCTL_CAPABILITY_HOST_SOCKET"]
    ) -> URL {
        if let override, !override.isEmpty {
            return URL(fileURLWithPath: override)
        }
        return SupportPaths.directory().appendingPathComponent("capability-host.sock")
    }
}
