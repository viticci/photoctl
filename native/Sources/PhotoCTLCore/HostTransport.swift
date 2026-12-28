import Darwin
import Foundation
import os

public final class HostClient {
    public static func send(
        _ request: HostRequest,
        socketPath: URL = Paths.socketPath(),
        timeout: TimeInterval = 30
    ) throws -> [String: Any] {
        try request.validate()
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else {
            throw PhotoCTLError.hostUnavailable("PhotoCTL Capability Host is unavailable.")
        }
        defer { close(fd) }

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let path = socketPath.path
        guard path.utf8.count < MemoryLayout.size(ofValue: addr.sun_path) else {
            throw PhotoCTLError.hostUnhealthy("Capability Host socket path is too long.")
        }
        fillUnixPath(&addr, path)

        let connected = withUnsafePointer(to: &addr) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else {
            throw PhotoCTLError.hostUnavailable("PhotoCTL Capability Host is unavailable.")
        }

        var timeval = timeval(tv_sec: __darwin_time_t(timeout), tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeval, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeval, socklen_t(MemoryLayout<timeval>.size))

        HostIO.applyNoSIGPIPE(fd)
        let payload = try HostFrame.encode(request)
        try HostIO.writeAll(fd, payload)
        return try readObject(fd)
    }
}

public final class HostServer: @unchecked Sendable {
    public typealias Handler = (HostRequest) throws -> [String: Any]

    private let socketPath: URL
    private let clientTimeout: TimeInterval
    private let stallGrace: TimeInterval
    private let onStall: @Sendable () -> Void
    private let handler: Handler
    private var listenFD: Int32 = -1
    // Every request is a person or an agent waiting for the answer.
    private let queue = DispatchQueue(label: "net.macstories.photoctl.host", qos: .userInitiated)
    // Its own queue, so it still runs when a stuck framework call has used up
    // the shared threads.
    private let watchdog = DispatchQueue(label: "net.macstories.photoctl.watchdog", qos: .userInitiated)
    private var running = false
    private var socketIdentity: (dev_t, ino_t)?

    public init(
        socketPath: URL,
        clientTimeout: TimeInterval = HostIO.clientTimeout,
        stallGrace: TimeInterval = 10,
        onStall: @escaping @Sendable () -> Void = HostServer.quitForRestart,
        handler: @escaping Handler
    ) {
        self.socketPath = socketPath
        self.clientTimeout = clientTimeout
        self.stallGrace = stallGrace
        self.onStall = onStall
        self.handler = handler
    }

