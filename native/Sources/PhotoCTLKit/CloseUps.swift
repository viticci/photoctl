import CoreGraphics
import PhotoCTLCore
import Vision

/// Faces drawn larger under a photo, so an AI app sees focus, closed eyes, and
/// skin without having to ask for each face by its place.
enum CloseUps {
    /// What the picture they are cut from measures on its longest side.
    static let sourceSide = 2048
    /// A face with fewer pixels than this in it shows nothing larger.
    static let smallest: CGFloat = 24
    private static let gap = 6

    /// The faces worth a close-up in a photo drawn this large, from left to
    /// right. `faces` are fractions of it, from the bottom left. One that is
    /// large already needs none, and one far smaller than the rest is a passer-by.
    static func chosen(_ faces: [CGRect], in size: CGSize, most: Int? = nil) -> [CGRect] {
        Array(worthy(faces, in: size).sorted { $0.height > $1.height }.prefix(most ?? max(1, Int(size.width / side(size)))))
            .sorted { $0.midX < $1.midX }
    }

    /// Says how many got a close-up when there was no room for all, or whoever
    /// looks would think the rest were checked too.
    static func note(_ faces: [CGRect], in size: CGSize, most: Int? = nil) -> String? {
        let all = worthy(faces, in: size).count, shown = chosen(faces, in: size, most: most).count
        return shown < all ? "\(shown) of \(all) faces enlarged" : nil
    }

    private static func worthy(_ faces: [CGRect], in size: CGSize) -> [CGRect] {
        let largest = faces.map(\.height).max() ?? 0
        guard largest * size.height < side(size) * 0.8 else { return [] }
        return faces.filter { $0.height >= largest * 0.4 && $0.height * CGFloat(sourceSide) * size.height / max(size.width, size.height) >= smallest }
    }

    private static func side(_ size: CGSize) -> CGFloat { (max(size.width, size.height) / 4).rounded(.down) }

    /// The photo with those faces in a row below it, cut from `source`, the same
    /// photo drawn larger.
    static func below(_ photo: CGImage, faces: [CGRect], from source: CGImage) throws -> CGImage {
        try below(photo, faces.map { (source, $0) }, side: Int(side(CGSize(width: photo.width, height: photo.height))))
    }

    /// Faces next to each other in twos, such as before and after an edit, two
    /// of these pairs to a row.
    static func below(_ photo: CGImage, pairs: [(source: CGImage, face: CGRect)]) throws -> CGImage {
        let across = min(4, max(1, pairs.count)), room = (photo.width - gap * (across - 1)) / across
        return try below(photo, pairs, side: min(room, Int(side(CGSize(width: photo.width, height: photo.height)))), across: across)
    }

    private static func below(_ photo: CGImage, _ faces: [(source: CGImage, face: CGRect)], side: Int, across: Int = .max) throws -> CGImage {
        let size = CGSize(width: photo.width, height: photo.height)
        guard !faces.isEmpty, side >= 32 else { return photo }
        let row = side + gap, strip = row * ((faces.count - 1) / across + 1)
        guard let space = CGColorSpace(name: CGColorSpace.displayP3), let context = CGContext(
            data: nil, width: photo.width, height: photo.height + strip, bitsPerComponent: 8, bytesPerRow: 0, space: space,
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ) else { throw PhotoCTLError.previewUnavailable("Could not draw the faces.") }
        context.interpolationQuality = .high
        context.setFillColor(gray: 0.1, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: photo.width, height: photo.height + strip))
        context.draw(photo, in: CGRect(origin: CGPoint(x: 0, y: strip), size: size))
        for (index, (source, face)) in faces.enumerated() {
            guard let cut = source.cropping(to: around(face, in: CGSize(width: source.width, height: source.height))) else { continue }
            context.draw(cut, in: CGRect(x: index % across * row, y: strip - row * (index / across + 1), width: side, height: side))
        }
        guard let image = context.makeImage() else { throw PhotoCTLError.previewUnavailable("Could not draw the faces.") }
        return image
    }

    /// A square around a face with some room, in pixels from the top left.
    static func around(_ face: CGRect, in size: CGSize) -> CGRect {
        let side = min(max(face.width * size.width, face.height * size.height) * 1.7, min(size.width, size.height)).rounded()
        let left = min(max(0, face.midX * size.width - side / 2), size.width - side)
        let top = min(max(0, (1 - face.midY) * size.height - side / 2), size.height - side)
        return CGRect(x: left.rounded(.down), y: top.rounded(.down), width: side, height: side)
    }

    static func find(in image: CGImage) -> [CGRect] {
        let request = VNDetectFaceRectanglesRequest()
        try? VNImageRequestHandler(cgImage: image).perform([request])
        return (request.results ?? []).map(\.boundingBox)
    }
}
