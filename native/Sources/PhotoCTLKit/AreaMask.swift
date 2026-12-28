import CoreImage
import Foundation
import ImageIO
import PhotoCTLCore

/// Draws where a layer applies: white where it does, black where it does not.
/// Mask values are numbers, not colors, so none of this is color managed.
enum AreaMask {
    /// `guide` is the unedited photo at the size being drawn.
    static func draw(_ layer: EditLayer, guide: CIImage) throws -> CIImage {
        let frame = guide.extent
        var whole = gray(0).cropped(to: frame)
        for area in layer.areas {
            var part = try soften(shape(area, guide: guide), area, frame: frame)
            if area.invert { part = scale(part, by: -1, plus: 1) }
            switch area.combine {
            case .add: whole = part.applyingFilter("CIMaximumCompositing", parameters: ["inputBackgroundImage": whole])
            case .subtract: whole = multiply(scale(part, by: -1, plus: 1), whole)
            case .intersect: whole = multiply(part, whole)
            }
            whole = whole.cropped(to: frame)
        }
        return layer.amount < 100 ? scale(whole, by: layer.amount / 100).cropped(to: frame) : whole
    }

    /// The mean of a mask, 0...1.
    static func coverage(_ mask: CIImage, context: CIContext) -> Double {
        let mean = mask.applyingFilter("CIAreaAverage", parameters: ["inputExtent": CIVector(cgRect: mask.extent)])
        var pixel = [Float](repeating: 0, count: 4)
        context.render(mean, toBitmap: &pixel, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBAf, colorSpace: nil)
        return Double(pixel[0])
    }

    /// Whether drawing this kind looks at the photo's own pixels.
    static func reads(_ kind: EditArea.Kind) -> Bool { kind == .color || kind == .brightness || kind.isFound }

    // MARK: Shapes

    private static func shape(_ area: EditArea, guide: CIImage) throws -> CIImage {
        let frame = guide.extent
        func place(_ point: [Double]) -> CGPoint {
            CGPoint(x: point[0] * frame.width, y: (1 - point[1]) * frame.height)
        }
        switch area.kind {
        case .linear:
            let (start, end) = (place(area.points[0]), place(area.points[1]))
            return CIFilter(name: "CISmoothLinearGradient", parameters: [
                "inputPoint0": CIVector(cgPoint: start), "inputPoint1": CIVector(cgPoint: end),
                "inputColor0": color(1), "inputColor1": color(0),
            ])!.outputImage!
        case .oval:
            let box = area.box!
            let center = place([box[0] + box[2] / 2, box[1] + box[3] / 2])
            // A circle of radius 1000, stretched into place.
            let inner = 1000 * (1 - (area.feather ?? 50) / 100)
            let circle = CIFilter(name: "CIRadialGradient", parameters: [
                "inputCenter": CIVector(x: 0, y: 0), "inputRadius0": min(inner, 999), "inputRadius1": 1000,
                "inputColor0": color(1), "inputColor1": color(0),
            ])!.outputImage!
            return circle.transformed(by: CGAffineTransform(translationX: center.x, y: center.y)
                .rotated(by: -(area.angle ?? 0) * .pi / 180)
                .scaledBy(x: box[2] * frame.width / 2000, y: box[3] * frame.height / 2000))
        case .polygon, .brush:
            return stretch(CIImage(cgImage: try outline(area, shape: frame.size), options: [.colorSpace: NSNull()]), over: frame)
        case .color:
            return pick(guide, table: ColorPicker.colors(near: area.samples ?? [], tolerance: area.tolerance ?? 25))
        case .brightness:
            return pick(guide, table: ColorPicker.brightness(from: area.from ?? 0, to: area.to ?? 1))
        default:
            guard let data = area.mask, let source = CGImageSourceCreateWithData(data as CFData, nil),
                  let stored = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
                throw PhotoCTLError.editFailed("The \(area.kind.rawValue) area could not be read.")
            }
            // Compression leaves a faint haze near black and white.
            let mask = scale(CIImage(cgImage: stored, options: [.colorSpace: NSNull()]), by: 1.04, plus: -0.02)
                .applyingFilter("CIColorClamp")
            let growth = max(frame.width, frame.height) / max(mask.extent.width, mask.extent.height)
            guard growth > 1.5 else { return stretch(mask, over: frame) }
            // Follow the photo's own edges instead of showing the mask's pixels.
            return guide.applyingFilter("CIEdgePreserveUpsampleFilter", parameters: [
                "inputSmallImage": mask, "inputSpatialSigma": 3, "inputLumaSigma": 0.15,
            ])
        }
    }

    /// Blurs an edge by its feather. `linear` and `oval` are soft by themselves.
    private static func soften(_ shape: CIImage, _ area: EditArea, frame: CGRect) -> CIImage {
        let feather: Double
        switch area.kind {
        case .linear, .oval: return shape.cropped(to: frame)
        case .polygon, .brush: feather = area.feather ?? 10
        default: feather = area.feather ?? 0
        }
        guard feather > 0 else { return shape.cropped(to: frame) }
        return shape.cropped(to: frame).clampedToExtent()
            .applyingFilter("CIGaussianBlur", parameters: ["inputRadius": feather / 100 * 0.05 * max(frame.width, frame.height)])
            .cropped(to: frame)
    }

    /// A polygon or a brush stroke, 2048 pixels on its longest side.
    private static func outline(_ area: EditArea, shape: CGSize) throws -> CGImage {
        let longest = 2048.0, scale = longest / max(shape.width, shape.height)
        let (width, height) = (max(1, Int(shape.width * scale)), max(1, Int(shape.height * scale)))
        return try bitmap(width: width, height: height) { context in
            let points = area.points.map { CGPoint(x: $0[0] * Double(width), y: (1 - $0[1]) * Double(height)) }
            if area.kind == .polygon {
                context.addLines(between: points)
                context.closePath()
                context.fillPath()
            } else {
                context.setLineWidth((area.size ?? 0.05) * longest)
                context.setLineCap(.round)
                context.setLineJoin(.round)
                context.addLines(between: points.count == 1 ? points + points : points)
                context.strokePath()
            }
        }
    }

    static func bitmap(width: Int, height: Int, _ draw: (CGContext) -> Void) throws -> CGImage {
        guard let context = CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue
        ) else { throw PhotoCTLError.editFailed("The area could not be drawn.") }
        context.setFillColor(gray: 1, alpha: 1)
        context.setStrokeColor(gray: 1, alpha: 1)
        draw(context)
        guard let image = context.makeImage() else { throw PhotoCTLError.editFailed("The area could not be drawn.") }
        return image
    }

    // MARK: Pixels

    private static func pick(_ guide: CIImage, table: Data) -> CIImage {
        // A touch of blur keeps noise from deciding, and preview and file alike.
        encoded(guide.clampedToExtent()
            .applyingFilter("CIGaussianBlur", parameters: ["inputRadius": max(guide.extent.width, guide.extent.height) * 0.0004])
            .cropped(to: guide.extent))
            .applyingFilter("CIColorCube", parameters: ["inputCubeDimension": ColorPicker.dimension, "inputCubeData": table])
    }

    /// Values as the eye sees them, which is what `ColorPicker` works in.
    static func encoded(_ image: CIImage) -> CIImage { image.applyingFilter("CILinearToSRGBToneCurve") }

    private static func color(_ value: CGFloat) -> CIColor {
        CIColor(red: value, green: value, blue: value, colorSpace: CGColorSpace(name: CGColorSpace.extendedLinearSRGB)!)!
    }
    private static func gray(_ value: CGFloat) -> CIImage { CIImage(color: color(value)) }

    private static func scale(_ image: CIImage, by factor: CGFloat, plus bias: CGFloat = 0) -> CIImage {
        image.applyingFilter("CIColorMatrix", parameters: [
            "inputRVector": CIVector(x: factor, y: 0, z: 0, w: 0),
            "inputGVector": CIVector(x: factor, y: 0, z: 0, w: 0),
            "inputBVector": CIVector(x: factor, y: 0, z: 0, w: 0),
            "inputAVector": CIVector(x: 0, y: 0, z: 0, w: 0),
            "inputBiasVector": CIVector(x: bias, y: bias, z: bias, w: 1),
        ])
        // A bias fills the plane outside the image too, making it endless.
        .cropped(to: image.extent)
    }

    private static func multiply(_ one: CIImage, _ other: CIImage) -> CIImage {
        one.applyingFilter("CIMultiplyCompositing", parameters: ["inputBackgroundImage": other])
    }

    static func stretch(_ image: CIImage, over frame: CGRect) -> CIImage {
        image.clampedToExtent()
            .transformed(by: CGAffineTransform(scaleX: frame.width / image.extent.width, y: frame.height / image.extent.height))
            .cropped(to: frame)
    }
}

