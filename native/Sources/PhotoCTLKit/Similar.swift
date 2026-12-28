import CoreGraphics
import Foundation
import Vision

/// Which photos show the same view or moment. Only a hint: the caller looks.
enum Similar {
    /// Found on 167 of a traveller's photos: closer than this and minutes
    /// apart, pairs were nearly always of one scene, and beyond it mostly not.
    static let distance: Float = 0.55
    static let time: TimeInterval = 600

    static func print(_ image: CGImage) -> VNFeaturePrintObservation? {
        let request = VNGenerateImageFeaturePrintRequest()
        try? VNImageRequestHandler(cgImage: image).perform([request])
        return request.results?.first
    }

    /// Places in `dates` that belong together, in groups of two or more.
    static func groups(_ dates: [Date?], distance: (Int, Int) -> Float?) -> [[Int]] {
        var group = Array(dates.indices)
        for later in dates.indices {
            for earlier in 0..<later where group[earlier] != group[later] {
                guard let one = dates[earlier], let other = dates[later], abs(one.timeIntervalSince(other)) <= time,
                      let apart = distance(earlier, later), apart < Self.distance else { continue }
                let (from, to) = (max(group[earlier], group[later]), min(group[earlier], group[later]))
                group = group.map { $0 == from ? to : $0 }
            }
        }
        return Dictionary(grouping: dates.indices) { group[$0] }.values.filter { $0.count > 1 }.sorted { $0[0] < $1[0] }
    }
}
