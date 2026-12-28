import CoreImage
import Foundation
import ImageIO
import PhotoCTLCore
import UniformTypeIdentifiers
import Vision

/// Works out the areas of an edit that depend on the picture: Vision looks for
/// objects, people, and faces, and some photos carry masks the camera made.
/// Each is found once and kept with the edit as a small gray picture.
final class AreaFinder {
    private let original: PhotoOriginal
    private var context: CIContext { Canvas.context }
    private var picture: CIImage?
    private var image: CGImage?
    private var hidden: [Face]?
    /// Every face `ready` found, in fractions from the bottom left.
    private(set) var faces: [CGRect] = []

    init(_ original: PhotoOriginal) { self.original = original }

    func resolve(_ version: EditVersion) throws -> EditVersion {
        var version = version
        var known = version.layers.flatMap(\.areas).filter(\.isResolved)
        for layer in version.layers.indices {
            for index in version.layers[layer].areas.indices where !version.layers[layer].areas[index].isResolved {
                try HostDeadline.check()
                var area = known.reduce(into: version.layers[layer].areas[index]) { $0.reuse($1) }
                if !area.isResolved {
                    if area.kind == .color {
                        area.samples = try area.points.map(sample)
                    } else {
                        area.mask = try mask(for: area)
                    }
                    known.append(area)
                }
                version.layers[layer].areas[index] = area
            }
        }
        return version
    }

    private func mask(for area: EditArea) throws -> Data {
        switch area.kind {
        case .object: return try store(object(area), area, side: 1024)
        case .subject: return try store(instances(VNGenerateForegroundInstanceMaskRequest(), area) { $0.results }, area, side: 1024)
        case .person where area.points.isEmpty: return try store(everyone(area), area, side: 2048)
        case .person: return try store(people(area), area, side: 2048)
        case .face: return try store(face(area), area, side: 2048)
        case .eyes, .lips: return try store(CIImage(cgImage: faces(area), options: Self.plain), area, side: 2048)
        case .depth: return try store(CIImage(cgImage: depth(area), options: Self.plain), area, side: 1024)
        case .sky: return try store(edged(carried(.auxiliarySemanticSegmentationSkyMatte, area)), area, side: 2048)
        case .skin: return try store(carried(.auxiliarySemanticSegmentationSkinMatte, area), area, side: 2048)
        case .hair: return try store(carried(.auxiliarySemanticSegmentationHairMatte, area), area, side: 2048)
        case .teeth: return try store(carried(.auxiliarySemanticSegmentationTeethMatte, area), area, side: 2048)
        case .glasses: return try store(carried(.auxiliarySemanticSegmentationGlassesMatte, area), area, side: 2048)
        case .linear, .oval, .polygon, .brush, .color, .brightness:
            throw PhotoCTLError.editFailed("\(area.kind.rawValue) is drawn, not found.")
        }
    }

    // MARK: The picture

    private static var plain: [CIImageOption: Any] { [.colorSpace: NSNull()] }

    private func smallPicture() throws -> CIImage {
        if let picture { return picture }
        let small = try original.open(side: 2048)
        picture = small
        return small
    }

    /// The original, 2048 pixels long.
    func smallImage() throws -> CGImage {
        if let image { return image }
        // A RAW file is decoded for one size at a time. Keep this one, so a
        // preview at another size does not decode it twice more.
        let decoder = original.isRAW ? RawDecoder.open(original.url) : nil
        if let kept = decoder?.areaPicture.value {
            image = kept
            return kept
        }
        let picture = try smallPicture()
        guard let drawn = context.createCGImage(picture, from: picture.extent, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!) else {
            throw PhotoCTLError.editFailed("The photo could not be drawn.")
        }
        image = drawn
        decoder?.areaPicture.update { $0 = drawn }
        return drawn
    }

    /// The color around a point, as `ColorPicker` reads it.
    private func sample(_ point: [Double]) throws -> [Double] {
        let picture = try smallPicture(), frame = picture.extent
        let reach = max(frame.width, frame.height) * 0.004
        let around = CGRect(x: point[0] * frame.width - reach, y: (1 - point[1]) * frame.height - reach, width: 2 * reach, height: 2 * reach)
            .intersection(frame)
        let mean = AreaMask.encoded(picture).applyingFilter("CIAreaAverage", parameters: ["inputExtent": CIVector(cgRect: around)])
        return Self.pixels(mean, CGRect(x: 0, y: 0, width: 1, height: 1), context).prefix(3).map { min(1, max(0, Double($0))) }
    }

    // MARK: Ready layers

    /// The `straighten` that levels the photo, when it plainly is not level.
    func straighten() -> Double? { (try? smallImage()).flatMap(Horizon.straighten) }

