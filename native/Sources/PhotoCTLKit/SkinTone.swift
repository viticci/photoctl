import CoreGraphics
import CoreImage
import Foundation
import PhotoCTLCore

/// The color of the skin on a face. In plain light skin of every shade has much
/// the same hue; what differs from person to person is how light it is.
struct SkinTone: Equatable {
    /// CIELAB: green to red, and blue to yellow.
    let a, b: Double

    /// The color's angle, 0 at pink and 90 at yellow, and its strength.
    var hue: Double { atan2(b, a) * 180 / .pi }
    var strength: Double { hypot(a, b) }

    /// Of some 90 faces in a traveller's photos, all that looked right were well
    /// inside these. Outside were a red cave, a blue bar, and pink shade. Darker
    /// and more golden skin, which those photos hardly had, needs the room at the
    /// yellow end and for weak color.
    private static let hues = 25.0...75.0, strengths = 9.0...42.0
    /// What to bring a face outside them to: inside, but no further than needed.
    private static let aim = (hues: 34.0...64.0, strengths: 18.0...40.0)

    /// More of a slider than this changes what a photo is. Shade takes much
    /// warmth and hardly any tint; only a colored lamp takes much of both.
    private static let most = 60.0, mostTint = 40.0

    /// How the skin looks, when that is not natural.
    var look: String? { color.map { strength < Self.coloredLight ? $0 : "\($0), in colored light" } }

    private var color: String? {
        if strength < Self.strengths.lowerBound { return "gray" }
        if Self.hues.contains(hue) { return strength <= Self.strengths.upperBound ? nil : hue < 46 ? "red" : "orange" }
        switch hue {
        case 75..<95: return "yellow"
        case 95..<170: return "green"
        case -30..<25: return "pink"
        case -65 ..< -30: return "purple"
        default: return "blue"
        }
    }

    /// Lit by a colored lamp. A natural face looks pasted into such a photo.
    private static let coloredLight = 60.0

    /// The sliders that would make the skin look natural, on top of what the edit
    /// has. Nil when it looks so now, and in colored light.
    func remedy(on color: CIColor) -> [String: Double]? {
        guard look != nil, strength < Self.coloredLight else { return nil }
        let strong = min(max(strength, Self.aim.strengths.lowerBound), Self.aim.strengths.upperBound)
        let angle = min(max(hue, Self.aim.hues.lowerBound), Self.aim.hues.upperBound) * .pi / 180
        let goal = SkinTone(a: strong * cos(angle), b: strong * sin(angle))
        var values = ["warmth": 0.0, "tint": 0.0, "saturation": 0.0]
        func tone(_ values: [String: Double]) throws -> SkinTone {
            Self.read(EditRenderer.tone(CIImage(color: color).cropped(to: CGRect(x: 0, y: 0, width: 4, height: 4)), settings: try EditSettings(values))).tone
        }
        // White balance shifts a color, and hardly weakens a strong one.
        if strength > Self.strengths.upperBound {
            for _ in 0..<4 {
                guard let now = try? tone(values) else { return nil }
                values["saturation"] = max(-Self.most, (1 + values["saturation"]! / 100) * strong / max(now.strength, 1) * 100 - 100)
            }
        }
        guard let balanced = try? Self.balance(values, toward: goal, most: Self.most, tone: tone), let after = try? tone(balanced),
              after.distance(to: goal) <= distance(to: goal) * 0.4, abs(balanced["tint"]!) <= Self.mostTint else { return nil }
        return balanced.mapValues { $0.rounded() }.filter { abs($0.value) >= 2 }
    }

    private func distance(to other: SkinTone) -> Double { hypot(a - other.a, b - other.b) }

