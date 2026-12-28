# Capability matrix

What PhotoCTL can do, where, and what each feature needs. `photoctl
capabilities --json` reports the same thing for the Mac it runs on,
under `features`, `metadata`, and `permissions`.

Two permissions exist, both held by **PhotoCTL Capability Host** and
never by Terminal, Python, or an AI app:

- **Photos**: library access, granted once at onboarding.
- **Automation → Photos**: Apple Events to the Photos app. Only
  `selection` needs it. Onboarding offers it; `photoctl permissions automation`
  can request it later.

## Reads and files

| Feature | CLI | MCP | Needs | Notes |
| --- | --- | --- | --- | --- |
| Albums, folders, counts | `albums`, `folders`, `stats` | `photoctl_albums`, `photoctl_folders`, `photoctl_stats` | Photos | |
| One asset | `show`, `info`, `resources` | `photoctl_show`, `photoctl_info`, `photoctl_resources` | Photos | `info` lists fields this Mac cannot read in `unsupported` |
| Several assets at once | `lookup` | `photoctl_lookup` | Photos | Up to 50, in input order, duplicates marked |
| Browse and search | `recent`, `search`, `favorites` | `photoctl_recent`, `photoctl_search`, `photoctl_favorites` | Photos | |
| Page through all matches | `--cursor` | `cursor` (the default) | Photos | Pages to the end of the library |
| See an asset | `preview` (a file) | `photoctl_preview` (an image block) | Photos | A derived JPEG, never the original |
| Copy files out | `export` | `photoctl_export` | Photos | New files only; see below |
| Is this file in the library? | `match` | `photoctl_match` | Photos | Reads the file, never imports it |
| Duplicate groups | `duplicates` | `photoctl_duplicates` | Photos | `exact` needs `--verify` |
| Photos app selection | `selection` | `photoctl_selection` | Photos and Automation | Photos must be open |
| Agent guide and prompts | — | guide resource and prompts | none | Static instructions |
| `photos` skill | — | `skills/list` and `skill://photos/SKILL.md` | none | Clients on MCP 2026-07-28 |
| Long calls as tasks | — | `tasks/get`, `tasks/cancel` | none | Clients with the MCP Tasks extension |
| Uploads and downloads | — | `photoctl_match`, `photoctl_export` | Photos | Clients with the draft MCP Files extension |
| Capability report and asset templates | — | resources | Photos for asset records and previews | Uses the host |

`export` writes new files into a folder: any folder in Terminal, and only
folders you allowed with `photoctl mcp export-folders` over MCP. The client
creates each file and hands the host the open file, so the host needs
no folder access; nothing is ever replaced and the library never
changes. iCloud downloads, for `export`, `preview`, `duplicates
--verify`, `match`, and Vision, happen only with `--icloud` / `icloud: true`.

## Metadata

| Field | Where it comes from | Needs | Filter or sort |
| --- | --- | --- | --- |
| Date taken, modified | PhotoKit | any macOS 14+ | `--since`, `--until`, `--days`; `--sort date`, `--sort modified` |
| Date added (import date) | PhotoKit `addedDate` | macOS 26 | `--added-since`, `--added-until`; `--sort added` |
| Caption | PhotoKit `extendedMetadata` | macOS 27 | matched by `search TEXT` |
| Keywords | PhotoKit `extendedMetadata` | macOS 27 | `--keyword`; matched by `search TEXT` |
| Rating | PhotoKit `rating` | macOS 27 | shown in `info` |
| Text in the image | Vision, on this Mac | any | `--text-in-image` |
| Image labels | Vision classifier, on this Mac | any | `--label` |
| Location, type, subtype, favorite, hidden, bursts, resources | PhotoKit | any | existing filters |

The host checks whether PhotoKit can sort and filter by date added.
`capabilities` reports the result as `metadata.addedDate.sortable` and `.filterable`. Where a field
is missing on an older Mac, the command that needs it fails with
`unsupported`; it never answers as if nothing matched.

Vision is not Photos' own index. It reads the image at up to 1,600
pixels, at most 100 images per call, and counts images it could not
read in `coverage.unreadable` (or in the stderr notice, without a cursor). With optimized storage, some images may lack a local copy large enough
for Vision. Those images require `--icloud`.

## Not available

| Metadata | Why |
| --- | --- |
| Named people and faces | Not in public PhotoKit |
| Photos' own recognized text | Not in public PhotoKit |
| Photos' own scene and object labels | Not in public PhotoKit |
| Aesthetic and quality scores | Not in public PhotoKit |
| Photos' duplicate fingerprints | Not in public PhotoKit; `duplicates` uses capture time, size, and SHA-256 instead |
| Libraries other than the System Photo Library | PhotoKit reads only that one |

Some of this metadata lives in the Photos database on disk. Reading it
would need Full Disk Access and a reader for a private database format
that changes between macOS releases, so PhotoCTL doesn't: it never opens
`Photos.sqlite` and never asks for Full Disk Access. See
[permissions](permissions.md) for what it does need.

## Library writes

After `photoctl edit on`, `edit` saves an edit of a photo that can be undone, and
`mark` fills the album To Delete, Best Photos, or To Retouch. PhotoCTL does not
change any other album, or titles, captions, keywords, favorites or dates,
import files, or delete.
