import CoreImage
import Foundation
import ImageIO

/// The full-size picture an iPhone stores in its RAW files. An edit starts from
/// it: it has the iPhone's work on faces and fine detail, which Apple's
/// development of the RAW data does not repeat. The RAW data adds what the
/// picture lost. Photos shows this picture for most RAW files, but on a Mac
/// develops upright ones itself, which can look a little darker.
struct CameraPicture {
    /// Previews up to this size share one small copy.
    private static let smallSide: CGFloat = 2048
    /// Below about this light, 8 bits are too few to brighten, and the RAW data
    /// takes over.
    private static let dark = 0.004
    private static let space = CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3)!

    private let full: CIImage
    private let small: CIImage

    /// Nil for a file without one, or from another make of camera: Photos
    /// develops those itself.
    init?(_ filter: CIRAWFilter, _ url: URL) {
        let source = CGImageSourceCreateWithURL(url as CFURL, nil)
        let all = source.flatMap { CGImageSourceCopyPropertiesAtIndex($0, 0, nil) } as? [CFString: Any]
        guard (all?[kCGImagePropertyTIFFDictionary] as? [CFString: Any])?[kCGImagePropertyTIFFMake] as? String == "Apple",
              Self.mixer != nil, let picture = filter.previewImage, picture.extent.size == filter.nativeSize else { return nil }
        let upright = picture.oriented(filter.orientation)
        full = upright.transformed(by: CGAffineTransform(translationX: -upright.extent.minX, y: -upright.extent.minY))
        let scale = min(1, Self.smallSide / max(full.extent.width, full.extent.height))
        let size = CGSize(width: (full.extent.width * scale).rounded(), height: (full.extent.height * scale).rounded())
        let reduced = Self.reduce(full, to: size)
        guard let drawn = Canvas.context.createCGImage(
            reduced, from: reduced.extent, format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.displayP3)!
        ) else { return nil }
        small = CIImage(cgImage: drawn)
    }

    func open(scale: CGFloat) -> CIImage {
        open(size: CGSize(width: (full.extent.width * scale).rounded(), height: (full.extent.height * scale).rounded()))
    }

    private func open(size: CGSize) -> CIImage {
        Self.reduce(max(size.width, size.height) <= Self.smallSide ? small : full, to: size)
    }

    private static func reduce(_ image: CIImage, to size: CGSize) -> CIImage {
        guard image.extent.size != size else { return image }
        let scale = size.height / image.extent.height
        return image.clampedToExtent().applyingFilter("CILanczosScaleTransform", parameters: [
            "inputScale": scale, "inputAspectRatio": size.width / image.extent.width / scale,
        ]).cropped(to: CGRect(origin: .zero, size: size))
    }

    /// This picture, changed as the RAW data changes from `shot`, as it was
    /// taken, to `edited`.
    func changed(from shot: CIImage, to edited: CIImage) -> CIImage {
        let camera = open(size: edited.extent.size).transformed(by: CGAffineTransform(translationX: edited.extent.minX, y: edited.extent.minY))
        return Self.mix(camera, shot: shot, edited: edited)
    }

    static func mix(_ camera: CIImage, shot: CIImage, edited: CIImage) -> CIImage {
        let inputs = [edited, shot, camera].compactMap { $0.matchedFromWorkingSpace(to: space) }
        guard inputs.count == 3 else { return edited }
        return mixer?.apply(extent: edited.extent, arguments: inputs + [dark])?.matchedToWorkingSpace(from: space) ?? edited
    }

    private static let mixer = (try? CIKernel.kernels(withMetalString: """
        #include <CoreImage/CoreImage.h>
        using namespace metal;
        [[stitchable]] float4 changed(coreimage::sample_t edited, coreimage::sample_t shot, coreimage::sample_t camera, float dark) {
            float3 from = max(shot.rgb, 0.0) + dark, to = max(camera.rgb, 0.0) + dark;
            return float4(max(edited.rgb, 0.0) * to / from, 1.0);
        }
        """))?.first as? CIColorKernel
}
