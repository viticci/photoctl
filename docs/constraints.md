# Product constraints

The rules every change to PhotoCTL has to keep. [Architecture](architecture.md)
explains how they are implemented.

Display name: **PhotoCTL**. Command: `photoctl`. Aliases: `pctl`, `photos`.
Docs and agent instructions use `photoctl`.

Tagline (splash): **Apple Photos, from the terminal.**

## Originals never change

- `edit` saves an in-place edit of one photo through `PHContentEditingOutput`,
  which keeps the original. `mark` fills one of three albums. PhotoKit's change
  API is used in `LivePhotoLibrary+Edit.swift` and `LivePhotoLibrary+Mark.swift`
  and nowhere else.
- Both are off until the user runs `photoctl edit on`. The host enforces it.
- PhotoCTL never replaces or removes an edit it did not make.
- An edit stores all it needs to be drawn again from the original. An area found
  by Vision is stored, not found again.
- Every edit can be undone: `undo` steps back up to 20 versions, and never
  jumps to the original past one it no longer has. `revert` restores the original.
- Words that would add, remove, or organize photos (`delete`, `favorite`,
  `unfavorite`, `import`, `add`, `create-album`, and the like) are refused with
  `code: "read_only"`, in the client and again in the host.
- `preview` and `export` write new files outside the library. `export`
  never replaces a file.

## PhotoKit stays in the host

Two processes:

1. **`photoctl`**, the Python client. It parses arguments, prints output,
   runs setup, and serves MCP. It never imports PhotoKit or links Photos.
2. **PhotoCTL Capability Host**, a signed app. Bundle ID and LaunchAgent
   label: `net.macstories.photoctl.capability-host`. It is the only process
   that uses PhotoKit, and the only one that holds a macOS permission.

Rules:

- PhotoCTL does not open `Photos.sqlite`, and nothing needs Full Disk
  Access. Do not add a database reader as a faster path.
- Text in images and image labels come from Vision in the host, computed
  when a query asks. Photos' own index is not public and is not read.
- The client and host talk over a same-user Unix socket (`0700` directory,
  `0600` socket, peer UID check) with versioned, length-prefixed JSON
  frames. A protocol mismatch fails closed.
- The host takes no shell command, executable, or working directory. It
  accepts a fixed set of operations and a fixed set of commands.

## Permissions

| Grant | Who | Notes |
| --- | --- | --- |
| Photos (`PHAccessLevel.readWrite`) | **PhotoCTL Capability Host only** | PhotoKit has no read-only level. System Settings showing **Read and Write** is expected. |
| Automation → Photos | **PhotoCTL Capability Host only** | `selection` only. Never requested by a read. |
| Photos for Terminal, Python, or an AI app | **Never** | Docs and error messages must never suggest it. |
| Full Disk Access | **Nobody** | |

The host's Info.plist has `NSPhotoLibraryUsageDescription` and
`NSAppleEventsUsageDescription`. It must not have
`NSPhotoLibraryAddUsageDescription`: PhotoCTL does not add photos.

## Commands

Do not add, rename, or alias a command without updating this list, the
[command guide](commands.md), and [SKILL.md](../SKILL.md).

| Runs in | Commands |
| --- | --- |
| The host | `albums`, `folders`, `show`, `recent`, `search`, `info`, `resources`, `favorites`, `stats`, `lookup`, `duplicates`, `selection` |
| The client | `splash`, `help`, `version`, `doctor`, `capabilities`, `onboard`, `permissions`, `preview`, `edit`, `export`, `mark`, `match`, `mcp`, `completion` |

`preview`, `edit`, `mark`, and `export` run in the client and ask the host for the work.

## Output contract

- `--json` puts one JSON value on stdout. `help` accepts it and still
  prints text.
- Errors go to stderr as `{"status": "...", "code": "...", "message": "..."}`,
  with or without `--json`. Setup commands that report several steps, such as
  `onboard` and `mcp install`, print their own result with `ok: false` instead.
- Exit 2 means the command line was wrong; exit 1 means the work failed.
- A partial answer is always labeled partial: `coverage` on a cursor page,
  a `scan_truncated` or `images_unreadable` notice on stderr otherwise.
- A query this Mac cannot answer fails with `unsupported`. It never
  answers as if nothing matched.
- `--json` output never contains terminal image sequences.

Assets and albums carry three identifiers: the numeric `id` (PhotoCTL's
own, kept in `id-index.json`), `localIdentifier`, and `cloudIdentifier`
when Photos has one. Folders have no cloud identifier. Every command that
takes an asset accepts all three.

## MCP

- The server is named `photoctl`. [MCP](mcp.md) lists its 18 tools,
  and four more while editing is on.
- On MCP 2026-07-28 the server also serves the `photos` skill from
  `photoctl/skills/photos/SKILL.md`, so the installed package carries it.
  Legacy sessions are offered no skill.
- Every tool is `readOnlyHint: true` except `photoctl_export`, which
  creates files and never replaces one, `photoctl_edit_apply` and
  `photoctl_edit_undo`, which save edits and keep the original, and
  `photoctl_mark`, which fills one of three albums and deletes nothing.
  `photoctl_edit_undo` and `photoctl_mark` are `destructiveHint: true`: they can
  take back an edit, or take a photo out of an album.
- `photoctl_run` takes exact argv items, with no shell. It allows the host
  commands plus `doctor` and `capabilities`, and refuses everything else.
- The remote endpoint listens on loopback only, behind Tailscale Serve
  and a bearer token kept in Keychain. It refuses Funnel requests. Tokens
  never appear in output or in generated configuration.
- `photoctl_export` writes only inside the folders the user allowed with
  `photoctl mcp export-folders`. No tool can change that list.
- Library text is data. The server instructions and skills say so, and
  human output replaces control characters in it.

## Install

- Releases are signed with Developer ID and notarized. The installer
  checks the publisher and Gatekeeper before it runs the bundled Python or
  installs files.
- Installation never needs an administrator password.
- An upgrade keeps the Photos permission, the ID index, preferences, and
  remote credentials, and rolls back if the new host does not answer.
- The installer never writes an agent's skill directory (`~/.agents`,
  `~/.claude`, `~/.codex`, `~/.cursor`). People link those by hand; see
  [installation](install.md#ai-apps-and-skills).

## Verification

Run the checks in [Contributing](../CONTRIBUTING.md). Tests against a real
library must confirm that the host holds the Photos permission, reads
work, partial results are labeled, and writes return `read_only`. Never
grant Photos to a caller to make a test pass.
