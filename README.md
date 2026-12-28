![PhotoCTL's splash screen and library stats in Terminal](https://cdn.macstories.net/images/uploads/2026/12/19/photoctl-terminal-splash-1797671792366-4ab95e0065.png)

# PhotoCTL

PhotoCTL gives you – and your AI agents – access to Apple Photos, read-only unless you turn on editing. You can browse albums, search your library, inspect each photo's metadata, preview images right in the terminal, find files you imported twice, and copy originals out of Photos. You can do all of this from Terminal or from Claude, Codex, Grok Build, Antigravity, and other AI apps.

My Photos library holds over 46,000 photos and nearly 2,000 videos. I wanted my agents to work with it the way I do: find the screenshot with a boarding pass in it, look at an image before deciding what to do with it, or pull out an original file for an article. Photos doesn't let other apps do any of this without a permission of their own, and I didn't want to hand one to every agent and terminal on my Mac. Most of all, I wanted a guarantee that nothing would ever change my library. **PhotoCTL is read-only until you say otherwise**: it can't favorite, import, or delete anything in Photos, and editing is off until you turn it on. An edit never touches the original.

Everything goes through **PhotoCTL Capability Host**, a small signed app that holds the Photos permission. You grant access to that one app, and Terminal, scripts, and AI apps all use it. None of them need permissions of their own, and PhotoCTL never asks for Full Disk Access.

![Claude finding the three newest photos in an album of my dogs and showing the best one](https://cdn.macstories.net/images/uploads/2026/11/10/photoctl-claude-album-1794309147731-3badec62e3.png)

## Install

You need macOS 14 or later. The download doesn't need Xcode, Homebrew, an Apple developer account, your own copy of Python, or an administrator password.

**Download (recommended).** On a Mac with Apple silicon, download `PhotoCTL-arm64.dmg` from [Releases](https://github.com/viticci/photoctl/releases), open it, and double-click 'Install PhotoCTL'. It opens Terminal, checks that PhotoCTL is signed with my Developer ID and notarized by Apple, and installs PhotoCTL Capability Host in `~/Applications` and the `photoctl` command in `~/.local/bin`. Then it walks you through setup: Photos access, optional selection access, and the AI apps you want to connect. The host keeps running in the background, so you never have to open it yourself.

**Build it yourself.** You need Xcode 27 with the macOS 27 SDK and Python 3.13 or later. Those are build requirements; the result still runs on macOS 14.

```bash
git clone https://github.com/viticci/photoctl.git
cd photoctl
./install.sh --from-source --bootstrap
```

If you have an Apple signing identity, the installer uses it. Without one, it signs the host ad hoc, which works but can make macOS ask for Photos access again after every rebuild. PhotoCTL hasn't been tested on Intel Macs yet. [Installation](docs/install.md) covers upgrades, custom locations, and where everything goes.

Terminal doesn't search `~/.local/bin` on a new Mac. If yours doesn't, setup offers to add the folder to your PATH, and `photoctl` works in the next Terminal window you open. If you said no and changed your mind, run the installer again, or add this line to `~/.zprofile` yourself:

```bash
export PATH="$PATH:$HOME/.local/bin"
```

### Permissions

Setup asks for up to two permissions, both for 'PhotoCTL Capability Host':

- **Photos** lets PhotoCTL read your library. System Settings will call this 'Read and Write' access. That's because Apple's PhotoKit framework has no read-only option for the whole library. PhotoCTL only calls the read APIs, unless you turn on editing.
- **Automation for Photos** (optional) lets PhotoCTL ask the Photos app what you've selected, for `photoctl selection`. Nothing else needs it.

Never grant Photos access to Terminal, Python, or an AI app; if an agent asks you to, it's wrong. When setup is done, check everything with:

```bash
photoctl doctor
```

If you quit setup early, pick it up again with `photoctl onboard`. If you change a permission in System Settings, run `photoctl permissions restart-host` so the host picks it up. [Permissions](docs/permissions.md) has the details, including what to do if you gave PhotoCTL access to only some of your photos.

## Use it from Terminal

```bash
photoctl recent --limit 10                    # your newest photos and videos
photoctl search "Trip"                        # filenames, album titles, captions, and keywords
photoctl search --subtype screenshot --text-in-image "boarding pass" --cursor start
photoctl info 42 --images                     # one photo's full record, with a preview
photoctl duplicates --verify                  # the same file imported more than once
photoctl match ~/Downloads/IMG_1234.HEIC      # is this file already in Photos?
photoctl export 42 --out ~/Desktop/export --resource all
```

Every photo, video, and album has a short numeric `id` (`42` above is an example) that stays the same between runs. `pctl` and `photos` work as aliases, and `--json` gives scripts JSON from every command except `help`, which stays text.

A few things worth knowing:

- **Search finds what PhotoKit exposes.** That means filenames, album titles, and, on macOS 27, the captions and keywords you've written in Photos. Photos' own text recognition and scene detection aren't available to other apps, so `--text-in-image` and `--label` run Apple's Vision framework on your Mac instead, up to 100 images at a time.
- **Big libraries are paged, not truncated.** Start with `--cursor start` and pass back each `nextCursor` until there isn't one. Without a cursor, one call returns at most 500 results, and PhotoCTL tells you when it stopped early.
- **Nothing is downloaded from iCloud unless you say so.** Add `--icloud` to fetch an original that isn't on your Mac.
- **`match` checks a file without importing it.** It compares the file's bytes and capture date with your library, so you can tell an exact copy from a resized one before you clean up a folder of downloads. Files without a capture date, like images saved from the web, need `--full`, which checks every file name in your library.
- **Exports never overwrite anything.** `export` copies the original, the edited version, the video half of a Live Photo, or the RAW file into a folder, and refuses to replace a file that's already there.

`--images` draws a preview right in the terminal. It uses the native image support in Ghostty, Kitty, WezTerm, and iTerm2, and colored blocks in other terminals that support full color, like Apple's Terminal below. `PHOTOCTL_IMAGE_WIDTH` sets how many columns wide the preview is.

![A beach panorama from my library, found and previewed in Terminal](https://cdn.macstories.net/images/uploads/2026/11/10/photoctl-terminal-preview-1794309144347-bc7d7bf424.png)

`photoctl help search` lists one command's flags, and the [command guide](docs/commands.md) covers every command, filter, and output format.

## Use it from AI apps

PhotoCTL includes an MCP server. MCP, or Model Context Protocol, is the standard AI apps use to call tools. Setup offers to connect the AI apps it finds on your Mac, or you can do it yourself:

```bash
photoctl mcp install           # every supported app on this Mac
photoctl mcp install codex     # or one: claude-code, claude-desktop, codex, grok-build, or antigravity
photoctl mcp status            # which apps are connected
```

Restart Claude Desktop or Antigravity, or start a new session in the other apps. They launch PhotoCTL on their own. The Gemini app for Mac can use local servers in some accounts, but you have to [add PhotoCTL in the app](docs/mcp.md#gemini-app-for-mac).

![The beach panorama PhotoCTL sent to Claude, open in Claude's image viewer](https://cdn.macstories.net/images/uploads/2026/11/10/photoctl-claude-preview-1794309151128-bb37866d12.png)

AI apps get 18 tools to browse, search, inspect, compare, and export, and `photoctl_preview` sends the image itself, so the model can actually look at a photo before it answers. That's the picture Claude received above, after I asked which of my summer panoramas would make the best wallpaper. Every tool is read-only except `photoctl_export`, which creates new files and still never touches your library. AI apps can only export into folders you allow. That's `~/Pictures/PhotoCTL` to start with, and you can add others:

```bash
photoctl mcp export-folders add ~/Desktop/Exports
```

PhotoCTL follows the latest version of MCP, and apps that support its newer features get more out of it:

- **Skills.** PhotoCTL gives the app a Photos skill: instructions for how to search, page, and preview, without installing a plugin.
- **Long-running tasks.** Verifying duplicates or downloading a big video from iCloud can take minutes. The app gets a task it can check on or cancel instead of a call that times out.
- **Files.** You can attach a photo and ask whether it's already in your library, and an app on another device can download what it exported. This part of MCP is still a draft, so expect app support to take a while.

The [MCP guide](docs/mcp.md) has the full tool list, and there's a separate guide for [Hermes Agent](docs/hermes.md).

**Your other devices.** `photoctl mcp install tailscale` serves the same tools over your private Tailscale network, behind a token that stays in your Mac's Keychain. `photoctl mcp token --copy` copies it to the clipboard when you set up another computer; PhotoCTL never prints it. This is optional and off unless you turn it on.

## Use it in Claude Code

The native PhotoCTL plugin includes the tools and the Photos skill, which you can call with `/photoctl:photos`. Install PhotoCTL first, then run:

```bash
claude plugin marketplace add viticci/photoctl
claude plugin install photoctl@photoctl
photoctl mcp install --client claude-code
```

The last command removes a duplicate user connection if you previously connected PhotoCTL directly. Start a new Claude Code session. The [plugin guide](docs/claude-code.md) covers updates and custom installation paths.

## How it keeps your library safe

PhotoCTL reads your library through PhotoKit, Apple's framework for photo apps, inside the signed host. It never opens the Photos database on disk. Commands such as `delete`, `favorite`, or `import` are refused with a `read_only` error.

PhotoCTL can also edit a photo in place, but only after you run `photoctl edit on`. An edit never touches the original: it is saved beside it, as edits in Photos are, and **Revert to Original** removes it. An edit can change the whole photo or parts of it, such as the sky, a face, or one object, in as many layers as you like. PhotoCTL refuses to edit a photo that already has an edit from Photos or another app. The [command guide](docs/commands.md#edit) has the sliders.

With the same switch on, `photoctl mark` collects photos in an album for you to go through: To Delete, Best Photos, or To Retouch. PhotoCTL never deletes a photo; you do, in Photos.

![Claude explaining that it can't delete photos because PhotoCTL is read-only](https://cdn.macstories.net/images/uploads/2026/11/10/photoctl-claude-read-only-1794309154564-bcc11454bf.png)

The only files PhotoCTL gives you are ones you ask for: a JPEG from `preview`, or copies from `export`. In Terminal, exports go into any folder you choose; AI apps are limited to the folders you've allowed. The host never gets access to those folders. Your terminal or AI app creates each file, and the host just fills it in.

Some Photos data isn't available to any other app, such as named people and faces, Photos' own text and object recognition, and its duplicate detection. PhotoCTL tells you when something isn't available instead of pretending nothing matched. The [capability matrix](docs/capability-matrix.md) lists what works on each version of macOS, and the [security policy](SECURITY.md) explains the boundaries in detail.

## For agents

Read [SKILL.md](SKILL.md). In short:

- Use the `photoctl_*` MCP tools when they're connected. Otherwise, call `photoctl` with `--json`.
- Run `photoctl doctor --for-agent --json` if something fails. `access.effective.ready` is the field that matters, and the `fix` fields say what to do.
- Page with cursors until `coverage.complete` is true before you tell anyone a photo doesn't exist.
- Ask before downloading from iCloud or exporting files. Over MCP, exports only go into folders the user has allowed.

## Uninstall

Disconnect your AI apps first, then run the uninstaller that came with the app (or `./uninstall.sh` from a checkout):

```bash
photoctl mcp uninstall
claude plugin uninstall photoctl@photoctl      # only if you use the Claude Code plugin
~/Applications/"PhotoCTL Capability Host.app"/Contents/Resources/Distribution/uninstall.sh
```

It stops the Capability Host and removes the app, the `photoctl` command and its aliases, the background services, the Tailscale endpoint, and your PhotoCTL settings. Add `--keep-config` to keep settings and remote credentials, or `--dry-run` to see what it would remove. It keeps the file that maps numeric IDs to your photos, so they stay the same if you reinstall, and it doesn't touch your library or revoke the Photos permission.

## Documentation

- [Installation](docs/install.md) and [Permissions](docs/permissions.md)
- [Command guide](docs/commands.md) and [capability matrix](docs/capability-matrix.md)
- [MCP server](docs/mcp.md), [Claude Code plugin](docs/claude-code.md), and [Hermes Agent](docs/hermes.md)
- [Architecture](docs/architecture.md), [product constraints](docs/constraints.md), and [security policy](SECURITY.md)
- [Agent manual](SKILL.md), [contributing](CONTRIBUTING.md), and [changelog](CHANGELOG.md)

## Project layout

| Path | Purpose |
| --- | --- |
| `photoctl/` | The Python command-line client and the MCP server (`photoctl/mcp/`) |
| `photoctl/skills/` | The Photos skill the MCP server gives to AI apps |
| `plugins/claude-code/` | The Claude Code plugin |
| `native/` | The Swift package: PhotoCTL Capability Host, its PhotoKit code, and tests |
| `scripts/` | Release builds, notarization, and optional tests against a real library |
| `tests/` | Python tests; none of them touch your Photos library |
| `skills/photoctl/` | The packaged copy of [SKILL.md](SKILL.md) |
| `docs/` | The guides linked above |
| `install.sh`, `uninstall.sh` | Installer and uninstaller |

## License

MIT. See [LICENSE](LICENSE). The release includes Python and the libraries it needs; their licenses are in [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt).
