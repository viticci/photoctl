import CoreImage
import Foundation
import ImageIO
import PhotoCTLCore
import UniformTypeIdentifiers

/// Draws an edit from the original file with Core Image: the whole photo first,
/// then each layer on top of the ones before it, then straighten and crop.
struct EditRenderer {
    private let original: PhotoOriginal
    private let version: EditVersion
    private let uncropped: Bool

    /// `uncropped` leaves out straighten and crop.
    init(_ original: PhotoOriginal, version: EditVersion, uncropped: Bool = false) {
        self.original = original
        self.version = version
        self.uncropped = uncropped
    }

    /// Longest side of the HDR layer. Core Image makes one as large as the
    /// photo, which took 6.5 GB of memory for a 48-megapixel RAW; this size
    /// looks the same and takes about half.
    private static let glowSide = 2048
    /// Longest side areas are worked out at. Their edges are softer than this
    /// shows, so a larger photo gains nothing from more.
    private static let maskSide = 4096
    private static var context: CIContext { Canvas.context }
    private static let colorSpace = CGColorSpace(name: CGColorSpace.displayP3)!

    /// The edited photo, `width` pixels on its longest side. `zoom` shows part
    /// of it instead, in the saved picture's own pixels, and draws only that.
    func picture(width: Int? = nil, zoom: PreviewZoom? = nil) throws -> CIImage {
        guard zoom == nil, let width else { return try draw(zoom: zoom.map { ($0, width ?? 1024) }) }
        return Self.shrink(try draw(side: try side(for: width)), to: width)
    }

    /// The edited photo with its small faces drawn larger below it, or nil when
    /// none is worth it. `faces` are fractions of the original, from its bottom left.
    /// `note` says when there was no room for all.
    func closeUps(_ faces: [CGRect], width: Int) throws -> (picture: CGImage, note: String?)? {
        guard !faces.isEmpty else { return nil }
        let whole = try start(side: width).extent.size, frame = placement(whole).frame
        let shown = places(of: faces, in: whole).compactMap(\.self)
        let scale = min(1, CGFloat(width) / max(frame.width, frame.height))
        let size = CGSize(width: frame.width * scale, height: frame.height * scale), chosen = CloseUps.chosen(shown, in: size)
        guard !chosen.isEmpty else { return nil }
        let large = try Self.drawn(try picture(width: max(width, CloseUps.sourceSide)))
        return (try CloseUps.below(try Self.drawn(Self.shrink(CIImage(cgImage: large), to: width)), faces: chosen, from: large), CloseUps.note(shown, in: size))
    }

    private static func drawn(_ picture: CIImage) throws -> CGImage {
        guard let drawn = context.createCGImage(picture, from: picture.extent, format: .RGBA8, colorSpace: colorSpace) else {
            throw PhotoCTLError.previewUnavailable("Could not draw the photo.")
        }
        return drawn
    }

    /// Where faces are in the frame the edit leaves, or nil for one it cut off.
    /// Both in fractions from the bottom left.
    private func places(of faces: [CGRect], in whole: CGSize) -> [CGRect?] {
        let (turn, frame) = placement(whole)
        return faces.map { face in
            let place = CGRect(x: face.minX * whole.width, y: face.minY * whole.height, width: face.width * whole.width, height: face.height * whole.height)
                .applying(turn)
            guard frame.contains(CGPoint(x: place.midX, y: place.midY)) else { return nil }
            return CGRect(
                x: (place.minX - frame.minX) / frame.width, y: (place.minY - frame.minY) / frame.height,
                width: place.width / frame.width, height: place.height / frame.height
            )
        }
    }