/// Lookup tables that turn a color into how much of it an area takes.
enum ColorPicker {
    static let dimension = 64

    /// Colors near any of the samples. Lightness counts for less than hue, so a
    /// blue sky is picked from its bright side to its dark one.
    static func colors(near samples: [[Double]], tolerance: Double) -> Data {
        let reach = 0.02 + tolerance / 100 * 0.24
        let targets = samples.map { lab($0[0], $0[1], $0[2]) }
        return table { red, green, blue in
            let color = lab(red, green, blue)
            let distance = targets.map { target in
                let (l, a, b) = ((color.0 - target.0) * 0.4, color.1 - target.1, color.2 - target.2)
                return (l * l + a * a + b * b).squareRoot()
            }.min() ?? .infinity
            return 1 - step(distance, 0.6 * reach, 1.4 * reach)
        }
    }

    /// Everything from one brightness to another, with soft ends.
    static func brightness(from: Double, to: Double) -> Data {
        table { red, green, blue in range(0.2126 * red + 0.7152 * green + 0.0722 * blue, from: from, to: to) }
    }

    static func range(_ value: Double, from: Double, to: Double) -> Double {
        let edge = 0.08
        let rise = from <= 0 ? 1 : step(value, from - edge, from)
        let fall = to >= 1 ? 1 : 1 - step(value, to, to + edge)
        return rise * fall
    }

    private static func step(_ value: Double, _ low: Double, _ high: Double) -> Double {
        let part = min(1, max(0, (value - low) / (high - low)))
        return part * part * (3 - 2 * part)
    }

    private static func table(_ keep: (Double, Double, Double) -> Double) -> Data {
        let last = Double(dimension - 1)
        var values: [Float] = []
        values.reserveCapacity(dimension * dimension * dimension * 4)
        for blue in 0..<dimension {
            for green in 0..<dimension {
                for red in 0..<dimension {
                    let value = Float(keep(Double(red) / last, Double(green) / last, Double(blue) / last))
                    values += [value, value, value, 1]
                }
            }
        }
        return values.withUnsafeBytes { Data($0) }
    }

    /// Oklab, where equal distances look equally different.
    private static func lab(_ red: Double, _ green: Double, _ blue: Double) -> (Double, Double, Double) {
        func linear(_ value: Double) -> Double { value <= 0.04045 ? value / 12.92 : pow((value + 0.055) / 1.055, 2.4) }
        let (r, g, b) = (linear(red), linear(green), linear(blue))
        let l = cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
        let m = cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
        let s = cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
        return (
            0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
        )
    }
}
