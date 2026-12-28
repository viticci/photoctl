# Contributing

PhotoCTL is a Python client and a signed Swift host for Apple Photos.
The repository is [viticci/photoctl](https://github.com/viticci/photoctl).

## Setup

Use Python 3.13+, [uv](https://docs.astral.sh/uv/), and Xcode 27+ with the
macOS 27 SDK, on a Mac new enough to run that Xcode. The result still runs
on macOS 14. Source builds work without an Apple developer account. A
stable signing identity keeps the Photos permission across rebuilds.

```bash
uv sync --frozen
```

See [installation](docs/install.md) to install the CLI and grant Photos access.

## Changes

- Keep PhotoKit in the signed host. Do not read `Photos.sqlite`.
- PhotoKit write APIs belong only in `LivePhotoLibrary+Edit.swift` and
  `LivePhotoLibrary+Mark.swift`, behind `photoctl edit on`. Never change an
  original or delete a photo.
- Record command additions or changes in [product constraints](docs/constraints.md).
- Keep JSON results on stdout and errors with `status`, `code`, and
  `message` on stderr.
- Update relevant docs and [CHANGELOG.md](CHANGELOG.md) when behavior changes.
- Keep `SKILL.md` and `skills/photoctl/SKILL.md` identical. The installer
  does not create agent skill links; see [installation](docs/install.md#ai-apps-and-skills).
- Keep `photoctl/skills/photos/SKILL.md`, the skill the MCP server serves,
  identical to the plugin's `plugins/claude-code/skills/photos/SKILL.md`.
- Use plain language. Describe behavior, requirements, and limits. Leave
  development history, promotional claims, and speculative plans out of
  usage instructions.
- Never commit real Photos contents or identifiers, credentials, or signing
  certificates.

## Checks

Run the same checks as CI:

```bash
uv run ruff check photoctl scripts tests
uv run pytest -q
uv build
swift build --package-path native -c release
swift test --package-path native
for script in install.sh uninstall.sh scripts/*.sh; do sh -n "$script"; done
plutil -lint native/Sources/PhotoCTLCapabilityHost/Info.plist
plutil -lint launchagent/net.macstories.photoctl.capability-host.plist
```

CI also installs and uninstalls under a temporary prefix and checks that
an installed command cannot import a package from its working directory.
CI does not access a Photos library. The optional library tests are separate:

```bash
uv run python scripts/installed_smoke.py
uv run python scripts/feature_matrix.py
uv run python scripts/bench.py --reps 5
```

These scripts do not change Photos. The feature matrix creates temporary
preview files. Both pick their assets and albums from the library they run
against; inspect skipped cases and test new behavior separately when needed.

For host changes, test a development copy before replacing the installed app:

```bash
scripts/dev_host.sh start
uv run python scripts/feature_matrix.py --bin /tmp/photoctl-dev/bin/photoctl
scripts/dev_host.sh stop
```

The copy uses the installed host's signing identity, a separate socket,
and a separate ID index. If it cannot use the existing Photos grant, the
script stops it without requesting another grant.

Include the tests run and any untested behavior in the pull request.

## Build a release

This section is for the maintainer. Release builds are signed with Federico
Viticci's Developer ID (team `4W35M4UN6R`), and the release installer only
accepts apps from that team, so a release built by anyone else fails its own
verification. Use
`--from-source` for your own builds.

The host app bundles a pinned Python runtime for the client. The native host
never runs Python, and nothing needs administrator privileges.

```bash
uv run python scripts/build_distribution.py --output dist/PhotoCTL-<version>-arm64 \
  --identity 'Developer ID Application: Federico Viticci (4W35M4UN6R)'
scripts/notarize_distribution.sh dist/PhotoCTL-<version>-arm64 KEYCHAIN_PROFILE
```

Use `--arch x86_64` for an Intel build and a separate output directory. On
Apple silicon that needs Rosetta: the build runs the bundled Python once, to
compile its standard library and to check that every client module loads.
The build verifies the pinned runtime checksum, rejects unsafe archive paths,
removes the parts of the runtime the client cannot load (pip, Tk, IDLE,
headers), and signs nested binaries before their apps. Notarization submits both apps,
staples their tickets, then builds, signs, notarizes, and checks the disk image.
`--asc` can replace `KEYCHAIN_PROFILE` to use existing App Store Connect CLI
authentication. Neither script publishes a GitHub release.

To publish, attach the disk images to a GitHub release with exactly these
names: `PhotoCTL-arm64.dmg` and, when built, `PhotoCTL-x86_64.dmg`. Mark it as
the latest release, not a pre-release: `./install.sh` without flags downloads
`releases/latest/download/PhotoCTL-<arch>.dmg`.

The hardened host needs both Photos Library and Apple Events entitlements.
The notarization script checks the signed app for both before submitting it.
A notarization ticket alone does not prove Photos access works.

The installer checks the publisher and Gatekeeper before running the bundled
Python or installing files.
It copies the verified payload without download quarantine attributes so the
background host can start without a second Open dialog.

Before publishing, test the quarantined disk image, installer, upgrade,
permission prompts, installed doctor and MCP, and an authenticated remote call.
Verify that an unauthenticated request is rejected and command output contains
no token. Record what was tested, including hardware and any pending checks,
in the GitHub release notes.

A release states its version in six places, and the tests fail until they
agree: `pyproject.toml`, `photoctl/__init__.py`, `uv.lock` (run `uv lock`),
`CFBundleShortVersionString` in the host's `Info.plist`,
`plugins/claude-code/.claude-plugin/plugin.json`, and a `## <version>`
section in `CHANGELOG.md`.