    /// What is easy to miss in the preview: where the edit burnt out detail, and
    /// for each face how its skin looks and what would help, when that is not
    /// natural. Drawn as large as the preview, because a RAW file is decoded
    /// anew for every size.
    func check(_ faces: [CGRect], width: Int) throws -> (burnt: (coverage: Double, middle: [Double])?, skin: [(look: String, add: [String: Double]?)?]) {
        func draw(_ picture: CIImage) -> CGImage? { Self.context.createCGImage(picture, from: picture.extent, format: .RGBA8, colorSpace: Self.colorSpace) }
        let frame = version.settings.values.filter { $0.key == "straighten" || EditSettings.cropNames.contains($0.key) }
        let plain = EditVersion(settings: try EditSettings(frame))
        guard version != plain || !faces.isEmpty, let after = draw(try picture(width: width)) else { return (nil, []) }
        var burnt: (coverage: Double, middle: [Double])?
        if version != plain {
            let before = Self.shrink(try EditRenderer(original, version: plain, uncropped: uncropped).picture(width: width), to: Highlights.side)
            if let before = draw(before), let after = draw(Self.shrink(CIImage(cgImage: after), to: Highlights.side)) {
                burnt = Highlights.lost(from: before, to: after)
            }
        }
        guard !faces.isEmpty, !SkinTone.isGray(after) else { return (burnt, []) }
        let size = CGSize(width: after.width, height: after.height)
        return (burnt, places(of: faces, in: try start(side: width).extent.size).map { place in
            guard let place, let skin = SkinTone.read(after, face: CGRect(
                x: place.minX * size.width, y: (1 - place.maxY) * size.height, width: place.width * size.width, height: place.height * size.height
            )), let look = skin.tone.look else { return nil }
            return (look, skin.tone.remedy(on: skin.color))
        })
    }

    /// How large to draw the whole photo, for the part a crop leaves to come
    /// out `width` pixels long. In steps, as a RAW file is decoded anew for
    /// every size. Turning a picture softens it, so that is done larger too.
    private func side(for width: Int) throws -> Int {
        let whole = try start(side: width).extent.size, shown = placement(whole).frame.size
        let more = max(whole.width, whole.height) / max(shown.width, shown.height, 1)
        let turned = !uncropped && version.settings["straighten"] != 0
        let step = [1, 1.5, 2, 3, 4, 6, 8, 12, 16].first { $0 >= more * (turned ? 1.95 : 0.98) } ?? 24
        return Int(CGFloat(width) * step)
    }

    private static func shrink(_ picture: CIImage, to width: Int) -> CIImage {
        let scale = CGFloat(width) / max(picture.extent.width, picture.extent.height)
        guard scale < 1 else { return picture }
        let size = CGSize(width: max(1, (picture.extent.width * scale).rounded()), height: max(1, (picture.extent.height * scale).rounded()))
        return picture.clampedToExtent().applyingFilter("CILanczosScaleTransform", parameters: ["inputScale": scale])
            .cropped(to: CGRect(origin: .zero, size: size))
    }

    /// The photo in gray with a layer's area in red, and how much of the whole
    /// photo that is, 0...1.
    func highlight(_ layer: EditLayer, width: Int, zoom: PreviewZoom? = nil) throws -> (picture: CIImage, coverage: Double) {
        let side = zoom == nil ? try side(for: width) : nil
        let photo = try original.open(side: side)
        var full = layer
        full.amount = 100
        let mask = try AreaMask.draw(full, guide: try original.open(side: side ?? Self.maskSide))
        let gray = photo.applyingFilter("CIColorControls", parameters: ["inputSaturation": 0])
        let red = gray.applyingFilter("CIColorMatrix", parameters: [
            "inputRVector": CIVector(x: 0.35, y: 0, z: 0, w: 0),
            "inputGVector": CIVector(x: 0, y: 0.35, z: 0, w: 0),
            "inputBVector": CIVector(x: 0, y: 0, z: 0.35, w: 0),
            "inputBiasVector": CIVector(x: 0.6, y: 0, z: 0, w: 0),
        ])
        let picture = red.applyingFilter("CIBlendWithMask", parameters: [
            "inputBackgroundImage": gray, "inputMaskImage": AreaMask.stretch(mask, over: photo.extent),
        ])
        let (turn, frame) = placement(photo.extent.size)
        let shown = Self.place(picture, turn, zoom?.area(in: frame, longestSide: width) ?? frame)
        return (zoom == nil ? Self.shrink(shown, to: width) : shown, AreaMask.coverage(mask, context: Self.context))
    }

    /// How much of the photo a layer covers at full strength, 0...1. `photo` is the original at any size.
    static func coverage(of layer: EditLayer, photo: CGImage) throws -> Double {
        var full = layer
        full.amount = 100
        return AreaMask.coverage(try AreaMask.draw(full, guide: shrink(CIImage(cgImage: photo), to: 512)), context: context)
    }

