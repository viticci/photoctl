import Foundation

/// One part of a photo, named by how it is found. Positions are fractions of
/// the whole upright photo from its top left, before straighten and crop, so a
/// layer stays where it is when the crop changes.
public struct EditArea: Sendable, Equatable {
    public enum Kind: String, Sendable, Codable, CaseIterable {
        // Drawn from the numbers given.
        case linear, oval, polygon, brush
        // Picked by what each pixel is.
        case color, brightness
        // Found in the picture by Vision.
        case object, subject, person, face, eyes, lips
        // Stored in the file by the camera.
        case sky, skin, hair, teeth, glasses, depth

        /// Worked out once, then stored with the edit as a small picture.
        public var isFound: Bool {
            switch self {
            case .linear, .oval, .polygon, .brush, .color, .brightness: return false
            default: return true
            }
        }
    }

    /// How an area joins the ones before it in its layer.
    public enum Combine: String, Sendable, Codable { case add, subtract, intersect }

    public var kind: Kind
    public var combine: Combine
    public var invert: Bool
    /// 0...100. How soft the edge is.
    public var feather: Double?
    /// `linear`: full strength, then none. `polygon` and `brush`: the outline or
    /// stroke. `color`: where to sample. Found kinds: which one is meant.
    public var points: [[Double]]
    /// `object`: places that do not belong to it.
    public var exclude: [[Double]]
    /// `oval` and `object`: x, y, width, height.
    public var box: [Double]?
    /// `oval`: degrees clockwise.
    public var angle: Double?
    /// `brush`: width, as a fraction of the photo's longest side.
    public var size: Double?
    /// `brightness` and `depth`: the range to keep, 0...1.
    public var from: Double?
    public var to: Double?
    /// `color`: 0...100. How far a color may be from the samples.
    public var tolerance: Double?

    /// `color`: the sampled colors, kept so the area never drifts.
    public var samples: [[Double]]?
    /// Found kinds: the area as a small gray picture, kept for the same reason
    /// and so any Mac can draw the edit again.
    public var mask: Data?

    public init(
        _ kind: Kind, combine: Combine = .add, invert: Bool = false, feather: Double? = nil,
        points: [[Double]] = [], exclude: [[Double]] = [], box: [Double]? = nil, angle: Double? = nil,
        size: Double? = nil, from: Double? = nil, to: Double? = nil, tolerance: Double? = nil
    ) {
        self.kind = kind
        self.combine = combine
        self.invert = invert
        self.feather = feather
        self.points = points
        self.exclude = exclude
        self.box = box
        self.angle = angle
        self.size = size
        self.from = from
        self.to = to
        self.tolerance = tolerance
    }

    public var isResolved: Bool {
        kind.isFound ? mask != nil : kind != .color || samples != nil
    }

    /// What was asked for, without what PhotoCTL worked out from it.
    public var request: EditArea {
        var copy = self
        copy.samples = nil
        copy.mask = nil
        return copy
    }

    /// The search behind a found area. Areas that agree on it share one result.
    public var search: EditArea {
        var copy = request
        copy.combine = .add
        copy.invert = false
        copy.feather = nil
        return copy
    }

    /// Takes over what `other` found, when that came from the same search.
    public mutating func reuse(_ other: EditArea) {
        guard !isResolved, other.isResolved, other.search == search else { return }
        samples = other.samples
        mask = other.mask
    }

