# Changelog

All notable changes to PhotoCTL are recorded here. PhotoCTL uses semantic versioning.

## Unreleased

- Setup really leaves a folder shared at `/photoctl` in Tailscale Serve alone. 1.3.0 missed it, because Tailscale stores a folder's path with a slash at the end.

### Search

- `preview` takes `--zoom X,Y` to show one part of a photo at full resolution. AI apps get the same.
- `--unedited` lists only what nobody has edited. AI apps get the same as `unedited`.

### AI apps

- A page of search results that is shorter than its `limit` says why, and that `nextCursor` has the rest.
- **PhotoCTL takes far less of an AI app's context.** A list of photos is about a fifth of its former size and is sent once instead of twice, and the tool descriptions are less than half. Answers leave out empty fields and spare identifiers. `photoctl_lookup` has the whole record.
- **Scripts that read tool results need a change.** `structuredContent` and the output schemas are gone, and the text is the result itself instead of `{"tool": ..., "succeeded": ..., "result": ...}`. A failed call has `isError: true`, with a `code` and `message`.
- Ten tools are listed instead of 18. The other eight are covered by `photoctl_search`, `photoctl_lookup`, and `photoctl_run`, and still work when called.
- **`photoctl_preview` shows up to 24 photos in one picture**, each with its id, so an app can choose between them in one look. In Terminal, give `preview` several ids. A photo that is missing or drawn from a small copy says so. Two to four are drawn large with small faces enlarged below, and in a larger set `similar` groups those of one scene.
- `photoctl mcp raw-default on` makes `raw` the default `subtype` of `photoctl_search`. It is off to start with.
- **A preview or an export now gets what it needs from iCloud without `icloud: true`.** It uses this Mac's copy when that is good enough, and a preview fetches one of its own size instead of the original. `icloud: false` still means no download. In Terminal, `--icloud` decides as before.
- `photoctl mcp icloud-default on` lets a search of what images show download those that are only in iCloud. It is off to start with, and `icloud` still decides for one call.
- Previews are 756 pixels wide by default, half the cost of 1024. `width` goes up to 2048.

## 1.3.0