    /// The original and the edit in one picture `width` pixels on its longest
    /// side: the edit to the right, or below for a wide photo.
    func comparison(width: Int) throws -> CIImage {
        Self.compared(try [EditRenderer(original, version: EditVersion()), self].map { try $0.picture(width: width) }, width: width)
    }

    /// The same with the largest of the small faces drawn larger below it, each
    /// as it was and as it is, or nil when none is worth it. `before` is the
    /// original, at least `CloseUps.sourceSide` long: drawing a RAW file takes seconds.
    func comparison(_ faces: [CGRect], before: @autoclosure () throws -> CGImage, width: Int) throws -> (picture: CGImage, note: String?)? {
        guard !faces.isEmpty else { return nil }
        let whole = try start(side: width).extent.size, frame = placement(whole).frame
        // About half the width is what each picture gets.
        let scale = CGFloat(width) / 2 / max(frame.width, frame.height)
        let kept = zip(faces, places(of: faces, in: whole)).compactMap { face, place in place.map { (was: face, now: $0) } }
        let size = CGSize(width: frame.width * scale, height: frame.height * scale), shown = kept.map(\.now)
        let chosen = CloseUps.chosen(shown, in: size, most: 4)
        guard !chosen.isEmpty else { return nil }
        let large = [try before(), try Self.drawn(try picture(width: max(width, CloseUps.sourceSide)))]
        let pairs = chosen.compactMap { now in kept.first { $0.now == now } }.flatMap { [(large[0], $0.was), (large[1], $0.now)] }
        let small = large.map { Self.shrink(CIImage(cgImage: $0), to: width) }
        return (try CloseUps.below(try Self.drawn(Self.compared(small, width: width)), pairs: pairs), CloseUps.note(shown, in: size, most: 4))
    }

    private static func compared(_ pictures: [CIImage], width: Int) -> CIImage {
        let stacked = pictures[0].extent.width > pictures[0].extent.height
        // Next to each other they are equally tall, above each other equally wide.
        let lengths = pictures.map { stacked ? $0.extent.height / $0.extent.width : $0.extent.width / $0.extent.height }
        let gap = (CGFloat(width) * 0.01).rounded(.up)
        let across = min(CGFloat(width), (CGFloat(width) - gap) / (lengths[0] + lengths[1]))
        let sizes = lengths.map { length in
            let along = max(1, (across * length).rounded(.down)), across = across.rounded(.down)
            return stacked ? CGSize(width: across, height: along) : CGSize(width: along, height: across)
        }
        let frame = stacked
            ? CGRect(x: 0, y: 0, width: sizes[0].width, height: sizes[0].height + gap + sizes[1].height)
            : CGRect(x: 0, y: 0, width: sizes[0].width + gap + sizes[1].width, height: sizes[0].height)
        let places = stacked
            ? [CGPoint(x: 0, y: sizes[1].height + gap), .zero]
            : [CGPoint.zero, CGPoint(x: sizes[0].width + gap, y: 0)]
        return zip(pictures, zip(sizes, places)).reduce(CIImage(color: .white).cropped(to: frame)) { result, next in
            let (picture, (size, place)) = next
            let small = picture.clampedToExtent()
                .applyingFilter("CILanczosScaleTransform", parameters: [
                    "inputScale": size.height / picture.extent.height,
                    "inputAspectRatio": (size.width / picture.extent.width) / (size.height / picture.extent.height),
                ])
                .cropped(to: CGRect(origin: .zero, size: size))
            return small.transformed(by: CGAffineTransform(translationX: place.x, y: place.y)).composited(over: result)
        }
    }

    // MARK: Drawing

    private func draw(side: Int? = nil, zoom: (PreviewZoom, width: Int)? = nil) throws -> CIImage {
        let start = try start(side: side), whole = start.extent
        let (turn, frame) = placement(whole.size)
        let shown = zoom.map { $0.0.area(in: frame, longestSide: $0.width) } ?? frame
        guard version != EditVersion() else { return Self.place(start, turn, shown) }
        let needed = shown.applying(turn.inverted()).insetBy(dx: -Self.reach(whole), dy: -Self.reach(whole)).integral.intersection(whole)
        let canvas = try autoreleasepool { try part(needed, of: start, side: side) }
        try settle(canvas, of: whole)
        if !layers.isEmpty { try paint([canvas], of: whole, guide: try guide(for: whole)) }
        return Self.place(canvas.image, turn, shown)
    }