    public func validate() throws {
        func wrong(_ why: String) -> PhotoCTLError { .invalidArgument("area", "\(kind.rawValue): \(why)") }
        func isFraction(_ value: Double) -> Bool { (0...1).contains(value) }
        for point in points + exclude {
            guard point.count == 2, point.allSatisfy(isFraction) else {
                throw wrong("each point is [x, y], from 0 to 1")
            }
        }
        guard points.count + exclude.count <= 2000 else { throw wrong("at most 2000 points") }
        if let box {
            guard box.count == 4, box.allSatisfy(\.isFinite), box[2] > 0, box[3] > 0,
                  box.allSatisfy({ (-1...2).contains($0) }) else {
                throw wrong("the box is [x, y, width, height], in fractions")
            }
        }
        func check(_ value: Double?, _ name: String, _ range: ClosedRange<Double>) throws {
            if let value, !range.contains(value) { throw wrong("\(name) goes from \(range.lowerBound) to \(range.upperBound)") }
        }
        try check(feather, "feather", 0...100)
        try check(tolerance, "tolerance", 1...100)
        try check(angle, "angle", -360...360)
        try check(size, "size", 0.001...1)
        try check(from, "from", 0...1)
        try check(to, "to", 0...1)

        var used: Set<String> = []
        switch kind {
        case .linear:
            guard points.count == 2, points[0] != points[1] else { throw wrong("give two points: full strength, then none") }
            used = ["points"]
        case .polygon:
            guard points.count >= 3 else { throw wrong("give at least 3 points") }
            used = ["points", "feather"]
        case .brush:
            guard !points.isEmpty, size != nil else { throw wrong("give points and size") }
            used = ["points", "size", "feather"]
        case .oval:
            guard let box else { throw wrong("give a box") }
            guard box[0] < 1, box[1] < 1, box[0] + box[2] > 0, box[1] + box[3] > 0 else { throw wrong("the box is outside the photo") }
            used = ["box", "angle", "feather"]
        case .color:
            guard (1...20).contains(points.count) else { throw wrong("give 1 to 20 points to sample") }
            used = ["points", "tolerance", "feather"]
        case .brightness, .depth:
            guard from != nil || to != nil else { throw wrong("give from, to, or both") }
            guard (from ?? 0) < (to ?? 1) else { throw wrong("from must be less than to") }
            used = ["from", "to", "feather"]
        case .object:
            guard !points.isEmpty || box != nil else { throw wrong("give a point on it, or a box around it") }
            used = ["points", "exclude", "box", "feather"]
        case .subject, .person, .face, .eyes, .lips:
            used = ["points", "feather"]
        case .sky, .skin, .hair, .teeth, .glasses:
            used = ["feather"]
        }
        let given: [(String, Bool)] = [
            ("points", !points.isEmpty), ("exclude", !exclude.isEmpty), ("box", box != nil), ("angle", angle != nil),
            ("size", size != nil), ("from", from != nil), ("to", to != nil), ("tolerance", tolerance != nil), ("feather", feather != nil),
        ]
        if let extra = given.first(where: { $0.1 && !used.contains($0.0) }) { throw wrong("\(extra.0) does not apply") }
    }
}

extension EditArea: Codable {
    enum CodingKeys: String, CodingKey, CaseIterable {
        case kind, combine, invert, feather, points, exclude, box, angle, size, from, to, tolerance, samples
    }

    public init(from decoder: any Decoder) throws {
        try refuseUnknownKeys(in: decoder, allowed: CodingKeys.allCases.map(\.rawValue) + ["maskID"], of: "area")
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let name = try values.decode(String.self, forKey: .kind)
        guard let kind = Kind(rawValue: name) else {
            throw PhotoCTLError.invalidArgument("area", "\(name) is not a kind; use \(Kind.allCases.map(\.rawValue).joined(separator: ", "))")
        }
        let how = try values.decodeIfPresent(String.self, forKey: .combine) ?? Combine.add.rawValue
        guard let combine = Combine(rawValue: how) else {
            throw PhotoCTLError.invalidArgument("area", "combine is add, subtract, or intersect")
        }
        self.init(
            kind, combine: combine,
            invert: try values.decodeIfPresent(Bool.self, forKey: .invert) ?? false,
            feather: try values.decodeIfPresent(Double.self, forKey: .feather),
            points: try values.decodeIfPresent([[Double]].self, forKey: .points) ?? [],
            exclude: try values.decodeIfPresent([[Double]].self, forKey: .exclude) ?? [],
            box: try values.decodeIfPresent([Double].self, forKey: .box),
            angle: try values.decodeIfPresent(Double.self, forKey: .angle),
            size: try values.decodeIfPresent(Double.self, forKey: .size),
            from: try values.decodeIfPresent(Double.self, forKey: .from),
            to: try values.decodeIfPresent(Double.self, forKey: .to),
            tolerance: try values.decodeIfPresent(Double.self, forKey: .tolerance)
        )
        samples = try values.decodeIfPresent([[Double]].self, forKey: .samples)
        if let id = try decoder.container(keyedBy: AnyKey.self).decodeIfPresent(String.self, forKey: AnyKey("maskID")),
           let table = decoder.userInfo[EditMasks.key] as? EditMasks {
            mask = table[id]
        }
    }

    /// Leaves out everything at its default, so an edit stays short to read.
    public func encode(to encoder: any Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        try values.encode(kind, forKey: .kind)
        if combine != .add { try values.encode(combine, forKey: .combine) }
        if invert { try values.encode(invert, forKey: .invert) }
        try values.encodeIfPresent(feather, forKey: .feather)
        if !points.isEmpty { try values.encode(points, forKey: .points) }
        if !exclude.isEmpty { try values.encode(exclude, forKey: .exclude) }
        try values.encodeIfPresent(box, forKey: .box)
        try values.encodeIfPresent(angle, forKey: .angle)
        try values.encodeIfPresent(size, forKey: .size)
        try values.encodeIfPresent(from, forKey: .from)
        try values.encodeIfPresent(to, forKey: .to)
        try values.encodeIfPresent(tolerance, forKey: .tolerance)
        // Only the stored form carries what PhotoCTL worked out.
        guard let table = encoder.userInfo[EditMasks.key] as? EditMasks else { return }
        try values.encodeIfPresent(samples, forKey: .samples)
        if let mask {
            var extra = encoder.container(keyedBy: AnyKey.self)
            try extra.encode(table.add(mask), forKey: AnyKey("maskID"))
        }
    }
}

