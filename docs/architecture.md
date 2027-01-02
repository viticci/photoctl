# Architecture

PhotoCTL separates the command-line client from the app that holds Photos
permission. The Python client handles arguments, output, setup, and MCP.
The signed Swift app, **PhotoCTL Capability Host**, uses PhotoKit to read
the System Photo Library.

```text
Terminal or AI app
  -> photoctl (Python client; MCP over stdio when requested)
     -> same-user Unix socket
        -> PhotoCTL Capability Host.app
           -> PhotoKit

Other tailnet devices (optional)
  -> Tailscale HTTPS /photoctl
     -> photoctl mcp serve --http on 127.0.0.1:7364
        -> photoctl -> host socket -> PhotoKit
```

The host's bundle ID and LaunchAgent label are
`net.macstories.photoctl.capability-host`. macOS starts it at login and
restarts it if it exits. It runs at the priority of an app
(`ProcessType: Interactive`), because someone is waiting on every request;
it does nothing between requests. The client never imports PhotoKit or
opens `Photos.sqlite`. See [installation](install.md) for paths and
[product constraints](constraints.md) for the rules changes follow.

## Host protocol

The socket's directory has mode `0700`; the socket has mode `0600`. The
host checks the connecting user's ID. Other processes running as the same
user can call it; this is not isolation from those processes.

Protocol 2 uses length-prefixed JSON frames. Operations are `ping`,
`status`, `permissionStatus`, `requestPermission`, `run`, and `export`.
The host validates the version, request size, and allowed command. It
accepts no shell command, executable, or working directory.

The host handles one request at a time. Other connections queue (backlog
64) and may time out. A timeout is `capability_host_timeout`; a refused
connection is `capability_host_unavailable`, even if a stale socket file
exists. A request still running 10 seconds after its deadline is stuck in a
call that cannot be cancelled, so the host quits and macOS starts a new one.
Requests queued behind it fail with `capability_host_unavailable`; retry
them. Run doctor for diagnosis. Reinstalling is not a timeout repair.

## Photos access

PhotoKit requires `PHAccessLevel.readWrite` to read a library. PhotoCTL
never calls `performChanges`. Library data remains unchanged, including
when it exports files. `selection` also needs the host's Automation
permission to query the Photos app through Apple Events.

The host reads albums, folders, metadata, resource information, and images.
Some fields depend on the OS: import date requires macOS 26; captions,
keywords, and ratings require macOS 27. `capabilities` reports availability.
Queries requiring unavailable metadata fail with `unsupported`.

## File output

The CLI's `preview` writes a derived JPEG to a path and can replace an
existing file. The MCP preview tool returns the image in its response.

`export` creates each destination as a new temporary file. It passes the
open file descriptor to the host with `SCM_RIGHTS` (Unix socket descriptor
passing). The host checks that the file is empty, regular, and writable,
then streams a resource into it while calculating SHA-256. It needs no
permission to open the destination folder.

After verification, the client renames the file without replacing an
existing name. Failed transfers remove their temporary file. If the client
disconnects, the host cancels the transfer. Successfully exported files from
earlier items remain if a later item fails. See [security](../SECURITY.md).

`match` goes the other way: the client reads a file you name, finds its
capture date, and asks the host for assets from that time. When an asset's
file has the same size, the host writes it to a temporary file the client
created, the same way `export` does, and the client compares hashes. The file
you name never reaches the host.

## MCP calls

Every tool call in one server runs on one worker thread, because the host
answers one request at a time. With the Tasks extension, a call that takes
more than five seconds returns a task and keeps running. Cancelling closes
the client's connection, and the host stops when nobody is waiting. Tasks are
kept in memory. See [MCP](mcp.md#long-calls).

## Paging and search

`recent`, `search`, and `favorites` share the query implementation in
PhotoCTLCore. Tests use that implementation with an in-memory library.

Text searches return three groups: an exact asset-ID match, assets from
matching albums, then assets matching filename or supported metadata.
Each group follows the requested sort order. Matching albums are merged
before paging.

A cursor records the query, resolved date window, search phase, last sort
date, and identifiers already read at that date. A checksum detects damage.
A library fingerprint uses the oldest asset's identifier; it is not a
snapshot of all library changes. Queries do not guarantee a stable snapshot
while assets are edited, added, or removed.

A page can stop at its result limit, 2,000 scanned candidates, 100 Vision
images, or near the request deadline. `nextCursor` resumes it, including
when it returned no matches. Only `coverage.complete: true` indicates the
last page. Without a cursor, paging is limited to the first 500 matches.

`selection` asks Photos for the whole list of selected identifiers on every
call and resolves only the ones on the page. Photos names each selected item
by its identifier, so the host reads them from that one answer. If a
reference has another form, it asks Photos for each identifier separately.
A selection cursor holds a position in the list and a fingerprint of the
list in its order, so any change to the selection makes it stale. The
paging logic is in PhotoCTLCore, shared with the tests.

## Vision

`--text-in-image` and `--label` render images at up to 1,600 pixels and use
Apple Vision's text-recognition or image-classification requests. This
runs on the Mac and does not read Photos' private content index. Each
page processes at most 100 images. Unreadable images count in
`coverage.unreadable`, or in the stderr notice of a search without a
cursor; they are not negative matches. Network downloads require
`--icloud`.

## Identifiers

Rows contain a numeric PhotoCTL `id`, a Photos `localIdentifier`, and a
`cloudIdentifier` when available. Prefer the numeric ID in later calls.
Photos identifiers are checked for exact equality after lookup.

Numeric IDs are stored in `~/Library/Application Support/PhotoCTL/id-index.json`
and are not reused while that file exists. Removing it changes the mapping;
after rebuilding, relist assets before using numeric IDs. A generation
sidecar lets doctor report rebuilds.

A damaged index stops hosted reads. Doctor and the host validate the index
and report the file and repair. Reinstalling or re-signing the host does
not repair it.

## Output

Successful `--json` data goes to stdout; error objects with `status`,
`code`, and `message` go to stderr. List shapes differ by command; see
[commands](commands.md). Partial non-cursor scans report `scan_truncated`
on stderr and exit 0. A Vision search that did not stop early but could
not read some images reports `images_unreadable` the same way. Cursor
pages include coverage in their result. `selection` without a cursor marks
a partial answer with `truncated: true`, and ends its human output with a
line that says how to page.

Human terminal images use Kitty, iTerm2, or half-block rendering. JSON
output never includes terminal image sequences.

## Distribution and credentials

`Install PhotoCTL.app` is the signed entry point on the disk image. It opens
a one-time script in Terminal that checks the adjacent host's publisher and
runs its bundled installer.
The installer verifies Gatekeeper approval, stages the host and client,
and rolls back file publication if host startup fails. It then runs onboarding.
macOS still requires the user to approve Photos and optional Automation access.

The release host bundle also carries a pinned Python runtime for the client.
The native host never executes Python. The command launcher ignores the
working directory, Python environment variables, and user site packages.

Remote tokens use macOS Keychain Services through Python's standard-library
`ctypes`. Secrets never pass as subprocess arguments. Endpoint metadata is
written atomically with mode 0600. The old file-based token is removed only
after a successful Keychain write. See [MCP](mcp.md) for transfer and rotation.