    /// Part of the photo as an edit finds it. Of a part, Apple's RAW engine can
    /// draw one size with no green or almost black, without an error, and then
    /// does so every time. Drawn in strips the same part comes out right.
    private func part(_ needed: CGRect, of start: CIImage, side: Int?) throws -> Canvas {
        let canvas = try Canvas(start.cropped(to: needed))
        guard original.isRAW, needed != start.extent else { return canvas }
        let small = try self.start(side: PictureCheck.side), scale = small.extent.width / start.extent.width
        let same = small.cropped(to: needed.applying(CGAffineTransform(scaleX: scale, y: scale)).integral.intersection(small.extent))
        guard let drawn = PictureCheck(canvas.image), let expected = PictureCheck(same), !drawn.resembles(expected) else { return canvas }
        return try Canvas(try self.start(side: side).cropped(to: needed), rows: 256)
    }

    /// The photo as an edit finds it, with what a RAW file does for the edit
    /// while it is developed.
    private func start(hdr: Bool = false, side: Int? = nil) throws -> CIImage {
        try original.open(version == EditVersion() ? nil : version.settings, hdr: hdr, side: side)
    }

    /// The rest of the whole-photo settings, on a canvas that has the start.
    /// Never in one go with opening a RAW file: at 48 megapixels Core Image
    /// then put parts of the photo in the wrong place, and reported no error.
    private func settle(_ canvas: Canvas, of frame: CGRect) throws {
        guard Self.adjusts(version.settings) else { return }
        try canvas.paint(canvas.frame, reach: Self.reach(frame)) {
            Self.adjust($0, settings: version.settings, side: max(frame.width, frame.height))
        }
    }

    private var layers: [EditLayer] { version.layers.filter { !$0.settings.isEmpty && $0.amount > 0 } }

    /// The photo that areas are matched to: the original, so that changing the
    /// whole photo never moves them.
    private func guide(for frame: CGRect) throws -> CIImage {
        try autoreleasepool {
            let small = try original.open(side: min(Self.maskSide, Int(max(frame.width, frame.height))))
            // Drawn shapes only need its size.
            return layers.contains { $0.areas.contains { AreaMask.reads($0.kind) } } ? try Canvas(small).image : CIImage(color: .clear).cropped(to: small.extent)
        }
    }

    /// How far around a pixel the sliders look, and a little more.
    private static func reach(_ frame: CGRect) -> CGFloat { max(frame.width, frame.height) * 0.05 }

    /// Each layer in turn, onto the same canvases: another layer takes time for
    /// the part it covers, and no more memory. `frame` is the whole photo.
    private func paint(_ canvases: [Canvas], of frame: CGRect, guide: CIImage) throws {
        for layer in layers {
            try HostDeadline.check()
            try autoreleasepool {
                let mask = try Canvas(try AreaMask.draw(layer, guide: guide), gray: true)
                let scale = CGAffineTransform(scaleX: frame.width / mask.frame.width, y: frame.height / mask.frame.height)
                let marked = mask.marked().insetBy(dx: -2, dy: -2).applying(scale).integral
                let area = AreaMask.stretch(mask.image, over: frame)
                for canvas in canvases {
                    let part = marked.intersection(canvas.frame)
                    guard !part.isEmpty else { continue }
                    try canvas.paint(part, reach: Self.reach(frame)) { image in
                        Self.adjust(PhotoOriginal.expose(image, settings: layer.settings), settings: layer.settings, side: max(frame.width, frame.height))
                            .applyingFilter("CIBlendWithMask", parameters: ["inputBackgroundImage": image, "inputMaskImage": area])
                    }
                }
            }
        }
    }

    /// Straightened and cropped, from (0, 0).
    private static func place(_ image: CIImage, _ turn: CGAffineTransform, _ shown: CGRect) -> CIImage {
        image.transformed(by: turn).cropped(to: shown)
            .transformed(by: CGAffineTransform(translationX: -shown.minX, y: -shown.minY))
    }

    // MARK: Adjusting

    /// What a layer does to the color of a picture.
    static func tone(_ picture: CIImage, settings: EditSettings) -> CIImage {
        adjust(PhotoOriginal.expose(picture, settings: settings), settings: settings)
    }