    /// What this photo offers without being asked, by name. All of it together
    /// takes about a fifth of a second; what fails is left out.
    func ready() throws -> [ReadyLayer] {
        let handler = VNImageRequestHandler(cgImage: try smallImage())
        let people = VNGeneratePersonInstanceMaskRequest(), everyone = VNGeneratePersonSegmentationRequest()
        let subject = VNGenerateForegroundInstanceMaskRequest(), seen = VNDetectFaceRectanglesRequest()
        everyone.qualityLevel = .balanced
        everyone.outputPixelFormat = kCVPixelFormatType_OneComponent8
        for request in [people, everyone, subject, seen] as [VNRequest] {
            try HostDeadline.check()
            try? handler.perform([request])
        }
        var found: [ReadyLayer] = []
        func offer(_ name: String, _ area: EditArea, _ shape: Shape?) {
            guard let shape, shape.coverage >= 0.003 else { return }
            found.append(ReadyLayer(name, areas: [area], coverage: shape.coverage, middle: shape.middle))
        }
        func drawn(_ observation: VNInstanceMaskObservation, _ instances: IndexSet) -> Shape? {
            (try? observation.generateScaledMaskForImage(forInstances: instances, from: handler)).map(shape)
        }

        let sky = matte(.auxiliarySemanticSegmentationSkyMatte).map(shape)
        offer("sky", EditArea(.sky), sky)
        if let sky, (0.03..<0.95).contains(sky.coverage) {
            found.append(ReadyLayer("all but sky", areas: [EditArea(.sky, invert: true)], coverage: 1 - sky.coverage))
        }
        let boxes = (seen.results ?? []).map(\.boundingBox)
        // Vision tells people apart in a plate of food too, and is sure of it.
        // Its other way of finding people does not, so both have to agree.
        var each: [(area: EditArea, shape: Shape)] = []
        if let all = (everyone.results?.first?.pixelBuffer).map(shape), let told = people.results?.first {
            let points = Self.points(on: told.instanceMask), close = try close(told, boxes)
            each = close.people.map { ($0.area, $0.shape) }.filter { $0.1.share(in: all) >= 0.4 }
            each += told.allInstances.subtracting(close.instances).compactMap { index in
                guard let point = points[index], let person = drawn(told, [index]), person.share(in: all) >= 0.4 else { return nil }
                return (EditArea(.person, points: [point]), person.within(all))
            }
            each.sort { $0.shape.middle[0] < $1.shape.middle[0] }
        }
        for (index, person) in each.enumerated() {
            offer(each.count == 1 ? "person" : "person \(index + 1)", person.area, person.shape)
        }
        let missed = hidden(in: each.map(\.shape), known: boxes)
        faces = boxes + missed.map(\.box)
        // However small: one that is drawn larger below the photo can be edited.
        if faces.contains(where: { $0.height * CGFloat(CloseUps.sourceSide) >= CloseUps.smallest }) {
            let all = Shape(ovals: faces)
            found.append(ReadyLayer(faces.count == 1 ? "face" : "faces", areas: [EditArea(.face)], coverage: all.coverage, middle: all.middle))
            found += Self.apart(faces, people: each.map(\.shape))
        }
        offer("skin", EditArea(.skin), matte(.auxiliarySemanticSegmentationSkinMatte).map(shape))
        offer("hair", EditArea(.hair), matte(.auxiliarySemanticSegmentationHairMatte).map(shape))
        if let told = subject.results?.first, let all = drawn(told, told.allInstances) {
            offer("subject", EditArea(.subject), all)
            if (0.003..<0.95).contains(all.coverage) {
                found.append(ReadyLayer("background", areas: [EditArea(.subject, invert: true)], coverage: 1 - all.coverage))
            }
        }
        return found
    }

    /// A few faces one by one, as light seldom falls on two people alike. Each has
    /// its person's number, or is counted from the left where they do not match.
    static func apart(_ faces: [CGRect], people: [Shape]) -> [ReadyLayer] {
        guard (2...4).contains(faces.count) else { return [] }
        let faces = faces.sorted { $0.midX < $1.midX }
        let owners = faces.compactMap { face in people.firstIndex { $0.covers([face.midX, 1 - face.midY]) } }
        let numbers = Set(owners).count == faces.count ? owners : Array(faces.indices)
        return zip(numbers, faces).sorted { $0.0 < $1.0 }.compactMap { number, face in
            guard face.height * CGFloat(CloseUps.sourceSide) >= CloseUps.smallest else { return nil }
            let middle = [face.midX, 1 - face.midY].map { (Double($0) * 10_000).rounded() / 10_000 }
            return ReadyLayer("face \(number + 1)", areas: [EditArea(.face, points: [middle])], coverage: Shape(ovals: [face]).coverage, middle: middle)
        }
    }

    /// A mask on a coarse grid, which is enough to say how much and where.
    struct Shape {
        static let side = 128
        let values: [Float]

