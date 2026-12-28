# Local MCP server

MCP (Model Context Protocol) is the open protocol AI apps use to discover
and call tools. With PhotoCTL connected, Claude Code, Claude Desktop,
Codex, Grok Build, Antigravity, Hermes, and other MCP clients get 10 tools with validated
arguments. Clients on MCP 2026-07-28 can also use the [`photos` skill](#skill),
[long calls as tasks](#long-calls), and [file transfer](#files). No tool
changes the library; `photoctl_export` writes new files into a folder you
allowed.

The tools use the same client and host as the CLI, so **PhotoCTL
Capability Host** keeps the Photos permission and the AI app needs none of
its own. [Hermes](hermes.md) and the [Claude Code plugin](claude-code.md)
have their own pages.

There are two transports:

- **stdio.** The app on this Mac launches `photoctl mcp serve` as a
  child process. Claude Code, Claude Desktop, Codex, Grok Build, and
  Antigravity use this.
- **Streamable HTTP over Tailscale.** A token-protected HTTPS endpoint,
  reachable only from devices on your Tailscale network. See
  [Connect your other devices](#connect-your-other-devices-tailscale).

```text
AI app  ->  photoctl mcp serve  ->  photoctl <command> --json  ->  Capability Host  ->  PhotoKit
other device  ->  https://<mac>.<tailnet>.ts.net/photoctl  ->  loopback :7364
```

`photoctl onboard` ends with **Connect your AI apps**, then an optional
Tailscale step (default no) when Tailscale is installed. The same
commands work any time:

```bash
photoctl mcp install                 # every supported app it detects
photoctl mcp install grok-build      # one app: claude-code, claude-desktop, codex, grok-build, or antigravity
photoctl mcp install tailscale       # optional: your other devices
photoctl mcp status
photoctl mcp uninstall               # disconnect every detected app
```

With no app named, `install` connects every supported app it detects on
this Mac, without asking. When it detects none, it changes nothing and
says how to name one. `tailscale` is never included unless you name it.
`uninstall` leaves an app alone when PhotoCTL was never added to it.
Restart Claude Desktop and Antigravity afterwards. Grok Build notices the change by itself,
and other apps pick PhotoCTL up in a new session. The AI app starts
`photoctl mcp serve` itself; do not run it by hand.

Grok Build is the app that was called Cursor until November 30, 2026. It
still reads `~/.cursor/mcp.json`, so that is the file `install` changes, and
a version that still says Cursor works too. `photoctl mcp install cursor`
does the same thing. Grok Build's terminal app, `grok`, reads that file
too; check it with `grok mcp doctor photoctl`. Grok Build also loads Claude
Code plugins, so with the [plugin](claude-code.md) enabled it lists PhotoCTL
twice. Both entries start the same server.

`install` uses each app's own mechanism (`claude mcp add`, `codex mcp add`,
or the app's JSON file) and the full path to `photoctl`, so apps with a
minimal `PATH` can start it. Other servers in those files are left alone.
For a client PhotoCTL does not know, `photoctl mcp config` prints the
entry to add.

The server is named `photoctl`. Claude Code shows its tools as
`mcp__photoctl__photoctl_search` and so on, or as
`mcp__plugin_photoctl_photoctl__photoctl_search` when they come from the
[Claude Code plugin](claude-code.md). With the plugin enabled, `install`
removes a duplicate user-level connection instead of adding a second one.

### Antigravity

The Antigravity app, its IDE, and its `agy` command read the same file,
`~/.gemini/config/mcp_config.json`, so one entry covers them all:

- **The app and the IDE** load the tools the next time they start.
- **The `agy` command** loads them in a new session. In one that is already
  open, type `/mcp`. `agy mcp list` shows whether `photoctl` is enabled.

Antigravity saves its own settings for a server in the same entry:
`disabled`, `enabledTools`, `disabledTools`, `tools`, and `timeoutSeconds`.
Running `photoctl mcp install antigravity` again keeps those and replaces
the rest. If you turned PhotoCTL off in Antigravity it stays off, and
`install` and `photoctl mcp status` say how to turn it on. In
`photoctl mcp status --json`, the app then has `"disabled": true`.

### Gemini app for Mac

`photoctl mcp install` does not connect the Gemini app, because you have to
turn on one of the app's own settings. Gemini doesn't offer local servers in
every account. If the form asks only for a **Server URL**, yours doesn't have
them yet, and you can't connect PhotoCTL there.

1. In Gemini, open **Settings → Personal Intelligence** and click **Manage**
   next to **Connected Apps**, or open **Customize → Connectors** in the
   sidebar. Then click **+ Custom** and choose **Local MCP**.
2. For **Name**, type `PhotoCTL`, and add a short **Description**.
3. For **Command**, paste what this prints in Terminal:

   ```bash
   echo "$HOME/.local/bin/photoctl mcp serve"
   ```

   If you installed PhotoCTL somewhere else, the **Command** line of
   `photoctl mcp status` has the command.

4. Turn on **Allow full file access**. Without it, Gemini's sandbox stops
   `photoctl` from starting and the form says **Couldn't start server**. This
   lifts Gemini's own file limits for PhotoCTL's server. It is not a macOS
   permission: PhotoCTL Capability Host still holds the access to Photos.
5. Click **Next**, read what Gemini asks you to approve, and connect.

To use it, start a new chat, type `@`, and choose **PhotoCTL**. If you don't
choose it, Gemini may answer that it cannot reach your photos without ever
calling PhotoCTL.

If Antigravity is connected too, Gemini also finds that `photoctl` entry and
fails to start it. This does not affect the one you added. Leave the entry in
place, because Antigravity uses it.

To disconnect, remove PhotoCTL on the same page. `photoctl mcp uninstall` and
`photoctl mcp status` do not cover the connection you added in Gemini.

These steps are for version 1.159 of the app.

## Tools

An agent reads every tool description in every conversation, so the server
lists only what no other tool covers, in few words. Limits it does not mention
are still checked, and an error names the one that was broken.

| Tool | Arguments | Runs |
| --- | --- | --- |
| `photoctl_doctor` | none | `doctor --for-agent` |
| `photoctl_albums` | `kind`, `limit`, `offset` | `albums` |
| `photoctl_search` | `type`, `subtype`, `unedited`, `sort`, `limit`, `cursor`, `favorites` (`true` for only favorites, `false` for the rest), dates taken and added, `query`, `album` / `album_id`, `near` / `radius`, `keyword`, `text_in_image`, `label` | `search --cursor -- QUERY` |
| `photoctl_lookup` | `asset_ids` (1-50) | `lookup -- IDS` |
| `photoctl_preview` | `asset_id` or `asset_ids` (up to 24), `width` (64-2048, default 756), `zoomX`, `zoomY` | the host's preview, as an image |
| `photoctl_selection` | none | `selection` |
| `photoctl_duplicates` | `type`, dates, `album` / `album_id`, `verify`, `icloud`, `limit`, `offset` | `duplicates` |
| `photoctl_export` | `asset_id`, `destination` (absolute folder), `resources` | `export ID --out DIR` |
| `photoctl_match` | `file` (an absolute path, or a [file the app sends](#files)), `icloud`, `full` | `match FILE` |
| `photoctl_run` | `args` (exact argv items, required, at most 127) | that read-only command |

Every tool but one is `readOnlyHint: true`. `photoctl_export` is
`readOnlyHint: false`, because it creates files, and
`destructiveHint: false`, because it never replaces one.

Eight more still work when they are called by name, for prompts and scripts
that use them: `photoctl_recent` and `photoctl_favorites` (now `photoctl_search`),
`photoctl_show`, `photoctl_info`, and `photoctl_resources` (now
`photoctl_lookup`), and `photoctl_folders`, `photoctl_stats`, and
`photoctl_capabilities` (now `photoctl_run`).

Each tool lists its accepted arguments. `search` takes album and location
filters; `duplicates` also takes album filters. Dates are accepted by
`search` and `duplicates`.

Search text matches filenames, album titles, ids, and on macOS 27
captions and keywords. `text_in_image` and `label` are read by Vision on
this Mac, not by Photos' own index; see [commands.md](commands.md#search).
The `query` goes to the CLI after `--`, so text that starts with a dash
(`--hidden`, `-1`) stays text instead of becoming a flag.
`photoctl_lookup` says, for each file, whether it is stored in iCloud
(`inCloud`) and whether it is on this Mac (`locallyAvailable`).

`photoctl mcp raw-default on` in Terminal makes `raw` the default `subtype` of
`photoctl_search`. It is off to start with. A call can still name another
subtype, or `any`. A search for videos or audio never gets it. A result it
narrowed says so in `filter`.

### What is fetched from iCloud

`photoctl_preview` and `photoctl_export` work on photos the app names, so they
download what is not on this Mac. Nothing is asked first.

A search with `text_in_image` or `label` reads up to 100 images a page that
nobody named, so it reads only what is on this Mac. `coverage.unreadable`
counts the others. To let these searches download them:

```bash
photoctl mcp icloud-default on           # off to start with; no tool can change it
```

`photoctl_match`, and `photoctl_duplicates` with `verify`, download only with
`icloud: true`. Preview, export, and search still take `icloud` as well,
though it is not listed: `false` means no download, whatever the setting.

### `photoctl_preview`

Returns an MCP `image` content block (`image/jpeg`) and JSON with the photo's
`id` and the preview's `width` and `height`. `kind` is `videoFrame` for a video,
and `edited` is `true` for a photo with an edit. The image is never repeated as
base64 inside the JSON.

`zoomX` and `zoomY`, measured on the picture as shown, after any crop, show the part around that point at full resolution, at
most `width` pixels across, instead of the whole photo made smaller. The
result then has `zoomed: true`.

`asset_ids` puts up to 24 photos in one picture with the id under each. `rows`
lists the same ids as they are laid out. Two to four photos are drawn large to
compare them, with small faces larger below each; a smaller `width` is not used.
A photo with an edit says `edited`. With more, the picture is 1120
pixels wide unless `width` says otherwise, and `similar` groups the ids of photos
that were taken within minutes and look like one scene. That is a hint: it can
miss one, or join two moments. A photo that cannot be shown leaves a gray tile that says
why, and the others still come. `notes` says the same by id: `not found`,
`in iCloud`, `timed out`, `no preview`, `small copy` when nothing larger could be
had, or how many faces were enlarged when there was no room for all. There is no zoom.

It is a derived preview, never the original: use `photoctl_export` for
files. The host uses the copy on this Mac when it is good enough for the size
asked for, and otherwise fetches one of that size from iCloud. Only a zoom
or an export fetches the original.

### `photoctl_export`

Copies files into `destination`, which must be an absolute path: the
server's working directory is wherever the AI app started it. Same
behavior as [`photoctl export`](commands.md#export): new files only,
never a replacement, SHA-256 per file. An original only in iCloud is
downloaded first.
Over Tailscale, `destination` is a folder on this Mac, not on the device
asking.

`destination` must be inside a folder you allowed. The default is
`~/Pictures/PhotoCTL`. Manage the list on this Mac; no tool can change it:

```bash
photoctl mcp export-folders              # list
photoctl mcp export-folders add ~/Desktop/Exports
photoctl mcp export-folders remove ~/Pictures/PhotoCTL
```

An empty list turns MCP export off. The terminal's own `photoctl export`
is not limited. An export is refused when the disk has less than 1 GB free.

### `photoctl_match`

Says whether a photo or video file is already in the library, without
importing it. Each row in `items` is `exact` (the same bytes) or `possible`
(the same size, capture second, or name), with a `reason`. With
`complete: false`, finding nothing is not proof the photo is missing: the file
has no capture date, or only part of the library was checked, and `notes` says
which. `full: true` looks for the file's name in the whole library, which takes
minutes on a large one. Same behavior as
[`photoctl match`](commands.md#match).

`file` is an absolute path on this Mac, or a file the app sends. Over
Tailscale, a path must be inside an allowed export folder, so a device with
the token cannot find out which other files are on this Mac.

## Paging

`photoctl_search` reads by cursor. Without an `offset` above 0, each call is one page with
`nextCursor` while more is left. When a page stopped early for another
reason, `coverage` says how far it read and why.
Pass `nextCursor` back as `cursor` with the same filters; `limit` may
change. The last page
has no `nextCursor`. Pages go on to the end
of the library, past the 500-row and 2,000-asset limits of one call.

Passing an `offset` above 0 selects simple offset paging inside the first
500 matches. `offset: 0` still reads by cursor, because clients often fill
it in as a default.

## Results

A tool answers with one block of JSON text, after the image if there is one.
A list command puts its rows in `items` with a `count` (`albums` keeps its own
`albums` key). There is no `structuredContent`: it would repeat the same JSON,
and some apps give an agent both.

The JSON is that of `photoctl <command> --json` without what an agent rarely
needs:

- A field that is empty, false, or the usual value (a photo, on this Mac, in
  the user's own library) is left out.
- A row names a photo by its `id`, without the two Photos identifiers.
- A list leaves out type identifiers, pixel sizes, whether the original is also
  in iCloud, and the dates it is not sorted or filtered by. `photoctl_lookup`
  has them. `photoctl_match` keeps the pixel sizes, to tell a resized copy.
- `photoctl_doctor` lists only the checks that did not pass.
- `photoctl_run` leaves nothing out.

A failed call has `isError: true` and a `code` and `message`. A `notice` is what
a command that worked still had to say.

### When the rows do not fit

Row lists use a 48,000-byte budget, counted without the fields left out; image content is separate. A single
record or a response with several lists stays whole, even above that budget.
MCP has no paging for tool answers, so PhotoCTL puts its continuation
fields inside the result.

A cursor page that does not fit is not cut: its `nextCursor` points past
every row it read, so cutting rows would skip them. The server asks the
host again for as many rows as fit, and returns that page with its own
`nextCursor` and a `note` that says so. For photos that is about 300 rows,
whatever the `limit`.

An offset page or another list that does not fit keeps as many **whole**
rows as fit and adds:

| Field | Meaning |
| --- | --- |
| `returned` | rows in this result |
| `count` | rows the command produced |
| `truncated` | `true` |
| `nextOffset` | the `offset` that fetches the next rows |
| `note` | the same thing in a sentence |

```json
{ "items": [ ... 87 rows ... ], "count": 500, "returned": 87,
  "truncated": true, "nextOffset": 87,
  "note": "500 rows were read and 87 fit in one MCP result; 413 are not here. Call again with offset 87 for the next rows." }
```

Call the tool again with `offset: 87` for the next rows, until the result
has no `nextOffset`. `photoctl_albums` works the same way. `nextOffset` is
absent past the last offset the command accepts (499 for assets, 10,000
for albums) and for a command with no `--offset`; the `note` then says to
narrow the query.

Rows are never split. A cut result never hides the data in `stdout` as
a clipped JSON string.

### `photoctl_run`

Prefer a dedicated tool. This one is for flags the others leave out, such as
`--hidden`, `--local`, and `--in-cloud`. Pass exact argv items, no shell.
`--json` is added.

Allowlist: `albums`, `folders`, `show`, `recent`, `search`, `info`,
`resources`, `favorites`, `stats`, `lookup`, `duplicates`, `selection`,
`doctor`, `capabilities`.

Denied: `mcp`, `onboard`, `permissions`, `help`, `splash`, `completion`,
`preview`, `export`, `match` (they have their own tools), and every library write. A
refused call fails as JSON-RPC error `-32602` (Invalid params), and the
message names the refused command. Nothing runs.

## Resources and prompts

The server lists a few resources an agent can read without calling a
tool:

| URI | Type | Content |
| --- | --- | --- |
| `photoctl://capabilities` | JSON | The `capabilities` report: features, metadata fields, permissions |
| `photoctl://guide` | Markdown | A short guide: paging, what search matches, permissions and file output |
| `photoctl://asset/{id}` | JSON | One asset's `info` record (template) |
| `photoctl://asset/{id}/preview` | JPEG | A 756-pixel preview. Never downloads (template) |

Prefer the numeric id in a template; percent-encode a Photos identifier.
A missing asset is MCP error `-32002` (resource not found). A client on MCP
2026-07-28 gets `-32602` instead, because that revision moved the code.

Available prompts:

| Prompt | Arguments | Asks for |
| --- | --- | --- |
| `find-text-in-screenshots` | `text` | Screenshots whose image contains the text, page by page, with unreadable images reported |
| `recent-imports` | `days`, a whole number from 1 to 3650 (default 7) | Recent imports, sorted by date added |
| `find-duplicates` | none | Duplicate groups, verified, with a suggestion of which copy to keep (nothing is deleted) |

## Skill

A client on MCP 2026-07-28 finds one skill, `photos`, through the MCP Skills
extension (`io.modelcontextprotocol/skills`). `skills/list` lists it and
`resources/read` reads `skill://photos/SKILL.md`. The skill tells an agent
which tools to call, how to page, and what PhotoCTL never does. Claude Code
shows it as `photoctl:photos`. It is the same text as the
[Claude Code plugin](claude-code.md)'s skill. Older clients are offered no
skill, and `skills/list` is an unknown method for them.

Claude Code reads skills over MCP from version 2.1.331.

## Long calls

Most calls take under a second. `photoctl_duplicates` with `verify`, an
export from iCloud, or `photoctl_match` with `full` can take minutes, longer
than some apps wait for a tool.

A client that declares the MCP Tasks extension
(`io.modelcontextprotocol/tasks`) gets a task when a call runs longer than
five seconds: `resultType: "task"` with a `taskId`. It asks for the result
with `tasks/get`, about every two seconds, and stops the work with
`tasks/cancel`. Shorter calls answer directly, and a client without the
extension waits for the result.

A task can be asked about for two hours. Tasks live in the server's memory,
so a task is gone when the AI app quits or the Tailscale endpoint restarts;
files it already exported stay. `tasks/list` is not part of the current
specification and is refused.

Cancelling a task, or a call over stdio with `notifications/cancelled`, also
stops the work in the Capability Host.

## Files

The MCP Files extension (`io.modelcontextprotocol/files`) lets an app send
the bytes of an attachment, and fetch files a tool made. **It is an
experimental draft and has changed shape before.** PhotoCTL follows the
version of 2026-12-18, and everything works without it: a path on this Mac
always does.

| Connection | Sending a file to `photoctl_match` | Getting an exported file |
| --- | --- | --- |
| stdio (an app on this Mac) | In the request, up to 48 MB; larger files by path | The path in the result |
| HTTP (Tailscale) | In the request, up to 4 MB; larger files by upload, up to 4 GB | A download address in the result |

For an upload, the first call answers `resultType: "input_required"` with an
address. The app sends the file there with `PUT`, then repeats the call with
the `requestState` it was given. The address takes one file of the announced
size, for 30 minutes.

For a download, the result of `photoctl_export` lists an address for each
file, valid for an hour and only while the file is the one PhotoCTL exported.

Both addresses are under `/photoctl` on this Mac and need the same token as
every other request. An uploaded file goes into a private folder, is compared,
and is deleted; one that is never used is deleted after about an hour. Nothing is imported into Photos. An upload is refused when it
would leave less than 1 GB free.

## Connect your other devices (Tailscale)

```bash
photoctl mcp install --client tailscale
```

Setup verifies that Tailscale is connected, HTTPS is enabled, and the port
is not exposed through public Funnel. It stores a random token in the login
Keychain, starts the loopback endpoint on `127.0.0.1:7364`, and adds the
`/photoctl` path to Tailscale Serve. Other service paths are left alone.
`--port N` moves the endpoint to another loopback port, and the
`/photoctl` path moves with it; a path that serves anything else is never
replaced.

Your other devices connect on port 443. To use another one:

```bash
photoctl mcp install tailscale --https-port 8443
```

The address is then `https://<mac>.<tailnet>.ts.net:8443/photoctl`, so connect
your other devices again. PhotoCTL sets up the new port before it removes its
path from the old one, and it remembers the port for later installs and
upgrades. PhotoCTL 1.2.1 and earlier only know port 443: before you go back to
one, run the same command with `--https-port 443`.

On this Mac:

```bash
photoctl mcp token --copy
photoctl mcp config --format tailscale
```

The first command copies the token without printing it. The second prints
connection instructions that contain no token. On the other Mac, run the
printed Keychain command and paste the token when prompted. The client
retrieves it from Keychain when connecting. Clear the clipboard afterward.

Claude Code uses `headersHelper`; Codex uses `http_headers_helper` in its
configuration. Claude Desktop uses a Keychain-backed `mcp-remote` command
and needs Node. The Claude Desktop and Hermes examples appear only in
`photoctl mcp config --format tailscale --json`. Preserve any existing
Hermes secrets helper when adding another credential.

`photoctl mcp token` reports storage status. With no endpoint set up yet,
it says so and creates nothing, and `--copy` fails; `photoctl mcp install
tailscale` creates one. `--copy` copies the value;
`--rotate` replaces it and restarts a loaded endpoint. These commands never
print the value, including with `--json`. If restart fails, rotation exits 1
and warns that the old token may still be accepted. Repair the endpoint
before considering it revoked, then update the other devices' Keychains.

The server's Keychain service is `photoctl-mcp-server`, with an account
derived from the config path. Remote Mac examples use `photoctl-mcp-token`
and account `photoctl`. `~/.config/photoctl/mcp-http.json` contains endpoint
metadata only. An older plaintext token migrates when the endpoint is started
or configured, or when `mcp token` is run. Migration removes it from the file
only after Keychain accepts it. Locked Keychain and missing credentials are
errors (`code: "credential_error"` on stderr); PhotoCTL never silently
replaces them with a new token.

`photoctl mcp uninstall tailscale` stops the endpoint and removes its Serve
path. It keeps the credential for reconnection. If Tailscale does not answer,
it changes nothing and says to run it again. Run `photoctl mcp status`
to check the endpoint; repair it with `photoctl mcp install --client tailscale`.
A Tailscale problem does not require reinstalling the Photos host.

`GET /health` needs no token and returns service metadata only. MCP requests
require `Authorization: Bearer <token>`; their Origin and Host are checked.
Tailscale traffic is private to the tailnet. Do not enable Funnel for this
endpoint: requests that arrive through Funnel are refused, and
`photoctl mcp status` reports it. [Tailscale documents the distinction](https://tailscale.com/docs/features/tailscale-serve).

## Host unavailable

If a tool reports that the Capability Host is unavailable, call
`photoctl_doctor` and follow its fix. Do not retry the hosted tool first.
Do not grant Photos to the AI app, Terminal, or Python.

## Permissions

MCP adds no macOS grant. The host already holds Photos. `photoctl_selection`
also needs the host's Automation grant for Photos, offered during onboarding
or requested with `photoctl permissions automation`; no tool call ever shows that prompt.
`photoctl_export` writes as the process running the MCP server, so a
folder macOS protects (Desktop, Documents, Downloads) may ask that app for access.
See [permissions.md](permissions.md).
