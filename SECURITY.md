# Security policy

PhotoCTL is a local macOS tool. It reads the current user’s
Apple Photos library through PhotoKit inside a signed app. Please do not
open a public issue that includes someone else’s photos or library
identifiers.

## Reporting a vulnerability

Email Federico Viticci at `viticci@macstories.net`. Include the affected
version, macOS version, reproduction steps, and impact. Do not attach
Photos library contents.

You should receive an acknowledgement within seven days.

## Supported versions

Security fixes target the latest release and `main`. Older versions are
not maintained.

## Photos permission

The only macOS privacy target is **PhotoCTL Capability Host**
(`net.macstories.photoctl.capability-host`). Photos access
(`PHAccessLevel.readWrite`) is requested so the host can **read** the
library. PhotoKit has no read-only access level.

Grant Photos only to that app. Do not grant Photos to Terminal, Python,
or an agent. Those processes speak to the host over a same-user Unix
socket (`0700` directory, `0600` socket, peer UID check). The socket is
not a sandbox against other processes already running as you.

The host Info.plist ships `NSPhotoLibraryUsageDescription`. It does not
ship `NSPhotoLibraryAddUsageDescription`.

## Two writes: a reversible edit, and three albums

There is no CLI or MCP tool that favorites, deletes, imports, or organizes
photos. Those verbs fail with `code: "read_only"`.

`edit` saves an in-place edit of one photo, or removes one PhotoCTL made:

- It is off by default. Only `photoctl edit on` in Terminal turns it on, by
  creating `editing-enabled` in the support directory. The host checks for that
  file on every request, and no MCP tool can create it. Another process running
  as you can: this is a guard against mistakes, not a sandbox.
- It is on for every app connected to PhotoCTL, including those on other devices
  over Tailscale or a proxy of yours. Anyone who holds the endpoint's token can then
  edit and mark photos. Uninstalling turns it off.
- It uses `PHContentEditingOutput`, so Photos keeps the original. The settings
  are stored with the photo, along with up to 20 earlier versions of them. So
  are the areas its layers cover, as small gray pictures, which can show the
  outline of a person or an object.
- Areas are found on this Mac with Apple's Vision. The first use of `object`
  asks macOS to download Apple's model; the photo is not sent anywhere.
- A photo with an edit PhotoCTL did not make is refused with
  `edited_elsewhere`, checked again just before saving. When the edit cannot be
  read, nothing is saved either.
- A picture is compared with a smaller drawing of the edit before it is saved.
  This catches a large part drawn wrong, not a small one.

`mark` puts photos in the album To Delete, Best Photos, or To Retouch, or takes them
out. It needs the same switch, fills no other album, and deletes nothing. It uses an
album of that name the user already has.

`performChanges` appears in two source files, `LivePhotoLibrary+Edit.swift` and
`LivePhotoLibrary+Mark.swift`; a test enforces it.

`photoctl_run` refuses `edit`, `mark`, `mcp`, `onboard`, `permissions`, `help`,
`splash`, `completion`, `preview`, `export`, `match`, and writes.

## File output

The CLI's `preview` saves a derived JPEG and replaces an existing output
file. It writes a temporary file beside the destination and renames it into
place, so a failed write leaves the old file whole and a symlink at the
destination is replaced, not written through. The file is `0600`, readable
only by you. The MCP preview tool returns an image without saving a
destination file.

`export` copies an asset's files into a folder. The client creates each
file itself (`O_CREAT | O_EXCL | O_NOFOLLOW`, a hidden temporary name)
and passes the open descriptor to the host over the socket
(`SCM_RIGHTS`). The host checks that it is an empty regular file open
for writing, streams the resource into it, and never opens a path, so it
needs no access to the destination folder. The file takes its final name
with `renamex_np(RENAME_EXCL)`, which refuses to replace anything,
dangling symlinks included, and only after checking that the temporary
name still points at the file it wrote. Exported files are `0600`. A
descriptor sent with any other request is closed unread.

File names come from the library, and a shared album can carry names
written by someone else. Before a name is used, `/`, `:`, and control
characters become `_`, leading dots and spaces are dropped, and the name
is cut to 255 bytes. A name can't leave the folder or hide as a dotfile.

