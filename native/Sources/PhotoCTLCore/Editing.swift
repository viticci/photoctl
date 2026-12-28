import CoreGraphics
import Foundation

/// What an edit does to a photo: named sliders, each a number. Zero, or a
/// missing name, leaves the photo as Photos develops it.
public struct EditSettings: Sendable, Equatable {
    public private(set) var values: [String: Double]

    /// Every slider and the numbers it takes. Exposure is in stops, straighten
    /// in degrees (positive turns the photo clockwise). The crop is a shape
    /// (width over height, 0 for the photo's own), how large it is next to the
    /// largest that fits, and its middle, in fractions of the straightened
    /// photo from its top left.
    public static let ranges: [String: ClosedRange<Double>] = [
        "exposure": -3...3,
        "brightness": -100...100,
        "contrast": -100...100,
        "highlights": -100...0,
        "shadows": -100...100,
        "blackPoint": 0...100,
        "warmth": -100...100,
        "tint": -100...100,
        "saturation": -100...100,
        "vibrance": -100...100,
        "clarity": 0...100,
        "sharpness": 0...100,
        "noiseReduction": 0...100,
        "straighten": -45...45,
        "cropAspect": 0...10,
        "cropScale": 0.05...1,
        "cropX": 0...1,
        "cropY": 0...1,
    ]
    public static let cropNames = ["cropAspect", "cropScale", "cropX", "cropY"]
    /// What leaves the photo as it is, where that is not 0.
    private static let unset = ["cropScale": 1, "cropX": 0.5, "cropY": 0.5]

    public init() { values = [:] }

    public init(_ raw: [String: Double]) throws {
        values = [:]
        self = try merging(raw)
    }

    /// These settings with `changes` on top. A slider set to 0 is dropped.
    public func merging(_ changes: [String: Double]) throws -> EditSettings {
        for (name, value) in changes.sorted(by: { $0.key < $1.key }) {
            guard let range = Self.ranges[name] else {
                throw PhotoCTLError.invalidArgument("setting", "\(name) is not a slider")
            }
            guard value.isFinite, range.contains(value), name != "cropAspect" || value == 0 || value >= 0.1 else {
                throw PhotoCTLError.invalidArgument(name, "expected \(Self.text(range.lowerBound)) to \(Self.text(range.upperBound))")
            }
        }
        var result = self
        for (name, value) in changes {
            result.values[name] = value == Self.unset[name] ?? 0 ? nil : value
        }
        if !result.crops {
            // The middle of the whole photo is nowhere else.
            (result.values["cropX"], result.values["cropY"]) = (nil, nil)
        }
        return result
    }

    /// Refuses changes that move a crop these settings do not have.
    func checkCrop(_ changes: [String: Double]) throws {
        guard !crops, changes["cropAspect"] == nil, changes["cropScale"] == nil, let name = ["cropX", "cropY"].first(where: { changes[$0] != nil }) else { return }
        throw PhotoCTLError.invalidArgument(name, "it moves a crop, and there is none yet; give cropAspect or cropScale too")
    }

    public subscript(name: String) -> Double { values[name] ?? 0 }
    public var isEmpty: Bool { values.isEmpty }

    private var crops: Bool { values["cropAspect"] != nil || values["cropScale"] != nil }

    /// Whether the edit shows less of the photo than there is.
    public var trims: Bool { crops || self["straighten"] != 0 }

    /// The part of `frame` the crop keeps, in whole pixels counted from the
    /// bottom left. Near an edge it moves inside, so it always has its shape.
    public func crop(in frame: CGRect) -> CGRect {
        guard crops else { return frame }
        let shape = values["cropAspect"] ?? frame.width / frame.height
        let width = min(frame.width, frame.height * shape) * (values["cropScale"] ?? 1)
        let size = CGSize(width: max(1, width.rounded()), height: max(1, min(frame.height, (width / shape).rounded())))
        let left = frame.width * (values["cropX"] ?? 0.5) - size.width / 2
        let bottom = frame.height * (1 - (values["cropY"] ?? 0.5)) - size.height / 2
        return CGRect(
            x: frame.minX + min(max(0, left.rounded()), frame.width - size.width),
            y: frame.minY + min(max(0, bottom.rounded()), frame.height - size.height),
            width: size.width, height: size.height
        )
    }