        init(_ values: [Float]) { self.values = values }

        /// Ovals in boxes measured from the bottom left, as Vision gives faces.
        init(ovals boxes: [CGRect]) {
            values = (0..<Self.side * Self.side).map { index in
                let x = (Double(index % Self.side) + 0.5) / Double(Self.side), y = 1 - (Double(index / Self.side) + 0.5) / Double(Self.side)
                return boxes.contains { box in
                    let (dx, dy) = ((x - box.midX) / box.width * 2, (y - box.midY) / box.height * 2)
                    return dx * dx + dy * dy <= 1
                } ? 1 : 0
            }
        }

        private var total: Double { Double(values.reduce(0, +)) }
        var coverage: Double { total / Double(values.count) }

        /// From the top left.
        var middle: [Double] {
            guard total > 0 else { return [0.5, 0.5] }
            var across = 0.0, down = 0.0
            for (index, value) in values.enumerated() {
                across += Double(value) * (Double(index % Self.side) + 0.5)
                down += Double(value) * (Double(index / Self.side) + 0.5)
            }
            return [across, down].map { $0 / total / Double(Self.side) }
        }

        func within(_ other: Shape) -> Shape { Shape(zip(values, other.values).map { $0 * $1 }) }

        /// The box around it, as `object` takes one, without the few strays.
        var box: [Double]? {
            let on = values.indices.filter { values[$0] > 0.5 }
            guard on.count >= 12 else { return nil }
            func ends(_ all: [Int]) -> (Double, Double) {
                let sorted = all.sorted(), strays = all.count / 200
                return (Double(sorted[strays]) / Double(Self.side), Double(sorted[sorted.count - 1 - strays] + 1) / Double(Self.side))
            }
            let (left, right) = ends(on.map { $0 % Self.side }), (top, bottom) = ends(on.map { $0 / Self.side })
            return [left, top, right - left, bottom - top]
        }

        func covers(_ point: [Double]) -> Bool {
            let (x, y) = (Int(point[0] * Double(Self.side)), Int(point[1] * Double(Self.side)))
            return values[min(Self.side - 1, max(0, y)) * Self.side + min(Self.side - 1, max(0, x))] > 0.5
        }

        /// How much of this one lies in the other.
        func share(in other: Shape) -> Double {
            total > 0 ? Double(zip(values, other.values).map(min).reduce(0, +)) / total : 0
        }
    }

    private func shape(_ buffer: CVPixelBuffer) -> Shape { shape(CIImage(cvPixelBuffer: buffer, options: Self.plain)) }

    private func shape(_ mask: CIImage) -> Shape {
        let side = CGFloat(Shape.side)
        let small = mask.transformed(by: CGAffineTransform(translationX: -mask.extent.minX, y: -mask.extent.minY))
            .transformed(by: CGAffineTransform(scaleX: side / mask.extent.width, y: side / mask.extent.height))
        let values = Self.pixels(small, CGRect(x: 0, y: 0, width: side, height: side), context)
        return Shape(stride(from: 0, to: values.count, by: 4).map { values[$0] })
    }

    /// A point on each thing Vision told apart: the place on it nearest its
    /// middle, because the middle of a ring is not on the ring.
    static func points(on buffer: CVPixelBuffer) -> [Int: [Double]] {
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(buffer), CVPixelBufferGetPixelFormatType(buffer) == kCVPixelFormatType_OneComponent8 else { return [:] }
        let (width, height, row) = (CVPixelBufferGetWidth(buffer), CVPixelBufferGetHeight(buffer), CVPixelBufferGetBytesPerRow(buffer))
        let pixels = base.assumingMemoryBound(to: UInt8.self)
        var places: [Int: [(x: Int, y: Int)]] = [:]
        for y in 0..<height {
            for x in 0..<width where pixels[y * row + x] > 0 { places[Int(pixels[y * row + x]), default: []].append((x, y)) }
        }
        return places.mapValues { all in
            let x = all.map(\.x).reduce(0, +) / all.count, y = all.map(\.y).reduce(0, +) / all.count
            func distance(_ place: (x: Int, y: Int)) -> Int { (place.x - x) * (place.x - x) + (place.y - y) * (place.y - y) }
            let best = all.min { distance($0) < distance($1) }!
            return [(Double(best.x) + 0.5) / Double(width), (Double(best.y) + 0.5) / Double(height)].map { ($0 * 10_000).rounded() / 10_000 }
        }
    }

    // MARK: Vision

    private func none(_ area: EditArea, _ why: String) -> PhotoCTLError { .invalidArgument("area", "\(area.kind.rawValue): \(why)") }