Over MCP, `photoctl_export` writes only inside folders you allowed with
`photoctl mcp export-folders add <folder>`. The default is
`~/Pictures/PhotoCTL`; an empty list turns MCP export off. Symlinks and
`..` are resolved before the check, and an export is refused when the volume
has less than 1 GB free. No tool can change the list, `photoctl_run`
included. Over Tailscale, export writes on this Mac, as the user running
the endpoint.

`match` opens the file it is given, reads it, and imports nothing. The client
parses the file's date itself, so an untrusted image never reaches the host.
From another device, a path must be inside an allowed export folder;
otherwise the answer would reveal which files exist on this Mac.

## File transfer over MCP

An AI app can send a file to `photoctl_match` in its request or, over the
HTTP endpoint, upload it to an address the server hands out. Both need the
bearer token. An upload address takes one `PUT` of the announced size, for 30
minutes, and the signed state that goes with it works once, for that exact
call. Files land in `~/Library/Application Support/PhotoCTL/uploads` (`0700`,
files `0600`) under random names, and are deleted after the comparison, or
after about an hour if nobody comes back for them. A file left by a server that stopped is deleted by a later one, after four
hours. A file is refused above 4 GB, or when it would leave less than 1 GB
free.

An export's download address serves only a file PhotoCTL just created. It
stops working after an hour, or when that file is replaced or edited, and it
never follows a symlink.

## Automation

`selection` sends Apple Events to Photos, which needs the Automation
grant for PhotoCTL Capability Host. The host only checks the grant
(`AEDeterminePermissionToAutomateTarget` without asking) during reads;
onboarding offers the grant, and `photoctl permissions automation` requests it directly. The
script it runs reads the `id` of each selected item and nothing else.

`mcp serve` is stdio by default. `mcp serve --http` listens on
loopback only, on port 7364 by default (`127.0.0.1:7364`;
`mcp install tailscale --port` changes it). Tailscale Serve is the network
boundary (`https://<mac>.<tailnet>.ts.net/photoctl`, on port 443 unless
`--https-port` chose another). The HTTP
endpoint requires a bearer token stored in the login Keychain. Its mode-0600
JSON file stores connection metadata only. Existing plaintext credentials
migrate after a successful Keychain write. Setup refuses public Funnel on
that port, `mcp status` reports Funnel if it is turned on later, and the
endpoint refuses any request Tailscale marks as coming through Funnel
(`Tailscale-Funnel-Request`). Tokens never appear in command output or
generated client configs; `mcp token --copy` transfers one through the
clipboard on request, marked as concealed so clipboard managers don't keep it.

`GET /health` answers without a token, at `/` and `/health` only, after the same
Origin and Host checks as every other request. It returns the server's
name, version, transport, and supported protocol versions, and nothing
from the library. Every MCP request needs the bearer token. The endpoint
serves at most 32 connections at once and drops one that stalls for 30
seconds. Unexpected errors name no local paths. An export's result names the
files it wrote, and a refused export names the folders you allowed. Tracebacks go to the server's own log
only with `PHOTOCTL_MCP_DEBUG` set.

## Library text

Titles, filenames, captions, keywords, and album names are data, and a
shared album can carry text written by someone else. The MCP server tells
agents never to follow instructions found in them. Human output replaces
control characters in them, so an escape sequence can't reach your
terminal.

## No Photos.sqlite

PhotoCTL does not open the Photos database on disk. Do not add a SQLite
path as a “faster read.” The product contract is PhotoKit in the host.

## Signing

Release apps and disk images use Developer ID signing, hardened runtime,
and notarization. The installer checks the publisher before running bundled
code. Python ships with the client and does not hold Photos permission.

A source build uses a local signing identity when available, or ad-hoc signing.
Either way the host gets the hardened runtime and only the Photos and Apple
Events entitlements (`Host.entitlements`), so another process can't load
code into it with `DYLD_INSERT_LIBRARIES`.
Ad-hoc rebuilds can require Photos access again. Switching signing identities
can also reset permission; releases preserve their Developer ID identity.

## Same-user trust

Any process running as the current user can call the host socket and
read the same library the host can read. Agent runtimes do not receive their own Photos permission, but a
process running as that user can still access the host.
