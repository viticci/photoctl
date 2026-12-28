import CoreImage
import Foundation
import ImageIO
@testable import PhotoCTLCore
@testable import PhotoCTLKit
import Testing
import UniformTypeIdentifiers

@Suite struct EditSettingsTests {
    @Test func changesLandOnTopOfEarlierSettings() throws {
        let first = try EditSettings(["exposure": 0.5, "warmth": 20])
        #expect(try first.merging(["warmth": 30, "contrast": 10]).values == ["exposure": 0.5, "warmth": 30, "contrast": 10])
        #expect(try first.merging(["warmth": 0]).values == ["exposure": 0.5])
    }

    @Test(arguments: [
        ["exposure": 3.1], ["exposure": .nan], ["highlights": 1], ["sepia": 1], ["cropX": 1.1],
        ["cropAspect": 0.05], ["cropAspect": 11], ["cropScale": 0], ["cropWidth": 0.5],
    ])
    func badSettingsAreRefused(_ raw: [String: Double]) {
        #expect(throws: PhotoCTLError.self) { try EditSettings(raw) }
    }

    @Test func whatWouldDoNothingIsRefused() {
        #expect(throws: PhotoCTLError.self) { try EditVersion().merging(["cropX": 0.2]) }
        // A crop that is there can be moved by itself.
        #expect(throws: Never.self) { try EditVersion().merging(["cropScale": 0.9]).merging(["cropY": 0.4]) }
        #expect(throws: Never.self) { try HostRequest(operation: "edit", asset: "1", action: "preview", settings: ["cropY": 0.4]).validate() }
        #expect(throws: PhotoCTLError.self) { try EditArea(.oval, box: [1.2, 0.5, 0.3, 0.3]).validate() }
        #expect(throws: Never.self) { try EditArea(.oval, box: [-0.2, 0.5, 0.3, 0.3]).validate() }
    }

    @Test func aFullCropIsNoCrop() throws {
        #expect(try EditSettings(["cropAspect": 0, "cropScale": 1, "cropX": 0.2, "cropY": 0]).isEmpty)
        let square = try EditSettings(["cropAspect": 1, "cropX": 0])
        #expect(try square.merging(["cropAspect": 0]).isEmpty)
        #expect(try square.merging(["cropScale": 0.5]).values == ["cropAspect": 1, "cropX": 0, "cropScale": 0.5])
    }

    @Test(arguments: [
        (["cropAspect": 1], CGRect(x: 0, y: 500, width: 3000, height: 3000)),
        (["cropAspect": 0.8, "cropY": 0], CGRect(x: 0, y: 250, width: 3000, height: 3750)),
        (["cropAspect": 16.0 / 9, "cropY": 1], CGRect(x: 0, y: 0, width: 3000, height: 1688)),
        (["cropScale": 0.5, "cropX": 0.9, "cropY": 0.5], CGRect(x: 1500, y: 1000, width: 1500, height: 2000)),
        (["cropAspect": 1, "cropScale": 0.1, "cropX": 0.5, "cropY": 0.25], CGRect(x: 1350, y: 2850, width: 300, height: 300)),
    ] as [([String: Double], CGRect)])
    func aCropHasTheShapeAskedForAndStaysInside(_ settings: [String: Double], _ expected: CGRect) throws {
        // Photos' own frame has its corner anywhere, as a straightened one does.
        let frame = CGRect(x: -1500, y: -2000, width: 3000, height: 4000)
        #expect(try EditSettings(settings).crop(in: frame) == expected.offsetBy(dx: -1500, dy: -2000))
    }

    @Test func undoWalksBackToTheOriginal() throws {
        let apply = { (record: EditRecord?, changes: [String: Double]) in
            try EditCommand(action: .apply, changes: changes).outcome(from: record)
        }
        let first = try apply(nil, ["exposure": 1])
        let second = try apply(first, ["warmth": 10])
        #expect(second?.version.settings.values == ["exposure": 1, "warmth": 10])
        let undo = EditCommand(action: .undo)
        #expect(try undo.outcome(from: second) == first)
        #expect(try undo.outcome(from: first) == nil)
        #expect(try EditCommand(action: .revert).outcome(from: second) == nil)
    }

    @Test func freshStartsFromTheOriginalAndTheSameEditAddsNoVersion() throws {
        let first = EditRecord(EditVersion(settings: try EditSettings(["exposure": 1])))
        let fresh = try EditCommand(action: .apply, changes: ["warmth": 10], fresh: true).outcome(from: first)
        #expect(fresh?.version.settings.values == ["warmth": 10])
        #expect(try EditCommand(action: .apply, changes: ["exposure": 1]).outcome(from: first) == first)
        #expect(throws: PhotoCTLError.self) { try EditCommand(action: .apply).outcome(from: nil) }
    }

