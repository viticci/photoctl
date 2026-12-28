# Commands

`photoctl --help` lists every command, and `photoctl COMMAND --help` lists
its flags with examples. `pctl` and `photos` run the same program.

PhotoCTL never changes an original in the Photos library. [`edit`](#edit), off
until you turn it on, saves edits you can undo. `preview` and `export` write
files outside the library: `preview` replaces an existing file at `--out`, and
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

The items selected in the Photos app right now, at most 500. It needs the
Automation permission; see [`permissions`](#permissions).

| Situation | Result |
| --- | --- |
| Nothing selected | `selected: 0` and empty `items` |
| Photos is not open | `photos_not_running` |
| Permission never asked, or refused | `automation_not_determined`, `automation_denied` |
| The selection is in a library PhotoKit does not read, or, with limited access, outside the photos PhotoCTL was given | `library_mismatch`, or those items in `notInLibrary` |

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

### `edit`

Edits one photo in place. Photos keeps the original, and the edit syncs like
any other.

```bash
photoctl edit on
photoctl edit preview 42 --exposure 0.3 --shadows 20 --out ~/Desktop/42.jpeg
photoctl edit apply 42 --exposure 0.3 --shadows 20
photoctl edit apply 42 --crop 4:5 --crop-to 0.3,0.1,0.4,0.8
photoctl edit preview 42 --layers @sky.json --out ~/Desktop/42.jpeg
photoctl edit undo 42
photoctl edit revert 42
photoctl edit off
```

| Action | What it does |
| --- | --- |
| `on`, `off` | Allow edits, or stop them. Off by default. `status` without an id says which |
| `status ID` | The settings and layers on the photo, and whose edit it is |
| `preview ID --out FILE` | Draws the edit as a JPEG. Saves nothing in Photos |
| `apply ID` | Saves the edit on the photo |
| `undo ID` | Goes back one PhotoCTL edit, up to 20. Past those it stops, and `revert` is left |
| `revert ID` | Removes PhotoCTL's edits and shows the original |

A `preview` without settings shows the photo as it is and lists its
[ready layers](#layers).

`photoctl edit --help` lists the sliders and their ranges. `--straighten` is in
degrees, clockwise.

`--crop` takes a shape: `1:1`, `4:5`, `16:9`, or any other `WIDTH:HEIGHT`, or
`original` for the photo's own. It keeps the largest part of that shape that
fits, so `4:3` takes a wide slice of a tall photo, and `3:4` a tall one of a
wide photo. The shape stays exact when the photo is straightened too.

`--crop-to X,Y,W,H` says what has to stay in: a box in fractions of the uncropped photo from its
top left. The crop is the smallest of its shape that holds the box. When the shape cannot
hold all of it, the crop is as large as it can be and the result says so. To set the crop by
hand instead, `--crop-scale N` makes it smaller, and `--crop-center X,Y` moves its middle, in
fractions of the straightened photo. Results give the size in pixels, how much of the photo is left,
and a warning under 3,000 pixels, which is too small for a full page.

`--neutral X,Y` takes a point on something that should be white or gray, in the same
fractions as `--crop-to`, and works out `--warmth` and `--tint`. Choose one in the same light as the rest,
with some detail left. It refuses a point that would tint the rest of the photo.

- **Edits build on each other.** Settings land on top of PhotoCTL's last edit,
  always drawn again from the original. 0 clears a slider,
  `--crop original --crop-to 0,0,1,1` clears the crop, and `--fresh` starts over.
- **Check detail with `--zoom X,Y`.** With `preview`, it shows that part of the
  edited photo at full resolution, as `apply` would save it. X and Y are measured on
  the picture as shown, after any crop, and not on the whole photo as `--crop-to` is.
- **Show the change with `--compare`.** With `preview`, it puts the original and
  the edit in one picture, and below them up to four small faces, before and after.
- **Go on from a preview with `--draft ID`.** Each `preview` prints a draft id.
  `apply --draft ID` saves exactly what it drew, and another `preview` can add
  to it. `--draft latest` is the last one of that photo. A `preview` of only an id shows what is
  saved, and names the last draft when that is something else. The host keeps the last
  400 you used, until it quits.
- **A tilted horizon is pointed out.** A `preview` of only an id gives the `--straighten`
  that would level it, up to 3 degrees. Check it: a slope or a wall seen from the side can fool it.
- **Small faces are drawn larger below a `preview`**, to check eyes, focus, and skin.
- **Other edits are safe.** A photo edited in Photos or another app fails with
  `edited_elsewhere`. Other apps see PhotoCTL's edit as a finished picture, not
  as sliders.
- **RAW and HDR.** RAW files are developed with Apple's RAW engine. An edit of an
  iPhone's RAW starts from the picture the iPhone made of it, and takes shadows
  and changes in light and color from the RAW data. Photos on a Mac can show an
  upright RAW a little darker, because it develops those itself. On macOS 15
  or later an edit of a photo with an HDR gain map keeps its HDR.
- **Not supported:** videos, Live Photos, animated images, and pictures with
  transparent parts, because the edit would lose what makes them so. Portrait
  blur that Photos keeps as an edit counts as one, so that photo fails with
  `edited_elsewhere`.
- **Nothing is downloaded** without `--icloud`, neither the original nor an edit
  that is still in iCloud.
- **A saved picture is checked first.** PhotoCTL compares it with a smaller drawing
  of the edit and saves nothing when a large part is wrong. A small fault can pass.

#### Layers

A layer edits part of a photo. `--layers` takes them as a JSON list, or
`@FILE`:

```json
[
  {"name": "sky", "areas": [{"kind": "sky"}], "settings": {"exposure": -0.5, "clarity": 15}},
  {"name": "suitcase", "areas": [{"kind": "object", "points": [[0.6, 0.63]]}], "settings": {"exposure": 0.3}, "amount": 80},
  {"name": "edges", "areas": [{"kind": "oval", "box": [0.1, 0.1, 0.8, 0.8], "invert": true}], "settings": {"exposure": -0.4}}
]
```

**Ready layers need no `areas`.** A `preview` that does not go on from a draft
finds what the photo shows and lists it: `sky`, `all but sky`, `person` (or `person 1`,
`person 2`, from left to right), `face` or `faces`, `skin`, `hair`, `subject`,
and `background`, each with how much of the photo it covers and where. Name one
to use it: `{"name": "sky", "settings": {"exposure": -0.5}}`. One you do not
name changes nothing and is not saved.

A photo can have any number of layers. They are drawn in order, after the
settings for the whole photo and before straighten and crop. `settings` takes
every slider except straighten, under its JSON name (`blackPoint`,
`noiseReduction`), and `amount` is the layer's strength in percent.

Like settings, layers build on the last edit. A name that exists changes that
layer, and only in what you give; `areas` replaces all of its areas. A new name
adds a layer on top. `{"name": "sky", "remove": true}` removes one.

| `kind` | Covers | Fields |
| --- | --- | --- |
| `linear` | A gradient: full strength at the first point, none at the second | `points` |
| `oval` | An ellipse. Its outer half fades out; `feather` (50) makes that more or less | `box`, `angle`, `feather` |
| `polygon` | An outline | `points` |
| `brush` | A stroke through the points | `points`, `size` |
| `color` | Everything the color of the points | `points`, `tolerance` (25) |
| `brightness` | A range of brightness | `from`, `to` |
| `object` | Any object: name a point on it, or a box around it. More `points`, and `exclude`, refine it. macOS 27 | `points`, `exclude`, `box` |
| `subject`, `person` | What stands out, or people. `points` choose which | `points` |
| `face`, `eyes`, `lips` | Those of every face, or of the faces at `points`. `face` is a soft oval | `points` |
| `sky`, `skin`, `hair`, `teeth`, `glasses` | What the camera marked, in HEIC and Apple ProRAW files. A photo with a sky usually carries it, and portraits carry the others | |
| `depth` | A range from far (0) to near (1), in portraits | `from`, `to` |

- Positions are fractions of the whole photo from its top left, before
  straighten and crop: `[x, y]`, or `[x, y, width, height]` for a box.
  `preview --uncropped` shows the photo that way.
- Several areas in one layer combine in order: `"combine"` is `add`,
  `subtract`, or `intersect`. `"invert": true` takes everything else, and
  `feather` (0 to 100) softens an edge.
- `preview --highlight NAME` shows in red what a layer covers, or a ready layer
  you have not used yet, and prints how much of the whole photo that is.
  `--json` adds the layer's areas.
  Look before you trust an area PhotoCTL found.
- PhotoCTL finds an area once and stores it with the edit. It does not move
  when other settings change.
- Areas are found on this Mac. The first use of `object` lets macOS download
  Apple's model for it, about 55 MB.

### `mark`

```bash
photoctl mark best 42 43
photoctl mark delete 44
photoctl mark delete 44 --undo
```

Puts up to 100 photos in an album, which it makes when there is none, and `--undo`
takes them out. There are three, and it fills no other: `delete` is To Delete, `best`
is Best Photos, and `retouch` is To Retouch, for photos with something in them that
only a retouching app can remove. An album of that name you made yourself is used
too, so `--undo` can take out a photo you put there. It deletes nothing: open the album in Photos, on any
of your devices, and decide there. `delete` leaves favorites alone. All need
`photoctl edit on`.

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

Only [`edit`](#edit), which keeps the original, and [`mark`](#mark), which fills an
album. PhotoCTL never deletes a photo. `delete`, `favorite`, `import`, `add`,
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
photoctl export 42 --out /tmp/photoctl-export --json
photoctl match /tmp/IMG_1234.HEIC --json
```
