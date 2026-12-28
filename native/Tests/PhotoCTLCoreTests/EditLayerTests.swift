import CoreImage
import Foundation
import ImageIO
@testable import PhotoCTLCore
@testable import PhotoCTLKit
import Testing
import UniformTypeIdentifiers

private let left = EditArea(.oval, feather: 0, box: [0, 0, 0.3, 1])

@Suite struct EditLayerTests {
    @Test func changesFindTheirLayerByName() throws {
        let first = try EditVersion().merging(["contrast": 5], layers: [
            LayerChange("sky", areas: [left], settings: ["exposure": -0.5, "warmth": 5]),
            LayerChange("face", areas: [EditArea(.face)], amount: 40),
        ])
        let second = try first.merging([:], layers: [
            LayerChange("sky", settings: ["warmth": 0, "clarity": 10]),
            LayerChange("door", areas: [EditArea(.object, points: [[0.5, 0.5]])]),
            LayerChange("face", remove: true),
        ])
        #expect(second.settings.values == ["contrast": 5])
        #expect(second.layers.map(\.name) == ["sky", "door"])
        #expect(second.layers[0].settings.values == ["exposure": -0.5, "clarity": 10])
        #expect(second.layers[0].areas == [left])
    }

    @Test func thereIsNoLimitOnLayers() throws {
        let many = (0..<300).map { LayerChange("layer \($0)", areas: [left], settings: ["exposure": 0.1]) }
        let version = try EditVersion().merging([:], layers: many)
        #expect(version.layers.count == 300)
        #expect(EditRecord.decode(try EditRecord(version).encoded().data, formatIdentifier: EditRecord.formatIdentifier, formatVersion: EditRecord.formatVersion)?.version == version)
    }

    @Test(arguments: [
        LayerChange("new"), LayerChange(" ", areas: [left]), LayerChange("gone", remove: true), LayerChange("none", areas: []),
        LayerChange("a", areas: [left], settings: ["straighten": 1]), LayerChange("a", areas: [left], settings: ["cropX": 0]),
        LayerChange("a", areas: [left], settings: ["exposure": 9]), LayerChange("a", areas: [left], amount: 101),
        LayerChange("a", areas: [EditArea(.sky, combine: .subtract)]),
        LayerChange("a", areas: [EditArea(.linear, points: [[0, 0]])]), LayerChange("a", areas: [EditArea(.linear, points: [[0, 0], [0, 0]])]),
        LayerChange("a", areas: [EditArea(.polygon, points: [[0, 0], [1, 1]])]), LayerChange("a", areas: [EditArea(.brush, points: [[0, 0]])]),
        LayerChange("a", areas: [EditArea(.oval)]), LayerChange("a", areas: [EditArea(.oval, box: [0, 0, 0, 1])]),
        LayerChange("a", areas: [EditArea(.color)]), LayerChange("a", areas: [EditArea(.brightness)]),
        LayerChange("a", areas: [EditArea(.brightness, from: 0.6, to: 0.4)]), LayerChange("a", areas: [EditArea(.object)]),
        LayerChange("a", areas: [EditArea(.sky, points: [[0.5, 0.5]])]), LayerChange("a", areas: [EditArea(.face, points: [[0.5, 2]])]),
        LayerChange("a", areas: [EditArea(.face, feather: .nan)]),
    ])
    func badLayersAreRefused(_ change: LayerChange) {
        #expect(throws: PhotoCTLError.self) { try EditVersion().merging([:], layers: [change]) }
    }

