# Commands

`photoctl --help` lists every command, and `photoctl COMMAND --help` lists
its flags with examples. `pctl` and `photos` run the same program.

PhotoCTL never changes the Photos library. `preview` and `export` write
files outside it: `preview` replaces an existing file at `--out`, and
`export` never replaces one.

## Output

| Mode | Stdout | Stderr |
| --- | --- | --- |
| Default | Tab-separated rows for a person: id, type, size, date, file name | Errors as JSON |
| `--json` | One JSON value | Errors as JSON |

An error is always one object: `{"status": "error", "code": "...", "message": "..."}`.
Agents and scripts pass `--json` on every command and branch on `code`.
Setup commands that report several steps (`onboard`, `mcp install`,
`mcp uninstall`, `mcp token --rotate`) print their own result instead, with
`ok: false` and exit code 1 when a step failed.
`help` accepts `--json` too and still prints text.
[SKILL.md](../SKILL.md#errors) lists every code and what to do about it.

`--images` draws the first result in the terminal; see [Images](#images).

## Browse and search

`recent`, `search`, and `favorites` return asset rows and share the same
filters and paging.

### `recent`

The newest assets first.

```bash
photoctl recent --days 7 --type video
photoctl recent --since 2026-09-17 --until 2026-09-17 --limit 20 --json
photoctl recent --sort added --added-since 2026-09-19 --cursor start --json
```

### `search`

```bash
photoctl search IMG_1234
photoctl search "Trip" --json
photoctl search --album Holiday --since 2026-01-01 --limit 20
photoctl search --near 40.7,-74.0 --radius-km 2
photoctl search --subtype screenshot --text-in-image invoice --cursor start --json
```

The text matches, in this order:

1. **One asset by id**: a numeric id, `localIdentifier`, or
   `cloudIdentifier`, exactly. Part of an identifier matches nothing.
2. **Album titles**: every asset in each album whose title contains the
   text. Albums that share a title are merged.
3. **Filenames**, and on macOS 27 the **captions** and **keywords** written
   in Photos.

Each group is in `--sort` order. Matching ignores case and accents and
treats every kind of space alike, so a typed space matches the narrow
space macOS puts in screen recording names.

Search-only filters:

| Flag | Matches |
| --- | --- |
| `--album TITLE`, `--album-id ID` | Assets in one album. A title that matches several albums fails with `ambiguous_album` and lists them. |
| `--near LAT,LON` | Assets taken within `--radius-km` (default 1, from 0.001 to 1000) of a point |
| `--keyword WORD` | An exact keyword, any case (macOS 27) |
| `--text-in-image TEXT` | Text that Vision reads in the image, on this Mac |
| `--label NAME` | A label Vision's classifier gives the image, such as `dog`, `beach`, or `document`. A label it doesn't have fails with `invalid_argument` and names close ones. |

Vision is not Photos' own index, which other apps cannot read. PhotoCTL
reads each image itself, at most 100 per call, so use these two filters
with `--cursor`. An image that could not be read counts in
`coverage.unreadable`, never as a miss. Without a cursor, a notice on
stderr gives that count instead; see [Scan limits](#scan-limits).
`--icloud` lets Vision download originals that are not on this Mac.

Put text that starts with a dash after `--`: `photoctl search -- --hidden`.

### `favorites`

Favorited assets. Takes the shared filters except dates and
`--favorite` / `--no-favorite`. It lists favorites; it cannot change them.

### Shared filters

| Flag | Meaning |
| --- | --- |
| `--type photo\|video\|audio\|all` | Media type |
| `--subtype KIND` | `screenshot`, `live`, `hdr`, `panorama`, `depth`, `slo-mo`, `timelapse`, `cinematic`, `raw`, or `spatial` |
| `--favorite`, `--no-favorite` | Only favorites, or only the rest (`recent` and `search`) |
| `--hidden` | Only hidden assets. They are left out otherwise. |
| `--local` | Only assets that can be shown without a download. For an edited one, that is the edited version |
| `--in-cloud` | Only assets stored in iCloud. They can be on this Mac too. |
| `--since DATE`, `--until DATE`, `--days N` | When the asset was taken (`recent` and `search`). Use `--days` alone, not with the other two |
| `--added-since DATE`, `--added-until DATE` | When it joined the library (macOS 26; `recent` and `search`) |
| `--sort date\|modified\|added` | Newest first by date taken (default), last change in Photos, or date added (macOS 26) |
| `--limit N` | Rows to return, 1–500, default 25 |
| `--offset N`, `--cursor CURSOR` | Paging; see below |

Dates are `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` in this Mac's time zone, or
an ISO-8601 stamp with its own offset. `--until` covers the whole day or second it
names. A date the calendar does not have, or a `--since` after `--until`,
fails with `invalid_argument`.

A value can follow its flag or be attached to it: `--limit 5` and
`--limit=5` are the same. A filter this Mac's macOS cannot answer fails
with `unsupported`; it never answers as if nothing matched.

### Paging with `--cursor`

Without `--cursor`, a call returns a bare array of at most the first
**500** matches, and `--offset` (0–499) pages inside them.

With `--cursor start`, the answer is a page object, and pages reach the
end of the library:

```json
{ "items": [ ... ], "count": 500,
  "nextCursor": "eyJk...",
  "coverage": { "scanned": 2000, "scanLimit": 2000, "stoppedBy": "scanLimit",
                "complete": false, "through": "2025-03-02T10:14:00+01:00" } }
```

Pass `nextCursor` back as `--cursor` with the same filters; only `--limit`
may change. The last page has no `nextCursor` and `coverage.complete: true`.
A page can be empty and still have a `nextCursor`: keep going.

A page cannot end among more than 1,000 assets that share one timestamp.
When that happens the call fails with `unsupported` and says to narrow
the query with dates or a type.

| `coverage` field | Meaning |
| --- | --- |
| `scanned` | Assets this page read |
| `scanLimit` | 2,000 when the filters test assets one at a time; absent otherwise |
| `stoppedBy` | `limit` (page full), `scanLimit`, `visionLimit` (100 images), `time`, or `end` |
| `complete` | True only on the last page |
| `through` | Sort date of the last asset read. A search with text reads album matches before filenames, so only `complete` says everything was covered |
| `imagesRead`, `unreadable`, `note` | With Vision filters: images read, images that could not be read, and what to do |

A cursor belongs to its filters, its command, and its library. Changed
filters or another command fail with `invalid_cursor`; a different library
fails with `stale_cursor`. Start again with `--cursor start`. `--cursor`
with an `--offset` above 0 is refused.

[`selection`](#selection) pages the same way through the items selected in
Photos.

### Scan limits

Date, media type, favorite, and hidden narrow the fetch itself. Search
text, `--subtype`, `--local`, `--in-cloud`, `--near`, and `--keyword` test
each asset, so one call stops after **2,000** candidates. A text search
reads every candidate's file names from Photos, which takes a few seconds
per call.

A cursor page says so in `coverage`. Without a cursor, stdout keeps its
shape and a one-line notice goes to stderr, with exit code 0:

```bash
$ photoctl recent --subtype panorama --limit 500 --json
[ ... 5 rows on stdout ... ]
{"candidates":47914,"code":"scan_truncated","message":"...","returned":5,"scanLimit":2000,"scanned":2000,"status":"partial","truncated":true}
```

`candidates` is how many assets the fetch selected, not how many match.
An empty result with this notice is inconclusive: continue with a cursor.

A `--text-in-image` or `--label` search without a cursor reports the
images Vision could not read the same way. Those images are unknown, not
misses. When the scan also stopped early, which Vision does after 100
images, the notice keeps `"code": "scan_truncated"` and adds an
`unreadable` count. When the scan did not stop early, the notice has
`"code": "images_unreadable"` and the same count. Check `unreadable` on
either one.

## Albums and folders

### `albums`

User, smart, and shared albums. JSON is `{ "albums": [...], "count": N }`.
Rows have `id`, `title`, `type`, `subtype`, `assetCount`, and the album's
date range. `--kind user|smart|shared|all` (default `all`), `--limit`, and
`--offset N`, which skips the first N albums (0–10,000).

### `folders`

Album folders. JSON is `{ "folders": [...], "albums": [...], "count": N }`.

```bash
photoctl folders            # top-level folders
photoctl folders Travel     # the folders and albums inside one
```

Name the folder by id or title, or with `--id` / `--name`. A bare number
is read as an id first, then as a title. A title finds folders inside
other folders too; one that matches several folders fails with
`ambiguous_album` and lists them.

## One asset

`show`, `info`, `resources`, `lookup`, `preview`, and `export` take a
numeric `id`, a `localIdentifier`, or a `cloudIdentifier`.

### `show`

The asset's row and the albums it is in: `{ "asset": {...}, "albums": [...] }`.

### `info`

The full record: the row plus `playbackStyle`, `location`, `albums`,
`resources`, and on macOS 27 `caption`, `keywords`, and `rating` (0 when
unset). `unsupported` names the fields this Mac cannot read, so a missing
value there is unknown, not empty.

### `lookup`

Full records for up to 50 assets in one call, in the order given.

```bash
photoctl lookup 42 7 6F2093E9-B5B7-4E2B-8A03-0E1E3C8A6F0D/L0/001 --json
```

JSON is `{ "items": [...], "count", "found", "missing", "duplicates" }`
with one item per input. `status` is `found`, `not_found`, or `duplicate`:
an earlier input named the same asset, and `sameAs` is that input's
position, from 0.

### `resources`

The files behind an asset: `type`, `originalFilename`, `uti`, pixel size,
`fileSize`, `inCloud` (stored in iCloud), and `locallyAvailable` (on this
Mac). A file can be both. Nothing is written or downloaded; use `export`
to copy files out.

## Library

### `duplicates`

Groups of assets that are the same file imported more than once.

```bash
photoctl duplicates
photoctl duplicates --type photo --since 2024-01-01 --verify --json
```

PhotoCTL compares capture time (to the millisecond), media type, pixel
size, and duration, then original file size and format. `--verify` also
compares the SHA-256 of the originals.

| `kind` | Means |
| --- | --- |
| `exact` | Byte-identical originals, checked with `--verify` |
| `unverified` | Everything but the bytes matches, or a member's size or bytes could not be read |

Resized copies and burst siblings never group. A member with edits is
marked `edited: true`. `--verify` reads the originals on this Mac;
`--icloud` downloads the rest. Filters: `--type`, `--since`, `--until`,
`--days`, `--album`, `--album-id`. `--limit` (1–200, default 25) and
`--offset` page through groups; `nextOffset` is the next page. `complete`
is false when the scan stopped to answer in time.

### `selection`

The items selected in the Photos app right now, in the order Photos lists
them. It needs the Automation permission; see [`permissions`](#permissions).

```bash
photoctl selection
photoctl selection --cursor start --limit 100 --json
```

Without `--cursor`, one call returns at most **500** items. When more are
selected, `truncated` is true, `selected` is the size of the whole
selection, and the human output ends with a line that says so:

```text
incomplete: read 500 of 1,400 selected items and stopped there. Use --cursor start to page through all of them.
```

With `--cursor start`, the answer is a page, and pages reach the end of the
selection. It has the same fields, plus `nextCursor` and `coverage` as in
[Paging with `--cursor`](#paging-with---cursor):

```json
{ "items": [ ... ], "count": 500, "selected": 1400,
  "notInLibrary": [], "truncated": true,
  "nextCursor": "eyJk...",
  "coverage": { "scanned": 500, "stoppedBy": "limit", "complete": false } }
```

Pass `nextCursor` back as `--cursor` until a page has none and
`coverage.complete` is true. To collect every id in a shell:

```bash
cursor=start
while [ -n "$cursor" ]; do
  page=$(photoctl selection --cursor "$cursor" --json) || break
  printf '%s\n' "$page" | jq -r '.items[].id'
  cursor=$(printf '%s\n' "$page" | jq -r '.nextCursor // empty')
done
```

- `--limit N` sets the selected items per page, 1–500, default 500, and may
  change between pages. `--limit` without `--cursor` reads the first page.
- Items in `notInLibrary` count toward `--limit` and appear on the page
  that reached them. `coverage.scanned` counts both lists.
- `selected` is always the size of the whole selection. `count` is the rows
  on this page, and `truncated` is true while more pages follow.
- `coverage.stoppedBy` is `limit`, `time` when the page ended early to
  answer before the deadline, or `end`.
- If the selection in Photos changes between pages, or Photos lists it in
  another order, the next page fails with `stale_cursor`. Start again with
  `--cursor start`.

| Situation | Result |
| --- | --- |
| Nothing selected | `selected: 0` and empty `items` |
| Photos is not open | `photos_not_running` |
| Permission never asked, or refused | `automation_not_determined`, `automation_denied` |
| The selection is in a library PhotoKit does not read, or, with limited access, outside the photos PhotoCTL was given | `library_mismatch`, or those items in `notInLibrary` |
| More than 500 items selected, without `--cursor` | The first 500 and `truncated: true` |
| The selection changed between two pages | `stale_cursor` |

### `stats`

Counts: `photos`, `videos`, `audio`, `favorites`, `hidden`, `screenshots`,
`selfies`, `panoramas`, `livePhotos`, `bursts`, `userAlbums`,
`smartAlbums`, `sharedAlbums`, plus `authorization` and `limitedLibrary`.

## Files

### `preview`

Saves a JPEG preview of one asset. A video gives the still frame Photos
shows for it.

```bash
photoctl preview 42 --out ~/Desktop/42.jpeg
photoctl preview 42 --out ~/Desktop/42.jpeg --image-width 1024 --icloud
```

`--out` is a file path. An existing file there is replaced in one step:
the JPEG is written beside it first, so a failed write leaves the old file
whole, and a symlink at `--out` is replaced rather than followed.
`--image-width` sets the longest side, 1–2048 pixels, default 2048. When
Photos returns no image, the command fails
with `preview_unavailable`, says why, and leaves `--out` alone. Only you can
read the file (`0600`). `--icloud`
allows a download when the original is only in iCloud.

### `export`

Copies an asset's files into a folder.

```bash
photoctl export 42 --out ~/Desktop/export
photoctl export 42 --out ~/Desktop/export --resource edited,live --icloud
```

| `--resource` | File |
| --- | --- |
| `original` (default) | The photo, video, or audio as imported |
| `edited` | The full-size render of the current edit, named like `IMG_1234 (edited).heic` |
| `live` | The video half of a Live Photo |
| `raw` | The RAW file of a RAW+JPEG pair |
| `all` | Each of the above the asset has |

Repeat `--resource` or separate roles with commas. `--out` is created
when missing. `--timeout` is seconds per file (10–3600, default 600).

- **Nothing is replaced.** A file that already has the name fails with
  `destination_exists`.
- **Nothing is downloaded** without `--icloud`. A file only in iCloud is
  `unavailable` with `code: "cloud_only"`.
- **Names are cleaned.** `/`, `:`, and control characters become `_`, leading
  dots and spaces are dropped, and only you can read the files (`0600`).
- **Nothing is left half-written.** A failed or interrupted file is
  removed. Files exported before the failure stay.

JSON is `{ "asset", "destination", "items", "count", "exported", "skipped", "failed" }`.
Each item has a `role` and a `status`: `exported` (with `path`, `bytes`,
and `sha256`), `skipped`, `unavailable`, or `failed`. If any file fails,
stdout still lists them all, stderr carries the first failure, and the
exit code is 1.

[Architecture](architecture.md#file-output) explains how the host writes
a file without access to your folders.

In Terminal, `export` writes into any folder. The limit set with
`photoctl mcp export-folders` is for AI apps.

### `match`

Says whether a photo or video file is already in the library. It reads the
file and imports nothing.

```bash
photoctl match ~/Downloads/IMG_1234.HEIC
photoctl match ~/Downloads/clip.mov --icloud --json
```

PhotoCTL reads the capture date inside the file and compares it with the
assets taken around that time. Without an exact match there, it looks for the
file's name too, in up to 2,000 assets. That takes a few seconds.

`--full` looks for the name in the whole library, at a few seconds per 2,000
assets. Use it for a file with no capture date, such as a saved web image, or
when the date was changed in Photos. Hidden photos are never checked.

| `kind` | `reason` | Meaning |
| --- | --- | --- |
| `exact` | `sameBytes` | The SHA-256 hashes agree. `resource` says which file: original, edited, live, or raw |
| `possible` | `sameSize` | Same size, but the asset's file could not be read; `detail` says why |
| `possible` | `sameCaptureDate` | Taken in the same second with other bytes: an edited, resized, or converted copy, or a neighboring shot. `detail` says if the bytes weren't checked |
| `possible` | `sameName` | The file has no date, and the names agree |

JSON is `{ "file", "items", "count", "exact", "compared", "complete", "notes" }`.
`complete` is false when the file has no capture date, when more than 2,000
assets were taken around it, when names were checked in only part of the
library, or when Photos gave no size for a file, so it was not compared. Finding nothing is then not proof that the photo is missing, and
`notes` says what was left out. `--icloud` allows downloading a same-size original to compare it.
No match exits 0.

## Setup and diagnosis

### `onboard`

Guided setup: Photos access, optional selection access, your AI apps, and
optional Tailscale. It asks before each change. `--yes` connects detected
AI apps without asking and never enables Tailscale. `--no-mcp` skips apps
and Tailscale; `--no-tailscale` skips only Tailscale. `--json` reports the
plan without changing anything; with `--yes` it also requests Photos access
and connects the apps.

### `doctor`

```bash
photoctl doctor
photoctl doctor --for-agent --json
```

Checks the installation, the host, Photos access, and AI app connections.
Each failed check has a `fix`. `access.effective.ready` says whether
PhotoCTL can read the library. `--for-agent` adds `agent_note`, the one
next step.

### `capabilities`

What this Mac can read: each feature and metadata field, whether it is
available, and why not.

### `permissions`

```bash
photoctl permissions                 # status
photoctl permissions photos          # ask for the library
photoctl permissions automation      # ask for the Photos selection
photoctl permissions restart-host    # after a change in System Settings
```

Both permissions belong to PhotoCTL Capability Host. macOS asks about
Automation only while Photos is open. See [permissions](permissions.md).

### `mcp`

Connects AI apps. See [MCP](mcp.md).

```bash
photoctl mcp install               # every supported app detected
photoctl mcp install codex         # one: claude-code, claude-desktop, codex, grok-build, antigravity
photoctl mcp install tailscale     # optional: your other devices
photoctl mcp status
photoctl mcp uninstall
photoctl mcp config                # a snippet for other MCP clients
photoctl mcp token --copy          # the Tailscale token, to the clipboard only
photoctl mcp tools
photoctl mcp doctor                # the launcher, the tools, and the connections
photoctl mcp export-folders        # where photoctl_export may write; add or remove a folder
```

With no app named, `install` and `uninstall` act on every supported app
detected on this Mac. With none detected, they change nothing and say how
to name one. `uninstall` leaves an app alone when PhotoCTL was never added
to it. An unknown app name fails with `invalid_argument`.

### `completion`

Prints completion code for `zsh` (default), `bash`, or `fish`, for
`photoctl`, `pctl`, and `photos`: commands, actions, and flags.

### `help`

`photoctl help`, `photoctl help COMMAND`, and `photoctl help COMMAND ACTION`
(such as `photoctl help mcp install`) print the same text as `--help`.

### `version`

Prints the version. `--json` gives `{ "name", "version" }`.

### `splash`

Shows the banner.

## Identifiers

| Field | Use |
| --- | --- |
| `id` | PhotoCTL's own number. Short, stable between runs, and the one to pass to the next command. It belongs to this Mac. |
| `localIdentifier` | Photos' identifier on this Mac |
| `cloudIdentifier` | Photos' identifier across devices, when iCloud Photos provides one |

Numeric ids live in `~/Library/Application Support/PhotoCTL/id-index.json`.
Deleting that file assigns the numbers again, to different assets.

## Exit codes

| Exit | Meaning | Codes |
| --- | --- | --- |
| 0 | The command answered | A partial scan also exits 0 |
| 2 | The command line was wrong | `unknown_command`, `missing_argument`, `invalid_argument`, `invalid_cursor` |
| 1 | The command line was fine and the work failed | Every other code, including `not_found` and `read_only` |

## Writes to the Photos library

There are none. `delete`, `favorite`, `import`, `edit`, `add`,
`create-album`, and similar words are refused with `code: "read_only"`.

## Images

```bash
photoctl show 42 --images
photoctl recent --limit 1 --images --image-width 800
```

`--images` draws the first result of `recent`, `search`, `favorites`,
`show`, `info`, `resources`, or `selection`. It uses Kitty graphics
(Ghostty, Kitty, WezTerm), iTerm2 inline images, or colored half-blocks in
other truecolor terminals. `--image-mode kitty|iterm2|halfblock|none`
overrides detection; `--image-mode=kitty` is the same. When the mode is
unknown or a preview cannot be drawn, one line on stderr says why, and the
command still succeeds. The preview is 32 columns wide;
`PHOTOCTL_IMAGE_WIDTH` sets another width, from 1 to 80. It works in a
terminal only, and never with `--json`.

## Agent examples

```bash
photoctl doctor --for-agent --json
photoctl stats --json
photoctl albums --json
photoctl folders --json
photoctl recent --cursor start --limit 100 --json
photoctl search IMG_1234 --json
photoctl favorites --json
photoctl show 42 --json
photoctl info 42 --json
photoctl lookup 42 43 44 --json
photoctl resources 42 --json
photoctl duplicates --verify --json
photoctl selection --json
photoctl selection --cursor start --json
photoctl export 42 --out /tmp/photoctl-export --json
photoctl match /tmp/IMG_1234.HEIC --json
```
