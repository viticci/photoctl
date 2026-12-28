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
    /// Preview, save, or undo an in-place edit of one photo.
    case edit
    /// Put photos in one of the albums of `MarkAlbum`, or take them out.
    case mark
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
    /// `edit`: what to do, the sliders to change, the preview's size,
    /// and the middle of the part to show at full resolution.
    public var action: String?
    public var settings: [String: Double]?
    public var fresh: Bool?
    public var width: Int?
    public var zoom: [Double]?
    /// `edit`: changes to layers, the draft to start from, and what to show.
    public var layers: [LayerChange]?
    public var draft: String?
    public var highlight: String?
    public var uncropped: Bool?
    public var compare: Bool?
    /// `edit`: a box the crop has to hold, and a point that should be white or gray.
    public var cropTo: [Double]?
    public var neutral: [Double]?
    /// `mark`: which album, the photos, and whether to take them out again.
    public var mark: String?
    public var assets: [String]?
    public var undo: Bool?

    public init(
        protocolVersion: Int = PhotoCTLInfo.protocolVersion,
        operation: String,
        argv: [String]? = nil,
        permission: String? = nil,
        deadlineEpoch: Double? = nil,
        asset: String? = nil,
        resource: String? = nil,
        allowNetwork: Bool? = nil,
        action: String? = nil,
        settings: [String: Double]? = nil,
        fresh: Bool? = nil,
        width: Int? = nil,
        zoom: [Double]? = nil,
        layers: [LayerChange]? = nil,
        draft: String? = nil,
        highlight: String? = nil,
        uncropped: Bool? = nil,
        compare: Bool? = nil,
        cropTo: [Double]? = nil,
        neutral: [Double]? = nil,
        mark: String? = nil,
        assets: [String]? = nil,
        undo: Bool? = nil
    ) {
        self.protocolVersion = protocolVersion
        self.operation = operation
        self.argv = argv
        self.permission = permission
        self.deadlineEpoch = deadlineEpoch
        self.asset = asset
        self.resource = resource
        self.allowNetwork = allowNetwork
        self.action = action
        self.settings = settings
        self.fresh = fresh
        self.width = width
        self.zoom = zoom
        self.layers = layers
        self.draft = draft
        self.highlight = highlight
        self.uncropped = uncropped
        self.compare = compare
        self.cropTo = cropTo
        self.neutral = neutral
        self.mark = mark
        self.assets = assets
        self.undo = undo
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
        let editFields = action != nil || settings != nil || fresh != nil || width != nil || zoom != nil
            || layers != nil || draft != nil || highlight != nil || uncropped != nil || compare != nil || cropTo != nil || neutral != nil
        if operation != .edit && editFields || operation != .mark && (mark != nil || assets != nil || undo != nil) {
            throw PhotoCTLError.invalidArgument("request", "unexpected fields")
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
        case .edit:
            guard argv == nil, permission == nil, resource == nil else {
                throw PhotoCTLError.invalidArgument("request", "unexpected fields")
            }
            guard let asset, !asset.isEmpty, asset.utf8.count <= 512, !asset.contains("\0") else {
                throw PhotoCTLError.missingArgument("asset")
            }
            _ = try editCommand()
        case .mark:
            guard argv == nil, permission == nil, !exportFields else {
                throw PhotoCTLError.invalidArgument("request", "unexpected fields")
            }
            _ = try MarkAlbum.parse(mark ?? "")
            guard let assets, (1...MarkAlbum.maxPhotos).contains(assets.count),
                  assets.allSatisfy({ !$0.isEmpty && $0.utf8.count <= 512 && !$0.contains("\0") })
            else {
                throw PhotoCTLError.invalidArgument("assets", "expected 1 to \(MarkAlbum.maxPhotos) ids")
            }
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

extension HostRequest {
    /// The `edit` this request asks for, with every value checked.
    public func editCommand() throws -> EditCommand {
        let action = try EditAction.parse(action ?? "")
        let draws = action == .preview || action == .apply
        guard draws || (settings == nil && fresh == nil && layers == nil && draft == nil && cropTo == nil && neutral == nil) else {
            throw PhotoCTLError.invalidArgument("settings", "only preview and apply take them")
        }
        guard action == .preview || (zoom == nil && highlight == nil && uncropped == nil && compare == nil) else {
            throw PhotoCTLError.invalidArgument("zoom", "only preview takes zoom, highlight, uncropped, and compare")
        }
        guard compare != true || (zoom == nil && highlight == nil) else {
            throw PhotoCTLError.invalidArgument("compare", "it shows the whole photo, so it goes without zoom and highlight")
        }
        guard draft == nil || fresh != true else {
            throw PhotoCTLError.invalidArgument("draft", "a draft and a fresh start exclude each other")
        }
        let width = width ?? 1024
        guard (64...2048).contains(width) else {
            throw PhotoCTLError.invalidArgument("width", "expected 64 to 2048")
        }
        _ = try EditSettings(settings ?? [:])
        if let cropTo {
            guard cropTo.count == 4, cropTo.allSatisfy({ (0...1).contains($0) }), cropTo[2] > 0, cropTo[3] > 0, cropTo[0] < 1, cropTo[1] < 1 else {
                throw PhotoCTLError.invalidArgument("cropTo", "expected x, y, width, height from 0 to 1, from the photo's top left")
            }
            guard ["cropScale", "cropX", "cropY"].allSatisfy({ settings?[$0] == nil }) else {
                throw PhotoCTLError.invalidArgument("cropTo", "it sets the size and place of the crop, so it goes without cropScale, cropX, and cropY")
            }
        }
        if let neutral {
            guard neutral.count == 2, neutral.allSatisfy({ (0...1).contains($0) }) else {
                throw PhotoCTLError.invalidArgument("neutral", "expected x, y from 0 to 1, from the photo's top left")
            }
            guard settings?["warmth"] == nil, settings?["tint"] == nil else {
                throw PhotoCTLError.invalidArgument("neutral", "it sets warmth and tint, so it goes without them")
            }
        }
        return EditCommand(
            action: action, changes: settings ?? [:], layers: layers ?? [], fresh: fresh ?? false, allowNetwork: allowNetwork ?? false,
            width: width, zoom: try zoom.map(PreviewZoom.init), draft: draft, highlight: highlight, uncropped: uncropped ?? false,
            compare: compare ?? false, cropTo: cropTo, neutral: neutral
        )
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

    public init(
        exitCode: Int,
        stdout: Data,
        stderr: Data,
        preview: Data? = nil,
        previewError: HostPreviewError? = nil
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