    private func object(_ area: EditArea) throws -> CIImage {
        guard #available(macOS 27, *) else {
            throw none(area, "picking any object needs macOS 27; use subject, person, or draw the area")
        }
        let image = try smallImage()
        let found: CGImage? = try waiting {
            func place(_ point: [Double]) -> NormalizedPoint { NormalizedPoint(x: point[0], y: 1 - point[1]) }
            var points = area.points[...]
            let request: GenerateIterativeSegmentationRequest
            if let box = area.box {
                request = GenerateIterativeSegmentationRequest(seedBox: NormalizedRect(x: box[0], y: 1 - box[1] - box[3], width: box[2], height: box[3]))
            } else {
                request = GenerateIterativeSegmentationRequest(seedPoint: place(points.removeFirst()))
            }
            // Every process asks once, even when macOS has the model already.
            // Only the first ever use on a Mac downloads it, about 55 MB.
            try await request.downloadAssets()
            // It refines what it found so far, so it has to look before every
            // further point. Given them all at once it made masks at random.
            var found = try await request.perform(on: image)
            for point in points {
                try request.addIncludedPoint(place(point))
                found = try await request.perform(on: image)
            }
            for point in area.exclude {
                try request.addExcludedPoint(place(point))
                found = try await request.perform(on: image)
            }
            return try found?.cgImage
        }
        guard let found else { throw none(area, "nothing was found there") }
        return CIImage(cgImage: found, options: Self.plain)
    }

    private func instances<Request: VNImageBasedRequest>(
        _ request: Request, _ area: EditArea, _ results: (Request) -> [VNInstanceMaskObservation]?
    ) throws -> CIImage {
        let handler = VNImageRequestHandler(cgImage: try smallImage())
        try handler.perform([request])
        guard let found = results(request)?.first, !found.allInstances.isEmpty else {
            throw none(area, "none was found in this photo")
        }
        var chosen = found.allInstances
        if !area.points.isEmpty {
            chosen = IndexSet(area.points.compactMap { Self.label(in: found.instanceMask, at: $0) }.filter(found.allInstances.contains))
            guard !chosen.isEmpty else { throw none(area, "none was found at that point") }
        }
        return CIImage(cvPixelBuffer: try found.generateScaledMaskForImage(forInstances: chosen, from: handler), options: Self.plain)
    }

    /// The people at these points. Vision tells people apart, but takes in the
    /// chair they sit on and the glass they hold. So that only says where each
    /// one is, and `object` traces them from there.
    private func people(_ area: EditArea) throws -> CIImage {
        let request = VNGeneratePersonInstanceMaskRequest(), faces = VNDetectFaceRectanglesRequest()
        let handler = VNImageRequestHandler(cgImage: try smallImage())
        try handler.perform([request, faces])
        guard let told = request.results?.first else { throw none(area, "none was found in this photo") }
        let boxes = (faces.results ?? []).map(\.boundingBox)
        let close = try close(told, boxes)
        let hugging = close.people.filter { person in area.points.contains(where: person.shape.covers) }
        let chosen = IndexSet(area.points.filter { point in !hugging.contains { $0.shape.covers(point) } }
            .compactMap { Self.label(in: told.instanceMask, at: $0) }.filter(told.allInstances.contains))
        guard !chosen.isEmpty || !hugging.isEmpty else { throw none(area, "none was found at that point") }
        let everyone = try everyone(area)
        let masks = try hugging.map(\.mask) + chosen.map { index -> CIImage in
            try HostDeadline.check()
            let one = CIImage(cvPixelBuffer: try told.generateScaledMaskForImage(forInstances: [index], from: handler), options: Self.plain)
            let rough = Self.both(one, everyone), place = shape(rough)
            if let box = place.box, let traced = try? object(EditArea(.object, box: box)) {
                // What it traced has to be that person, and not just their shirt.
                let found = shape(traced)
                if found.share(in: place) >= 0.7, found.coverage >= place.coverage * 0.5 { return AreaMask.stretch(traced, over: one.extent) }
            }
            // Vision may have seen only a part of someone.
            let own = boxes.filter { Self.labels(in: told.instanceMask, $0)[index, default: 0] >= 0.5 }
            if own.count == 1, let whole = trace(own[0], among: boxes) { return AreaMask.stretch(whole.mask, over: one.extent) }
            return rough
        }
        return masks.dropFirst().reduce(masks[0]) {
            AreaMask.stretch($1, over: $0.extent).applyingFilter("CIMaximumCompositing", parameters: ["inputBackgroundImage": $0])
        }
    }

    /// People who hug are one person to Vision, or one and some pieces. It does
    /// tell their faces apart, so `object` traces each from their own face and
    /// chest. `instances` are the ones that these people replace.
    private func close(_ told: VNInstanceMaskObservation, _ faces: [CGRect]) throws -> (people: [(area: EditArea, mask: CIImage, shape: Shape)], instances: IndexSet) {
        let on = faces.map { face in IndexSet(Self.labels(in: told.instanceMask, face).filter { $0.value >= 0.2 }.keys) }
        var instances = told.allInstances.filteredIndexSet { index in on.filter { $0.contains(index) }.count > 1 }
        for labels in on where !labels.isDisjoint(with: instances) { instances.formUnion(labels) }
        let shared = faces.indices.filter { !on[$0].isDisjoint(with: instances) }.map { faces[$0] }
        guard (2...6).contains(shared.count) else { return ([], []) }
        var people: [(area: EditArea, mask: CIImage, shape: Shape)] = []
        for face in shared {
            try HostDeadline.check()
            guard let person = trace(face, among: shared) else { return ([], []) }
            people.append(person)
        }
        return (people, instances)
    }

    /// The person with this face, or nil unless that is their own face and
    /// nobody else's. A child's doll has a face too, but no body to tell from
    /// the child's.
    private func trace(_ face: CGRect, among faces: [CGRect]) -> (area: EditArea, mask: CIImage, shape: Shape)? {
        let others = faces.filter { $0 != face }.sorted { abs($0.midX - face.midX) < abs($1.midX - face.midX) }
        let area = EditArea(.object, points: Self.spots(face), exclude: others.prefix(3).flatMap(Self.spots))
        guard let mask = try? object(area) else { return nil }
        let person = shape(mask)
        guard Shape(ovals: [face]).share(in: person) >= 0.5, others.allSatisfy({ Shape(ovals: [$0]).share(in: person) < 0.25 }) else { return nil }
        return (area, mask, person)
    }

    /// The middle of a face and the chest below it, from the top left.
    private static func spots(_ face: CGRect) -> [[Double]] {
        func rounded(_ value: CGFloat) -> Double { (Double(value) * 10_000).rounded() / 10_000 }
        let middle = 1 - face.midY, chest = min(0.98, middle + face.height * 1.5)
        return [[rounded(face.midX), rounded(middle)], [rounded(face.midX), rounded(chest)]]
    }

    private static func both(_ mask: CIImage, _ other: CIImage) -> CIImage {
        AreaMask.stretch(other, over: mask.extent)
            .applyingFilter("CIMultiplyCompositing", parameters: ["inputBackgroundImage": mask]).cropped(to: mask.extent)
    }

    /// Faces are ovals with a soft edge, kept to the people in the photo so
    /// they do not reach the sky beside a cheek.
    private func face(_ area: EditArea) throws -> CIImage {
        let ovals = CIImage(cgImage: try faces(area), options: Self.plain)
        guard let people = try? everyone(area) else { return ovals }
        let kept = Self.both(ovals, people)
        // A statue has a face too.
        return shape(kept).coverage >= shape(ovals).coverage * 0.3 ? kept : ovals
    }

    /// How much of a box, from the bottom left, is on each thing Vision told apart.
    private static func labels(in buffer: CVPixelBuffer, _ box: CGRect) -> [Int: Double] {
        let steps = (0..<20).map { (Double($0) + 0.5) / 20 }
        var found: [Int] = []
        for x in steps {
            for y in steps {
                let point = [Double(box.minX) + x * Double(box.width), 1 - Double(box.maxY) + y * Double(box.height)]
                if let label = label(in: buffer, at: point.map { min(1, max(0, $0)) }) { found.append(label) }
            }
        }
        return Dictionary(grouping: found) { $0 }.mapValues { Double($0.count) / 400 }
    }

    private static func label(in buffer: CVPixelBuffer, at point: [Double]) -> Int? {
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(buffer), CVPixelBufferGetPixelFormatType(buffer) == kCVPixelFormatType_OneComponent8 else { return nil }
        let (width, height) = (CVPixelBufferGetWidth(buffer), CVPixelBufferGetHeight(buffer))
        let x = min(width - 1, Int(point[0] * Double(width))), y = min(height - 1, Int(point[1] * Double(height)))
        let value = Int(base.load(fromByteOffset: y * CVPixelBufferGetBytesPerRow(buffer) + x, as: UInt8.self))
        return value == 0 ? nil : value
    }

    private func everyone(_ area: EditArea) throws -> CIImage {
        let request = VNGeneratePersonSegmentationRequest()
        request.qualityLevel = .accurate
        request.outputPixelFormat = kCVPixelFormatType_OneComponent8
        try VNImageRequestHandler(cgImage: try smallImage()).perform([request])
        guard let buffer = request.results?.first?.pixelBuffer else { throw none(area, "none was found in this photo") }
        return CIImage(cvPixelBuffer: buffer, options: Self.plain)
    }

    /// A face, and the part of the photo Vision was shown when it found it, in
    /// fractions from the bottom left.
    private struct Face {
        let seen: VNFaceObservation
        let part: CGRect

        var box: CGRect {
            let box = seen.boundingBox
            return CGRect(
                x: part.minX + box.minX * part.width, y: part.minY + box.minY * part.height,
                width: box.width * part.width, height: box.height * part.height
            )
        }
    }

    private static func faces(in image: CGImage, part: CGRect = CGRect(x: 0, y: 0, width: 1, height: 1)) throws -> [Face] {
        // Found first and outlined after: asked for outlines at once, Vision
        // passed over a dark face that it does find.
        let handler = VNImageRequestHandler(cgImage: image)
        let boxes = VNDetectFaceRectanglesRequest(), request = VNDetectFaceLandmarksRequest()
        try handler.perform([boxes])
        guard let found = boxes.results, !found.isEmpty else { return [] }
        request.inputFaceObservations = found
        try handler.perform([request])
        return (request.results ?? []).filter { $0.landmarks != nil }.map { Face(seen: $0, part: part) }
    }

    /// The faces of people whose face Vision missed, a dark one mostly. It finds
    /// some of them when shown that person's upper half alone.
    private func hidden(in people: [Shape], known: [CGRect]) -> [Face] {
        if let hidden { return hidden }
        var found: [Face] = []
        for person in people.prefix(6) where !known.contains(where: { person.covers([$0.midX, 1 - $0.midY]) }) {
            guard let image = try? smallImage(), let box = person.box else { continue }
            let (width, height) = (Double(image.width), Double(image.height)), across = box[2] * width
            let side = max(across * 1.2, min(box[3] * height, across * 1.6))
            let cut = CGRect(x: (box[0] + box[2] / 2) * width - side / 2, y: box[1] * height - side * 0.1, width: side, height: side)
                .intersection(CGRect(x: 0, y: 0, width: width, height: height)).integral
            guard cut.width >= 48, cut.height >= 48, let part = image.cropping(to: cut) else { continue }
            let scale = 768 / max(cut.width, cut.height)
            let large = CIImage(cgImage: part).transformed(by: CGAffineTransform(scaleX: scale, y: scale))
            guard let shown = context.createCGImage(large, from: large.extent.integral) else { continue }
            let place = CGRect(x: cut.minX / width, y: 1 - cut.maxY / height, width: cut.width / width, height: cut.height / height)
            let own = ((try? Self.faces(in: shown, part: place)) ?? []).first { face in
                person.covers([face.box.midX, 1 - face.box.midY]) && !(known + found.map(\.box)).contains { $0.intersects(face.box) }
            }
            if let own { found.append(own) }
        }
        hidden = found
        return found
    }

    /// The people Vision tells apart, as `ready` counts them.
    private func shapes() throws -> [Shape] {
        let handler = VNImageRequestHandler(cgImage: try smallImage())
        let people = VNGeneratePersonInstanceMaskRequest(), everyone = VNGeneratePersonSegmentationRequest()
        everyone.qualityLevel = .balanced
        everyone.outputPixelFormat = kCVPixelFormatType_OneComponent8
        try handler.perform([people, everyone])
        guard let told = people.results?.first, let all = (everyone.results?.first?.pixelBuffer).map(shape) else { return [] }
        return told.allInstances.compactMap { index in
            guard let person = (try? told.generateScaledMaskForImage(forInstances: [index], from: handler)).map(shape),
                  person.share(in: all) >= 0.4 else { return nil }
            return person.within(all)
        }
    }

    /// Faces, or their eyes or lips, drawn from the outlines Vision gives.
    private func faces(_ area: EditArea) throws -> CGImage {
        let image = try smallImage()
        var found = try Self.faces(in: image)
        found += hidden(in: hidden == nil ? (try? shapes()) ?? [] : [], known: found.map(\.box))
        guard !found.isEmpty else { throw none(area, "no face was found in this photo") }
        if !area.points.isEmpty {
            // One face for each point: two that kiss are both around it.
            let chosen = Set(area.points.compactMap { point -> Int? in
                let place = CGPoint(x: point[0], y: 1 - point[1])
                return found.indices.filter { index in
                    let box = found[index].box
                    return box.insetBy(dx: -box.width * 0.2, dy: -box.height * 0.2).contains(place)
                }.min { one, other in
                    func apart(_ index: Int) -> CGFloat { hypot(found[index].box.midX - place.x, found[index].box.midY - place.y) }
                    return apart(one) < apart(other)
                }
            })
            found = chosen.sorted().map { found[$0] }
            guard !found.isEmpty else { throw none(area, "no face was found at that point") }
        }
        let size = CGSize(width: image.width, height: image.height)
        return try AreaMask.bitmap(width: image.width, height: image.height) { context in
            for face in found {
                guard let marks = face.seen.landmarks else { continue }
                let part = CGSize(width: face.part.width * size.width, height: face.part.height * size.height)
                func outline(_ region: VNFaceLandmarkRegion2D?, grow: CGFloat = 1) -> [CGPoint] {
                    let points = (region?.pointsInImage(imageSize: part) ?? [])
                        .map { CGPoint(x: $0.x + face.part.minX * size.width, y: $0.y + face.part.minY * size.height) }
                    let middle = CGPoint(
                        x: points.map(\.x).reduce(0, +) / CGFloat(max(1, points.count)),
                        y: points.map(\.y).reduce(0, +) / CGFloat(max(1, points.count))
                    )
                    return points.map { CGPoint(x: middle.x + ($0.x - middle.x) * grow, y: middle.y + ($0.y - middle.y) * grow) }
                }
                func add(_ points: [CGPoint]) {
                    guard points.count > 2 else { return }
                    context.addLines(between: points)
                    context.closePath()
                }
                switch area.kind {
                case .eyes:
                    add(outline(marks.leftEye, grow: 1.15))
                    context.fillPath()
                    add(outline(marks.rightEye, grow: 1.15))
                    context.fillPath()
                case .lips:
                    add(outline(marks.outerLips))
                    add(outline(marks.innerLips))
                    context.fillPath(using: .evenOdd)
                default:
                    // Vision's box runs from the brows to the chin; a face goes on to the hairline.
                    let box = CGRect(
                        x: face.box.minX * size.width, y: face.box.minY * size.height,
                        width: face.box.width * size.width, height: face.box.height * size.height
                    )
                    context.saveGState()
                    context.translateBy(x: box.midX, y: box.midY)
                    context.rotate(by: CGFloat(face.seen.roll?.doubleValue ?? 0))
                    // Rings from the outside in, each a little brighter.
                    context.setBlendMode(.lighten)
                    let rings = 24
                    for ring in 0...rings {
                        let part = CGFloat(ring) / CGFloat(rings), inset = part * box.width * 0.1
                        context.setFillColor(gray: part * part * (3 - 2 * part), alpha: 1)
                        context.fillEllipse(in: CGRect(x: -box.width * 0.52, y: -box.height * 0.57, width: box.width * 1.04, height: box.height * 1.29).insetBy(dx: inset, dy: inset))
                    }
                    context.restoreGState()
                }
            }
        }
    }

    // MARK: What the camera stored

    private func matte(_ option: CIImageOption) -> CIImage? {
        CIImage(contentsOf: original.url, options: [option: true, .applyOrientationProperty: true, .colorSpace: NSNull()])
    }

    private func carried(_ option: CIImageOption, _ area: EditArea) throws -> CIImage {
        guard let matte = matte(option) else {
            throw none(area, area.kind == .sky ? "this photo carries no mask of it; use object with a point on it" : "this photo carries no mask of it; only some photos of people do")
        }
        return matte
    }

    /// The camera's sky fades out before it reaches a roof, which left a bright
    /// rim there. This takes it up to the photo's own edges. Not all the way to
    /// black and white: where the camera was unsure, that made blotches. And not
    /// where a tower fades into fog: an edge there drew a bright line across it.
    private func edged(_ sky: CIImage) throws -> CIImage {
        let sky = sky.transformed(by: CGAffineTransform(translationX: -sky.extent.minX, y: -sky.extent.minY))
        let gain = CGFloat(1.5), less = CGFloat(-0.1)
        let edged = sky.applyingFilter("CIGuidedFilter", parameters: [
            "inputGuideImage": AreaMask.stretch(AreaMask.encoded(try smallPicture()), over: sky.extent),
            "inputRadius": max(sky.extent.width, sky.extent.height) * 0.006, "inputEpsilon": 0.001,
        ]).cropped(to: sky.extent).applyingFilter("CIColorMatrix", parameters: [
            "inputRVector": CIVector(x: gain, y: 0, z: 0, w: 0),
            "inputGVector": CIVector(x: 0, y: gain, z: 0, w: 0),
            "inputBVector": CIVector(x: 0, y: 0, z: gain, w: 0),
            "inputBiasVector": CIVector(x: less, y: less, z: less, w: 0),
        ]).applyingFilter("CIColorClamp")
        let side = max(sky.extent.width, sky.extent.height), wide = sky.clampedToExtent()
        func each(_ image: CIImage, _ curve: [CGFloat]) -> CIImage {
            let curve = CIVector(values: curve, count: 4)
            return image.applyingFilter("CIColorPolynomial", parameters: [
                "inputRedCoefficients": curve, "inputGreenCoefficients": curve, "inputBlueCoefficients": curve,
            ]).applyingFilter("CIColorClamp")
        }
        // 1 where the camera's sky is neither one nor the other over some width.
        let unsure = each(wide, [0, 5, -5, 0])
            .applyingFilter("CIMorphologyMinimum", parameters: ["inputRadius": side * 0.012])
            .applyingFilter("CIMorphologyMaximum", parameters: ["inputRadius": side * 0.034])
            .applyingFilter("CIGaussianBlur", parameters: ["inputRadius": side * 0.01])
        return wide.applyingFilter("CIGaussianBlur", parameters: ["inputRadius": side * 0.02])
            .applyingFilter("CIBlendWithMask", parameters: ["inputBackgroundImage": edged, "inputMaskImage": each(unsure, [0, 2, 0, 0])])
            .cropped(to: sky.extent)
    }

    private func depth(_ area: EditArea) throws -> CGImage {
        let all: [CIImageOption: Any] = [.applyOrientationProperty: true, .colorSpace: NSNull()]
        guard let map = CIImage(contentsOf: original.url, options: all.merging([.auxiliaryDisparity: true]) { $1 }) else {
            throw none(area, "this photo carries no depth; only portraits do")
        }
        let (width, height) = (Int(map.extent.width), Int(map.extent.height))
        let pixels = Self.pixels(map, map.extent, context)
        let near = stride(from: 0, to: pixels.count, by: 4).map { pixels[$0].isFinite ? Double(pixels[$0]) : 0 }
        // The far and near ends, without the few strays outside them.
        let sorted = near.sorted()
        let far = sorted[sorted.count / 100], close = sorted[sorted.count - 1 - sorted.count / 100]
        guard close > far else { throw none(area, "this photo's depth is flat") }
        let bytes = near.map { UInt8(255 * ColorPicker.range(min(1, max(0, ($0 - far) / (close - far))), from: area.from ?? 0, to: area.to ?? 1)) }
        guard let provider = CGDataProvider(data: Data(bytes) as CFData), let image = CGImage(
            width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 8, bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
            bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue), provider: provider, decode: nil, shouldInterpolate: true, intent: .defaultIntent
        ) else { throw PhotoCTLError.editFailed("The depth could not be read.") }
        return image
    }

    // MARK: Storing

    private func store(_ mask: CIImage, _ area: EditArea, side: CGFloat) throws -> Data {
        let mask = mask.transformed(by: CGAffineTransform(translationX: -mask.extent.minX, y: -mask.extent.minY))
        let scale = min(1, side / max(mask.extent.width, mask.extent.height))
        let frame = CGRect(x: 0, y: 0, width: (mask.extent.width * scale).rounded(), height: (mask.extent.height * scale).rounded())
        let small = scale < 1
            ? mask.clampedToExtent().applyingFilter("CILanczosScaleTransform", parameters: ["inputScale": scale]).cropped(to: frame)
            : mask
        let most = small.applyingFilter("CIAreaMaximum", parameters: ["inputExtent": CIVector(cgRect: frame)])
        guard Self.pixels(most, CGRect(x: 0, y: 0, width: 1, height: 1), context)[0] > 0.3 else {
            throw none(area, "none was found in this photo")
        }
        // Linear gray in and out, so the numbers stay what they are.
        let data = NSMutableData()
        guard let drawn = context.createCGImage(small, from: frame, format: .L8, colorSpace: CGColorSpace(name: CGColorSpace.linearGray)!),
              let file = CGImageDestinationCreateWithData(data, UTType.heic.identifier as CFString, 1, nil) else {
            throw PhotoCTLError.editFailed("The \(area.kind.rawValue) area could not be stored.")
        }
        CGImageDestinationAddImage(file, drawn, [kCGImageDestinationLossyCompressionQuality: 0.85] as CFDictionary)
        guard CGImageDestinationFinalize(file) else { throw PhotoCTLError.editFailed("The \(area.kind.rawValue) area could not be stored.") }
        return data as Data
    }

    private static func pixels(_ image: CIImage, _ frame: CGRect, _ context: CIContext) -> [Float] {
        let (width, height) = (Int(frame.width), Int(frame.height))
        var values = [Float](repeating: 0, count: width * height * 4)
        context.render(image, toBitmap: &values, rowBytes: width * 16, bounds: frame, format: .RGBAf, colorSpace: nil)
        return values
    }

    /// Runs Vision's async calls for a host that answers one request per thread.
    private func waiting<Value: Sendable>(_ work: @escaping @Sendable () async throws -> Value) throws -> Value {
        let gate = DispatchSemaphore(value: 0)
        let answer = Box<Result<Value, any Error>?>(nil)
        let task = Task.detached {
            do {
                let value = try await work()
                answer.update { $0 = .success(value) }
            } catch {
                answer.update { $0 = .failure(error) }
            }
            gate.signal()
        }
        guard gate.wait(timeout: .now() + max(1, (HostDeadline.remaining() ?? 120) - 1)) == .success, let result = answer.value else {
            task.cancel()
            throw PhotoCTLError.deadlineExceeded("Vision did not finish in time.")
        }
        do { return try result.get() } catch let error as PhotoCTLError { throw error } catch {
            throw PhotoCTLError.editFailed("Vision could not find the area: \(error.localizedDescription)")
        }
    }
}