    @Test func historyIsBounded() throws {
        var record = EditRecord(EditVersion(settings: try EditSettings(["exposure": 0.01])))
        for step in 2...50 { record = record.advanced(to: EditVersion(settings: try EditSettings(["exposure": Double(step) / 100]))) }
        #expect(record.history.count == EditRecord.maxHistory)
        #expect(record.history.last?.settings["exposure"] == 0.49)
        // The oldest version kept is not the original, so undo must not go there.
        let undo = EditCommand(action: .undo)
        for _ in 1...EditRecord.maxHistory { record = try #require(try undo.outcome(from: record)) }
        #expect(record.history.isEmpty && record.trimmed)
        #expect(throws: PhotoCTLError.self) { try undo.outcome(from: record) }
        #expect(try EditCommand(action: .revert).outcome(from: record) == nil)
    }

    @Test func onlyPhotoCTLsOwnRecordIsRead() throws {
        let record = EditRecord(EditVersion(settings: try EditSettings(["exposure": 1])), history: [EditVersion(settings: try EditSettings(["tint": 5]))])
        let data = try record.encoded().data
        let id = EditRecord.formatIdentifier, version = EditRecord.formatVersion
        #expect(EditRecord.decode(data, formatIdentifier: id, formatVersion: version) == record)
        #expect(EditRecord.decode(data, formatIdentifier: "com.apple.photo", formatVersion: version) == nil)
        #expect(EditRecord.decode(data, formatIdentifier: id, formatVersion: "2") == nil)
        #expect(EditRecord.decode(Data("{}".utf8), formatIdentifier: id, formatVersion: version) == nil)
    }

    /// A record is read from the library, where anything could have written it.
    /// One that cannot be drawn used to stop the host.
    @Test func aDamagedRecordIsNotRead() throws {
        func reads(_ area: [String: Any], amount: Double = 100, exposure: Double = 1) throws -> Bool {
            let layer: [String: Any] = ["name": "a", "amount": amount, "settings": ["exposure": exposure], "areas": [area]]
            let data = try PropertyListSerialization.data(fromPropertyList: [
                "version": ["settings": [String: Double](), "layers": [layer]] as [String: Any], "history": [Any](), "masks": [String: Data](),
            ] as [String: Any], format: .binary, options: 0)
            return EditRecord.decode(data, formatIdentifier: EditRecord.formatIdentifier, formatVersion: EditRecord.formatVersion) != nil
        }
        let oval: [String: Any] = ["kind": "oval", "box": [0.2, 0.2, 0.5, 0.5]]
        #expect(try reads(oval))
        #expect(try reads(["kind": "color", "points": [[0.5, 0.5]], "samples": [[0.5, 0.5, 0.5]]]))
        #expect(try !reads(oval, amount: 900))
        #expect(try !reads(oval, exposure: 90))
        for bad: [String: Any] in [
            ["kind": "linear"], ["kind": "oval"], ["kind": "brush", "points": [[0.5]], "size": 0.1],
            ["kind": "color", "points": [[0.5, 0.5]], "samples": [[0.5]]],
        ] {
            #expect(try !reads(bad), "\(bad)")
        }
    }

    @Test func editingIsOffUntilTurnedOn() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        #expect(throws: PhotoCTLError.editingOff) { try EditingSwitch.require(directory: folder) }
        let file = folder.appendingPathComponent(EditingSwitch.fileName)
        try FileManager.default.createSymbolicLink(at: file, withDestinationURL: URL(fileURLWithPath: "/etc/hosts"))
        #expect(!EditingSwitch.isOn(directory: folder))
        try FileManager.default.removeItem(at: file)
        try Data().write(to: file)
        #expect(EditingSwitch.isOn(directory: folder))
    }

    @Test func editRequestsAreChecked() throws {
        try HostRequest(operation: "edit", asset: "1", action: "apply", settings: ["exposure": 1]).validate()
        for bad in [
            HostRequest(operation: "edit", asset: "1", action: "delete"),
            HostRequest(operation: "edit", action: "revert"),
            HostRequest(operation: "edit", asset: "1", action: "revert", settings: ["exposure": 1]),
            HostRequest(operation: "edit", asset: "1", action: "apply", settings: ["exposure": 9]),
            HostRequest(operation: "edit", argv: ["stats"], asset: "1", action: "status"),
            HostRequest(operation: "status", action: "apply"),
            HostRequest(operation: "edit", asset: "1", action: "apply", settings: ["exposure": 1], zoom: [0.5, 0.5]),
            HostRequest(operation: "edit", asset: "1", action: "undo", layers: [LayerChange("a", remove: true)]),
            HostRequest(operation: "edit", asset: "1", action: "apply", highlight: "a"),
            HostRequest(operation: "edit", asset: "1", action: "apply", compare: true),
            HostRequest(operation: "edit", asset: "1", action: "preview", zoom: [0.5, 0.5], compare: true),
            HostRequest(operation: "edit", asset: "1", action: "preview", highlight: "a", compare: true),
            HostRequest(operation: "edit", asset: "1", action: "apply", fresh: true, draft: "1a"),
            HostRequest(operation: "status", layers: []),
            HostRequest(operation: "edit", asset: "1", action: "preview", settings: ["exposure": 1], zoom: [0.5]),
            HostRequest(operation: "edit", asset: "1", action: "preview", settings: ["exposure": 1], zoom: [0.5, 2]),
        ] {
            #expect(throws: PhotoCTLError.self) { try bad.validate() }
        }
    }
}