/// The masks of one stored edit, each kept once however many layers and
/// earlier versions use it.
final class EditMasks: @unchecked Sendable {
    static let key = CodingUserInfoKey(rawValue: "photoctl.masks")!
    private(set) var all: [String: Data]
    private var ids: [Data: String] = [:]

    init(_ all: [String: Data] = [:]) { self.all = all }
    subscript(id: String) -> Data? { all[id] }

    func add(_ mask: Data) -> String {
        if let id = ids[mask] { return id }
        let id = String(all.count)
        ids[mask] = id
        all[id] = mask
        return id
    }
}

/// An edit of part of a photo: where, and what changes there.
public struct EditLayer: Sendable, Equatable, Codable {
    public var name: String
    public var areas: [EditArea]
    /// 0...100. How strongly the layer shows.
    public var amount: Double
    public var settings: EditSettings

    public init(name: String, areas: [EditArea], amount: Double = 100, settings: EditSettings = EditSettings()) {
        self.name = name
        self.areas = areas
        self.amount = amount
        self.settings = settings
    }
}

/// A layer PhotoCTL offers for a photo before anyone asks, such as its sky. It
/// joins an edit when a change names it, and costs nothing until then.
public struct ReadyLayer: Sendable, Equatable, Codable {
    public var name: String
    public var areas: [EditArea]
    /// How much of the photo it covers, 0...1.
    public var coverage: Double
    /// The middle of what it covers, in fractions from the top left. Nil where
    /// that says nothing, as for a background.
    public var middle: [Double]?

    public init(_ name: String, areas: [EditArea], coverage: Double, middle: [Double]? = nil) {
        self.name = name
        self.areas = areas
        self.coverage = coverage
        self.middle = middle
    }

    /// The layer that is the one face at `middle`, when it has its own.
    public static func name(ofFaceAt middle: [Double], among ready: [ReadyLayer]) -> String? {
        ready.first { layer in
            (layer.name == "face" || layer.name.hasPrefix("face ")) && zip(layer.middle ?? [2, 2], middle).allSatisfy { abs($0 - $1) < 0.02 }
        }?.name
    }

    /// `face` and `faces` are one layer, named by how many there are. Either
    /// name finds it.
    public static func name(_ name: String, among known: [String]) -> String {
        guard !known.contains(name), let other = ["face": "faces", "faces": "face"][name], known.contains(other) else { return name }
        return other
    }
}

/// A layer as a reply shows it. Only `status` lists the areas: whoever just
/// sent them knows them, and an outline can be long.
public struct LayerSummary: Sendable, Equatable, Codable {
    public var name: String
    public var amount: Double
    public var settings: EditSettings
    public var areas: [EditArea]?
    /// How much of the photo it covers, 0...1, on a preview that gave its areas.
    public var coverage: Double?

    init(_ layer: EditLayer, areas: Bool, coverage: Double? = nil) {
        self.coverage = coverage
        name = layer.name
        amount = layer.amount
        settings = layer.settings
        self.areas = areas ? layer.areas : nil
    }
}

/// A change to one layer. An existing name changes that layer, a new name adds
/// one on top. Whatever is left out stays as it was.
public struct LayerChange: Sendable, Equatable, Codable {
    public var name: String
    public var areas: [EditArea]?
    public var amount: Double?
    public var settings: [String: Double]?
    public var remove: Bool?

    public init(_ name: String, areas: [EditArea]? = nil, amount: Double? = nil, settings: [String: Double]? = nil, remove: Bool? = nil) {
        self.name = name
        self.areas = areas
        self.amount = amount
        self.settings = settings
        self.remove = remove
    }

    enum CodingKeys: String, CodingKey, CaseIterable { case name, areas, amount, settings, remove }

    public init(from decoder: any Decoder) throws {
        try refuseUnknownKeys(in: decoder, allowed: CodingKeys.allCases.map(\.rawValue), of: "layer")
        let values = try decoder.container(keyedBy: CodingKeys.self)
        name = try values.decode(String.self, forKey: .name)
        areas = try values.decodeIfPresent([EditArea].self, forKey: .areas)
        amount = try values.decodeIfPresent(Double.self, forKey: .amount)
        settings = try values.decodeIfPresent([String: Double].self, forKey: .settings)
        remove = try values.decodeIfPresent(Bool.self, forKey: .remove)
    }
}