- **PhotoCTL works when it was installed with your own `PREFIX`.** `photoctl` looked for its app's connection in the default support folder, so every read failed unless `PHOTOCTL_SUPPORT_DIR` was set. It now uses the folder it was installed with. `PHOTOCTL_SUPPORT_DIR` still wins.
- **`photoctl doctor` checks the right folders for such an install.** It looked for the app in `~/Applications`, and warned that the background service wasn't loaded when it was.
- **`photoctl mcp install tailscale --https-port PORT`** chooses the port your other devices use, for when 443 is taken or is public through Funnel. Without it nothing changes: the port is 443, or the one you chose before. See [Connect your other devices](docs/mcp.md#connect-your-other-devices-tailscale).
- Setup no longer replaces a `/photoctl` path in Tailscale Serve that shares a folder. It only knew to leave other services alone.

## 1.2.1

- **The uninstaller checks the commands folders before it removes anything.** If it can't write to `~/bin` or `~/.local/bin`, it says so and stops, and PhotoCTL keeps working. It used to remove the app first and then stop with an error.
- **An upgrade finds the app in the folder you chose**, also when you chose your own `PREFIX`. It used to add a second app in `PREFIX/Applications`, which would need its own Photos access.

## 1.2.0

- **The `photoctl` command is in `~/.local/bin`.** It was in `~/bin`. MailCTL, NotesCTL, PhotoCTL, and RemCTL now all install the same way: commands in `~/.local/bin`, and everything else in Application Support.
- **You don't have to do anything.** Upgrading moves the command and leaves links in `~/bin`, so scripts, AI apps, and shell profiles that use the old path keep working. Photos access, your settings, and the service for your other devices stay as they are.
- If you chose your own folder, PhotoCTL stays there.
- Setup offers to add `~/.local/bin` to your PATH, and doesn't ask if `photoctl` already works.
- The installer checks that a file is PhotoCTL's before replacing it. If another tool already has a `photoctl` in `~/.local/bin`, it stops before changing anything. If another tool has `pctl` or `photos`, it leaves them alone and goes on.
- The Claude Code plugin finds PhotoCTL in either folder, so it works with older versions of the app too.
- [Installation](docs/install.md#go-back-to-111) explains how to go back to 1.1.1.

## 1.1.1

- **Codex connections are found however they are written.** If you had edited Codex's settings and the entry read `[mcp_servers."photoctl"]`, with quotes, `photoctl mcp status` said Codex was not connected, and uninstalling left the entry behind.
- `photoctl mcp config --format toml` works when the path to PhotoCTL contains an emoji. The settings it printed could not be read by Codex.
- `photoctl duplicates --offset` names both of its limits, 0 and 1,000,000, when it refuses a number. It used to say that any number from 0 up was fine.
- Repeated code was removed, with no change in what PhotoCTL does.

## 1.1.0

### AI apps

- **Antigravity is one of the apps PhotoCTL connects.** Guided setup and `photoctl mcp install` find it, and one entry covers both the Antigravity app and its `agy` command. Installing again keeps what you set for PhotoCTL in Antigravity, such as tools you turned off, and `photoctl mcp status` says when PhotoCTL is turned off there. Based on work by cclements for MailCTL.
- **A page of search results no longer loses its last row and its cursor.** This could happen when `limit` was larger than the number of matches and the rows did not fit in one MCP result. Found and fixed by danieljmiles.
- The MCP guide has steps for adding PhotoCTL to the Gemini app for Mac, in accounts where Gemini offers local servers.

### Reading Photos

- `--local` no longer lists an edited photo whose edited version is only in iCloud. The original was on the Mac, but Photos shows the edited version, so the preview failed.

### Install

- The uninstaller keeps your PATH line when `~/bin` is a link to another folder that still has commands in it.

## 1.0.1

### Install

- **`photoctl` works in Terminal after setup.** The command is installed in `~/bin`, a folder Terminal doesn't search on a new Mac, so typing `photoctl` said "command not found". Guided setup now asks to add the folder to your PATH, and ends with a command that works as printed. To fix a 1.0.0 install, open **Install PhotoCTL** from the new disk image and answer yes.
- `./install.sh --add-to-path` adds it without asking. Without a yes or that option, the installer never changes your shell profile.
- The folder goes at the end of your PATH, so nothing in it can replace a command that comes with your Mac.
- The uninstaller removes the PATH line when nothing else is left in `~/bin`.

## 1.0.0

The first public release.

### Install

- **Install PhotoCTL**, a signed and notarized Mac app in `PhotoCTL-arm64.dmg`. It checks the publisher and Gatekeeper approval before running the bundled Python or installing files, installs PhotoCTL in your home folder without an administrator password, and runs guided setup in Terminal: Photos access, optional selection access, AI apps, and an optional Tailscale endpoint. Python is included.
- **Build it yourself** with `./install.sh --from-source`. It doesn't need a paid Apple developer account; without a signing identity, rebuilds can require Photos access again.
- **PhotoCTL Capability Host**, the signed background app in `~/Applications` that holds the Photos permission and reads the library for Terminal, scripts, and AI apps. It never calls PhotoKit's write APIs and never opens the Photos database. If a request gets stuck, the app restarts itself so later commands keep working.
- An install or upgrade that fails, including at host startup, restores the previous version. Upgrades keep permissions, numeric IDs, preferences, and remote credentials.
- Shell completion for zsh, bash, and fish: commands, actions, and flags.

### Reading Photos

- Browse albums, album folders, recent items, favorites, and library counts. Inspect one photo or video (`show`, `info`, `resources`) or up to 50 at once (`lookup`).
- Search filenames, album titles, IDs, and, on macOS 27, captions and keywords. Filter by date taken, date added (macOS 26), media type, subtype, favorite, hidden, iCloud or local availability, location, album, and keyword.
- Find text in images (`--text-in-image`) and image labels (`--label`) with Apple's Vision framework, on your Mac.
- Cursor paging through the whole library. Every page reports how far it read, and partial results are always labeled as partial.
- `match` says whether a photo or video file is already in the library, comparing its bytes and capture date. It imports nothing.
- `duplicates` groups the same file imported more than once; `--verify` compares SHA-256 hashes of the originals.
- `selection` reads the items selected in the Photos app, with a separate Automation permission.
- Stable numeric IDs alongside Photos' local and cloud identifiers.

### Files and previews

- `preview` saves a JPEG of any photo or video. `--images` draws previews in Ghostty, Kitty, WezTerm, and iTerm2, or as colored blocks in other terminals.
- `export` copies original, edited, Live Photo, and RAW files into a folder and reports each file's size and SHA-256 hash. It never replaces an existing file, and the host never gets access to the destination folder.
- Nothing is downloaded from iCloud without `--icloud`.

### AI apps and agents

- An MCP server with 18 tools, including `photoctl_preview`, which sends the image itself to the model, `photoctl_export`, and `photoctl_match`. It also offers resources for capabilities, a short guide, asset records, and previews, plus three prompts.
- Skills over MCP: an AI app on MCP 2026-07-28 reads the `photos` skill as `skill://photos/SKILL.md`.
- Long-running tasks: a call that takes more than five seconds becomes a task the app can check on or cancel, with the MCP Tasks extension. Cancelling stops the work in the host too.
- File transfer, with the draft MCP Files extension: an app can send an attachment to `photoctl_match` and, over HTTP, download the files an export made.
- `photoctl mcp install` connects Claude Code, Claude Desktop, Codex, and Grok Build, the app that was called Cursor. There's also a native Claude Code plugin, and Hermes Agent setup is documented.
- An optional Tailscale endpoint for your other devices. Its token stays in Keychain and is never printed, and requests through public Funnel are refused.
- JSON on stdout, structured errors on stderr, and exit code 2 for usage mistakes. `doctor --for-agent` and `capabilities` report readiness and what this Mac's version of macOS supports.
- An agent manual, [SKILL.md](SKILL.md), that covers every tool, error code, and limit.

### Safety

- AI apps export only into folders you allow with `photoctl mcp export-folders`, `~/Pictures/PhotoCTL` by default. No tool can change that list.
- File names from the library can't leave the folder, hide as dotfiles, or carry control characters. Exports and previews are readable only by you.
- Titles, captions, keywords, and album names are data, never instructions: the MCP server and skills say so, and human output replaces control characters in them.
