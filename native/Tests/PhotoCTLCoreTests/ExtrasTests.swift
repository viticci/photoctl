import Darwin
import Foundation
import Testing
import PhotoCTLCore
import PhotoCTLKit

/// `lookup`, `duplicates`, `selection`, and the export operation.
struct ExtrasTests {
    private func run<T: Decodable>(_ argv: [String], _ library: FakePhotoLibrary, as type: T.Type) throws -> T {
        try JSONDecoder().decode(type, from: try HostedRunner.run(argv: argv, library: library))
    }

    private func code(_ argv: [String], _ library: FakePhotoLibrary) -> String? {
        do {
            _ = try HostedRunner.run(argv: argv, library: library)
            return nil
        } catch let error as PhotoCTLError {
            return error.code
        } catch {
            return "other"
        }
    }

    // MARK: - lookup

    @Test func lookupAnswersEveryInputInOrder() throws {
        let library = FakeFixtures.holidayLibrary()
        let payload = try run(["lookup", "2", "404", "asset/clip", "1"], library, as: LookupPayload.self)
        #expect(payload.items.map(\.input) == ["2", "404", "asset/clip", "1"])
        #expect(payload.items.map(\.status) == ["found", "not_found", "duplicate", "found"])
        // The same asset named twice, by id and by identifier, is returned
        // once and pointed at the first time it was named.
        #expect(payload.items[2].sameAs == 0)
        #expect(payload.items[2].asset == nil)
        #expect(payload.items[0].asset?.id == 2)
        #expect(payload.found == 2)
        #expect(payload.missing == 1)
        #expect(payload.duplicates == 1)
    }

    @Test func lookupRefusesTooManyIds() {
        let ids = (1...(Lookup.maxIDs + 1)).map(String.init)
        #expect(code(["lookup"] + ids, FakeFixtures.holidayLibrary()) == "invalid_argument")
        #expect(code(["lookup"], FakeFixtures.holidayLibrary()) == "missing_argument")
    }

    @Test func infoSaysWhichFieldsThisMacCannotRead() throws {
        let library = FakeFixtures.holidayLibrary()
        let full = try run(["info", "1"], library, as: AssetDetail.self)
        #expect(full.unsupported.isEmpty)
        #expect(full.keywords == [])

        library.support.extendedMetadata = false
        library.support.rating = false
        let older = try run(["info", "1"], library, as: AssetDetail.self)
        #expect(older.unsupported == ["caption", "keywords", "rating"])
        // Unknown, not "no keywords".
        #expect(older.keywords == nil)
    }

    // MARK: - duplicates

    private func candidate(_ key: String, seconds: Double, width: Int = 4032, bytes: Int? = 1_000, sha: String? = nil) -> DuplicateCandidate {
        DuplicateCandidate(
            key: key,
            captured: Date(timeIntervalSince1970: seconds),
            mediaType: "photo",
            pixelWidth: width,
            pixelHeight: 3024,
            bytes: bytes,
            uti: "public.heic",
            sha256: sha
        )
    }

    @Test func invalidMetadataDoesNotCrashOrGroupUnrelatedAssets() {
        let first = candidate("invalid-a", seconds: .infinity)
        let second = candidate("invalid-b", seconds: .nan)
        #expect(DuplicateGrouping.candidateGroups([first, second]).isEmpty)
    }

    @Test func onlyTheSameInstantTypeAndSizeGroup() {
        let groups = DuplicateGrouping.candidateGroups([
            candidate("a", seconds: 100),
            candidate("b", seconds: 100),
            // A resized copy: other dimensions, never grouped.
            candidate("c", seconds: 100, width: 2016),
            // A shot a moment later: another instant.
            candidate("d", seconds: 100.2),
            candidate("e", seconds: 50),
        ])
        #expect(groups.map { $0.map(\.key) } == [["a", "b"]])
    }