    /// Whether `adjust` changes anything.
    private static func adjusts(_ settings: EditSettings) -> Bool {
        ["highlights", "shadows", "brightness", "contrast", "blackPoint", "vibrance", "saturation", "clarity", "sharpness"].contains { settings[$0] != 0 }
    }

    /// `side` is the longest side of the whole photo, when `base` is part of it.
    private static func adjust(_ base: CIImage, settings: EditSettings, side: CGFloat? = nil) -> CIImage {
        let frame = base.extent
        let side = side ?? max(frame.width, frame.height)
        // Filters that look at neighbours need pixels past the edge.
        var image = base.clampedToExtent()

        if settings["highlights"] != 0 {
            let darker = image.applyingFilter("CIHighlightShadowAdjust", parameters: [
                "inputRadius": side * 0.004, "inputHighlightAmount": 1 + settings["highlights"] / 100 * 0.7,
            ])
            // The filter darkens red, green, and blue each by its own brightness,
            // which made bright skin look sunburnt. Take only its light.
            image = relit?.apply(extent: image.extent, arguments: [image, darker, 0, 1]) ?? darker
        }
        if settings["shadows"] != 0 {
            image = image.applyingFilter("CIHighlightShadowAdjust", parameters: [
                "inputRadius": side * 0.004, "inputShadowAmount": settings["shadows"] / 100,
            ])
        }
        if settings["brightness"] != 0 || settings["contrast"] != 0 || settings["blackPoint"] != 0 {
            // Tone moves by what the eye sees, so work on the display curve.
            image = image.applyingFilter("CILinearToSRGBToneCurve")
            if settings["brightness"] != 0 {
                image = image.applyingFilter("CIGammaAdjust", parameters: ["inputPower": pow(2, -settings["brightness"] / 100)])
            }
            let black = settings["blackPoint"] / 100 * 0.15
            let contrast = pow(2, settings["contrast"] / 100 * 0.7)
            // First black to 0 with white held at 1, then spread around the middle.
            let scale = contrast / (1 - black)
            let offset = 0.5 - 0.5 * contrast - black * scale
            image = image.applyingFilter("CIColorMatrix", parameters: [
                "inputRVector": CIVector(x: scale, y: 0, z: 0, w: 0),
                "inputGVector": CIVector(x: 0, y: scale, z: 0, w: 0),
                "inputBVector": CIVector(x: 0, y: 0, z: scale, w: 0),
                "inputBiasVector": CIVector(x: offset, y: offset, z: offset, w: 0),
            ])
            image = image.applyingFilter("CISRGBToneCurveToLinear")
        }
        if settings["vibrance"] != 0 {
            image = image.applyingFilter("CIVibrance", parameters: ["inputAmount": settings["vibrance"] / 100])
        }
        if settings["saturation"] != 0 {
            image = image.applyingFilter("CIColorControls", parameters: ["inputSaturation": 1 + settings["saturation"] / 100])
        }
        if settings["clarity"] != 0 {
            let much = settings["clarity"] / 100 * 0.6
            let clearer = image.applyingFilter("CIUnsharpMask", parameters: ["inputRadius": side * 0.008, "inputIntensity": much])
            // This filter too works on red, green, and blue apart: around a bright
            // green badge a dark coat turned purple. With its light alone the coat
            // was black there, so that has a limit.
            image = relit?.apply(extent: image.extent, arguments: [image, clearer, max(0, 1 - 2 * much), 1 + much]) ?? clearer
        }
        if settings["sharpness"] != 0 {
            image = image.applyingFilter("CISharpenLuminance", parameters: ["inputSharpness": settings["sharpness"] / 100])
        }
        return image.cropped(to: frame)
    }

    /// The first picture's color with the second one's light, made darker or
    /// brighter by no more than the limits.
    private static let relit = (try? CIKernel.kernels(withMetalString: """
        #include <CoreImage/CoreImage.h>
        using namespace metal;
        [[stitchable]] float4 light(coreimage::sample_t color, coreimage::sample_t light, float least, float most) {
            float3 weights = float3(0.2126, 0.7152, 0.0722);
            float from = max(dot(color.rgb, weights), 0.0001), to = max(dot(light.rgb, weights), 0.0);
            return float4(color.rgb * clamp(to / from, least, most), color.a);
        }
        """))?.first as? CIColorKernel

