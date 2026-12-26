# Installation

## Release build

On a Mac with Apple silicon, download `PhotoCTL-arm64.dmg` from
[Releases](https://github.com/viticci/photoctl/releases), open it, and
double-click **Install PhotoCTL**. The app opens Terminal and starts guided
setup. It installs the matching client and host, starts the background
service, requests Photos access, and offers selection access and AI app
connections. You can skip every AI app and use PhotoCTL only from Terminal.
Tailscale is optional and off unless you choose it.

Release builds require macOS 14 or later. Python is included. You do not
need Xcode, Homebrew, signing credentials, or an administrator password.
Both apps and the disk image are signed with Developer ID and notarized.
The installer verifies the publisher and macOS Gatekeeper approval before
running the bundled Python or installing files.

There is no Intel release yet, and PhotoCTL hasn't been tested on Intel
Macs.

From a checkout, `./install.sh` downloads the latest published release and
installs it with that release's verified, bundled installer; add `--bootstrap`
for guided setup. It does not build the checkout. If no release exists for
your architecture, it stops and explains
how to build from source.

Check the result in a new Terminal window:

```bash
photoctl doctor --for-agent --json
```

Grant Photos only to **PhotoCTL Capability Host**.
[Permissions](permissions.md) explains the macOS prompts and how to change a
denied grant.

### The `photoctl` command and your PATH

The command is in `~/.local/bin`, a folder Terminal doesn't search on a new Mac.
When that's the case, guided setup asks to add it to your PATH, the list of
folders your shell searches for commands. For an install without questions,
use `./install.sh --add-to-path`. The installer changes your shell profile
only after a yes or with that option. It adds two lines:

```bash
# Added by PhotoCTL (install.sh --add-to-path)
export PATH="$PATH:$HOME/.local/bin"
```

The folder goes at the end, so nothing in it can replace a command that
comes with your Mac. Open a new Terminal window to use the change.

| Shell | File |
| --- | --- |
| zsh, the default | `~/.zprofile`, or `.zprofile` in `$ZDOTDIR` |
| bash | The first of `~/.bash_profile`, `~/.bash_login`, and `~/.profile` that exists, or a new `~/.bash_profile` |
| fish | `fish/conf.d/photoctl.fish` in `~/.config` or `$XDG_CONFIG_HOME`, with `fish_add_path --path --append "$HOME/.local/bin"` |
| Others | `~/.profile` |

If `photoctl` is still "command not found", run the installer again and
answer yes, or type the full path, `~/.local/bin/photoctl`.

## Upgrade

Open **Install PhotoCTL** from the new disk image. The installer replaces
the client and host together and restarts PhotoCTL's services. It preserves
the ID index, preferences, and remote credentials.

Developer ID releases keep the same app identity across upgrades. Switching
from a development or ad-hoc build to a release can require granting Photos
again. Run doctor after changing installation type.

The installer waits for the new host to answer before keeping the update.
If installation or host startup fails, it restores the previous files and
starts the previous host. A later permission denial leaves the installed
app in place so you can finish with `photoctl onboard`.

An existing remote endpoint restarts automatically. The installer checks
that a new process serves the installed version. If that check fails, it
reports the endpoint failure and keeps the healthy local installation;
run `photoctl mcp status` and `photoctl mcp install --client tailscale` to repair it.
An upgrade never enables a remote endpoint you have not already enabled.

### From a version before 1.2.0

Until 1.2.0 the commands were in `~/bin`. An upgrade moves them to
`~/.local/bin` and leaves links in `~/bin`, so your scripts, AI apps, and
shell profile keep working. There is nothing for you to change, and Photos
access stays. The service for your other devices starts from the new path
with the same address and token.

If you chose your own folder with `PREFIX` or `PHOTOCTL_BIN_DIR`, the commands
stay there. PhotoCTL also leaves alone any `pctl` or `photos` in
`~/.local/bin` that belongs to another tool. If another tool has a `photoctl`
there, the installer stops before it changes anything. If it can't write to
`~/.local/bin`, the commands stay in `~/bin` until an upgrade that can.

### Go back to 1.1.1

Remove the links in `~/bin` first, because 1.1.1 stops when it finds them:

```bash
for name in photoctl pctl photos; do
  [ "$(readlink ~/bin/$name)" = ~/.local/bin/photoctl ] && rm ~/bin/$name
done
```

If you build from source, also copy the record of how the host was signed to
where 1.1.1 looks for it, or macOS can ask for Photos access again:

```bash
cp ~/Library/"Application Support"/PhotoCTL/.photoctl-capability-host-signing-identity ~/bin/
```

Then open **Install PhotoCTL** from the
[1.1.1 disk image](https://github.com/viticci/photoctl/releases/tag/v1.1.1).
Your settings, Photos access, and AI app connections stay, and the commands
in both folders run 1.1.1. You can upgrade again at any time.

### After an upgrade

Start a new session in connected AI apps after an update: an existing
session may still have the previous client code loaded. The Claude Code
plugin always starts the installed launcher, so a PhotoCTL app update does
not require reinstalling the plugin. Update the plugin separately when its
instructions change; see [Claude Code](claude-code.md).

## Build this checkout

Requires Python 3.13+ and Xcode 27+ with the macOS 27 SDK, on a Mac new
enough to run that Xcode. Those are build requirements: the result still
runs on macOS 14 or later.

```bash
./install.sh --from-source --bootstrap
```

A local Apple signing identity is reused when available. Without one, the
host is signed ad hoc; rebuilding can reset Photos permission. You don't
need a paid developer account for an ad-hoc source build. Use a notarized
release for normal installations.

A source build runs the client with your own Python instead of the one a
release includes. If you turned on the Tailscale endpoint under a release,
macOS asks for your login Keychain password the first time the new Python
reads the endpoint's token. Choose **Always Allow**, then run
`photoctl mcp install --client tailscale`.

To check a source build without installing or starting it:

```bash
./install.sh --from-source --dry-run
```

Maintainers can install a locally built release with:

```bash
./install.sh --prebuilt '/path/to/PhotoCTL Capability Host.app' --bootstrap
```

This requires the same publisher and Gatekeeper checks as the disk image.
There is no unsigned-release bypass.

## Installed files

| Path | Purpose |
| --- | --- |
| `~/.local/bin/photoctl` | CLI launcher |
| `~/.local/bin/pctl`, `~/.local/bin/photos` | Aliases |
| `~/bin/photoctl`, `~/bin/pctl`, `~/bin/photos` | Links to the launcher, only after an upgrade from a version before 1.2.0 |
| `~/Applications/PhotoCTL Capability Host.app` | Signed native host; releases include the client's Python runtime |
| `~/Library/LaunchAgents/net.macstories.photoctl.capability-host.plist` | Starts the host at login |
| `~/Library/Application Support/PhotoCTL/` | Client package, socket, the numeric ID index (`id-index.json`, `id-index.generation`), and `uploads/`, where a file an AI app sends waits to be compared. `.photoctl-capability-host-signing-identity` is the identity the host was signed with, so the next source build can reuse it and keep the Photos grant. `commands-folder` is there only if you chose another folder for the commands |
| `~/.config/photoctl/` | Preferences and allowed export folders (`config.json`), and remote endpoint metadata (`mcp-http.json`, `mcp-http.lock`); never the token |
| `~/Library/LaunchAgents/net.macstories.photoctl.mcp-http.plist` | Runs the optional Tailscale endpoint, only once you enable it |
| `~/Library/Logs/PhotoCTL/mcp-http.log` | That endpoint's log |
| Login Keychain, service `photoctl-mcp-server` | This Mac's remote endpoint token |

`PREFIX` and the `PHOTOCTL_*_DIR` variables shown by `./install.sh --help`
support test installations. Use `PHOTOCTL_SKIP_LAUNCHSERVICES=1` only with
a temporary prefix; it prevents tests from changing the live service.
The config directory follows `$HOME`, not `PREFIX`, so a test uninstall
leaves it alone unless `PHOTOCTL_CONFIG_DIR` names a throwaway one.

## AI apps and skills

Claude Code users can install the [native PhotoCTL plugin](claude-code.md).
It includes the tools and a Photos skill. Setup recognizes an enabled user
plugin and removes only a duplicate user-level PhotoCTL server. It leaves
project connections alone. Direct MCP registration remains available:

```bash
photoctl mcp install --client claude-code
photoctl mcp install --client claude-desktop
photoctl mcp install --client codex
photoctl mcp install --client grok-build
photoctl mcp install --client antigravity
photoctl mcp status
```

Restart the client or start a new session. See [MCP](mcp.md) and
[Hermes](hermes.md) for other clients.

[SKILL.md](../SKILL.md) contains agent instructions. Releases include a copy
in the app. You can link an agent's skill directory to it, or to a checkout:

```bash
# The copy inside the installed release
ln -s ~/Applications/"PhotoCTL Capability Host.app"/Contents/Resources/skills/photoctl ~/.codex/skills/photoctl
# Or a checkout
ln -s /path/to/PhotoCTL ~/.codex/skills/photoctl
```

Inspect an existing destination before replacing it. Neither the installer
nor MCP registration creates skill links. `skills/photoctl/SKILL.md` is the
packaged copy and must match the root file.

## Uninstall

Releases include the uninstaller inside the app. From a checkout, run
`./uninstall.sh` instead:

```bash
UNINSTALL=~/Applications/"PhotoCTL Capability Host.app"/Contents/Resources/Distribution/uninstall.sh
"$UNINSTALL" --dry-run
"$UNINSTALL" --keep-config
```

The uninstaller removes PhotoCTL's command, aliases, host, services, client
package, and Tailscale mount. It preserves the numeric ID index, Photos
permission, the endpoint log, and manually created skill links. `--keep-config`
preserves preferences and remote credentials too; omit it to remove them.
If setup added `~/.local/bin` or `~/bin` to your PATH, the uninstaller removes
that line only when nothing else is left in the folder, because other tools
can depend on it.

AI app connections are separate. Run `photoctl mcp uninstall` before removing
PhotoCTL; it disconnects every supported app it detects, and leaves an app
alone when PhotoCTL was never added to it. To disconnect one app, name it,
as in `photoctl mcp uninstall grok-build`.
If you use the Claude Code plugin, remove it with
`claude plugin uninstall photoctl@photoctl` before uninstalling PhotoCTL.
If you added PhotoCTL to the [Gemini app for Mac](mcp.md#gemini-app-for-mac),
remove it there too; `photoctl mcp uninstall` cannot.
