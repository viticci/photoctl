import CoreImage
import Vision

/// How far a photo is from level, for those with a horizon to see it by.
enum Horizon {
    /// More than this is a slope, or a wall seen at an angle.
    static let most = 3.0
    /// Less than this nobody sees.
    static let least = 0.5
    private static let side: CGFloat = 1024
    private static let turn = 3.0, tolerance = 0.6

    /// The `straighten` that levels the photo. Nil when it is level, or when
    /// there is no telling: Vision always calls itself certain, so this turns
    /// the photo and believes it only when what it sees turns along.
    static func straighten(_ image: CGImage) -> Double? {
        guard let tilt = tilt(CIImage(cgImage: image)), (least...most).contains(abs(tilt)) else { return nil }
        let picture = CIImage(cgImage: image), (width, height) = (picture.extent.width, picture.extent.height)
        let angle = turn * .pi / 180
        let kept = min(width / (width * cos(angle) + height * sin(angle)), height / (width * sin(angle) + height * cos(angle)))
        let turned = picture
            .transformed(by: CGAffineTransform(translationX: -width / 2, y: -height / 2).concatenating(CGAffineTransform(rotationAngle: -angle)))
            .cropped(to: CGRect(x: -width * kept / 2, y: -height * kept / 2, width: width * kept, height: height * kept).insetBy(dx: 1, dy: 1).integral)
        guard let again = self.tilt(turned), abs(again - tilt - turn) <= tolerance else { return nil }
        return (-tilt * 10).rounded() / 10
    }

    /// In degrees, clockwise.
    private static func tilt(_ picture: CIImage) -> Double? {
        let scale = min(1, side / max(picture.extent.width, picture.extent.height))
        let small = picture.transformed(by: CGAffineTransform(scaleX: scale, y: scale), highQualityDownsample: true)
        guard let drawn = Canvas.context.createCGImage(small, from: small.extent.integral.insetBy(dx: 1, dy: 1)) else { return nil }
        let request = VNDetectHorizonRequest()
        try? VNImageRequestHandler(cgImage: drawn).perform([request])
        return request.results?.first.map { Double($0.angle) * 180 / .pi }
    }
}