/// Draws small synthetic pictures, so the direction of every slider is pinned.
@Suite struct EditRendererTests {
    /// 400x300: a dark, a middle, and a light vertical band, muted red.
    static func original(orientation: Int = 1) throws -> URL {
        let bands = [0.15, 0.45, 0.8].enumerated().map { index, level in
            CIImage(color: CIColor(red: min(1, level * 1.2), green: level, blue: level))
                .cropped(to: CGRect(x: index * 400 / 3, y: 0, width: 134, height: 300))
        }
        let image = bands.dropFirst().reduce(bands[0]) { $1.composited(over: $0) }
            .cropped(to: CGRect(x: 0, y: 0, width: 400, height: 300))
            .settingProperties([kCGImagePropertyOrientation as String: orientation])
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).jpg")
        try CIContext().writeJPEGRepresentation(of: image, to: url, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!)
        return url
    }

    private func render(_ settings: [String: Double], orientation: Int = 1) throws -> CIImage {
        let url = try Self.original(orientation: orientation)
        defer { try? FileManager.default.removeItem(at: url) }
        let picture = try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(settings))).picture()
        // Core Image reads the file only when it draws, so draw before it goes.
        return CIImage(cgImage: CIContext().createCGImage(picture, from: picture.extent)!)
    }

    /// Mean red, green, and blue, 0...1, of one band.
    private func band(_ image: CIImage, _ index: Int) -> [Float] {
        let area = CGRect(x: 40 + index * 133, y: 100, width: 50, height: 100)
        let mean = image.applyingFilter("CIAreaAverage", parameters: ["inputExtent": CIVector(cgRect: area)])
        var pixel = [Float](repeating: 0, count: 4)
        CIContext().render(mean, toBitmap: &pixel, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBAf, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!)
        return Array(pixel.prefix(3))
    }
    private func light(_ image: CIImage, _ index: Int) -> Float { band(image, index).reduce(0, +) / 3 }
    private func color(_ image: CIImage) -> Float { let c = band(image, 1); return c.max()! - c.min()! }

    @Test func lightSlidersMoveTheRightWay() throws {
        let plain = try render(["clarity": 0.001])
        #expect(light(try render(["exposure": 1]), 1) > light(plain, 1) + 0.05)
        #expect(light(try render(["brightness": 50]), 1) > light(plain, 1) + 0.05)
        #expect(light(try render(["shadows": 80]), 0) > light(plain, 0) + 0.01)
        #expect(light(try render(["highlights": -100]), 2) < light(plain, 2) - 0.01)
        #expect(light(try render(["blackPoint": 80]), 0) < light(plain, 0) - 0.05)
        let contrast = try render(["contrast": 60])
        #expect(light(contrast, 0) < light(plain, 0) && light(contrast, 2) > light(plain, 2))
    }

    /// Bright skin turned redder, because each color was darkened by itself.
    @Test func highlightsKeepTheirColor() throws {
        func ratio(_ image: CIImage) -> Float {
            let linear = band(image, 2).map { pow(($0 + 0.055) / 1.055, 2.4) }
            return linear[0] / linear[1]
        }
        #expect(abs(ratio(try render(["highlights": -100])) - ratio(try render(["clarity": 0.001]))) < 0.02)
    }

    @Test func colorSlidersMoveTheRightWay() throws {
        let plain = band(try render(["clarity": 0.001]), 1)
        let warm = band(try render(["warmth": 40]), 1)
        #expect(warm[0] - warm[2] > plain[0] - plain[2] + 0.03)
        let magenta = band(try render(["tint": 50]), 1)
        #expect(magenta[1] - magenta[0] < plain[1] - plain[0] - 0.01)
        #expect(color(try render(["saturation": -100])) < 0.01)
        #expect(color(try render(["vibrance": 80])) > plain.max()! - plain.min()!)
    }

    @Test func cropIsMeasuredFromTheTopLeft() throws {
        let image = try render(["cropAspect": 2.0 / 3, "cropScale": 0.5, "cropX": 0, "cropY": 0])
        #expect(image.extent.size == CGSize(width: 100, height: 150))
        let dark = CIImage(cgImage: CIContext().createCGImage(image, from: image.extent)!)
        #expect(light(dark, 0) < 0.25)
    }

    @Test func straighteningKeepsTheShapeOfACrop() throws {
        let image = try render(["cropAspect": 1, "straighten": 10])
        #expect(image.extent.width == image.extent.height)
    }

    @Test(arguments: [1, 6]) func aComparisonShowsTheOriginalFirst(_ orientation: Int) throws {
        let url = try Self.original(orientation: orientation)
        defer { try? FileManager.default.removeItem(at: url) }
        let renderer = try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(["exposure": -3, "cropAspect": 1])))
        let picture = try renderer.comparison(width: 200)
        let (width, height) = (picture.extent.width, picture.extent.height)
        #expect(max(width, height) <= 200 && max(width, height) > 194)
        // Wide photos are stacked, tall ones stand side by side.
        #expect((height > width) == (orientation == 1))
        let drawn = CIImage(cgImage: CIContext().createCGImage(picture, from: picture.extent)!)
        func light(_ area: CGRect) -> Float {
            let mean = drawn.applyingFilter("CIAreaAverage", parameters: ["inputExtent": CIVector(cgRect: area)])
            var pixel = [Float](repeating: 0, count: 4)
            CIContext().render(mean, toBitmap: &pixel, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBAf, colorSpace: nil)
            return pixel[1]
        }
        let first = orientation == 1 ? CGRect(x: 0, y: height * 0.7, width: width, height: height * 0.3) : CGRect(x: 0, y: 0, width: width * 0.3, height: height)
        let last = orientation == 1 ? CGRect(x: 0, y: 0, width: width, height: height * 0.3) : CGRect(x: width * 0.7, y: 0, width: width * 0.3, height: height)
        #expect(light(first) > light(last) * 2)
    }

    /// A bright green badge on a dark coat. Its own light must not spill over.
    @Test func clarityKeepsTheColorAroundABrightThing() throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("photoctl-badge-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: url) }
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        func plain(_ red: CGFloat, _ green: CGFloat, _ blue: CGFloat) -> CIImage { CIImage(color: CIColor(red: red, green: green, blue: blue, colorSpace: space)!) }
        let photo = plain(0.4, 1, 0.1).cropped(to: CGRect(x: 400, y: 400, width: 200, height: 200)).composited(over: plain(0.25, 0.22, 0.2)).cropped(to: CGRect(x: 0, y: 0, width: 1000, height: 1000))
        try CIContext().writePNGRepresentation(of: photo, to: url, format: .RGBA8, colorSpace: space)
        let clear = try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(["clarity": 40]))).picture(width: 1000)
        var pixel = [UInt8](repeating: 0, count: 4)
        CIContext().render(clear, toBitmap: &pixel, rowBytes: 4, bounds: CGRect(x: 396, y: 500, width: 1, height: 1), format: .RGBA8, colorSpace: space)
        // Red, green, blue in their order, as in the coat, and not black.
        #expect(pixel[0] >= pixel[1] && pixel[1] >= pixel[2] && pixel[1] > 35, "\(pixel)")
    }

    @Test func onlyDetailTheEditBurntOutIsReported() throws {
        let url = try Self.original()
        defer { try? FileManager.default.removeItem(at: url) }
        func lost(_ settings: [String: Double]) throws -> (coverage: Double, middle: [Double])? {
            try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(settings))).check([], width: 400).burnt
        }
        #expect(try lost([:]) == nil && lost(["cropScale": 0.5]) == nil && lost(["exposure": -1]) == nil)
        let burnt = try #require(try lost(["exposure": 3]))
        #expect(burnt.coverage > 0.2)
    }

    /// A photo of one color, with a face said to be in the middle of it.
    private static func skin(_ rgb: [CGFloat], _ settings: [String: Double] = [:], beside: [CGFloat] = [0.2, 0.4, 0.7]) throws -> (look: String, add: [String: Double]?)? {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("photoctl-skin-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: url) }
        let space = CGColorSpace(name: CGColorSpace.displayP3)!, whole = CGRect(x: 0, y: 0, width: 200, height: 200)
        func plain(_ rgb: [CGFloat]) -> CIImage { CIImage(color: CIColor(red: rgb[0], green: rgb[1], blue: rgb[2], colorSpace: space)!) }
        let photo = plain(rgb).cropped(to: CGRect(x: 50, y: 50, width: 100, height: 100)).composited(over: plain(beside)).cropped(to: whole)
        try CIContext().writePNGRepresentation(of: photo, to: url, format: .RGBA8, colorSpace: space)
        let face = CGRect(x: 0.3, y: 0.3, width: 0.4, height: 0.4)
        return try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(settings))).check([face], width: 200).skin.first ?? nil
    }

    @Test(arguments: [[0.84, 0.63, 0.53], [0.72, 0.52, 0.38], [0.43, 0.29, 0.21], [0.30, 0.21, 0.17], [0.50, 0.38, 0.23]] as [[CGFloat]])
    func naturalSkinOfAnyShadeIsNotReported(_ skin: [CGFloat]) throws {
        #expect(try Self.skin(skin) == nil)
    }

    @Test(arguments: [
        ([0.70, 0.56, 0.60], "pink"), ([0.61, 0.57, 0.55], "gray"), ([0.80, 0.47, 0.37], "red"), ([0.72, 0.60, 0.42], "yellow"),
    ] as [([CGFloat], String)])
    func theNumbersForSkinMakeItNatural(_ skin: [CGFloat], _ look: String) throws {
        let found = try #require(try Self.skin(skin))
        #expect(found.look == look)
        let add = try #require(found.add)
        #expect(!add.isEmpty)
        #expect(try Self.skin(skin, add) == nil)
    }

    @Test func skinIsNotJudgedByTheWrongLight() throws {
        // A colored lamp: a natural face would look pasted in.
        let lit = try #require(try Self.skin([0.95, 0.35, 0.12]))
        #expect(lit.look.hasSuffix("in colored light") && lit.add == nil)
        // Stage light, which is green or magenta, and shade, which is only cold.
        for (skin, natural) in [([0.42, 0.56, 0.50], false), ([0.60, 0.42, 0.62], false), ([0.62, 0.55, 0.60], true)] as [([CGFloat], Bool)] {
            let found = try #require(try Self.skin(skin))
            #expect((found.add != nil) == natural)
        }
        // A silhouette, and a black and white photo.
        #expect(try Self.skin([0.10, 0.11, 0.13]) == nil)
        #expect(try Self.skin([0.6, 0.6, 0.6], beside: [0.3, 0.3, 0.3]) == nil)
        // Of a face the crop leaves out, nothing.
        #expect(try Self.skin([0.70, 0.56, 0.60], ["cropScale": 0.2, "cropX": 0, "cropY": 0]) == nil)
    }

    @Test func aCroppedPreviewIsAsLargeAsAskedFor() throws {
        let url = try Self.original()
        defer { try? FileManager.default.removeItem(at: url) }
        let original = try PhotoOriginal(url)
        let crop = try EditVersion().merging(["cropScale": 0.5], layers: [LayerChange("a", areas: [EditArea(.oval, box: [0, 0, 1, 1])])])
        let renderer = EditRenderer(original, version: crop)
        #expect(try renderer.picture(width: 150).extent.width == 150)
        #expect(try renderer.highlight(crop.layers[0], width: 150).picture.extent.width == 150)
        // Never larger than the photo has pixels for.
        #expect(try renderer.picture(width: 1024).extent.width == 200)
        // The same place, whether it shows the edit or the layer.
        let zoom = try PreviewZoom([0.25, 0.25])
        #expect(try renderer.picture(width: 80, zoom: zoom).extent == renderer.highlight(crop.layers[0], width: 80, zoom: zoom).picture.extent)
    }

    /// A lattice of bright lines finer than a preview shows: small, it is one
    /// middling tone, and an edit does something else to that.
    @Test func finePatternsDoNotStopASave() throws {
        let space = CGColorSpace(name: CGColorSpace.sRGB)!, folder = FileManager.default.temporaryDirectory
        let (photo, saved) = (folder.appendingPathComponent("photoctl-lattice-\(UUID().uuidString).png"), folder.appendingPathComponent("photoctl-lattice-\(UUID().uuidString).jpg"))
        defer { for url in [photo, saved] { try? FileManager.default.removeItem(at: url) } }
        let lines = CIFilter(name: "CIStripesGenerator", parameters: ["inputWidth": 3, "inputSharpness": 1, "inputColor0": CIColor.white, "inputColor1": CIColor.black])!.outputImage!
        try CIContext().writePNGRepresentation(of: lines.cropped(to: CGRect(x: 0, y: 0, width: 4096, height: 256)), to: photo, format: .RGBA8, colorSpace: space)
        try EditRenderer(PhotoOriginal(photo), version: EditVersion(settings: EditSettings(["contrast": 40, "exposure": -0.5]))).write(to: saved, type: .jpeg)
    }

    @Test func aSavedPictureWithAPartInTheWrongPlaceIsNoticed() throws {
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        func gray(_ value: CGFloat, _ frame: CGRect) -> CIImage { CIImage(color: CIColor(red: value, green: value, blue: value, colorSpace: space)!).cropped(to: frame) }
        let whole = CGRect(x: 0, y: 0, width: 640, height: 480)
        let good = try #require(PictureCheck(gray(0.5, whole)))
        #expect(try #require(PictureCheck(gray(0.55, whole))).matches(good))
        // As the RAW engine can draw a part of a photo: with no green.
        let magenta = CIImage(color: CIColor(red: 0.5, green: 0, blue: 0.5, colorSpace: space)!).cropped(to: whole)
        #expect(try #require(PictureCheck(gray(0.55, whole))).resembles(good) && !#require(PictureCheck(magenta)).resembles(good))
        #expect(try !#require(PictureCheck(gray(0.9, CGRect(x: 500, y: 20, width: 60, height: 40)).composited(over: gray(0.5, whole)))).matches(good))
    }

    @Test func aRAWEditStartsFromTheCamerasPicture() {
        let space = CGColorSpace(name: CGColorSpace.extendedLinearSRGB)!
        func gray(_ light: CGFloat) -> CIImage { CIImage(color: CIColor(red: light, green: light, blue: light, colorSpace: space)!).cropped(to: CGRect(x: 0, y: 0, width: 4, height: 4)) }
        func light(_ image: CIImage) -> Double {
            var pixel = [Float](repeating: 0, count: 4)
            CIContext().render(image, toBitmap: &pixel, rowBytes: 16, bounds: CGRect(x: 1, y: 1, width: 1, height: 1), format: .RGBAf, colorSpace: space)
            return Double(pixel[1])
        }
        // Nothing changed: the camera's picture. Twice the light: twice that.
        #expect(abs(light(CameraPicture.mix(gray(0.5), shot: gray(0.4), edited: gray(0.4))) - 0.5) < 0.01)
        #expect(abs(light(CameraPicture.mix(gray(0.5), shot: gray(0.4), edited: gray(0.8))) - 1) < 0.02)
        // Where that picture is black, what the RAW data has comes through.
        #expect(light(CameraPicture.mix(gray(0), shot: gray(0.0005), edited: gray(0.008))) > 0.006)
        // Brighter than white stays so, for HDR.
        #expect(light(CameraPicture.mix(gray(1), shot: gray(1), edited: gray(3))) > 2.9)
    }

    /// A saved edit has no transparency, so what was clear would come out black.
    @Test(arguments: [(0.0, false), (0.5, false), (1.0, true)] as [(CGFloat, Bool)])
    func aPictureWithTransparentPartsIsRefused(_ alpha: CGFloat, _ opens: Bool) throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: url) }
        let context = try #require(CGContext(
            data: nil, width: 200, height: 100, bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ))
        context.setFillColor(CGColor(gray: 0.5, alpha: 1))
        context.fill(CGRect(x: 0, y: 0, width: 200, height: 100))
        context.clear(CGRect(x: 0, y: 0, width: 5, height: 5))
        context.setFillColor(CGColor(gray: 0.5, alpha: alpha))
        context.fill(CGRect(x: 0, y: 0, width: 5, height: 5))
        let file = try #require(CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(file, try #require(context.makeImage()), nil)
        #expect(CGImageDestinationFinalize(file))
        if opens { _ = try PhotoOriginal(url) } else { #expect(throws: PhotoCTLError.self) { try PhotoOriginal(url) } }
    }

    @Test func theSizeIsThatOfTheSavedPicture() throws {
        let url = try Self.original(orientation: 6)
        defer { try? FileManager.default.removeItem(at: url) }
        let size = try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(["cropAspect": 1]))).cropped()
        #expect(size.size == CGSize(width: 300, height: 300))
        #expect(size.kept == 0.75)
        #expect(size.box == [0, 0.125, 1, 0.75])
    }

    @Test(arguments: [
        ([0.5, 0.2, 0.3, 0.4], 0.0, 0.0), ([0.5, 0.2, 0.3, 0.4], 0.8, 0.0), ([0.0, 0.7, 0.2, 0.3], 1.5, 0.0), ([0.4, 0.4, 0.2, 0.2], 0.8, 8.0),
    ])
    func aCropHoldsWhatItIsAskedToAndLittleMore(_ box: [Double], _ aspect: Double, _ straighten: Double) throws {
        let url = try Self.original()
        defer { try? FileManager.default.removeItem(at: url) }
        let photo = try PhotoOriginal(url), start = try EditSettings(["cropAspect": aspect, "straighten": straighten])
        let crop = try EditRenderer(photo, version: EditVersion(settings: start)).crop(to: box)
        #expect(crop.holdsAll)
        let shown = try EditRenderer(photo, version: EditVersion(settings: start.merging(crop.changes))).cropped()
        #expect(shown.box[0] <= box[0] + 0.01 && shown.box[1] <= box[1] + 0.01)
        #expect(shown.box[0] + shown.box[2] >= box[0] + box[2] - 0.01 && shown.box[1] + shown.box[3] >= box[1] + box[3] - 0.01)
        #expect(abs(shown.size.width / shown.size.height - (aspect == 0 ? 4.0 / 3 : aspect)) < 0.02)
        // As small as that shape can be: it touches the box on two sides.
        if straighten == 0 { #expect(min(abs(shown.box[2] - box[2]), abs(shown.box[3] - box[3])) < 0.01) }
    }

    @Test func aCropSaysWhenItsShapeCannotHoldTheArea() throws {
        let url = try Self.original()
        defer { try? FileManager.default.removeItem(at: url) }
        let tall = try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(["cropAspect": 0.5])))
        let crop = try tall.crop(to: [0.1, 0.4, 0.8, 0.2])
        #expect(!crop.holdsAll && crop.changes["cropScale"] == 1)
        // The whole photo is no crop.
        let whole = try EditRenderer(PhotoOriginal(url), version: EditVersion()).crop(to: [0, 0, 1, 1])
        #expect(whole.holdsAll)
        #expect(try EditSettings(["cropScale": 0.4]).merging(whole.changes).isEmpty)
    }

    @Test(arguments: [[0.57, 0.52, 0.46], [0.47, 0.50, 0.56], [0.50, 0.55, 0.49]] as [[CGFloat]])
    func aNeutralPointTurnsGray(_ rgb: [CGFloat]) throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("photoctl-gray-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: url) }
        let space = CGColorSpace(name: CGColorSpace.displayP3)!
        func plain(_ rgb: [CGFloat], _ area: CGRect) -> CIImage { CIImage(color: CIColor(red: rgb[0], green: rgb[1], blue: rgb[2], colorSpace: space)!).cropped(to: area) }
        // The card is at the top left. The rest is black, white, and lit by a lamp.
        let photo = plain(rgb, CGRect(x: 0, y: 100, width: 100, height: 100))
            .composited(over: plain([1, 1, 1], CGRect(x: 100, y: 100, width: 100, height: 100)))
            .composited(over: plain([0.62, 0.50, 0.36], CGRect(x: 0, y: 0, width: 100, height: 100)))
            .composited(over: plain([0, 0, 0], CGRect(x: 0, y: 0, width: 200, height: 200)))
        try CIContext().writePNGRepresentation(of: photo, to: url, format: .RGBA8, colorSpace: space)
        let original = try PhotoOriginal(url), renderer = EditRenderer(original, version: EditVersion())
        let found = try renderer.neutral(at: [0.25, 0.25], width: 200)
        let edited = try EditRenderer(original, version: EditVersion(settings: EditSettings(found))).picture(width: 200)
        #expect(SkinTone.read(edited.cropped(to: CGRect(x: 40, y: 140, width: 20, height: 20)).transformed(by: CGAffineTransform(translationX: -40, y: -140))).tone.strength < 1.5)
        // Too bright, too dark, and in light the rest does not have.
        for wrong in [[0.75, 0.25], [0.75, 0.75], [0.25, 0.75]] {
            #expect(throws: PhotoCTLError.self) { try renderer.neutral(at: wrong, width: 200) }
        }
    }

    @Test func straightenKeepsTheShapeAndLeavesNoEmptyCorners() throws {
        let image = try render(["straighten": 10])
        #expect(abs(image.extent.width / image.extent.height - 4.0 / 3) < 0.02)
        #expect(image.extent.width < 400)
        let least = image.applyingFilter("CIAreaMinimum", parameters: ["inputExtent": CIVector(cgRect: image.extent)])
        var pixel = [Float](repeating: 0, count: 4)
        CIContext().render(least, toBitmap: &pixel, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBAf, colorSpace: nil)
        #expect(pixel[3] > 0.99)
    }

    @Test func aSidewaysOriginalIsDrawnUpright() throws {
        #expect(try render(["exposure": 0.5], orientation: 6).extent.size == CGSize(width: 300, height: 400))
    }

    @Test func anHDRPhotoStaysHDRAtFullSize() throws {
        guard #available(macOS 15, *) else { return }
        let folder = FileManager.default.temporaryDirectory
        let original = folder.appendingPathComponent("\(UUID().uuidString).heic")
        let edited = folder.appendingPathComponent("\(UUID().uuidString).heic")
        defer { [original, edited].forEach { try? FileManager.default.removeItem(at: $0) } }
        let frame = CGRect(x: 0, y: 0, width: 4000, height: 3000)
        let linear = CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3)!
        func scene(_ level: CGFloat) -> CIImage {
            CIImage(color: CIColor(red: level, green: level, blue: level, colorSpace: linear)!)
                .cropped(to: CGRect(x: 0, y: 0, width: 2000, height: 3000))
                .composited(over: CIImage(color: CIColor(red: 0.2, green: 0.2, blue: 0.2, colorSpace: linear)!).cropped(to: frame))
        }
        try CIContext().writeHEIFRepresentation(of: scene(1), to: original, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!, options: [.hdrImage: scene(3)])
        // The bright half is lifted by a layer too, which must not push it past the original.
        let version = try EditVersion().merging(["shadows": 60], layers: [
            LayerChange("bright", areas: [EditArea(.brightness, from: 0.9)], settings: ["exposure": 1]),
        ])
        try EditRenderer(PhotoOriginal(original), version: version).write(to: edited, type: .heic)
        let image = try #require(CIImage(contentsOf: edited, options: [.expandToHDR: true]))
        #expect(image.extent.size == frame.size)
        let most = image.applyingFilter("CIAreaMaximum", parameters: ["inputExtent": CIVector(cgRect: frame)])
        var pixel = [Float](repeating: 0, count: 4)
        CIContext().render(most, toBitmap: &pixel, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBAf, colorSpace: linear)
        #expect(pixel[0] > 2 && pixel[0] < 3.1)
        // With nothing left brighter than white there is no HDR to keep. That
        // refused to save photos of fog.
        #expect(EditRenderer.brightest(image) > EditRenderer.visiblyBright)
        let dim = try EditVersion().merging(["exposure": -3])
        #expect(throws: Never.self) { try EditRenderer(PhotoOriginal(original), version: dim).write(to: edited, type: .heic) }
    }

    @Test func thePreviewIsBounded() throws {
        let url = try Self.original()
        defer { try? FileManager.default.removeItem(at: url) }
        let picture = try EditRenderer(PhotoOriginal(url), version: EditVersion(settings: EditSettings(["exposure": 0.5]))).picture(width: 200)
        let image = try #require(CIImage(data: PreviewJPEG.jpeg(picture)))
        #expect(max(image.extent.width, image.extent.height) <= 200)
    }
}

