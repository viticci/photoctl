import Darwin
import Foundation
import Testing
import PhotoCTLCore

/// Every suite that starts a `HostServer` or sets `HostDeadline` is nested here. The server keeps
/// one request context for the whole process, which fits a host that
/// answers one request at a time, but not test suites running side by side
/// in one process: one suite's connection could clear another's
/// descriptors. So these run one at a time.
@Suite(.serialized) struct HostSocketTests {}

extension HostSocketTests {
    /// The host answers one client at a time. A client that never sends, or
    /// stops reading its reply, must not hold up every caller behind it.
    struct HostServerTests {
        @Test func startupNeverDeletesAnExistingFile() throws {
            let url = socketURL()
            defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data("keep me".utf8).write(to: url)
            defer { try? FileManager.default.removeItem(at: url) }
            let server = HostServer(socketPath: url) { _ in [:] }
            #expect(throws: PhotoCTLError.self) { try server.start() }
            server.stop()
            #expect(try String(contentsOf: url, encoding: .utf8) == "keep me")
        }

        @Test func aSecondHostCannotReplaceTheRunningHost() throws {
            let url = socketURL()
            defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
            let first = HostServer(socketPath: url) { _ in ["status": "first"] }
            try first.start()
            defer { first.stop() }
            let second = HostServer(socketPath: url) { _ in ["status": "second"] }
            #expect(throws: PhotoCTLError.self) { try second.start() }
            second.stop()
            #expect(try HostClient.send(.ping(), socketPath: url)["status"] as? String == "first")
        }

        private func socketURL() -> URL {
            URL(fileURLWithPath: NSTemporaryDirectory())
                .appendingPathComponent("pctl-\(UUID().uuidString.prefix(8))")
                .appendingPathComponent("host.sock")
        }

        private struct ConnectFailed: Error {}

        /// A bare connection, the way a stray `nc -U` or a suspended client
        /// looks to the host.
        private func connectRaw(to url: URL) throws -> Int32 {
            let fd = socket(AF_UNIX, SOCK_STREAM, 0)
            guard fd >= 0 else { throw ConnectFailed() }
            var addr = sockaddr_un()
            addr.sun_family = sa_family_t(AF_UNIX)
            url.path.withCString { path in
                withUnsafeMutableBytes(of: &addr.sun_path) { buffer in
                    _ = strncpy(buffer.baseAddress!.assumingMemoryBound(to: CChar.self), path, buffer.count - 1)
                }
            }
            let connected = withUnsafePointer(to: &addr) { pointer in
                pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
                }
            }
            guard connected == 0 else {
                close(fd)
                throw ConnectFailed()
            }
            return fd
        }

        @Test func aClientThatNeverSendsDoesNotHoldUpTheNextOne() throws {
            let url = socketURL()
            defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
            let server = HostServer(socketPath: url, clientTimeout: 0.3) { _ in
                ["status": "ok", "protocolVersion": PhotoCTLInfo.protocolVersion]
            }
            try server.start()
            defer { server.stop() }
            let silent = try connectRaw(to: url)
            defer { close(silent) }

            let started = Date()
            let reply = try HostClient.send(.ping(), socketPath: url, timeout: 5)
            #expect(reply["status"] as? String == "ok")
            #expect(Date().timeIntervalSince(started) < 3)
        }

        @Test func aClientThatStopsReadingDoesNotHoldUpTheNextOne() throws {
            let url = socketURL()
            defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
            // Far more than the socket buffers hold, so writing it blocks
            // until the client reads.
            let filler = String(repeating: "x", count: 1_000_000)
            let server = HostServer(socketPath: url, clientTimeout: 0.3) { _ in
                ["status": "ok", "protocolVersion": PhotoCTLInfo.protocolVersion, "filler": filler]
            }
            try server.start()
            defer { server.stop() }
            let stalled = try connectRaw(to: url)
            defer { close(stalled) }
            try HostIO.writeAll(stalled, try HostFrame.encode(HostRequest.ping()))

            let started = Date()
            let reply = try HostClient.send(.ping(), socketPath: url, timeout: 5)
            #expect(reply["status"] as? String == "ok")
            #expect((reply["filler"] as? String)?.count == filler.count)
            #expect(Date().timeIntervalSince(started) < 3)
        }

        /// A cancelled call closes its socket. The command must stop then,
        /// or it holds up the next caller until its own deadline.
        @Test func workStopsWhenItsCallerHangsUp() throws {
            let url = socketURL()
            defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
            let first = NSLock()
            nonisolated(unsafe) var calls = 0
            let server = HostServer(socketPath: url) { _ in
                first.lock()
                calls += 1
                let long = calls == 1
                first.unlock()
                let started = Date()
                while long, Date().timeIntervalSince(started) < 5 {
                    do { try HostDeadline.check() } catch { break }
                    usleep(10_000)
                }
                return ["status": "ok", "protocolVersion": PhotoCTLInfo.protocolVersion]
            }
            try server.start()
            defer { server.stop() }
            let caller = try connectRaw(to: url)
            try HostIO.writeAll(caller, try HostFrame.encode(HostRequest.ping()))
            usleep(200_000)
            close(caller)

            let started = Date()
            #expect(try HostClient.send(.ping(), socketPath: url, timeout: 8)["status"] as? String == "ok")
            #expect(Date().timeIntervalSince(started) < 3)
        }

        /// Vision once waited forever on one image, where no deadline check
        /// could run, and every later command timed out behind it.
        @Test func aRequestStuckPastItsDeadlineIsReported() throws {
            let url = socketURL()
            defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
            let stalled = DispatchSemaphore(value: 0)
            let release = DispatchSemaphore(value: 0)
            let server = HostServer(socketPath: url, stallGrace: 0.2, onStall: { stalled.signal() }) { request in
                if request.argv == ["stats"] { release.wait() }
                return ["status": "ok", "protocolVersion": PhotoCTLInfo.protocolVersion]
            }
            try server.start()
            defer { server.stop() }

            // A request that answers in time leaves nothing behind to fire.
            _ = try HostClient.send(.run(["recent"], timeout: 0.1), socketPath: url, timeout: 5)
            #expect(stalled.wait(timeout: .now() + 0.6) == .timedOut)

            let caller = try connectRaw(to: url)
            defer { close(caller) }
            try HostIO.writeAll(caller, try HostFrame.encode(HostRequest.run(["stats"], timeout: 0.1)))
            #expect(stalled.wait(timeout: .now() + 3) == .success)
            release.signal()
        }
    }
}
