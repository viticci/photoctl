import Foundation
import PhotoCTLCore
import PhotoCTLKit

enum HostRuntime {
    /// Opens the socket and returns the running server, or nil after saying
    /// why it could not start. The caller keeps it alive and runs the app.
    static func start(socketOverride: String?) -> HostServer? {
        let socket = socketOverride.map { URL(fileURLWithPath: $0) } ?? Paths.socketPath()
        let server = HostServer(socketPath: socket) { request in
            try handle(request)
        }
        do {
            try server.start()
        } catch {
            FileHandle.standardError.write(Data("Error: \(error)\n".utf8))
            return nil
        }
        return server
    }

    static func handle(_ request: HostRequest) throws -> [String: Any] {
        if request.protocolVersion != PhotoCTLInfo.protocolVersion {
            throw PhotoCTLError.protocolMismatch
        }
        guard let operation = HostOperation(rawValue: request.operation) else {
            throw PhotoCTLError.invalidArgument("operation", "unknown host operation")
        }
        switch operation {
        case .ping:
            return ["status": "ok", "protocolVersion": PhotoCTLInfo.protocolVersion]
        case .status:
            return statusPayload()
        case .permissionStatus:
            let photos = PhotosLibraryAccess.snapshot()
            return [
                "status": "ok",
                "protocolVersion": PhotoCTLInfo.protocolVersion,
                "permissions": [
                    "photos": photos.status.rawValue,
                    // Only looks; never shows the Automation prompt.
                    "automation": PhotosSelection.permission(ask: false).rawValue,
                ],
            ]
        case .requestPermission:
            switch HostPermission(rawValue: request.permission ?? "") {
            case .photos:
                let photos = PhotosLibraryAccess.requestRead()
                return [
                    "status": "ok",
                    "protocolVersion": PhotoCTLInfo.protocolVersion,
                    "permissions": ["photos": photos.status.rawValue],
                ]
            case .automation:
                return [
                    "status": "ok",
                    "protocolVersion": PhotoCTLInfo.protocolVersion,
                    "permissions": ["automation": PhotosSelection.permission(ask: true).rawValue],
                ]
            case nil:
                throw PhotoCTLError.invalidArgument("permission", "expected photos or automation")
            }
        case .export:
            try HostDeadline.check()
            HostDeadline.set(request.deadlineEpoch)
            defer { HostDeadline.clear() }
            guard let descriptor = HostRequestContext.takeDescriptor() else {
                throw PhotoCTLError.invalidArgument("export", "send exactly one open file with the request")
            }
            defer { close(descriptor) }
            let library = try HostLibrary.live()
            let exported = try library.exportResource(
                token: request.asset ?? "",
                role: try ExportRole.parse(request.resource ?? ""),
                allowNetwork: request.allowNetwork ?? false,
                descriptor: descriptor,
                cancelled: HostRequestContext.clientHungUp
            )
            var payload = dictionary(exported)
            payload["status"] = "ok"
            payload["protocolVersion"] = PhotoCTLInfo.protocolVersion
            return payload
        case .edit:
            try HostDeadline.check()
            HostDeadline.set(request.deadlineEpoch)
            defer { HostDeadline.clear() }
            try EditingSwitch.require()
            let edited = try HostLibrary.live().edit(
                token: request.asset ?? "",
                command: try request.editCommand(),
                cancelled: HostRequestContext.clientHungUp
            )
            var payload = dictionary(edited)
            payload["status"] = "ok"
            payload["protocolVersion"] = PhotoCTLInfo.protocolVersion
            return payload
        case .mark:
            try HostDeadline.check()
            HostDeadline.set(request.deadlineEpoch)
            defer { HostDeadline.clear() }
            try EditingSwitch.require()
            let marked = try HostLibrary.live().mark(
                try MarkAlbum.parse(request.mark ?? ""), tokens: request.assets ?? [], undo: request.undo ?? false
            )
            var payload = dictionary(marked)
            payload["status"] = "ok"
            payload["protocolVersion"] = PhotoCTLInfo.protocolVersion
            return payload
        case .run:
            let argv = request.argv ?? []
            try HostCommands.validateArgv(argv)
            try HostDeadline.check()
            HostDeadline.set(request.deadlineEpoch)
            defer { HostDeadline.clear() }
            do {
                // Opening the library reads the id index, which can fail. It
                // belongs inside this catch so a damaged index reaches the
                // caller as its own named error instead of escaping to the
                // socket layer, which relabels every Swift error alike.
                let library = try HostLibrary.live()
                try HostDeadline.check()
                let output = try HostCommands.run(argv, library: library)
                try HostDeadline.check()
                return dictionary(
                    HostRunResult(
                        exitCode: 0,
                        stdout: output.stdout,
                        stderr: output.stderr,
                        preview: output.preview,
                        previewError: output.previewError
                    )
                )
            } catch {
                // Any other error is still a host failure, and callers read
                // `code` from stderr. It used to arrive as plain
                // "Error: <NSError>", which no agent could act on.
                let failure = error as? PhotoCTLError ?? .hostUnhealthy(error.localizedDescription)
                let payload = (try? JSONSupport.encodeObject(failure.jsonDictionary())) ?? failure.message
                return dictionary(
                    HostRunResult(
                        exitCode: Int(failure.exitCode),
                        stdout: Data(),
                        stderr: Data((payload + "\n").utf8),
                        preview: nil
                    )
                )
            }
        }
    }

    static func statusPayload() -> [String: Any] {
        let photos = PhotosLibraryAccess.snapshot()
        var payload = HostStatusFactory.ready(
            photos: photos,
            appPath: Bundle.main.bundlePath,
            socketPath: Paths.socketPath().path
        )
        let probe = photos.canRead
            ? PhotosLibraryAccess.probeOpen()
            : (opened: false, error: nil)
        payload["ready"] = photos.canRead && probe.opened
        payload["fullReady"] = photos.status == .authorized && probe.opened
        payload["library"] = [
            "accessLevel": photos.accessLevel.rawValue,
            "limited": photos.limited,
            "cloudIdentifierAvailable": cloudIdentifiersAvailable(authorized: photos.canRead),
            "authorization": photos.status.rawValue,
            "opened": probe.opened,
            "probeError": (probe.error ?? NSNull()) as Any,
        ]
        payload["commandScope"] = CapabilityPolicy.commandScopePayload()
        payload["permissions"] = [
            "photos": photos.status.rawValue,
            "automation": PhotosSelection.permission(ask: false).rawValue,
        ]
        if photos.canRead {
            payload["metadata"] = dictionary(PhotoKitFeatures.current())
        }
        return payload
    }

    private static func cloudIdentifiersAvailable(authorized: Bool) -> Bool {
        guard authorized else { return false }
        return CloudIdentifiers.mappingsAvailable()
    }

    private static func dictionary<T: Encodable>(_ value: T) -> [String: Any] {
        let data = (try? JSONEncoder().encode(value)) ?? Data("{}".utf8)
        return (try? JSONSupport.decodeObject(data)) ?? [:]
    }
}

