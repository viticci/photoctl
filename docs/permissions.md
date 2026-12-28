# Permissions

PhotoCTL reads Apple Photos. The grant belongs to one signed app,
**PhotoCTL Capability Host**, not to Terminal, Python, or an agent.

Bundle ID: `net.macstories.photoctl.capability-host`.

## What is granted

| Capability | Permission | Granted to |
| --- | --- | --- |
| Library reads (`albums`, `folders`, `show`, `recent`, `search`, `info`, `resources`, `favorites`, `stats`, `lookup`, `duplicates`, `match`), previews, and `export` | Photos, `PHAccessLevel.readWrite` | **PhotoCTL Capability Host** |
| `selection` (what is selected in the Photos app) | Automation → Photos | **PhotoCTL Capability Host** |
| MCP / `photoctl mcp serve` | none of the above | Same-user stdio |
| MCP HTTP / Tailscale `/photoctl` | none of the above | Loopback `:7364` + tailnet HTTPS |

PhotoKit has no read-only access level. `addOnly` cannot list the
library. The host therefore requests `readWrite`. It calls
`performChanges` only for `edit` and `mark`, after `photoctl edit on`. System Settings → Privacy & Security → Photos saying **Read and Write** is
expected.

The host Info.plist includes `NSPhotoLibraryUsageDescription`. It does
**not** include `NSPhotoLibraryAddUsageDescription`. PhotoCTL does not
add photos.

## What you must not grant

Do not add Terminal, `python3`, a Python environment, Hermes, Codex, Claude,
Grok Build, Antigravity, or any agent runtime to Photos. Those processes talk to the host
over a local socket. They do not need their own Photos permission.

If an agent tells you to grant Photos to Terminal, ignore it. Run
`photoctl doctor --for-agent --json` instead.

## Guided setup

```bash
photoctl onboard
photoctl permissions
```

`onboard` asks the host to request Photos, then runs the same health
check agents use. Repeat it after changing Settings.

After you change the Photos grant while the host is already running,
run `photoctl permissions restart-host`, then run doctor again. macOS applies Photos changes to a newly started process.

## Automation, for `selection`

`selection` asks the Photos app which items are selected. PhotoKit has
no selection, so this uses Apple Events, which macOS guards with a
separate grant: **Automation → PhotoCTL Capability Host → Photos**.

Onboarding offers this permission and opens Photos if you accept. You can also request it later:

```bash
# Open Photos first; macOS asks only while it is running.
photoctl permissions automation
```

Other commands only check it, without a prompt, and `selection` fails
with `automation_not_determined` or `automation_denied` until it is
allowed. Change it later in System Settings → Privacy & Security →
Automation. `photoctl capabilities --json` reports it under
`permissions.automation`.

## Export destinations

In Terminal, `export` writes into any folder you name. An AI app can only
export into folders you allowed with `photoctl mcp export-folders add`;
`~/Pictures/PhotoCTL` is allowed from the start. The file is created by the
`photoctl` process, not by the host, so the host never needs access to
your folders. If the folder is one macOS protects (Desktop, Documents,
Downloads), the app running `photoctl` (your terminal, or the AI app
running the MCP server) may be asked for access to it. That is a
folder permission, not a Photos one.

## Limited library

If Photos access is limited, PhotoCTL can only see the subset you picked.
`selection` then fails with `library_mismatch` when every selected item is
outside that subset, and its message says access is limited.

Open **System Settings → Privacy & Security → Photos → PhotoCTL Capability
Host** and allow access to the full library. Then restart the host, because
macOS applies the change only to a newly started process:

```bash
photoctl permissions restart-host
photoctl doctor --for-agent --json
```

## Doctor

```bash
photoctl doctor --for-agent --json
```

This is the command to run when the host is unavailable, the protocol
does not match, or Photos is denied. Each failed check has a `fix`.

Ready means `access.effective.ready: true`: the host is installed and
answering, and Photos is authorized on the host.

## Full Disk Access

PhotoCTL never needs it. It does not read the Photos database; see
[capability-matrix.md](capability-matrix.md) for what that leaves out.

## Why the Photos pane looks like a write grant

Apple’s Photos privacy pane labels `readWrite` as Read and Write. There
is no “Read Only” row for PhotoKit library access. PhotoCTL’s contract
is narrower: it never changes an original. Its only writes, an edit you can undo
and photos put in one of three albums, stay off until you turn them on. [SECURITY.md](../SECURITY.md) states the same boundary.