/// Everything one edit does: the whole photo first, then each layer in order.
public struct EditVersion: Sendable, Equatable, Codable {
    public var settings: EditSettings
    public var layers: [EditLayer]

    public init(settings: EditSettings = EditSettings(), layers: [EditLayer] = []) {
        self.settings = settings
        self.layers = layers
    }

    public var isEmpty: Bool { settings.isEmpty && layers.isEmpty }

    /// Whether every layer has what drawing it takes. A stored edit comes from
    /// the library, so it is checked as a new one is.
    var canBeDrawn: Bool {
        layers.allSatisfy { layer in
            (0...100).contains(layer.amount) && !layer.areas.isEmpty && layer.areas.allSatisfy { area in
                (try? area.validate()) != nil && area.isResolved
                    && (area.samples ?? []).allSatisfy { $0.count == 3 && $0.allSatisfy(\.isFinite) }
            }
        }
    }

    /// `ready` is asked only for a new layer that names no areas.
    public func merging(
        _ changes: [String: Double], layers layerChanges: [LayerChange] = [], ready: () throws -> [ReadyLayer] = { [] }
    ) throws -> EditVersion {
        try settings.checkCrop(changes)
        var result = EditVersion(settings: try settings.merging(changes), layers: layers)
        for change in layerChanges { try result.merge(change, ready: ready) }
        return result
    }

    private mutating func merge(_ change: LayerChange, ready: () throws -> [ReadyLayer]) throws {
        var name = change.name.trimmingCharacters(in: .whitespacesAndNewlines)
        if change.areas == nil { name = ReadyLayer.name(name, among: layers.map(\.name)) }
        guard !name.isEmpty, name.count <= 60 else {
            throw PhotoCTLError.invalidArgument("layer", "a name has 1 to 60 characters")
        }
        let index = layers.firstIndex { $0.name == name }
        if change.remove == true {
            guard let index else { throw PhotoCTLError.invalidArgument("layer", "there is no layer called \(name)") }
            layers.remove(at: index)
            return
        }
        var layer = index.map { layers[$0] } ?? EditLayer(name: name, areas: [])
        if let areas = change.areas {
            // An area asked for again is the same area: keep what was found.
            let known = layer.areas
            layer.areas = areas.map { area in known.reduce(into: area.request) { $0.reuse($1) } }
        } else if index == nil {
            let offered = try ready()
            name = ReadyLayer.name(name, among: offered.map(\.name))
            layer.name = name
            guard let match = offered.first(where: { $0.name == name }) else {
                let names = offered.map(\.name).joined(separator: ", ")
                throw PhotoCTLError.invalidArgument("layer", "\(name) needs areas" + (names.isEmpty ? "" : "; ready without them: \(names)"))
            }
            layer.areas = match.areas
        }
        guard let first = layer.areas.first else {
            throw PhotoCTLError.invalidArgument("layer", "\(name) needs at least one area")
        }
        guard first.combine == .add else {
            throw PhotoCTLError.invalidArgument("layer", "\(name): the first area must add")
        }
        try layer.areas.forEach { try $0.validate() }
        if let amount = change.amount {
            guard (0...100).contains(amount) else { throw PhotoCTLError.invalidArgument("amount", "expected 0 to 100") }
            layer.amount = amount
        }
        if let changes = change.settings {
            if let frame = changes.keys.first(where: { $0 == "straighten" || EditSettings.cropNames.contains($0) }) {
                throw PhotoCTLError.invalidArgument(frame, "it applies to the whole photo, not to a layer")
            }
            layer.settings = try layer.settings.merging(changes)
        }
        if let index { layers[index] = layer } else { layers.append(layer) }
    }
}

struct AnyKey: CodingKey {
    let stringValue: String
    var intValue: Int? { nil }
    init(_ value: String) { stringValue = value }
    init?(stringValue: String) { self.stringValue = stringValue }
    init?(intValue: Int) { nil }
}

/// A misspelled name would otherwise be dropped in silence.
private func refuseUnknownKeys(in decoder: any Decoder, allowed: [String], of what: String) throws {
    let given = try decoder.container(keyedBy: AnyKey.self).allKeys.map(\.stringValue)
    if let extra = given.sorted().first(where: { !allowed.contains($0) }) {
        throw PhotoCTLError.invalidArgument(what, "\(extra) is not a field; use \(allowed.filter { $0 != "samples" && $0 != "maskID" }.joined(separator: ", "))")
    }
}