    private static func text(_ value: Double) -> String {
        value == value.rounded() ? String(Int(value)) : String(value)
    }
}

extension EditSettings: Codable {
    public init(from decoder: any Decoder) throws { try self.init([String: Double](from: decoder)) }
    public func encode(to encoder: any Encoder) throws { try values.encode(to: encoder) }
}

/// What PhotoCTL stores with a photo it edited: the edit now, and the ones
/// before it, newest last. The original stays in the library, so this is enough
/// to draw any of these versions again.
public struct EditRecord: Sendable, Equatable {
    /// Names PhotoCTL's edits in Photos. Any other name is someone else's edit.
    public static let formatIdentifier = "net.macstories.photoctl.edit"
    public static let formatVersion = "1"
    public static let maxHistory = 20

    public var version: EditVersion
    public var history: [EditVersion]
    /// Whether versions older than `history` were dropped to keep this short.
    /// The version before the oldest one is then not the original.
    public var trimmed: Bool

    public init(_ version: EditVersion, history: [EditVersion] = [], trimmed: Bool = false) {
        self.version = version
        self.history = history
        self.trimmed = trimmed
    }

    /// This record after `next` is applied, keeping today's version to go back to.
    public func advanced(to next: EditVersion) -> EditRecord {
        let all = history + [version]
        return EditRecord(next, history: Array(all.suffix(Self.maxHistory)), trimmed: trimmed || all.count > Self.maxHistory)
    }

    /// The version before this one, or nil when that is the original.
    public func previous() throws -> EditRecord? {
        guard let last = history.last else {
            guard !trimmed else {
                throw PhotoCTLError.editFailed("PhotoCTL no longer has the version before this one. Go back to the original instead, or change the edit.")
            }
            return nil
        }
        return EditRecord(last, history: Array(history.dropLast()), trimmed: trimmed)
    }

    /// A property list, because it holds the masks as they are.
    private struct Stored: Codable {
        var version: EditVersion
        var history: [EditVersion]
        var trimmed: Bool

        init(_ record: EditRecord) { (version, history, trimmed) = (record.version, record.history, record.trimmed) }

        init(from decoder: any Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            version = try values.decode(EditVersion.self, forKey: .version)
            history = try values.decode([EditVersion].self, forKey: .history)
            trimmed = try values.decodeIfPresent(Bool.self, forKey: .trimmed) ?? (history.count >= EditRecord.maxHistory)
        }

        enum CodingKeys: String, CodingKey { case version, history, trimmed, masks }

        func encode(to encoder: any Encoder) throws {
            var values = encoder.container(keyedBy: CodingKeys.self)
            try values.encode(version, forKey: .version)
            try values.encode(history, forKey: .history)
            try values.encode(trimmed, forKey: .trimmed)
            // Last: writing the layers is what fills it.
            try values.encode((encoder.userInfo[EditMasks.key] as? EditMasks)?.all ?? [:], forKey: .masks)
        }
    }

    private struct StoredMasks: Decodable { var masks: [String: Data] }

    /// Photos expects a short description of an edit, and syncs it. When this
    /// one grows past `maxBytes`, the oldest versions go first. Returns what is
    /// left with its data.
    public func encoded(maxBytes: Int = 1_000_000) throws -> (record: EditRecord, data: Data) {
        var record = self
        while true {
            let encoder = PropertyListEncoder()
            encoder.outputFormat = .binary
            encoder.userInfo[EditMasks.key] = EditMasks()
            let data = try encoder.encode(Stored(record))
            if data.count <= maxBytes { return (record, data) }
            guard !record.history.isEmpty else {
                throw PhotoCTLError.editFailed("This edit is too large to store with the photo. Use fewer layers, or simpler outlines.")
            }
            record.history.removeFirst()
            record.trimmed = true
        }
    }

    /// Nil when the data is not a record this version can read. It is then
    /// treated as someone else's edit, never guessed at.
    public static func decode(_ data: Data, formatIdentifier: String, formatVersion: String) -> EditRecord? {
        guard formatIdentifier == Self.formatIdentifier, formatVersion == Self.formatVersion,
              let table = try? PropertyListDecoder().decode(StoredMasks.self, from: data) else { return nil }
        let decoder = PropertyListDecoder()
        decoder.userInfo[EditMasks.key] = EditMasks(table.masks)
        guard let stored = try? decoder.decode(Stored.self, from: data),
              ([stored.version] + stored.history).allSatisfy(\.canBeDrawn)
        else { return nil }
        return EditRecord(stored.version, history: stored.history, trimmed: stored.trimmed)
    }
}