    /// `values` with the warmth and tint that bring the color `tone` reads nearest
    /// to `goal`. One slider at a time, so that one at its end stop does not
    /// mislead the other. Nil where neither changes the color.
    static func balance(_ values: [String: Double], toward goal: SkinTone, most: Double, tone: ([String: Double]) throws -> SkinTone) rethrows -> [String: Double]? {
        var values = values, now = try tone(values)
        for round in 0..<8 {
            for name in ["warmth", "tint"] {
                let at = values[name] ?? 0, more = try tone(values.merging([name: at + (at > 0 ? -5 : 5)]) { $1 }), step = at > 0 ? -5.0 : 5
                let (a, b) = ((more.a - now.a) / step, (more.b - now.b) / step)
                guard hypot(a, b) > 0.001 else { return nil }
                values[name] = min(max(at + ((goal.a - now.a) * a + (goal.b - now.b) * b) / (a * a + b * b), -most), most)
                now = try tone(values)
            }
            if round > 0, now.distance(to: goal) < 0.5 { break }
        }
        return values
    }

    // MARK: Reading

    /// The skin on a face, whose box is in pixels from the top left, and its color.
    static func read(_ image: CGImage, face: CGRect) -> (tone: SkinTone, color: CIColor)? {
        let inner = face.insetBy(dx: face.width * 0.18, dy: face.height * 0.15).integral
            .intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard inner.width >= 8, inner.height >= 8, let cut = image.cropping(to: inner), let values = Highlights.pixels(cut, cut.width, cut.height) else { return nil }
        let (width, height) = (cut.width, cut.height)
        var all: [(light: Double, a: Double, b: Double, index: Int)] = []
        for index in 0..<width * height {
            let (x, y) = ((Double(index % width) + 0.5) / Double(width) * 2 - 1, (Double(index / width) + 0.5) / Double(height) * 2 - 1)
            guard x * x + y * y <= 1 else { continue }
            let (light, a, b) = lab(values[index * 4..<index * 4 + 3].map { Double($0) / 255 })
            all.append((light, a, b, index))
        }
        // Leave out eyes, beard, and glasses, and what shines.
        all.sort { $0.light < $1.light }
        let kept = all[(all.count * 4 / 10)..<(all.count * 9 / 10)]
        // A face in the dark has no color to judge until it is lifted.
        guard kept.count >= 20, kept[kept.startIndex + kept.count / 2].light >= 22 else { return nil }
        func middle(_ values: [Double]) -> Double { values.sorted()[values.count / 2] }
        let tone = SkinTone(a: middle(kept.map(\.a)), b: middle(kept.map(\.b)))
        // A pixel that has it, for the filters to work on.
        let nearest = kept.min { hypot($0.a - tone.a, $0.b - tone.b) < hypot($1.a - tone.a, $1.b - tone.b) }!.index * 4
        let parts = (0..<3).map { CGFloat(values[nearest + $0]) / 255 }
        guard let color = CIColor(red: parts[0], green: parts[1], blue: parts[2], colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!) else { return nil }
        return (tone, color)
    }

    /// The light and color of a picture that has only one color.
    static func read(_ picture: CIImage) -> (light: Double, tone: SkinTone) {
        var values = [Float](repeating: 0, count: 4)
        Canvas.context.render(
            picture, toBitmap: &values, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBAf,
            colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!
        )
        let (light, a, b) = lab(values.prefix(3).map { Double($0) })
        return (light, SkinTone(a: a, b: b))
    }

    /// Whether a picture has no color to speak of, as in black and white.
    static func isGray(_ image: CGImage) -> Bool {
        guard let values = Highlights.pixels(image, 64, 64) else { return false }
        let colored = (0..<64 * 64).filter { index in
            let (_, a, b) = lab(values[index * 4..<index * 4 + 3].map { Double($0) / 255 })
            return hypot(a, b) > 6
        }
        return colored.count < 64 * 64 / 50
    }

    /// Display P3, over its own white.
    private static func lab(_ color: [Double]) -> (light: Double, a: Double, b: Double) {
        let rgb = color.map { $0 <= 0.04045 ? max(0, $0) / 12.92 : pow(($0 + 0.055) / 1.055, 2.4) }
        let x = (0.486571 * rgb[0] + 0.265668 * rgb[1] + 0.198217 * rgb[2]) / 0.950456
        let y = 0.228975 * rgb[0] + 0.691739 * rgb[1] + 0.079287 * rgb[2]
        let z = (0.045113 * rgb[1] + 1.043944 * rgb[2]) / 1.089058
        func f(_ t: Double) -> Double { t > 0.008856 ? cbrt(t) : 7.787 * t + 16.0 / 116 }
        return (116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z)))
    }
}
