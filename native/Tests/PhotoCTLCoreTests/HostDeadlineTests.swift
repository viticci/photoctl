import Foundation
import Testing
import PhotoCTLCore
import PhotoCTLKit

extension HostSocketTests {
    /// The server sets the same process-wide deadline for each request.
    struct HostDeadlineTests {
        @Test func unsetDeadlinePasses() throws {
            HostDeadline.clear()
            try HostDeadline.check()
        }

        @Test func futureDeadlinePasses() throws {
            HostDeadline.set(Date().timeIntervalSince1970 + 30)
            defer { HostDeadline.clear() }
            try HostDeadline.check()
        }

        @Test func remainingIsNilWithoutADeadline() {
            HostDeadline.clear()
            #expect(HostDeadline.remaining() == nil)
        }

        @Test func remainingCountsDownAndStopsAtZero() {
            HostDeadline.set(100)
            defer { HostDeadline.clear() }
            #expect(HostDeadline.remaining(now: 70) == 30)
            #expect(HostDeadline.remaining(now: 130) == 0)
        }

        /// Finding 15: an unanswered Photos prompt held the single-flight host
        /// open with no bound at all. The wait is now the smaller of what the
        /// caller is still waiting for and the prompt timeout.
        /// A preview gave up after a fixed 15 seconds while the caller had
        /// allowed 90 for an iCloud download.
        @Test func thePreviewWaitHonoursTheClientDeadline() {
            #expect(PreviewJPEG.waitSeconds(remaining: nil) == PreviewJPEG.timeout)
            #expect(PreviewJPEG.waitSeconds(remaining: 90) == 89)
            #expect(PreviewJPEG.waitSeconds(remaining: 0.5) == 1)
        }

        @Test func thePromptWaitHonoursTheClientDeadline() {
            #expect(PhotosLibraryAccess.promptWaitSeconds(remaining: nil) == PhotosLibraryAccess.promptTimeout)
            #expect(PhotosLibraryAccess.promptWaitSeconds(remaining: 12) == 12)
            #expect(PhotosLibraryAccess.promptWaitSeconds(remaining: 600) == PhotosLibraryAccess.promptTimeout)
            #expect(PhotosLibraryAccess.promptWaitSeconds(remaining: -5) == 0)
        }

        @Test func thePromptWaitReadsTheDeadlineInFlight() {
            HostDeadline.set(Date().timeIntervalSince1970 + 5)
            defer { HostDeadline.clear() }
            let budget = PhotosLibraryAccess.promptWaitSeconds()
            #expect(budget > 0)
            #expect(budget <= 5)
        }

        @Test func expiredDeadlineThrows() {
            HostDeadline.set(0)
            defer { HostDeadline.clear() }
            do {
                try HostDeadline.check()
                Issue.record("expected deadline_exceeded")
            } catch let error as PhotoCTLError {
                #expect(error.code == "deadline_exceeded")
            } catch {
                Issue.record("unexpected \(error)")
            }
        }
    }
}