    @Test func aRequestIsReadAsAnAgentWritesIt() throws {
        let text = """
        [{"name": "case", "areas": [{"kind": "object", "points": [[0.5, 1]], "exclude": [[0, 0]]}, {"kind": "sky", "combine": "subtract"}], "settings": {"exposure": 1}}]
        """
        let layers = try JSONDecoder().decode([LayerChange].self, from: Data(text.utf8))
        #expect(layers == [LayerChange(
            "case", areas: [EditArea(.object, points: [[0.5, 1]], exclude: [[0, 0]]), EditArea(.sky, combine: .subtract)], settings: ["exposure": 1]
        )])
        for wrong in [
            #"{"name": "a", "area": []}"#, #"{"name": "a", "areas": [{"kind": "moon"}]}"#, #"{"name": "a", "areas": [{"kind": "sky", "fether": 1}]}"#,
            #"{"name": "a", "areas": [{"kind": "sky", "combine": "xor"}]}"#,
        ] {
            #expect(throws: PhotoCTLError.self) { try JSONDecoder().decode(LayerChange.self, from: Data(wrong.utf8)) }
        }
    }

    @Test func whatWasFoundStaysUntilTheAreaChanges() throws {
        var version = try EditVersion().merging([:], layers: [LayerChange("a", areas: [EditArea(.face)])])
        version.layers[0].areas[0].mask = Data([1, 2, 3])
        #expect(try version.merging([:], layers: [LayerChange("a", areas: [EditArea(.face)], amount: 50)]).layers[0].areas[0].mask == Data([1, 2, 3]))
        #expect(try version.merging([:], layers: [LayerChange("a", areas: [EditArea(.face, feather: 5)])]).layers[0].areas[0].mask == Data([1, 2, 3]))
        #expect(try version.merging([:], layers: [LayerChange("a", areas: [EditArea(.face, points: [[0.5, 0.5]])])]).layers[0].areas[0].mask == nil)
    }

    @Test func masksAreStoredOnceAndTheOldestVersionsMakeRoom() throws {
        let mask = Data((0..<20_000).map { _ in UInt8.random(in: 0...255) })
        func version(_ step: Int) throws -> EditVersion {
            var version = try EditVersion().merging(["exposure": Double(step) / 100], layers: [LayerChange("a", areas: [EditArea(.face)])])
            version.layers[0].areas[0].mask = mask
            return version
        }
        var record = EditRecord(try version(1))
        for step in 2...10 { record = record.advanced(to: try version(step)) }
        let data = try record.encoded().data
        #expect(data.count < 30_000)
        let read = { EditRecord.decode($0, formatIdentifier: EditRecord.formatIdentifier, formatVersion: EditRecord.formatVersion) }
        #expect(read(data) == record)
        // What was left out is not counted as a version to go back to.
        let fewer = try record.encoded(maxBytes: data.count - 1)
        let less = try #require(read(fewer.data))
        #expect(less == fewer.record && less.trimmed && !record.trimmed)
        #expect(less.version == record.version && less.history == Array(record.history.dropFirst()))
        #expect(throws: PhotoCTLError.self) { try record.encoded(maxBytes: 1000) }
        // A mask that is missing cannot be drawn, so the record is not ours to change.
        record.version.layers[0].areas[0].mask = nil
        #expect(read(try record.encoded().data) == nil)
    }

    @Test func aReplyNamesAreasOnlyForStatus() throws {
        let record = EditRecord(try EditVersion().merging([:], layers: [LayerChange("a", areas: [left], settings: ["exposure": 1])]))
        func layer(_ action: EditAction) -> LayerSummary {
            EditPayload(id: 1, localIdentifier: "A", action: action, edit: "photoctl", record: record, saved: false).layers[0]
        }
        #expect(layer(.status).areas == [left])
        #expect(layer(.preview).areas == nil && layer(.preview).settings["exposure"] == 1)
    }

    @Test func aReadyLayerNeedsOnlyItsName() throws {
        let sky = ReadyLayer("sky", areas: [EditArea(.sky)], coverage: 0.4, middle: [0.5, 0.2])
        var asked = 0
        func ready() -> [ReadyLayer] { asked += 1; return [sky] }
        let used = try EditVersion().merging([:], layers: [LayerChange("sky", settings: ["exposure": -0.5])], ready: ready)
        #expect(used.layers == [EditLayer(name: "sky", areas: [EditArea(.sky)], settings: try EditSettings(["exposure": -0.5]))])
        // Once it is a layer, or with areas of its own, nothing is looked for.
        _ = try used.merging([:], layers: [LayerChange("sky", amount: 50), LayerChange("door", areas: [left])], ready: ready)
        #expect(asked == 1)
        do {
            _ = try EditVersion().merging([:], layers: [LayerChange("moon", settings: ["exposure": 1])], ready: ready)
            Issue.record("a layer without areas was taken")
        } catch { #expect("\(error)".contains("moon") && "\(error)".contains("sky")) }
    }

    @Test func faceAndFacesAreTheSameReadyLayer() throws {
        let faces = ReadyLayer("faces", areas: [EditArea(.face)], coverage: 0.01)
        let used = try EditVersion().merging([:], layers: [LayerChange("face", settings: ["exposure": 0.5])], ready: { [faces] })
        #expect(used.layers.map(\.name) == ["faces"])
        let more = try used.merging([:], layers: [LayerChange("face", amount: 50)])
        #expect(more.layers.map(\.name) == ["faces"] && more.layers[0].amount == 50)
        // One drawn by hand keeps the name it was given.
        #expect(try used.merging([:], layers: [LayerChange("face", areas: [left])]).layers.map(\.name) == ["faces", "face"])
    }

    @Test func aPreviewMayStartWithThePhotoAsItIs() throws {
        #expect(try EditCommand(action: .preview).outcome(from: nil) == EditRecord(EditVersion()))
        #expect(throws: PhotoCTLError.self) { try EditCommand(action: .apply).outcome(from: nil) }
    }

    @Test func aDraftBelongsToItsPhoto() throws {
        let drafts = EditDrafts()
        let version = try EditVersion().merging(["exposure": 1])
        let id = drafts.keep(version, of: "A")
        #expect(drafts.keep(version, of: "A") == id)
        #expect(drafts.latest(of: "A") == id)
        #expect(drafts.latest(of: "B") == nil)
        // Looking again at what is saved makes that the last one.
        #expect(drafts.keep(EditVersion(), of: "D") == drafts.latest(of: "D"))
        #expect(drafts.keep(version, of: "A") == drafts.latest(of: "A"))
        // A fresh look leaves an unsaved one behind, and says so once.
        let left = drafts.keep(version, of: "E")
        #expect(drafts.unsaved(of: "E", saved: EditVersion()) == left)
        #expect(drafts.unsaved(of: "E", saved: version) == nil)
        #expect(drafts.unsaved(of: "B", saved: EditVersion()) == nil)
        _ = drafts.keep(EditVersion(), of: "E")
        #expect(drafts.unsaved(of: "E", saved: EditVersion()) == nil)
        #expect(EditCommand(action: .preview).isLook)
        #expect(!EditCommand(action: .preview, changes: ["exposure": 1]).isLook && !EditCommand(action: .preview, draft: id).isLook)
        drafts.saved("A")
        #expect(drafts.latest(of: "A") == nil)
        #expect(try drafts.draft(id, of: "A").version == version)
        #expect(throws: PhotoCTLError.self) { try drafts.draft(id, of: "B") }
        let sky = ReadyLayer("sky", areas: [EditArea(.sky)], coverage: 0.4)
        #expect(try drafts.draft(drafts.keep(EditVersion(), ready: [sky], of: "A"), of: "A").ready == [sky])
        // Many others later it is still there, because it was used.
        for step in 1...600 {
            _ = drafts.keep(try EditVersion().merging(["warmth": Double(step) / 10]), of: "C")
            if step % 300 == 0 { #expect(try drafts.draft(id, of: "A").version == version) }
        }
        let next = try EditCommand(action: .apply, changes: ["warmth": 5], draft: id).outcome(from: nil, drafted: version)
        #expect(next?.version.settings.values == ["exposure": 1, "warmth": 5])
    }
}

/// Layers over a 400x300 picture with a dark, a middle, and a light band.
@Suite struct AreaMaskTests {
    private func draw(_ layers: [LayerChange], _ settings: [String: Double] = [:], width: Int? = nil, zoom: PreviewZoom? = nil) throws -> CGImage {
        let url = try EditRendererTests.original()
        defer { try? FileManager.default.removeItem(at: url) }
        let original = try PhotoOriginal(url)
        let version = try AreaFinder(original).resolve(EditVersion().merging(settings, layers: layers))
        let picture = try EditRenderer(original, version: version).picture(width: width, zoom: zoom)
        return CIContext().createCGImage(picture, from: picture.extent, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!)!
    }

    /// Green, 0...255, at a point in fractions from the top left.
    private func green(_ image: CGImage, _ x: Double, _ y: Double) -> Int {
        let place = CGRect(x: Int(x * Double(image.width - 1)), y: Int(y * Double(image.height - 1)), width: 1, height: 1)
        var pixel = [UInt8](repeating: 0, count: 4)
        let context = CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: CGColorSpace(name: CGColorSpace.displayP3)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
        context.draw(image.cropping(to: place)!, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        return Int(pixel[1])
    }

    /// How much brighter a layer over `areas` makes each point of the middle band and of the two others.
    private func lift(_ areas: [EditArea], amount: Double = 100, at points: [(Double, Double)]) throws -> [Int] {
        let plain = try draw([]), image = try draw([LayerChange("a", areas: areas, amount: amount, settings: ["exposure": 0.8])])
        return points.map { green(image, $0.0, $0.1) - green(plain, $0.0, $0.1) }
    }

    @Test func drawnAreasLandWhereTheyAreAsked() throws {
        let box = EditArea(.oval, feather: 0, box: [0.4, 0.1, 0.2, 0.2])
        let inBox = [(0.5, 0.2), (0.5, 0.8)]
        var change = try lift([box], at: inBox)
        #expect(change[0] > 20 && change[1] == 0)
        change = try lift([EditArea(.oval, invert: true, feather: 0, box: box.box)], at: inBox)
        #expect(change[0] == 0 && change[1] > 20)
        change = try lift([EditArea(.polygon, feather: 0, points: [[0.4, 0], [0.6, 0], [0.6, 0.3], [0.4, 0.3]])], at: inBox)
        #expect(change[0] > 20 && change[1] == 0)
        change = try lift([EditArea(.brush, feather: 0, points: [[0.4, 0.8], [0.6, 0.8]], size: 0.1)], at: inBox)
        #expect(change[0] == 0 && change[1] > 20)
        change = try lift([EditArea(.linear, points: [[0.5, 0], [0.5, 1]])], at: [(0.5, 0.02), (0.5, 0.5), (0.5, 0.98)])
        #expect(change[0] > change[1] + 5 && change[1] > change[2] + 5 && change[2] <= 1)
    }

    @Test func anOvalTurnsClockwise() throws {
        // A wide, thin oval at 45 degrees runs from the top left to the bottom right.
        let change = try lift([EditArea(.oval, feather: 0, box: [0.3, 0.45, 0.4, 0.1], angle: 45)], at: [(0.42, 0.39), (0.58, 0.39)])
        #expect(change[0] > 20 && change[1] == 0)
    }

    @Test func areasCombineInOrderAndAmountScalesThem() throws {
        let wide = EditArea(.oval, feather: 0, box: [0.35, 0, 0.3, 1]), low = EditArea(.polygon, combine: .subtract, feather: 0, points: [[0, 0.5], [1, 0.5], [1, 1], [0, 1]])
        var change = try lift([wide, low], at: [(0.5, 0.3), (0.5, 0.7)])
        #expect(change[0] > 20 && change[1] == 0)
        var inside = low
        inside.combine = .intersect
        change = try lift([wide, inside], at: [(0.5, 0.3), (0.5, 0.7)])
        #expect(change[0] == 0 && change[1] > 20)
        let half = try lift([wide], amount: 50, at: [(0.5, 0.3)])[0]
        #expect(half > 8 && half < 20)
    }

    @Test func pixelsArePickedByColorAndBrightness() throws {
        let bands = [(0.15, 0.5), (0.5, 0.5), (0.85, 0.5)]
        var change = try lift([EditArea(.brightness, from: 0.3, to: 0.6)], at: bands)
        #expect(change[0] == 0 && change[1] > 20 && change[2] == 0)
        change = try lift([EditArea(.brightness, to: 0.25)], at: bands)
        #expect(change[0] > 5 && change[1] == 0 && change[2] == 0)
        change = try lift([EditArea(.color, points: [[0.5, 0.5]], tolerance: 10)], at: bands)
        #expect(change[0] == 0 && change[1] > 20 && change[2] == 0)
    }

    @Test func theWholePhotoEditDoesNotMoveAnArea() throws {
        // Three stops brighter, nothing would be left between 0.3 and 0.6.
        let layer = LayerChange("a", areas: [EditArea(.brightness, from: 0.3, to: 0.6)], settings: ["saturation": -100, "exposure": -2])
        let image = try draw([layer], ["exposure": 1])
        #expect(green(image, 0.5, 0.5) < green(try draw([], ["exposure": 1]), 0.5, 0.5) - 40)
    }

    @Test func aStoredMaskFitsAnyPhotoSize() throws {
        let url = try EditRendererTests.original()
        defer { try? FileManager.default.removeItem(at: url) }
        // White over the top left quarter.
        let small = try AreaMask.bitmap(width: 100, height: 75) { $0.fill(CGRect(x: 0, y: 37, width: 50, height: 38)) }
        let file = NSMutableData()
        let writer = CGImageDestinationCreateWithData(file, UTType.png.identifier as CFString, 1, nil)!
        CGImageDestinationAddImage(writer, small, nil)
        #expect(CGImageDestinationFinalize(writer))
        var layer = EditLayer(name: "a", areas: [EditArea(.sky)])
        layer.areas[0].mask = file as Data
        for width in [80, 400] {
            let (_, coverage) = try EditRenderer(PhotoOriginal(url), version: EditVersion(layers: [layer])).highlight(layer, width: width)
            #expect(abs(coverage - 0.25) < 0.03)
            let mask = try AreaMask.draw(layer, guide: PhotoOriginal(url).open(side: width))
            let drawn = CIContext().createCGImage(mask, from: mask.extent)!
            #expect(green(drawn, 0.2, 0.2) > 250 && green(drawn, 0.8, 0.2) < 5 && green(drawn, 0.2, 0.8) < 5)
        }
    }

    @Test func laterLayersDrawOverEarlierOnes() throws {
        let all = EditArea(.brightness, from: 0)
        let gray = LayerChange("gray", areas: [all], settings: ["saturation": -100])
        let warm = LayerChange("warm", areas: [all], settings: ["warmth": 60])
        func redness(_ image: CGImage) -> Int {
            let mean = CIImage(cgImage: image).applyingFilter("CIAreaAverage", parameters: ["inputExtent": CIVector(cgRect: CGRect(x: 0, y: 0, width: 400, height: 300))])
            var pixel = [UInt8](repeating: 0, count: 4)
            CIContext().render(mean, toBitmap: &pixel, rowBytes: 4, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!)
            return Int(pixel[0]) - Int(pixel[2])
        }
        #expect(redness(try draw([gray, warm])) > 10)
        #expect(abs(redness(try draw([warm, gray]))) <= 1)
    }

    @Test func aZoomShowsTheSavedPixels() throws {
        let layers = [LayerChange("a", areas: [EditArea(.oval, box: [0.2, 0.2, 0.6, 0.6])], settings: ["exposure": 0.7, "clarity": 50, "shadows": 30])]
        let frame: [String: Double] = ["straighten": 5, "cropAspect": 1.5, "cropScale": 0.7, "cropX": 0.4, "cropY": 0.6]
        let whole = try draw(layers, frame)
        let zoom = try PreviewZoom([0.4, 0.6])
        let part = try draw(layers, frame, width: 80, zoom: zoom)
        let area = zoom.area(in: CGRect(x: 0, y: 0, width: whole.width, height: whole.height), longestSide: 80)
        #expect(CGSize(width: part.width, height: part.height) == area.size)
        let same = whole.cropping(to: CGRect(x: area.minX, y: CGFloat(whole.height) - area.maxY, width: area.width, height: area.height))!
        for (x, y) in [(0.1, 0.1), (0.5, 0.5), (0.9, 0.2), (0.3, 0.9)] {
            #expect(abs(green(part, x, y) - green(same, x, y)) <= 2)
        }
    }

    @Test func eachThingFoundHasAPointOnIt() throws {
        // A ring on the left, whose middle is not on it, and a block on the right.
        var made: CVPixelBuffer?
        CVPixelBufferCreate(nil, 100, 50, kCVPixelFormatType_OneComponent8, nil, &made)
        let buffer = try #require(made)
        CVPixelBufferLockBaseAddress(buffer, [])
        let pixels = CVPixelBufferGetBaseAddress(buffer)!.assumingMemoryBound(to: UInt8.self)
        let row = CVPixelBufferGetBytesPerRow(buffer)
        func label(_ x: Int, _ y: Int) -> UInt8 {
            let ring = (10..<30).contains(x) && (10..<30).contains(y) && !((15..<25).contains(x) && (15..<25).contains(y))
            return ring ? 1 : (80..<90).contains(x) && (40..<50).contains(y) ? 2 : 0
        }
        for y in 0..<50 { for x in 0..<100 { pixels[y * row + x] = label(x, y) } }
        CVPixelBufferUnlockBaseAddress(buffer, [])
        let points = AreaFinder.points(on: buffer)
        #expect(points.count == 2)
        for (index, point) in points { #expect(label(Int(point[0] * 100), Int(point[1] * 50)) == UInt8(index)) }
    }

    @Test func aShapeKnowsHowMuchItCoversAndWhere() {
        let face = AreaFinder.Shape(ovals: [CGRect(x: 0, y: 0.5, width: 0.5, height: 0.5)])
        #expect(abs(face.coverage - 0.25 * .pi / 4) < 0.005)
        #expect(abs(face.middle[0] - 0.25) < 0.01 && abs(face.middle[1] - 0.25) < 0.01)
        let left = AreaFinder.Shape(ovals: [CGRect(x: -20, y: -10, width: 20.25, height: 21)])
        #expect(abs(face.share(in: left) - 0.5) < 0.05)
        #expect(AreaFinder.Shape(ovals: []).share(in: face) == 0)
        #expect(abs(face.within(left).coverage - face.coverage / 2) < 0.02)
        #expect(zip(face.box ?? [], [0, 0, 0.5, 0.5]).allSatisfy { abs($0 - $1) < 0.03 } && face.box != nil)
        #expect(AreaFinder.Shape(ovals: []).box == nil)
    }

    @Test func eachOfAFewFacesIsALayerWithItsPersonsNumber() {
        let left = CGRect(x: 0.1, y: 0.6, width: 0.2, height: 0.2), right = CGRect(x: 0.6, y: 0.6, width: 0.2, height: 0.2)
        let people = [CGRect(x: 0.5, y: 0.1, width: 0.4, height: 0.8), CGRect(x: 0, y: 0.1, width: 0.4, height: 0.8)].map { AreaFinder.Shape(ovals: [$0]) }
        let own = AreaFinder.apart([right, left], people: people)
        #expect(own.map(\.name) == ["face 1", "face 2"] && own[0].middle == [0.7, 0.3])
        // One person is missing: from the left.
        #expect(AreaFinder.apart([right, left], people: [people[0]])[0].middle == [0.2, 0.3])
        #expect(AreaFinder.apart([left], people: people).isEmpty)
    }

    @Test func aPlainPictureOffersNoPeopleOrSky() throws {
        let url = try EditRendererTests.original()
        defer { try? FileManager.default.removeItem(at: url) }
        let names = Set(try AreaFinder(PhotoOriginal(url)).ready().map(\.name))
        #expect(names.isSubset(of: ["subject", "background"]))
    }

    @Test func aPhotoWithoutTheAreaSaysSo() throws {
        for kind in [EditArea.Kind.sky, .hair, .face] {
            #expect(throws: PhotoCTLError.self) { try draw([LayerChange("a", areas: [EditArea(kind)], settings: ["exposure": 1])]) }
        }
        #expect(throws: PhotoCTLError.self) { try draw([LayerChange("a", areas: [EditArea(.depth, to: 0.5)], settings: ["exposure": 1])]) }
    }
}

@Suite struct CanvasTests {
    /// Wide enough to be drawn in strips, with detail everywhere.
    private let picture = CIFilter(name: "CIRandomGenerator")!.outputImage!
        .applyingFilter("CIColorMatrix", parameters: ["inputAVector": CIVector(x: 0, y: 0, z: 0, w: 0), "inputBiasVector": CIVector(x: 0, y: 0, z: 0, w: 1)])
        .applyingFilter("CIColorClamp")
        .cropped(to: CGRect(x: 0, y: 0, width: 1700, height: 1100))

    private func values(_ image: CIImage) -> [Float] {
        var values = [Float](repeating: 0, count: Int(image.extent.width * image.extent.height) * 4)
        Canvas.context.render(image, toBitmap: &values, rowBytes: Int(image.extent.width) * 16, bounds: image.extent, format: .RGBAf, colorSpace: CGColorSpace(name: CGColorSpace.extendedLinearSRGB)!)
        return values
    }

    @Test func paintingInStripsMatchesPaintingAtOnce() throws {
        func blur(_ image: CIImage) -> CIImage {
            image.clampedToExtent().applyingFilter("CIGaussianBlur", parameters: ["inputRadius": 12]).cropped(to: image.extent)
        }
        let canvas = try Canvas(picture), part = CGRect(x: 10, y: 30, width: 1600, height: 1000)
        #expect(Canvas.rows(width: part.width) < part.height)
        try canvas.paint(part, reach: 60, blur)
        let expected = try Canvas(blur(picture).cropped(to: part).composited(over: picture))
        let most = zip(values(canvas.image), values(expected.image)).map { abs($0 - $1) }.max()!
        #expect(most < 0.005)
    }

    @Test func aMaskKnowsWhereItIsMarked() throws {
        let black = CIImage(color: .black).cropped(to: CGRect(x: 0, y: 0, width: 64, height: 48))
        let mark = CGRect(x: 5, y: 7, width: 20, height: 9)
        #expect(try Canvas(CIImage(color: .white).cropped(to: mark).composited(over: black), gray: true).marked() == mark)
        #expect(try Canvas(black, gray: true).marked().isNull)
    }

    @Test func layersThatSearchTheSameShareWhatWasFound() throws {
        var found = EditArea(.object, points: [[0.5, 0.5]])
        found.mask = Data([1])
        var other = EditArea(.object, combine: .subtract, invert: true, feather: 9, points: [[0.5, 0.5]])
        other.reuse(found)
        #expect(other.mask == found.mask && other.invert && other.feather == 9)
        var elsewhere = EditArea(.object, points: [[0.1, 0.5]])
        elsewhere.reuse(found)
        #expect(elsewhere.mask == nil)
    }
}