    @Test func aGroupSplitsByOriginalSize() {
        let parts = DuplicateGrouping.splitBySize([
            candidate("a", seconds: 1, bytes: 10),
            candidate("b", seconds: 1, bytes: 10),
            candidate("c", seconds: 1, bytes: 11),
        ])
        #expect(parts.map { $0.map(\.key) } == [["a", "b"]])
    }

    /// A pair where only one original's size could be read was dropped, so
    /// `--verify` never got to hash it.
    @Test func aMemberOfUnknownSizeStaysWithTheUnmatchedOnes() {
        let parts = DuplicateGrouping.splitBySize([
            candidate("a", seconds: 1, bytes: 10),
            candidate("b", seconds: 1, bytes: nil),
        ])
        #expect(parts.map { $0.map(\.key) } == [["a", "b"]])
    }

    @Test func exactNeedsEveryMemberHashedAndEqual() {
        let exact = DuplicateGrouping.verify([
            candidate("a", seconds: 1, sha: "x"),
            candidate("b", seconds: 1, sha: "x"),
            candidate("c", seconds: 1, sha: "y"),
        ])
        #expect(exact.exact.map { $0.map(\.key) } == [["a", "b"]])
        #expect(exact.unverified == nil)

        let unread = DuplicateGrouping.verify([
            candidate("a", seconds: 1, sha: "x"),
            candidate("b", seconds: 1, sha: nil),
        ])
        #expect(unread.exact.isEmpty)
        #expect(unread.unverified?.count == 2)
    }

    private func duplicateLibrary() -> FakePhotoLibrary {
        let taken = Date(timeIntervalSince1970: 1_700_000_000)
        func asset(_ id: Int, bytes: Int, edited: Bool = false, width: Int = 4032) -> AssetSnapshot {
            AssetSnapshot(
                row: AssetRow(
                    id: id, localIdentifier: "dup/\(id)", mediaType: "photo", pixelWidth: width, pixelHeight: 3024,
                    favorite: false, hasAdjustments: edited, originalFilename: "IMG_0001.HEIC"
                ),
                resources: [ResourceRow(type: "photo", originalFilename: "IMG_0001.HEIC", uti: "public.heic", fileSize: bytes)],
                creationDate: taken,
                modificationDate: taken
            )
        }
        let library = FakePhotoLibrary(assets: [
            asset(1, bytes: 500),
            asset(2, bytes: 500, edited: true),
            asset(3, bytes: 500),
            asset(4, bytes: 499),
            asset(5, bytes: 500, width: 2016),
        ])
        library.digests = ["dup/1": "aa", "dup/2": "aa", "dup/3": "aa"]
        return library
    }

    @Test func duplicatesAreUnverifiedUntilTheBytesAreCompared() throws {
        let library = duplicateLibrary()
        let plain = try run(["duplicates"], library, as: DuplicatesPayload.self)
        #expect(plain.groups.map(\.kind) == ["unverified"])
        #expect(plain.groups[0].members.map(\.id) == [1, 2, 3])
        #expect(plain.verified == false)

        let verified = try run(["duplicates", "--verify"], library, as: DuplicatesPayload.self)
        #expect(verified.groups.map(\.kind) == ["exact"])
        #expect(verified.groups[0].members.map(\.edited) == [false, true, false])
        #expect(verified.groups[0].members.allSatisfy { $0.sha256 == "aa" })
    }

    @Test func aMemberThatCannotBeReadLeavesItsGroupUnverified() throws {
        let library = duplicateLibrary()
        library.digests["dup/3"] = nil
        let payload = try run(["duplicates", "--verify"], library, as: DuplicatesPayload.self)
        #expect(payload.groups.map(\.kind) == ["unverified"])
        #expect(payload.groups[0].members.first { $0.id == 3 }?.unreadable?.contains("iCloud") == true)
    }

    @Test func duplicateFlagsParse() throws {
        let invocation = try HostedInvocation.parse(["duplicates", "--type", "photo", "--verify", "--limit", "5", "--offset", "10", "--icloud"])
        guard case .duplicates(let query) = invocation.command else {
            Issue.record("expected duplicates")
            return
        }
        #expect(query.mediaType == .photo)
        #expect(query.verify)
        #expect(query.limit == 5)
        #expect(query.offset == 10)
        #expect(invocation.iCloud)
        #expect((try? HostedInvocation.parse(["duplicates", "--limit", "201"])) == nil)
    }