public enum EditAction: String, Sendable, Codable, CaseIterable {
    /// The settings on the photo now. Draws nothing.
    case status
    /// Draw the edit and return it. The library does not change.
    case preview
    /// Draw the edit and save it on the photo.
    case apply
    /// Go back one PhotoCTL edit.
    case undo
    /// Remove PhotoCTL's edit, back to the original.
    case revert

    public static func parse(_ raw: String) throws -> EditAction {
        guard let action = EditAction(rawValue: raw) else {
            throw PhotoCTLError.invalidArgument("edit", "expected status, preview, apply, undo, or revert")
        }
        return action
    }

    public var saves: Bool { self == .apply || self == .undo || self == .revert }
}

public struct EditCommand: Sendable, Equatable {
    public var action: EditAction
    public var changes: [String: Double]
    public var layers: [LayerChange]
    /// Start from the original instead of the settings already on the photo.
    public var fresh: Bool
    public var allowNetwork: Bool
    public var width: Int
    public var zoom: PreviewZoom?
    /// The id an earlier preview returned: start from exactly what it drew.
    /// `latest` is the last one of this photo, or its saved edit without one.
    public var draft: String?
    /// The layer whose area `preview` shows in red instead of drawing the edit.
    public var highlight: String?
    /// Leave out straighten and crop, to see where layer positions fall.
    public var uncropped: Bool
    /// Show the original and the edit in one picture.
    public var compare: Bool
    /// What the crop has to hold: x, y, width, and height in fractions of the
    /// uncropped photo from its top left. Works out the crop's size and place.
    public var cropTo: [Double]?
    /// A point on something white or gray, in the same fractions. Works out
    /// warmth and tint.
    public var neutral: [Double]?
    public static let latest = "latest"

    public init(
        action: EditAction, changes: [String: Double] = [:], layers: [LayerChange] = [], fresh: Bool = false, allowNetwork: Bool = false,
        width: Int = 1024, zoom: PreviewZoom? = nil, draft: String? = nil, highlight: String? = nil, uncropped: Bool = false,
        compare: Bool = false, cropTo: [Double]? = nil, neutral: [Double]? = nil
    ) {
        self.action = action
        self.changes = changes
        self.layers = layers
        self.fresh = fresh
        self.allowNetwork = allowNetwork
        self.width = width
        self.zoom = zoom
        self.draft = draft
        self.highlight = highlight
        self.uncropped = uncropped
        self.compare = compare
        self.cropTo = cropTo
        self.neutral = neutral
    }

    /// The version this command's changes go on top of.
    public func base(from current: EditRecord?, drafted: EditVersion?) -> EditVersion {
        drafted ?? (fresh ? nil : current?.version) ?? EditVersion()
    }

    /// Whether it asks for a picture of the photo as it is saved, and no change.
    public var isLook: Bool {
        action == .preview && draft == nil && !fresh && changes.isEmpty && layers.isEmpty && cropTo == nil && neutral == nil
    }

    /// The record this command leaves on the photo; nil means the original.
    /// `drafted` is what the draft it names drew, `ready` what the photo offers.
    public func outcome(
        from current: EditRecord?, drafted: EditVersion? = nil, ready: () throws -> [ReadyLayer] = { [] }
    ) throws -> EditRecord? {
        switch action {
        case .status:
            return current
        case .revert:
            return nil
        case .undo:
            return try current?.previous()
        case .preview, .apply:
            let next = try base(from: current, drafted: drafted).merging(changes, layers: layers, ready: ready)
            // A preview may start with the photo as it is.
            guard !next.isEmpty || action == .preview else {
                throw PhotoCTLError.invalidArgument("edit", "these settings change nothing; use revert to remove an edit")
            }
            guard let current else { return EditRecord(next) }
            return next == current.version ? current : current.advanced(to: next)
        }
    }
}