    /// How straighten turns the picture, and the part of it straighten and crop
    /// keep: the largest upright rectangle of the same shape, cropped.
    private func placement(_ size: CGSize) -> (turn: CGAffineTransform, frame: CGRect) {
        guard !uncropped else { return (.identity, CGRect(origin: .zero, size: size)) }
        let (turn, frame) = straightened(size)
        return (turn, version.settings.crop(in: frame))
    }

    private func straightened(_ size: CGSize) -> (turn: CGAffineTransform, frame: CGRect) {
        var turn = CGAffineTransform.identity
        var frame = CGRect(origin: .zero, size: size)
        let degrees = version.settings["straighten"]
        if degrees != 0 {
            let angle = degrees * .pi / 180
            let (sine, cosine) = (abs(sin(angle)), cos(angle))
            let shrink = min(
                size.width / (size.width * cosine + size.height * sine),
                size.height / (size.width * sine + size.height * cosine)
            )
            // Core Image's y axis points up, so clockwise is a negative angle.
            turn = CGAffineTransform(translationX: -size.width / 2, y: -size.height / 2)
                .concatenating(CGAffineTransform(rotationAngle: -angle))
            let kept = CGSize(width: size.width * shrink, height: size.height * shrink)
            frame = CGRect(x: -kept.width / 2, y: -kept.height / 2, width: kept.width, height: kept.height).insetToPixels()
        }
        return (turn, frame)
    }

    /// The saved picture's size, how much of the photo it shows, 0...1, and the
    /// box around that, in fractions from the photo's top left.
    func cropped() throws -> (size: CGSize, kept: Double, box: [Double]) {
        let whole = try original.open().extent.size, (turn, frame) = placement(whole)
        let shown = frame.applying(turn.inverted()).intersection(CGRect(origin: .zero, size: whole))
        let box = [shown.minX / whole.width, 1 - shown.maxY / whole.height, shown.width / whole.width, shown.height / whole.height]
        return (frame.size, frame.width * frame.height / (whole.width * whole.height), box.map { (Double($0) * 1000).rounded() / 1000 })
    }

    /// The smallest crop of its shape that holds a box, given as `cropped` gives
    /// one, and whether it holds all of it. No shape can be larger than the photo.
    func crop(to box: [Double]) throws -> (changes: [String: Double], holdsAll: Bool) {
        let whole = try original.open().extent.size, (turn, frame) = straightened(whole)
        let area = CGRect(x: box[0] * whole.width, y: (1 - box[1] - box[3]) * whole.height, width: box[2] * whole.width, height: box[3] * whole.height)
            .intersection(CGRect(origin: .zero, size: whole)).applying(turn).intersection(frame)
        guard !area.isNull else { throw PhotoCTLError.invalidArgument("cropTo", "straighten trims that part of the photo") }
        let shape = version.settings["cropAspect"] == 0 ? frame.width / frame.height : version.settings["cropAspect"]
        let most = min(frame.width, frame.height * shape), needed = max(area.width, area.height * shape)
        return ([
            "cropScale": min(max(needed / most, 0.05), 1),
            "cropX": min(max((area.midX - frame.minX) / frame.width, 0), 1),
            "cropY": min(max(1 - (area.midY - frame.minY) / frame.height, 0), 1),
        ], needed <= most * 1.005)
    }

    // MARK: White balance

    /// The warmth and tint that make a place white or gray. `point` is in
    /// fractions of the photo from its top left. Refuses what would tint the rest:
    /// a shirt in the shade of a sunny photo, or anything under a colored lamp.
    func neutral(at point: [Double], width: Int) throws -> [String: Double] {
        let side = try side(for: width)
        func tone(_ values: [String: Double]) throws -> (light: Double, tone: SkinTone) {
            let photo = try original.open(try EditSettings(values), side: side), frame = photo.extent
            let reach = max(frame.width, frame.height) * 0.006
            let around = CGRect(x: point[0] * frame.width - reach, y: (1 - point[1]) * frame.height - reach, width: 2 * reach, height: 2 * reach).intersection(frame)
            return SkinTone.read(photo.applyingFilter("CIAreaAverage", parameters: ["inputExtent": CIVector(cgRect: around.integral)]))
        }
        let before = try tone([:])
        guard (8.0...98).contains(before.light) else {
            throw PhotoCTLError.invalidArgument("neutral", "that point is too \(before.light < 8 ? "dark" : "bright") to read a color from; choose a white or gray one with some light and detail")
        }
        let found = try SkinTone.balance(["warmth": 0, "tint": 0], toward: SkinTone(a: 0, b: 0), most: 100) { try tone($0).tone }
        guard let found, try tone(found).tone.strength <= max(2, before.tone.strength * 0.25) else {
            throw PhotoCTLError.invalidArgument("neutral", "no white balance makes that point white or gray; choose another, or set warmth and tint")
        }
        let (warmth, tint) = (Int(found["warmth"]!.rounded()), Int(found["tint"]!.rounded()))
        guard max(abs(warmth), abs(tint)) <= Self.mostBalance else {
            throw PhotoCTLError.invalidArgument("neutral", "that point needs warmth \(warmth) and tint \(tint), which would tint the rest of the photo; it is not white or gray, or stands in other light, so choose another")
        }
        return ["warmth": Double(warmth), "tint": Double(tint)]
    }