    public func start() throws {
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        guard socketPath.path.utf8.count < MemoryLayout.size(ofValue: addr.sun_path) else {
            throw PhotoCTLError.hostUnhealthy("Capability Host socket path is too long.")
        }
        fillUnixPath(&addr, socketPath.path)
        let directory = socketPath.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var info = stat()
        guard lstat(directory.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFDIR,
              info.st_uid == getuid(), chmod(directory.path, 0o700) == 0 else {
            throw PhotoCTLError.hostUnhealthy("The socket directory must belong to you and must not be a symlink.")
        }
        if lstat(socketPath.path, &info) == 0 {
            guard (info.st_mode & S_IFMT) == S_IFSOCK, info.st_uid == getuid() else {
                throw PhotoCTLError.hostUnhealthy("Refusing to replace a file at the Capability Host socket path.")
            }
            let probe = socket(AF_UNIX, SOCK_STREAM, 0)
            guard probe >= 0 else { throw PhotoCTLError.hostUnhealthy("could not check the existing host socket") }
            defer { close(probe) }
            _ = fcntl(probe, F_SETFL, O_NONBLOCK)
            let connected = withUnsafePointer(to: &addr) { pointer in
                pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    connect(probe, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
                }
            }
            guard connected != 0, errno == ECONNREFUSED else {
                throw PhotoCTLError.hostUnhealthy("A Capability Host already owns this socket.")
            }
            guard unlink(socketPath.path) == 0 else { throw PhotoCTLError.hostUnhealthy("could not remove stale host socket") }
        } else if errno != ENOENT {
            throw PhotoCTLError.hostUnhealthy("could not inspect host socket")
        }

        listenFD = socket(AF_UNIX, SOCK_STREAM, 0)
        guard listenFD >= 0 else { throw PhotoCTLError.hostUnhealthy("could not create host socket") }
        HostIO.applyNoSIGPIPE(listenFD)

        let bound = withUnsafePointer(to: &addr) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(listenFD, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard bound == 0, listen(listenFD, HostIO.listenBacklog) == 0 else {
            close(listenFD)
            listenFD = -1
            if bound == 0 { unlink(socketPath.path) }
            throw PhotoCTLError.hostUnhealthy("could not bind host socket")
        }
        guard chmod(socketPath.path, 0o600) == 0, lstat(socketPath.path, &info) == 0 else {
            close(listenFD)
            listenFD = -1
            unlink(socketPath.path)
            throw PhotoCTLError.hostUnhealthy("could not secure host socket")
        }
        socketIdentity = (info.st_dev, info.st_ino)
        running = true
        queue.async { [weak self] in
            self?.acceptLoop()
        }
    }

    public func stop() {
        running = false
        if listenFD >= 0 {
            close(listenFD)
            listenFD = -1
        }
        var info = stat()
        if let identity = socketIdentity, lstat(socketPath.path, &info) == 0,
           info.st_dev == identity.0, info.st_ino == identity.1 {
            unlink(socketPath.path)
        }
        socketIdentity = nil
    }

    private func acceptLoop() {
        while running {
            let client = accept(listenFD, nil, nil)
            if client < 0 {
                if !running { return }
                continue
            }
            // This loop never returns, so the pool around its block never
            // drains. Everything Photos and Foundation autoreleased while
            // answering stayed alive for the life of the host: about 0.7 MB
            // per `recent --limit 100`, on a host launchd keeps running.
            autoreleasepool {
                HostIO.applyNoSIGPIPE(client)
                // One client at a time, so a client that never sends, or stops
                // reading (a job suspended with Ctrl-Z), held up every other
                // caller for as long as it stayed that way.
                HostIO.applyTimeout(client, seconds: clientTimeout)
                handle(client)
            }
        }
    }

    private func handle(_ fd: Int32) {
        defer { close(fd) }
        var descriptors: [Int32] = []
        defer {
            // A descriptor the handler did not take is closed here, so a
            // client that sends one with the wrong request leaks nothing.
            HostRequestContext.end(client: fd)
            descriptors.forEach { close($0) }
        }
        do {
            try authenticate(fd)
            let received = try receiveHeader(fd)
            descriptors = received.descriptors
            let length = Int(HostFrame.readUInt32(received.header))
            guard length > 0, length <= HostFrame.maxRequestBytes else { throw PhotoCTLError.invalidFrame }
            let object = try HostFrame.decode(body: try readExact(fd, length))
            let data = try JSONSerialization.data(withJSONObject: object)
            let request = try JSONDecoder().decode(HostRequest.self, from: data)
            try request.validate()
            HostRequestContext.begin(client: fd, descriptors: descriptors)
            descriptors = []
            // macOS naps an app that sits idle in the background, and a
            // napped process runs throttled. Someone is waiting on this.
            let activity = ProcessInfo.processInfo.beginActivity(
                options: .userInitiatedAllowingIdleSystemSleep,
                reason: "Answering a PhotoCTL request"
            )
            defer { ProcessInfo.processInfo.endActivity(activity) }
            let response = try answer(request)
            try HostIO.writeAll(fd, try HostFrame.encodeObject(response))
        } catch let error as PhotoCTLError {
            try? HostIO.writeAll(fd, try HostFrame.encode(HostErrorResult(error)))
        } catch let error as DecodingError {
            try? HostIO.writeAll(fd, try HostFrame.encode(HostErrorResult(.invalidArgument("request", error.plainReason))))
        } catch {
            try? HostIO.writeAll(
                fd,
                try HostFrame.encode(HostErrorResult(.hostUnhealthy(error.localizedDescription)))
            )
        }
    }

    /// Run the handler, and call `onStall` if it is still running `stallGrace`
    /// seconds after the request's deadline. The handler checks the deadline
    /// between steps, so this fires only when one step never returns. By then
    /// the client has stopped waiting.
    private func answer(_ request: HostRequest) throws -> [String: Any] {
        guard let deadline = request.deadlineEpoch else { return try handler(request) }
        let remaining = max(0, deadline - Date().timeIntervalSince1970)
        // Not `asyncAfter`: macOS may run that late, by 13 seconds on a
        // three-minute wait.
        let stall = DispatchSource.makeTimerSource(queue: watchdog)
        stall.schedule(deadline: .now() + remaining + stallGrace, leeway: .milliseconds(100))
        stall.setEventHandler(handler: DispatchWorkItem(block: onStall))
        stall.activate()
        defer { stall.cancel() }
        return try handler(request)
    }

    /// A stuck framework call cannot be cancelled, and the host answers one
    /// request at a time, so it quits and launchd starts a new one. `_exit`
    /// skips cleanup that could wait on the stuck call.
    public static let quitForRestart: @Sendable () -> Void = {
        Logger(subsystem: "net.macstories.photoctl", category: "host")
            .fault("A request is stuck past its deadline. Quitting so launchd starts a new host.")
        _exit(EX_TEMPFAIL)
    }

    /// Only the same user may talk to the host. `getpeereid` asks the
    /// kernel for the peer's effective uid on a Unix socket.
    private func authenticate(_ fd: Int32) throws {
        var uid: uid_t = 0
        var gid: gid_t = 0
        guard getpeereid(fd, &uid, &gid) == 0 else {
            throw PhotoCTLError.hostUnhealthy("could not authenticate client")
        }
        guard uid == getuid() else {
            throw PhotoCTLError.hostUnhealthy("peer uid mismatch")
        }
    }
}

/// The client socket and any descriptors that came with the request in
/// flight. The host is single-flight, so one process-wide slot is enough,
/// the same way `HostDeadline` holds one deadline.
public enum HostRequestContext {
    private final class Box: @unchecked Sendable {
        let lock = NSLock()
        var client: Int32?
        var descriptors: [Int32] = []
    }

    private static let box = Box()

    static func begin(client: Int32, descriptors: [Int32]) {
        box.lock.lock()
        box.client = client
        box.descriptors = descriptors
        box.lock.unlock()
    }

    /// Close whatever the handler did not take. Only the connection that
    /// began the context ends it: a connection that failed before `begin`
    /// must not clear the slot of one that is still being answered.
    static func end(client: Int32) {
        box.lock.lock()
        guard box.client == client else {
            box.lock.unlock()
            return
        }
        let leftover = box.descriptors
        box.client = nil
        box.descriptors = []
        box.lock.unlock()
        leftover.forEach { close($0) }
    }

    /// Hand the one descriptor the request carried to the caller, who then
    /// owns it. Nil when there was none, or more than one.
    public static func takeDescriptor() -> Int32? {
        box.lock.lock()
        defer { box.lock.unlock() }
        guard box.descriptors.count == 1 else { return nil }
        return box.descriptors.removeFirst()
    }

    /// True once the client has closed its end: it was interrupted, or gave
    /// up waiting. Long work polls this so it can stop instead of finishing
    /// for nobody.
    public static func clientHungUp() -> Bool {
        box.lock.lock()
        let client = box.client
        box.lock.unlock()
        guard let client else { return false }
        var probe = pollfd(fd: client, events: Int16(POLLIN), revents: 0)
        guard poll(&probe, 1, 0) > 0 else { return false }
        if probe.revents & Int16(POLLHUP | POLLERR | POLLNVAL) != 0 { return true }
        var byte: UInt8 = 0
        return recv(client, &byte, 1, MSG_PEEK | MSG_DONTWAIT) == 0
    }
}

/// Descriptors passed over the socket (SCM_RIGHTS). Darwin aligns control
/// messages to four bytes; Swift has no CMSG_* macros, so the layout is
/// written out here.
enum HostDescriptors {
    /// Room for more than any real client sends, so a truncated message
    /// still hands back what it carried and nothing leaks.
    static let maxDescriptors = 64
    private static let headerSize = align(MemoryLayout<cmsghdr>.size)
    static let controlSpace = headerSize + align(MemoryLayout<Int32>.size * maxDescriptors)

    static func align(_ length: Int) -> Int {
        (length + 3) & ~3
    }

    static func parse(_ control: UnsafeRawBufferPointer, length: Int) -> [Int32] {
        var descriptors: [Int32] = []
        var offset = 0
        while offset + headerSize <= length {
            let header = control.loadUnaligned(fromByteOffset: offset, as: cmsghdr.self)
            let messageLength = Int(header.cmsg_len)
            guard messageLength >= headerSize else { break }
            // A truncated message keeps its full length in `cmsg_len`; only
            // the bytes that arrived hold descriptors.
            let present = min(messageLength, length - offset)
            if header.cmsg_level == SOL_SOCKET, header.cmsg_type == SCM_RIGHTS {
                let count = (present - headerSize) / MemoryLayout<Int32>.size
                for index in 0..<count {
                    descriptors.append(
                        control.loadUnaligned(fromByteOffset: offset + headerSize + index * 4, as: Int32.self)
                    )
                }
            }
            offset += align(messageLength)
        }
        return descriptors
    }
}

/// Read the four-byte frame header with `recvmsg`, so descriptors the
/// client sent with its first bytes arrive with it.
private func receiveHeader(_ fd: Int32) throws -> (header: Data, descriptors: [Int32]) {
    var header = [UInt8](repeating: 0, count: 4)
    var control = [UInt8](repeating: 0, count: HostDescriptors.controlSpace)
    var descriptors: [Int32] = []
    var truncated = false
    let received: Int = header.withUnsafeMutableBytes { headerBytes in
        control.withUnsafeMutableBytes { controlBytes in
            var vector = iovec(iov_base: headerBytes.baseAddress, iov_len: 4)
            return withUnsafeMutablePointer(to: &vector) { vectorPointer in
                var message = msghdr()
                message.msg_iov = vectorPointer
                message.msg_iovlen = 1
                message.msg_control = controlBytes.baseAddress
                message.msg_controllen = socklen_t(HostDescriptors.controlSpace)
                let count = recvmsg(fd, &message, 0)
                if count > 0 {
                    descriptors = HostDescriptors.parse(
                        UnsafeRawBufferPointer(controlBytes),
                        length: Int(message.msg_controllen)
                    )
                    truncated = message.msg_flags & MSG_CTRUNC != 0
                }
                return count
            }
        }
    }
    guard received > 0, !truncated else {
        descriptors.forEach { close($0) }
        throw PhotoCTLError.invalidFrame
    }
    if received < 4 {
        do {
            let rest = try readExact(fd, 4 - received)
            header.replaceSubrange(received..<4, with: rest)
        } catch {
            descriptors.forEach { close($0) }
            throw error
        }
    }
    return (Data(header), descriptors)
}

private func fillUnixPath(_ addr: inout sockaddr_un, _ path: String) {
    let limit = MemoryLayout.size(ofValue: addr.sun_path)
    path.withCString { cString in
        withUnsafeMutableBytes(of: &addr.sun_path) { buffer in
            guard let base = buffer.baseAddress else { return }
            _ = strncpy(base.assumingMemoryBound(to: CChar.self), cString, limit)
        }
    }
}

private func readExact(_ fd: Int32, _ count: Int) throws -> Data {
    var data = Data(count: count)
    var readCount = 0
    while readCount < count {
        let got = data.withUnsafeMutableBytes { raw -> Int in
            Darwin.read(fd, raw.baseAddress!.advanced(by: readCount), count - readCount)
        }
        if got <= 0 { throw PhotoCTLError.invalidFrame }
        readCount += got
    }
    return data
}

private func readObject(_ fd: Int32) throws -> [String: Any] {
    let header = try readExact(fd, 4)
    let length = Int(HostFrame.readUInt32(header))
    guard length > 0, length <= HostFrame.maxResponseBytes else { throw PhotoCTLError.invalidFrame }
    return try HostFrame.decode(body: try readExact(fd, length))
}

private extension DecodingError {
    /// Which field is wrong, for a caller that wrote the request by hand.
    var plainReason: String {
        switch self {
        case .keyNotFound(let key, _): return "\(key.stringValue) is missing"
        case .typeMismatch(_, let context), .valueNotFound(_, let context), .dataCorrupted(let context):
            let path = context.codingPath.map { $0.intValue.map(String.init) ?? $0.stringValue }.joined(separator: ".")
            return path.isEmpty ? context.debugDescription : "\(path) has the wrong type"
        @unknown default: return localizedDescription
        }
    }
}