public struct EditPayload: Sendable, Equatable, Codable {
    public var id: Int
    public var localIdentifier: String
    public var action: String
    /// `none`, `photoctl`, or `other`: whose edit the photo carries after this.
    public var edit: String
    public var settings: [String: Double]
    public var layers: [LayerSummary]
    /// How many earlier PhotoCTL versions `undo` can go back through.
    public var earlierVersions: Int
    /// Whether this call changed the library.
    public var saved: Bool
    /// The JPEG `preview` drew. Absent for every other action.
    public var previewBase64: String?
    /// Names what `preview` drew, for the next preview or `apply`.
    public var draft: String?
    /// The draft before it, when that was not saved and this one does not go on from it.
    public var unsavedDraft: String?
    /// How much of the photo the highlighted layer covers, 0...1.
    public var coverage: Double?
    /// What straighten and crop leave: the saved picture's width and height,
    /// and how much of the photo that is, 0...1. Absent when they leave it all.
    public var croppedSize: [Int]?
    public var kept: Double?
    /// The box a crop shows, as `cropTo` takes it, and whether its shape was
    /// wrong for holding all it was asked to.
    public var cropBox: [Double]?
    public var cropCutsArea: Bool?
    /// The layers this photo offers by name, on a preview without a draft.
    public var ready: [ReadyLayer]?
    /// How much of the picture this edit burnt out, 0...1, and about where.
    public var burntOut: Double?
    public var burntOutAt: [Double]?
    /// The faces whose skin does not look natural.
    public var skin: [SkinNote]?
    /// The degrees that would level a photo that looks tilted, on a preview without a draft.
    public var levelBy: Double?
    /// How many small faces were drawn larger, when that was not all of them.
    public var facesShown: String?

    /// `highlight` names the layer to give the areas of; `status` gives them all.
    public init(
        id: Int, localIdentifier: String, action: EditAction, edit: String, record: EditRecord?, saved: Bool, preview: Data? = nil,
        draft: String? = nil, unsavedDraft: String? = nil, coverage: Double? = nil, highlight: String? = nil, cropped: (size: CGSize, kept: Double, box: [Double])? = nil, cropCutsArea: Bool = false,
        ready: [ReadyLayer]? = nil, burntOut: (coverage: Double, middle: [Double])? = nil,
        skin: [SkinNote] = [], straighten: Double? = nil, covers: [String: Double] = [:], faces: String? = nil
    ) {
        self.id = id
        self.localIdentifier = localIdentifier
        self.action = action.rawValue
        self.edit = edit
        settings = record?.version.settings.values ?? [:]
        layers = (record?.version.layers ?? []).map { LayerSummary($0, areas: action == .status || $0.name == highlight, coverage: covers[$0.name]) }
        earlierVersions = record?.history.count ?? 0
        self.saved = saved
        previewBase64 = preview?.base64EncodedString()
        self.draft = draft
        self.unsavedDraft = unsavedDraft
        self.coverage = coverage
        croppedSize = cropped.map { [Int($0.size.width), Int($0.size.height)] }
        kept = cropped?.kept
        cropBox = cropped?.box
        self.cropCutsArea = cropCutsArea ? true : nil
        self.ready = ready
        self.burntOut = burntOut?.coverage
        burntOutAt = burntOut?.middle
        self.skin = skin.isEmpty ? nil : skin
        levelBy = straighten
        facesShown = faces
    }
}

/// A face whose skin has a color that skin has only in colored light.
public struct SkinNote: Sendable, Equatable, Codable {
    /// The ready layer that is this face. Absent in a group, which has none each.
    public var name: String?
    /// The middle of the face, in fractions from the photo's top left.
    public var at: [Double]
    /// A color, such as pink or gray.
    public var looks: String
    /// The sliders that would make it natural, on top of what the edit has.
    /// Absent when nothing sensible does.
    public var add: [String: Double]?

    public init(name: String?, at: [Double], looks: String, add: [String: Double]?) {
        (self.name, self.at, self.looks, self.add) = (name, at, looks, add)
    }
}

/// Editing is off until the user turns it on with `photoctl edit on`, which
/// creates this file. The host checks it on every request.
public enum EditingSwitch {
    public static let fileName = "editing-enabled"

    public static func isOn(directory: URL = SupportPaths.directory()) -> Bool {
        var info = stat()
        let path = directory.appendingPathComponent(fileName).path
        return lstat(path, &info) == 0 && info.st_mode & S_IFMT == S_IFREG && info.st_uid == getuid()
    }

    public static func require(directory: URL = SupportPaths.directory()) throws {
        guard isOn(directory: directory) else { throw PhotoCTLError.editingOff }
    }
}