    /// A camera's own white balance is seldom further off. A white shirt in the
    /// shade of a sunny photo asked for 65, and a dress in a red cave for 95.
    private static let mostBalance = 60

    // MARK: Writing

    /// The full-size picture Photos shows for the edit.
    func write(to url: URL, type: UTType) throws {
        defer { Self.context.clearCaches() }
        // Everything that needs the decoded original first. It is the largest
        // thing in memory, and nobody previews right after saving.
        let expected = try autoreleasepool { PictureCheck(try draw(side: max(PictureCheck.drawnSide, try side(for: PictureCheck.side)))) }
        let whole = try start().extent
        let guide = layers.isEmpty ? nil : try guide(for: whole)
        var canvas: Canvas? = try autoreleasepool { try Canvas(try start()) }
        let glow = type.conforms(to: .heic) ? try autoreleasepool { try drawGlow() } : nil
        RawDecoder.forget()

        let gain = try glow.flatMap { try hdrLayer($0) }
        var drawn: CGImage?
        if let full = canvas {
            try settle(full, of: whole)
            if let guide { try paint([full], of: whole, guide: guide) }
            let (turn, frame) = placement(whole.size)
            drawn = autoreleasepool { Self.drawInStrips(Self.place(full.image, turn, frame)) }
        }
        canvas = nil
        Self.context.clearCaches()
        guard let drawn, let file = CGImageDestinationCreateWithURL(url as CFURL, type.identifier as CFString, 1, nil)
        else { throw PhotoCTLError.editFailed("The edited picture could not be drawn.") }
        var options = original.metadata
        options[kCGImageDestinationLossyCompressionQuality as String] = type.conforms(to: .heic) ? 0.92 : 0.95
        CGImageDestinationAddImage(file, drawn, options as CFDictionary)
        if #available(macOS 15, *), let gain {
            CGImageDestinationAddAuxiliaryDataInfo(file, kCGImageAuxiliaryDataTypeISOGainMap, gain)
        }
        guard CGImageDestinationFinalize(file) else {
            throw PhotoCTLError.editFailed("The edited picture could not be written.")
        }
        guard let expected, let written = PictureCheck(url), written.matches(expected) else {
            throw PhotoCTLError.editFailed("The full-size picture did not come out like its preview, so nothing was saved.")
        }
    }

    /// The whole picture, drawn a strip at a time. Drawing it in one go made
    /// Core Image hold several full-size copies in memory.
    private static func drawInStrips(_ image: CIImage) -> CGImage? {
        let frame = image.extent
        let (width, height) = (Int(frame.width), Int(frame.height))
        guard let bitmap = CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
            space: colorSpace, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ), let pixels = bitmap.data else { return nil }
        let rows = Int(Canvas.rows(width: frame.width))
        for top in stride(from: 0, to: height, by: rows) {
            autoreleasepool {
                let count = min(rows, height - top)
                // The bitmap starts at the top row; Core Image counts from the bottom.
                context.render(
                    image, toBitmap: pixels + top * width * 4, rowBytes: width * 4,
                    bounds: CGRect(x: frame.minX, y: frame.maxY - CGFloat(top + count), width: frame.width, height: CGFloat(count)),
                    format: .RGBA8, colorSpace: colorSpace
                )
            }
        }
        return bitmap.makeImage()
    }

    /// The whole-photo edit drawn small, plain and with its brightest parts
    /// kept, for a photo that has them.
    private struct Glow {
        let plain, bright: Canvas
        let guide: CIImage
        /// How many times brighter than plain the original gets.
        let peak: CGFloat
    }

    private func drawGlow() throws -> Glow? {
        guard #available(macOS 15, *), original.hasGainMap else { return nil }
        let peak = CGFloat(max(1, CIImage(contentsOf: original.url, options: [.expandToHDR: true])?.contentHeadroom ?? 1))
        let plain = try Canvas(try start(side: Self.glowSide)), guide = try guide(for: plain.frame)
        // Bright comes last: a RAW file is decoded anew for it.
        return Glow(plain: plain, bright: try Canvas(try start(hdr: true, side: Self.glowSide)), guide: guide, peak: peak)
    }

    /// Core Image works out the HDR layer when it writes a file, so have it
    /// write the small pair and take the layer from that.
    private func hdrLayer(_ glow: Glow) throws -> CFDictionary? {
        guard #available(macOS 15, *) else { return nil }
        for canvas in [glow.plain, glow.bright] { try settle(canvas, of: canvas.frame) }
        try paint([glow.plain, glow.bright], of: glow.plain.frame, guide: glow.guide)
        let (turn, frame) = placement(glow.plain.frame.size), peak = glow.peak
        let plain = Self.place(glow.plain.image, turn, frame)
        // No spot of the edit gets brighter than the original did. Contrast and
        // exposure push highlights far past it, and shadows made dark specks glow.
        let most = plain.applyingFilter("CIColorMatrix", parameters: [
            "inputRVector": CIVector(x: peak, y: 0, z: 0, w: 0),
            "inputGVector": CIVector(x: 0, y: peak, z: 0, w: 0),
            "inputBVector": CIVector(x: 0, y: 0, z: peak, w: 0),
        ]).applyingFilter("CIColorClamp", parameters: ["inputMaxComponents": CIVector(x: peak, y: peak, z: peak, w: 1)])
        let bright = Self.place(glow.bright.image, turn, frame)
            .applyingFilter("CIMinimumCompositing", parameters: ["inputBackgroundImage": most])
        guard let small = Self.context.heifRepresentation(of: plain, format: .RGBA8, colorSpace: Self.colorSpace, options: [.hdrImage: bright]),
              let source = CGImageSourceCreateWithData(small as CFData, nil)
        else { throw PhotoCTLError.editFailed("The photo's HDR could not be kept.") }
        if let layer = CGImageSourceCopyAuxiliaryDataInfoAtIndex(source, 0, kCGImageAuxiliaryDataTypeISOGainMap) { return layer }
        // Core Image writes none for a photo with nothing brighter than white,
        // such as one of fog. Only single pixels may have been.
        guard Self.brightest(bright) < Self.visiblyBright else { throw PhotoCTLError.editFailed("The photo's HDR could not be kept.") }
        return nil
    }

    /// Brighter than white by less than this, a spot looks no different.
    static let visiblyBright: Float = 1.25

    /// The brightest spot, about a hundredth of the picture wide; white is 1.
    static func brightest(_ picture: CIImage) -> Float {
        let side = 128, from = picture.extent
        let small = picture.transformed(by: CGAffineTransform(translationX: -from.minX, y: -from.minY))
            .transformed(by: CGAffineTransform(scaleX: CGFloat(side) / from.width, y: CGFloat(side) / from.height), highQualityDownsample: true)
        var pixels = [Float](repeating: 0, count: side * side * 4)
        context.render(
            small, toBitmap: &pixels, rowBytes: side * 16, bounds: CGRect(x: 0, y: 0, width: side, height: side),
            format: .RGBAf, colorSpace: CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3)
        )
        return pixels.indices.lazy.filter { $0 % 4 != 3 }.map { pixels[$0] }.max() ?? 0
    }
}

private extension CGRect {
    /// The whole pixels inside this rectangle.
    func insetToPixels() -> CGRect {
        let left = (minX - 0.001).rounded(.up), bottom = (minY - 0.001).rounded(.up)
        let right = (maxX + 0.001).rounded(.down), top = (maxY + 0.001).rounded(.down)
        return CGRect(x: left, y: bottom, width: max(1, right - left), height: max(1, top - bottom))
    }
}