    @Test func duplicateOffsetNamesBothItsLimits() throws {
        _ = try HostedInvocation.parse(["duplicates", "--offset", "1000000"])
        #expect(throws: PhotoCTLError.invalidArgument("offset", "expected 0...1000000")) {
            try HostedInvocation.parse(["duplicates", "--offset", "1000001"])
        }
    }

    // MARK: - selection

    @Test func selectionTellsEveryReasonApart() throws {
        let library = FakeFixtures.holidayLibrary()
        #expect(code(["selection"], library) == "photos_not_running")

        library.selectedIdentifiers = []
        #expect(try run(["selection"], library, as: SelectionPayload.self).selected == 0)

        library.selectedIdentifiers = ["asset/beach", "OTHER-LIBRARY/L0/001"]
        let partial = try run(["selection"], library, as: SelectionPayload.self)
        #expect(partial.items.map(\.id) == [1])
        #expect(partial.notInLibrary == ["OTHER-LIBRARY/L0/001"])

        library.selectedIdentifiers = ["OTHER-LIBRARY/L0/001"]
        #expect(code(["selection"], library) == "library_mismatch")

        library.selectedIdentifiers = ["asset/beach"]
        library.automation = .notDetermined
        #expect(code(["selection"], library) == "automation_not_determined")
        library.automation = .denied
        #expect(code(["selection"], library) == "automation_denied")
    }

    /// With limited access, a selection PhotoKit cannot see may be photos
    /// PhotoCTL was not given. The error used to blame another library only.
    @Test func aLimitedGrantIsNamedWhenNoSelectedItemIsReadable() throws {
        let library = FakeFixtures.holidayLibrary()
        library.auth = AuthorizationSnapshot(status: .limited)
        library.selectedIdentifiers = ["NOT-SHARED/L0/001"]
        do {
            _ = try HostedRunner.run(argv: ["selection"], library: library)
            Issue.record("expected library_mismatch")
        } catch let error as PhotoCTLError {
            #expect(error.code == "library_mismatch")
            #expect(error.message.contains("access is limited"))
        }
    }

    // MARK: - the export operation

    @Test func exportRequestsCarryTheirOwnFieldsOnly() throws {
        try HostRequest(operation: "export", deadlineEpoch: 1, asset: "42", resource: "live", allowNetwork: false).validate()
        #expect(throws: PhotoCTLError.self) {
            try HostRequest(operation: "export", asset: "42", resource: "thumbnail").validate()
        }
        #expect(throws: PhotoCTLError.self) {
            try HostRequest(operation: "export", resource: "original").validate()
        }
        #expect(throws: PhotoCTLError.self) {
            try HostRequest(operation: "run", argv: ["stats"], asset: "42").validate()
        }
        try HostRequest.requestPermission("automation").validate()
        #expect(throws: PhotoCTLError.self) {
            try HostRequest.requestPermission("camera").validate()
        }
    }

    @Test func exportIsNotAWriteAndTheLibraryWritesStillAre() throws {
        #expect(CapabilityPolicy.localCommands.contains("export"))
        #expect(!CapabilityPolicy.writeCommands.contains("export"))
        #expect(throws: PhotoCTLError.self) { try HostedInvocation.parse(["delete", "1"]) }
    }
}