@Suite struct EditPlacesTests {
    @Test func aCropBoxAndANeutralPointGoWithAPreviewOrASave() throws {
        for action in ["preview", "apply"] {
            let command = try HostRequest(operation: "edit", asset: "42", action: action, settings: ["cropAspect": 0.8], cropTo: [0, 0.1, 1, 0.9], neutral: [0.5, 1]).editCommand()
            #expect(command.cropTo == [0, 0.1, 1, 0.9] && command.neutral == [0.5, 1])
        }
        for wrong in [
            HostRequest(operation: "edit", asset: "42", action: "undo", neutral: [0.5, 0.5]),
            HostRequest(operation: "edit", asset: "42", action: "preview", cropTo: [0, 0, 1]),
            HostRequest(operation: "edit", asset: "42", action: "preview", cropTo: [0.2, 0.2, 0, 0.5]),
            HostRequest(operation: "edit", asset: "42", action: "preview", cropTo: [0, 0, 1.2, 1]),
            HostRequest(operation: "edit", asset: "42", action: "preview", settings: ["cropScale": 0.5], cropTo: [0, 0, 1, 1]),
            HostRequest(operation: "edit", asset: "42", action: "preview", neutral: [0.5, -1]),
            HostRequest(operation: "edit", asset: "42", action: "preview", settings: ["tint": 5], neutral: [0.5, 0.5]),
            HostRequest(operation: "mark", mark: "best", assets: ["42"]).with(neutral: [0.5, 0.5]),
        ] {
            #expect(throws: PhotoCTLError.self) { try wrong.validate() }
        }
    }
}

private extension HostRequest {
    func with(neutral: [Double]) -> HostRequest {
        var request = self
        request.neutral = neutral
        return request
    }
}

@Suite struct MarkingTests {
    @Test func aMarkTakesOneOfItsAlbumsAndPhotos() throws {
        for album in ["delete", "best", "retouch"] {
            try HostRequest(operation: "mark", mark: album, assets: ["42", "43"], undo: true).validate()
        }
        for wrong in [
            HostRequest(operation: "mark", mark: "best"),
            HostRequest(operation: "mark", assets: ["42"]),
            HostRequest(operation: "mark", mark: "Holiday", assets: ["42"]),
            HostRequest(operation: "mark", mark: "best", assets: []),
            HostRequest(operation: "mark", mark: "best", assets: [""]),
            HostRequest(operation: "mark", mark: "best", assets: Array(repeating: "42", count: MarkAlbum.maxPhotos + 1)),
            HostRequest(operation: "mark", asset: "42", mark: "best", assets: ["42"]),
            HostRequest(operation: "mark", action: "apply", mark: "best", assets: ["42"]),
            HostRequest(operation: "edit", asset: "42", action: "status", assets: ["42"]),
            HostRequest(operation: "edit", asset: "42", action: "status", mark: "best"),
        ] {
            #expect(throws: PhotoCTLError.self) { try wrong.validate() }
        }
    }
}