extension HostSocketTests {
    /// The export operation's descriptor, end to end over a real socket.
    struct DescriptorTests {
        /// The client sends an open file with the request. The host writes into
        /// that file and nowhere else.
        @Test func aDescriptorSentWithTheRequestReachesTheHandler() throws {
            let socketURL = URL(fileURLWithPath: NSTemporaryDirectory())
                .appendingPathComponent("pctl-\(UUID().uuidString.prefix(8))")
                .appendingPathComponent("host.sock")
            defer { try? FileManager.default.removeItem(at: socketURL.deletingLastPathComponent()) }
            let server = HostServer(socketPath: socketURL, clientTimeout: 2) { request in
                guard let descriptor = HostRequestContext.takeDescriptor() else {
                    throw PhotoCTLError.invalidArgument("export", "no descriptor")
                }
                defer { close(descriptor) }
                let bytes = Array("exported \(request.resource ?? "")".utf8)
                _ = bytes.withUnsafeBytes { Darwin.write(descriptor, $0.baseAddress, bytes.count) }
                return ["status": "ok", "protocolVersion": PhotoCTLInfo.protocolVersion]
            }
            try server.start()
            defer { server.stop() }

            let fileURL = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("pctl-\(UUID().uuidString).out")
            let file = open(fileURL.path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
            #expect(file >= 0)
            defer { unlink(fileURL.path) }

            let client = try Self.connect(socketURL)
            defer { close(client) }
            let frame = try HostFrame.encode(HostRequest(operation: "export", asset: "42", resource: "original"))
            try Self.send(frame, descriptor: file, on: client)
            close(file)
            let reply = try Self.readReply(client)
            #expect(reply["status"] as? String == "ok")
            #expect(try String(contentsOf: fileURL, encoding: .utf8) == "exported original")
        }

        private struct SocketFailed: Error {}

        private static func connect(_ url: URL) throws -> Int32 {
            let fd = socket(AF_UNIX, SOCK_STREAM, 0)
            var address = sockaddr_un()
            address.sun_family = sa_family_t(AF_UNIX)
            url.path.withCString { path in
                withUnsafeMutableBytes(of: &address.sun_path) { buffer in
                    _ = strncpy(buffer.baseAddress!.assumingMemoryBound(to: CChar.self), path, buffer.count - 1)
                }
            }
            let connected = withUnsafePointer(to: &address) { pointer in
                pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
                }
            }
            guard fd >= 0, connected == 0 else { throw SocketFailed() }
            return fd
        }

        /// `sendmsg` with one SCM_RIGHTS descriptor, laid out the way Darwin
        /// aligns control messages.
        private static func send(_ data: Data, descriptor: Int32, on socket: Int32) throws {
            let headerSize = (MemoryLayout<cmsghdr>.size + 3) & ~3
            var control = [UInt8](repeating: 0, count: headerSize + 4)
            control.withUnsafeMutableBytes { raw in
                var header = cmsghdr(cmsg_len: socklen_t(headerSize + 4), cmsg_level: SOL_SOCKET, cmsg_type: SCM_RIGHTS)
                withUnsafeBytes(of: &header) { raw.copyMemory(from: $0) }
                raw.storeBytes(of: descriptor, toByteOffset: headerSize, as: Int32.self)
            }
            var payload = [UInt8](data)
            let sent = payload.withUnsafeMutableBytes { bytes in
                control.withUnsafeMutableBytes { controlBytes in
                    var vector = iovec(iov_base: bytes.baseAddress, iov_len: bytes.count)
                    return withUnsafeMutablePointer(to: &vector) { vectorPointer in
                        var message = msghdr()
                        message.msg_iov = vectorPointer
                        message.msg_iovlen = 1
                        message.msg_control = controlBytes.baseAddress
                        message.msg_controllen = socklen_t(controlBytes.count)
                        return sendmsg(socket, &message, 0)
                    }
                }
            }
            guard sent == data.count else { throw SocketFailed() }
        }

        private static func readReply(_ socket: Int32) throws -> [String: Any] {
            func exactly(_ count: Int) throws -> Data {
                var data = Data(count: count)
                var got = 0
                while got < count {
                    let read = data.withUnsafeMutableBytes { Darwin.read(socket, $0.baseAddress!.advanced(by: got), count - got) }
                    guard read > 0 else { throw SocketFailed() }
                    got += read
                }
                return data
            }
            let length = Int(HostFrame.readUInt32(try exactly(4)))
            return try HostFrame.decode(body: try exactly(length))
        }
    }
}
