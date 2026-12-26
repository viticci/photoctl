#!/usr/bin/env python3
"""Exercise every PhotoCTL feature against the installed CLI, read-only.

This is the end-to-end counterpart to the unit suite. The unit tests
prove the client validates and forwards correctly against a fake host;
this script proves the real signed Capability Host answers every command
and flag on a real Photos library. It never writes to Photos: every verb
it runs is in the read-only scope, and it refuses to run a write verb
even if one is added to a case by mistake.

Usage:
    python3 scripts/feature_matrix.py [--bin PATH] [--only TEXT] [--json OUT]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from photoctl.capability_policy import WRITE_VERBS  # noqa: E402

DEFAULT_TIMEOUT = 180.0
# How many of the newest assets discovery reads to characterise the library.
DISCOVERY_WINDOW = 25


@dataclass
class Case:
    group: str
    name: str
    argv: list[str]
    expect_exit: int = 0
    keys: tuple[str, ...] = ()
    contains: tuple[str, ...] = ()
    error_code: str | None = None
    json_out: bool = True
    is_list: bool = False
    # A refusal's message must name each of these: the code alone does not
    # tell the caller how to get past it.
    message_contains: tuple[str, ...] = ()


@dataclass
class Outcome:
    case: Case
    passed: bool
    detail: str
    seconds: float = 0.0


@dataclass
class Targets:
    """Real ids and titles the cases aim at, found once per run."""

    asset_id: str
    album_title: str
    folder_title: str | None = None
    local_identifier: str | None = None
    cloud_identifier: str | None = None
    # The newest asset whose image data is on this Mac. `preview` renders
    # from local data only, so it needs this rather than the newest asset.
    preview_id: str | None = None
    # The newest asset whose original is only in iCloud, if there is one.
    cloud_only_id: str | None = None
    # The newest video on this Mac. A video has no image data of its own,
    # so its preview takes a different path from a photo's.
    video_preview_id: str | None = None
    # A title more than one user album carries, and those albums' ids.
    # `search <title>` has to merge them; `search --album <title>` refuses.
    shared_album_title: str | None = None
    shared_album_ids: tuple[str, ...] = ()


def cases(
    asset_id: str,
    album_title: str,
    folder_title: str | None,
    local_identifier: str | None = None,
    cloud_identifier: str | None = None,
) -> list[Case]:
    """Every documented command and flag, with a real id to aim at."""
    out: list[Case] = []

    def add(group, name, argv, **kw):
        out.append(Case(group=group, name=name, argv=argv, **kw))

    # --- local commands: no Photos access needed --------------------------
    add("local", "version", ["version"], json_out=False, contains=("photoctl ",))
    add("local", "--version", ["--version"], json_out=False, contains=("photoctl ",))
    add("local", "splash", ["splash", "--json"], keys=("rendered",))
    add("local", "splash human", ["splash"], json_out=False, contains=("PhotoCTL",))
    add("local", "help", ["help"], json_out=False, contains=("photoctl",))
    add("local", "--help", ["--help"], json_out=False, contains=("Commands",))
    add(
        "local",
        "capabilities",
        ["capabilities", "--json"],
        keys=("commands", "writes", "protocolVersion"),
    )
    add("local", "doctor", ["doctor", "--json"], keys=("ok", "access", "capabilityHost"))
    add(
        "local",
        "doctor --for-agent",
        ["doctor", "--for-agent", "--json"],
        keys=("ok", "access", "library", "commandScope"),
    )
    add("local", "permissions status", ["permissions", "status", "--json"], keys=("photos",))
    for shell in ("zsh", "bash", "fish"):
        add(
            "local",
            f"completion {shell}",
            ["completion", shell],
            json_out=False,
            contains=("photoctl",),
        )
    add("local", "mcp tools", ["mcp", "tools", "--json"], keys=("tools",))
    add("local", "mcp status", ["mcp", "status", "--json"], keys=("clients",))
    add("local", "mcp config", ["mcp", "config"], json_out=False, contains=("photoctl",))
    add("local", "mcp doctor", ["mcp", "doctor", "--json"], keys=("clients",))

    # --- catalog ----------------------------------------------------------
    add("catalog", "stats", ["stats", "--json"], keys=("photos", "videos"))
    add("catalog", "albums", ["albums", "--json"], keys=("albums", "count"))
    for kind in ("user", "smart", "shared", "all"):
        add("catalog", f"albums --kind {kind}", ["albums", "--json", "--kind", kind], keys=("albums",))
    add("catalog", "albums --type user", ["albums", "--json", "--type", "user"], keys=("albums",))
    add("catalog", "albums --limit 3", ["albums", "--json", "--limit", "3"], keys=("albums",))
    add("catalog", "folders", ["folders", "--json"], keys=("folders", "count"))
    add("catalog", "folders --limit 2", ["folders", "--json", "--limit", "2"], keys=("folders",))
    if folder_title:
        add(
            "catalog",
            "folders <title>",
            ["folders", folder_title, "--json"],
            keys=("folders",),
        )
        add(
            "catalog",
            "folders --name",
            ["folders", "--name", folder_title, "--json"],
            keys=("folders",),
        )

    # --- asset listing ----------------------------------------------------
    add("assets", "recent", ["recent", "--json"], keys=("id", "localIdentifier", "mediaType"), is_list=True)
    add("assets", "recent --limit 3", ["recent", "--json", "--limit", "3"], keys=("id", "localIdentifier", "mediaType"), is_list=True)
    add(
        "assets",
        "recent --offset 5",
        ["recent", "--json", "--limit", "3", "--offset", "5"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )
    for media in ("photo", "image", "video", "audio", "all"):
        add(
            "assets",
            f"recent --type {media}",
            ["recent", "--json", "--limit", "3", "--type", media],
            keys=("id", "localIdentifier", "mediaType"), is_list=True,
        )
    for sort in ("date", "modified", "added"):
        add(
            "assets",
            f"recent --sort {sort}",
            ["recent", "--json", "--limit", "3", "--sort", sort],
            keys=("id", "localIdentifier", "mediaType"), is_list=True,
        )
    for flag in ("--favorite", "--no-favorite", "--hidden", "--in-cloud", "--local"):
        add(
            "assets",
            f"recent {flag}",
            ["recent", "--json", "--limit", "3", flag],
            keys=("id", "localIdentifier", "mediaType"), is_list=True,
        )
    # `--limit=3` is `--limit 3`. The host refused the attached spelling
    # after the client had accepted it.
    add(
        "assets",
        "recent --limit=3",
        ["recent", "--json", "--limit=3"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )
    add("assets", "recent --days 30", ["recent", "--json", "--limit", "3", "--days", "30"], keys=("id", "localIdentifier", "mediaType"), is_list=True)
    add(
        "assets",
        "recent --since/--until",
        ["recent", "--json", "--limit", "3", "--since", "2024-01-01", "--until", "2024-12-31"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )
    add("assets", "favorites", ["favorites", "--json", "--limit", "3"], keys=("id", "localIdentifier", "mediaType"), is_list=True)
    add(
        "assets",
        "favorites --type photo",
        ["favorites", "--json", "--limit", "3", "--type", "photo"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )

    # --- search -----------------------------------------------------------
    add("search", "search <text>", ["search", "IMG", "--json", "--limit", "3"], keys=("id", "localIdentifier", "mediaType"), is_list=True)
    add(
        "search",
        "search --album",
        ["search", "--album", album_title, "--json", "--limit", "3"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )
    add(
        "search",
        "search --near",
        ["search", "--near", "45.4642,9.1900", "--radius-km", "25", "--json", "--limit", "3"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )
    add(
        "search",
        "search --near southern",
        ["search", "--near", "-33.8688,151.2093", "--radius-km", "50", "--json", "--limit", "3"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )
    for subtype in (
        "screenshot",
        "live",
        "hdr",
        "panorama",
        "depth",
        "slo-mo",
        "timelapse",
        "cinematic",
        "raw",
        "spatial",
    ):
        add(
            "search",
            f"search --subtype {subtype}",
            ["search", "--json", "--limit", "3", "--subtype", subtype],
            keys=("id", "localIdentifier", "mediaType"), is_list=True,
        )

    # A browse defers the stable id and the cloud identifier until a row
    # survives its filters, so text search must resolve both by lookup.
    # These cases prove the shape of the answer only. `agreement_cases`
    # below proves the answer itself.
    add(
        "search",
        "search by numeric id",
        ["search", asset_id, "--json", "--limit", "3"],
        keys=("id", "localIdentifier", "mediaType"), is_list=True,
    )
    if local_identifier:
        add(
            "search",
            "search by localIdentifier",
            ["search", local_identifier, "--json", "--limit", "3"],
            keys=("id", "localIdentifier", "mediaType"), is_list=True,
        )
    if cloud_identifier:
        add(
            "search",
            "search by cloudIdentifier",
            ["search", cloud_identifier, "--json", "--limit", "3"],
            keys=("id", "localIdentifier", "mediaType"), is_list=True,
        )

    # --- one asset --------------------------------------------------------
    add("one", "show", ["show", asset_id, "--json"], keys=("asset", "albums"))
    add(
        "one",
        "info",
        ["info", asset_id, "--json"],
        keys=("id", "resources", "albums", "playbackStyle"),
    )
    add("one", "resources", ["resources", asset_id, "--json"], keys=("resources", "count", "id"))
    if local_identifier:
        add(
            "one",
            "show by localIdentifier",
            ["show", local_identifier, "--json"],
            keys=("asset",),
        )
    if cloud_identifier:
        add(
            "one",
            "show by cloudIdentifier",
            ["show", cloud_identifier, "--json"],
            keys=("asset",),
        )

    # --- several assets, pages, and duplicates -------------------------------
    add("one", "lookup", ["lookup", asset_id, asset_id, "--json"], keys=("items", "found", "missing", "duplicates"))
    page_keys = ("items", "count", "coverage")
    add("paging", "recent --cursor start", ["recent", "--json", "--cursor", "start", "--limit", "3"], keys=page_keys)
    add("paging", "search --cursor start", ["search", "IMG", "--json", "--cursor", "start", "--limit", "3"], keys=page_keys)
    add("paging", "favorites --cursor start", ["favorites", "--json", "--cursor", "start", "--limit", "3"], keys=page_keys)
    add(
        "paging",
        "recent --added-since",
        ["recent", "--json", "--cursor", "start", "--sort", "added", "--added-since", "2020-01-01", "--limit", "3"],
        keys=page_keys,
    )
    add(
        "paging",
        "search --keyword",
        ["search", "--keyword", "photoctl-matrix-no-such-keyword", "--json", "--cursor", "start", "--limit", "3"],
        keys=page_keys,
    )
    add(
        "paging",
        "search --text-in-image",
        ["search", "--subtype", "screenshot", "--text-in-image", "e", "--json", "--cursor", "start", "--limit", "3"],
        keys=page_keys,
    )
    add(
        "paging",
        "search --label",
        ["search", "--label", "document", "--json", "--cursor", "start", "--limit", "3"],
        keys=page_keys,
    )
    add("catalog", "duplicates", ["duplicates", "--json", "--limit", "3"], keys=("groups", "totalGroups", "scanned", "complete"))

    # --- refusals ---------------------------------------------------------
    add("refuse", "unknown command", ["teleport"], expect_exit=2, error_code="unknown_command")
    add(
        "refuse",
        "cursor with offset",
        ["recent", "--cursor", "start", "--offset", "3", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add("refuse", "damaged cursor", ["recent", "--cursor", "garbage", "--json"], expect_exit=2, error_code="invalid_cursor")
    add("local", "bare invocation shows the splash", [], json_out=False, contains=("PhotoCTL",))
    for verb in sorted(WRITE_VERBS)[:6]:
        add(
            "refuse",
            f"write verb {verb}",
            [verb, "1", "--json"],
            expect_exit=1,
            error_code="read_only",
        )
    add(
        "refuse",
        "limit above the cap",
        ["recent", "--json", "--limit", "99999"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "offset above the cap",
        ["recent", "--json", "--offset", "9999"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "impossible latitude",
        ["search", "--near=91,0", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "album and album-id together",
        ["search", "--album", "x", "--album-id", "1", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    # The host parses the argv a second time, so a mistake it catches has
    # to exit the same 2 as one the client catches.
    add(
        "refuse",
        "bad flag value is not an unknown command",
        ["recent", "--type", "bogus", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "host-caught bad identifier",
        ["show", "-1", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "host-caught folder selectors",
        ["folders", "--id", "1", "--name", "X", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "--since after --until",
        ["recent", "--json", "--since", "2025-01-01", "--until", "2024-01-01"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "--radius-km without --near",
        ["search", "IMG", "--radius-km", "1", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add(
        "refuse",
        "unknown flag with an attached value",
        ["recent", "--bogus=1", "--json"],
        expect_exit=2,
        error_code="invalid_argument",
    )
    add("refuse", "unknown help topic", ["help", "bogus"], expect_exit=2, error_code="unknown_command")
    add(
        "refuse",
        "unknown album",
        ["search", "--album", "ZZ_NO_SUCH_ALBUM_ZZ", "--json"],
        expect_exit=1,
        error_code="not_found",
    )
    add(
        "refuse",
        "unknown asset id",
        ["show", "99999999", "--json"],
        expect_exit=1,
        error_code="not_found",
    )
    return out


def run_case(binary: str, case: Case, timeout: float) -> Outcome:
    if case.argv and case.argv[0] in WRITE_VERBS and case.expect_exit == 0:
        return Outcome(case, False, "refused to run a write verb")
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            [binary, *case.argv], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return Outcome(case, False, f"timeout after {timeout:.0f}s", timeout)
    seconds = time.perf_counter() - started
    if completed.returncode != case.expect_exit:
        detail = (completed.stderr or completed.stdout).strip().replace("\n", " ")[:160]
        return Outcome(
            case, False, f"exit {completed.returncode} (want {case.expect_exit}) {detail}", seconds
        )

    if case.expect_exit != 0:
        # An error goes out as one JSON object on stderr, with stdout empty.
        if completed.stdout.strip():
            return Outcome(case, False, "an error must leave stdout empty", seconds)
        try:
            payload = json.loads(completed.stderr)
        except ValueError:
            return Outcome(case, False, "error was not a JSON object on stderr", seconds)
        if case.error_code and payload.get("code") != case.error_code:
            return Outcome(
                case, False, f"code {payload.get('code')} (want {case.error_code})", seconds
            )
        message = str(payload.get("message") or "")
        for needle in case.message_contains:
            if needle not in message:
                return Outcome(case, False, f"message does not name {needle!r}: {message[:120]}", seconds)
        return Outcome(case, True, payload.get("code", "error"), seconds)

    for needle in case.contains:
        if needle not in completed.stdout:
            return Outcome(case, False, f"missing {needle!r} in output", seconds)
    if case.json_out:
        try:
            payload = json.loads(completed.stdout)
        except ValueError:
            return Outcome(case, False, "stdout was not JSON", seconds)
        if case.is_list:
            if not isinstance(payload, list):
                return Outcome(case, False, f"want a JSON array, got {type(payload).__name__}", seconds)
            for row in payload:
                missing = [key for key in case.keys if key not in row]
                if missing:
                    return Outcome(case, False, f"row missing keys {missing}", seconds)
            return Outcome(case, True, f"{len(payload)} rows", seconds)
        if not isinstance(payload, dict):
            return Outcome(case, False, f"want a JSON object, got {type(payload).__name__}", seconds)
        missing = [key for key in case.keys if key not in payload]
        if missing:
            return Outcome(case, False, f"missing keys {missing}", seconds)
    return Outcome(case, True, f"{len(completed.stdout)} bytes", seconds)


def probe(binary: str, argv: list[str], timeout: float = 120.0):
    completed = subprocess.run(
        [binary, *argv], capture_output=True, text=True, timeout=timeout
    )
    if completed.returncode != 0:
        return None
    try:
        return json.loads(completed.stdout)
    except ValueError:
        return None


def discover(binary: str) -> Targets:
    """Find real assets, an album and a folder, so the cases aim at something.

    The newest asset is whatever synced last, which is often a photo taken
    on another device that Photos has not downloaded yet. Every other case
    reads metadata and does not care. `preview` does: it renders from the
    image data held on this Mac and refuses, by design, when the original
    is only in iCloud. So it gets its own target, the newest asset the
    library reports as locally available, and the refusal is covered by a
    case of its own instead of arriving as a surprise.
    """
    asset_id = "1"
    local_identifier = None
    cloud_identifier = None
    cloud_only_id = None
    recent = probe(binary, ["recent", "--json", "--limit", str(DISCOVERY_WINDOW)])
    if isinstance(recent, list) and recent:
        first = recent[0]
        asset_id = str(first.get("id", 1))
        local_identifier = first.get("localIdentifier")
        cloud_identifier = first.get("cloudIdentifier")
        # A photo: a video that is not on this Mac can still show a frame
        # Photos keeps locally, so its preview need not refuse.
        for row in recent:
            if row.get("locallyAvailable") is False and row.get("mediaType") == "photo":
                cloud_only_id = str(row.get("id"))
                break

    # `--local` keeps only assets with `locallyAvailable: true`, and the
    # host stops at the first match, so this stays cheap on a big library.
    preview_id = None
    available = probe(binary, ["recent", "--json", "--limit", "1", "--local"])
    if isinstance(available, list) and available:
        preview_id = str(available[0].get("id"))

    # A video has no image data to render, so its preview takes a path of
    # its own, and that path needs a video whose file is on this Mac.
    video_preview_id = None
    video = probe(binary, ["recent", "--json", "--limit", "1", "--type", "video", "--local"])
    if isinstance(video, list) and video:
        video_preview_id = str(video[0].get("id"))

    # The `--album` cases need a title no other album carries, or `--album`
    # refuses it as ambiguous, and at most 500 assets, or the agreement
    # check compares part of the album with part of another answer. A title
    # several albums share is kept apart for the check that `search` merges
    # them, and the one with the most assets gives that check the most to do.
    album_title = "Favorites"
    shared_album_title = None
    shared_album_ids: tuple[str, ...] = ()
    albums = probe(binary, ["albums", "--json", "--kind", "user", "--limit", "1000"])
    if isinstance(albums, dict) and albums.get("albums"):
        rows = [row for row in albums["albums"] if row.get("title")]
        counts = Counter(row["title"] for row in rows)
        unique = [row for row in rows if counts[row["title"]] == 1]
        sized = [row for row in unique if 2 <= (row.get("assetCount") or 0) <= 500]
        chosen = sized or unique or rows
        if chosen:
            album_title = chosen[0]["title"]
        shared = [title for title, count in counts.items() if count > 1]
        if shared:

            def size(title: str) -> int:
                return sum(row.get("assetCount") or 0 for row in rows if row["title"] == title)

            shared_album_title = max(shared, key=size)
            shared_album_ids = tuple(
                str(row["id"])
                for row in rows
                if row["title"] == shared_album_title and row.get("id") is not None
            )

    folder_title = None
    folders = probe(binary, ["folders", "--json", "--limit", "5"])
    if isinstance(folders, dict) and folders.get("folders"):
        folder_title = folders["folders"][0].get("title")
    return Targets(
        asset_id=asset_id,
        album_title=album_title,
        folder_title=folder_title,
        local_identifier=local_identifier,
        cloud_identifier=cloud_identifier,
        preview_id=preview_id,
        cloud_only_id=cloud_only_id,
        video_preview_id=video_preview_id,
        shared_album_title=shared_album_title,
        shared_album_ids=shared_album_ids,
    )


def preview_case(
    binary: str, preview_id: str | None, timeout: float, name: str = "preview --out"
) -> Outcome:
    """`preview` writes a derived JPEG. Prove it writes, outside the library."""
    case = Case(
        "preview",
        name,
        ["preview", preview_id or "<none>", "--out", "<temp>"],
    )
    if preview_id is None:
        # Never report green on a case that did not run: say what is missing.
        return Outcome(
            case,
            False,
            "the library reports no locally available asset to render",
        )
    directory = tempfile.mkdtemp(prefix="photoctl-featurematrix-")
    target = Path(directory) / "preview.jpg"
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            [binary, "preview", preview_id, "--out", str(target), "--image-width", "256", "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        seconds = time.perf_counter() - started
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip().replace("\n", " ")[:160]
            return Outcome(case, False, f"exit {completed.returncode} {detail}", seconds)
        if not target.is_file() or target.stat().st_size == 0:
            return Outcome(case, False, "no JPEG was written", seconds)
        head = target.read_bytes()[:3]
        if head != b"\xff\xd8\xff":
            return Outcome(case, False, f"not a JPEG: {head!r}", seconds)
        return Outcome(case, True, f"{target.stat().st_size} bytes", seconds)
    except subprocess.TimeoutExpired:
        return Outcome(case, False, f"timeout after {timeout:.0f}s", timeout)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def agreement_cases(
    binary: str,
    album_title: str,
    asset_id: str,
    local_identifier: str | None,
    cloud_identifier: str | None,
    timeout: float,
) -> list[Outcome]:
    """Prove what `search` returns, not just that it returns the right shape.

    Every `Case` above checks keys and exit codes. `search <album title>`
    returned an empty list for months while all of them passed, and
    `search <numeric id>` returned other assets entirely. A check that
    compares one command's answer with another's is what catches that.
    """
    outcomes: list[Outcome] = []

    def record(name: str, argv: list[str], passed: bool, detail: str, seconds: float) -> None:
        outcomes.append(Outcome(Case("agreement", name, argv), passed, detail, seconds))

    def timed(argv: list[str]):
        started = time.perf_counter()
        result = probe(binary, argv, timeout=timeout)
        return result, time.perf_counter() - started

    # The album's own assets must be findable by its title. This is the
    # reproduction from the deep test report, finding 1.
    scoped_argv = ["search", "--album", album_title, "--json", "--limit", "500"]
    scoped, scoped_seconds = timed(scoped_argv)
    text_argv = ["search", album_title, "--json", "--limit", "500"]
    by_title, seconds = timed(text_argv)
    if not isinstance(scoped, list):
        record("album title agrees with --album", scoped_argv, False,
               f"--album {album_title!r} did not answer", scoped_seconds)
    elif not scoped:
        record("album title agrees with --album", text_argv, True,
               f"skipped: --album {album_title!r} is empty", seconds)
    elif not isinstance(by_title, list):
        record("album title agrees with --album", text_argv, False, "no JSON list", seconds)
    else:
        missing = {row["id"] for row in scoped} - {row["id"] for row in by_title}
        record(
            "album title agrees with --album",
            text_argv,
            not missing,
            f"{len(by_title)} rows, {len(scoped)} in the album"
            + (f", {len(missing)} of them missing" if missing else ""),
            seconds,
        )

    # A numeric id names one asset, the way `show` reads it. Finding 3.
    argv = ["search", asset_id, "--json", "--limit", "500"]
    rows, seconds = timed(argv)
    found = isinstance(rows, list) and any(str(row["id"]) == asset_id for row in rows)
    record("numeric id finds that asset", argv, found,
           f"id {asset_id} " + ("found" if found else "not in the answer"), seconds)

    if local_identifier:
        argv = ["search", local_identifier, "--json", "--limit", "500"]
        rows, seconds = timed(argv)
        ok = isinstance(rows, list) and any(
            row["localIdentifier"] == local_identifier for row in rows
        )
        record("localIdentifier finds that asset", argv, ok,
               "found" if ok else "not in the answer", seconds)

        # Part of a UUID must match nothing. It used to match a handful of
        # unrelated assets, and comparing identifiers is what made a search
        # pay a PhotoKit round trip for every asset it scanned.
        fragment = local_identifier.split("-")[0]
        argv = ["search", fragment, "--json", "--limit", "500"]
        rows, seconds = timed(argv)
        ok = isinstance(rows, list) and not any(
            row["localIdentifier"] == local_identifier for row in rows
        )
        record("identifier fragment matches nothing", argv, ok,
               "no substring hits" if ok else "matched on an identifier substring", seconds)

    if cloud_identifier:
        argv = ["search", cloud_identifier, "--json", "--limit", "500"]
        rows, seconds = timed(argv)
        ok = isinstance(rows, list) and any(
            row.get("cloudIdentifier") == cloud_identifier for row in rows
        )
        record("cloudIdentifier finds that asset", argv, ok,
               "found" if ok else "not in the answer", seconds)

    return outcomes


def _instant(value: object) -> datetime | None:
    """A row's ISO 8601 date, or None when it has none."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def newest_first(rows: list[dict], key: str) -> str | None:
    """None when `rows` run newest first by `key`, else where they stop.

    Rows without that date go last, the way PhotoCTL sorts them.
    """
    previous = None
    undated = False
    for position, row in enumerate(rows):
        instant = _instant(row.get(key))
        if instant is None:
            undated = True
            continue
        if undated:
            return f"row {position} has a {key} but follows an undated row"
        if previous is not None and instant > previous:
            return f"row {position} is newer than the row before it"
        previous = instant
    return None


def merge_misses(page: list[dict], album_rows: list[dict]) -> list:
    """Ids of album assets that belong on `page` and are not there.

    `search <title>` puts the assets of every album whose title matches
    ahead of filename matches, merged newest first. So an asset of those
    albums that is newer than the page's last row belongs on the page,
    whichever album holds it. An album the check does not know about can
    only push rows off the page, never pull older ones on, so knowing some
    of the matching albums is enough.
    """
    on_page = {row["id"] for row in page}
    last = _instant(page[-1].get("creationDate")) if page else None
    missing: dict = {}
    for row in album_rows:
        instant = _instant(row.get("creationDate"))
        if instant is None or row["id"] in on_page:
            continue
        # An undated last row ranks behind every dated one.
        if last is None or instant > last:
            missing[row["id"]] = None
    return list(missing)


def order_cases(
    binary: str,
    shared_title: str | None,
    shared_ids: tuple[str, ...],
    timeout: float,
) -> list[Outcome]:
    """Prove the order rows come back in, and that pages add up.

    A page is a slice of one ordered answer: page two starts where page
    one stopped. A search that re-sorted what it had found repeated some
    rows across pages and skipped others, and every shape check passed.
    """
    outcomes: list[Outcome] = []

    def record(name: str, argv: list[str], passed: bool, detail: str, seconds: float) -> None:
        outcomes.append(Outcome(Case("agreement", name, argv), passed, detail, seconds))

    def timed(argv: list[str]):
        started = time.perf_counter()
        result = probe(binary, argv, timeout=timeout)
        return result, time.perf_counter() - started

    def ids(rows: list[dict]) -> list:
        return [row["id"] for row in rows]

    attached, _ = timed(["recent", "--json", "--limit=5"])
    argv = ["recent", "--json", "--limit", "5"]
    separate, seconds = timed(argv)
    ok = isinstance(attached, list) and isinstance(separate, list) and ids(attached) == ids(separate)
    record("--limit=5 is --limit 5", argv, ok, "same rows" if ok else "different rows", seconds)

    pageable = [("recent", ["recent", "--json"]), ("search IMG", ["search", "IMG", "--json"])]
    if shared_title:
        pageable.append((f"search {shared_title!r}", ["search", shared_title, "--json"]))
    for label, base in pageable:
        whole, _ = timed([*base, "--limit", "10"])
        first, _ = timed([*base, "--limit", "5"])
        argv = [*base, "--limit", "5", "--offset", "5"]
        second, seconds = timed(argv)
        if not all(isinstance(part, list) for part in (whole, first, second)):
            record(f"{label} pages add up", argv, False, "no JSON list", seconds)
            continue
        ok = ids(first) + ids(second) == ids(whole)
        detail = f"{len(whole)} rows" if ok else f"{ids(first)} + {ids(second)} != {ids(whole)}"
        record(f"{label} pages add up", argv, ok, detail, seconds)

    # `added` used to be a second name for `modified`. It is the date an
    # asset joined the library now (macOS 26), and orders by it.
    for sort, key in (("date", "creationDate"), ("modified", "modificationDate"), ("added", "addedDate")):
        argv = ["recent", "--json", "--limit", "25", "--sort", sort]
        rows, seconds = timed(argv)
        problem = newest_first(rows, key) if isinstance(rows, list) else "no JSON list"
        detail = problem or f"{len(rows)} rows in order"
        record(f"--sort {sort} is newest {key} first", argv, problem is None, detail, seconds)

    # A cursor page continues exactly where the page before it ended.
    whole, _ = timed(["recent", "--json", "--limit", "10"])
    first, _ = timed(["recent", "--json", "--limit", "5", "--cursor", "start"])
    following = first.get("nextCursor") if isinstance(first, dict) else None
    argv = ["recent", "--json", "--limit", "5", "--cursor", str(following)]
    second, seconds = timed(argv) if following else (None, 0.0)
    ok = (
        isinstance(whole, list)
        and isinstance(first, dict)
        and isinstance(second, dict)
        and ids(first["items"]) + ids(second["items"]) == ids(whole)
    )
    record("cursor pages add up to the offset page", argv, ok, "same rows" if ok else "different rows", seconds)

    # Several albums can share a title. Reading the first one until the
    # page was full returned its oldest photos while another album of the
    # same name held last month's.
    if shared_title and shared_ids:
        argv = ["search", shared_title, "--json", "--limit", "20"]
        page, seconds = timed(argv)
        name = "albums that share a title merge newest first"
        album_rows: list[dict] = []
        silent = []
        for album_id in shared_ids:
            rows, _ = timed(["search", "--album-id", album_id, "--json", "--limit", "20"])
            if isinstance(rows, list):
                album_rows.extend(rows)
            else:
                silent.append(album_id)
        if not isinstance(page, list):
            record(name, argv, False, "no JSON list", seconds)
        elif silent:
            record(name, argv, False, f"--album-id {silent[0]} did not answer", seconds)
        else:
            missing = merge_misses(page, album_rows)
            detail = f"{len(shared_ids)} albums, {len(page)} rows"
            if missing:
                detail += f", {len(missing)} newer assets missing, first {missing[0]}"
            record(name, argv, not missing, detail, seconds)

    return outcomes


def launcher_case(binary: str, timeout: float) -> Outcome:
    """The installed command runs the installed code, wherever it starts.

    `python -m` puts the current directory ahead of the rest of the import
    path. Started inside a checkout, the launcher ran the checkout's code,
    and so did this matrix, which then tested the checkout instead of the
    install. A decoy package in the working directory shows which answered.
    """
    argv = ["version"]
    case = Case("install", "launcher ignores the current directory", argv, json_out=False)
    executable = os.path.abspath(shutil.which(binary) or binary)
    directory = tempfile.mkdtemp(prefix="photoctl-featurematrix-")
    try:
        decoy = Path(directory) / "photoctl"
        decoy.mkdir()
        (decoy / "__init__.py").write_text("", encoding="utf-8")
        (decoy / "__main__.py").write_text(
            "print('decoy photoctl')\nraise SystemExit(97)\n", encoding="utf-8"
        )
        started = time.perf_counter()
        completed = subprocess.run(
            [executable, *argv], capture_output=True, text=True, timeout=timeout, cwd=directory
        )
        seconds = time.perf_counter() - started
    except subprocess.TimeoutExpired:
        return Outcome(case, False, f"timeout after {timeout:.0f}s", timeout)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    if "decoy photoctl" in completed.stdout:
        return Outcome(case, False, "ran the photoctl package in the current directory", seconds)
    if completed.returncode != 0:
        return Outcome(case, False, f"exit {completed.returncode}", seconds)
    return Outcome(case, True, completed.stdout.strip()[:40], seconds)


def preview_refusal_case(binary: str, cloud_only_id: str, timeout: float) -> Outcome:
    """An original that is only in iCloud is a documented refusal, not a fault.

    `preview` never reaches the network unless `--icloud` asks it to, so an
    asset Photos has not downloaded has no bytes to render. `docs/commands.md`
    promises the refusal; this pins it. `run_case` checks the envelope, exit 1
    with `preview_unavailable` on stderr and nothing on stdout, and that the
    message names `--icloud`: Photos' own text for this refusal is an error
    number. The one thing it cannot see is that `--out` was left alone.
    """
    directory = tempfile.mkdtemp(prefix="photoctl-featurematrix-")
    target = Path(directory) / "preview.jpg"
    argv = ["preview", cloud_only_id, "--out", str(target), "--image-width", "256", "--json"]
    name = "preview refuses an iCloud-only original"
    try:
        outcome = run_case(
            binary,
            Case(
                "preview",
                name,
                argv,
                expect_exit=1,
                error_code="preview_unavailable",
                message_contains=("--icloud",),
            ),
            timeout,
        )
        if outcome.passed and target.exists():
            detail = "a refused preview must write no file"
            return Outcome(outcome.case, False, detail, outcome.seconds)
        return outcome
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def resolve_binary(explicit: str | None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("PHOTOCTL_BIN")
    if env:
        return env
    home_bin = Path.home() / "bin" / "photoctl"
    if home_bin.exists():
        return str(home_bin)
    found = shutil.which("photoctl")
    if found:
        return found
    raise SystemExit("photoctl not found: pass --bin or set PHOTOCTL_BIN")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live read-only feature matrix")
    parser.add_argument("--bin", help="photoctl binary (default: ~/bin/photoctl)")
    parser.add_argument("--only", help="run only cases whose name contains this text")
    parser.add_argument("--json", dest="json_path", help="write the full report here")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    binary = resolve_binary(args.bin)
    targets = discover(binary)
    print(
        f"asset={targets.asset_id} album={targets.album_title!r} "
        f"folder={targets.folder_title!r} local={targets.local_identifier!r} "
        f"cloud={targets.cloud_identifier!r} preview={targets.preview_id!r} "
        f"cloudOnly={targets.cloud_only_id!r} video={targets.video_preview_id!r} "
        f"shared={targets.shared_album_title!r} x{len(targets.shared_album_ids)}",
        file=sys.stderr,
        flush=True,
    )

    def wanted(name: str) -> bool:
        return not args.only or args.only in name

    selected = [
        case
        for case in cases(
            targets.asset_id,
            targets.album_title,
            targets.folder_title,
            targets.local_identifier,
            targets.cloud_identifier,
        )
        if wanted(case.name)
    ]
    # Report each case as it lands: a scan-heavy search takes tens of
    # seconds, and a run that prints nothing for minutes reads as hung.
    outcomes: list[Outcome] = []
    for case in selected:
        outcome = run_case(binary, case, args.timeout)
        outcomes.append(outcome)
        mark = "ok  " if outcome.passed else "FAIL"
        print(
            f"{mark} [{outcome.case.group}] {outcome.case.name}: "
            f"{outcome.detail} ({outcome.seconds:.2f}s)",
            file=sys.stderr,
            flush=True,
        )

    def record(outcome: Outcome) -> None:
        outcomes.append(outcome)
        mark = "ok  " if outcome.passed else "FAIL"
        print(
            f"{mark} [{outcome.case.group}] {outcome.case.name}: "
            f"{outcome.detail} ({outcome.seconds:.2f}s)",
            file=sys.stderr,
            flush=True,
        )

    if wanted("agreement"):
        for outcome in agreement_cases(
            binary,
            targets.album_title,
            targets.asset_id,
            targets.local_identifier,
            targets.cloud_identifier,
            args.timeout,
        ):
            record(outcome)
        for outcome in order_cases(
            binary,
            targets.shared_album_title,
            targets.shared_album_ids,
            args.timeout,
        ):
            record(outcome)

    if wanted("launcher ignores the current directory"):
        record(launcher_case(binary, args.timeout))

    if wanted("preview --out"):
        record(preview_case(binary, targets.preview_id, args.timeout))
    # Only a library with a video on this Mac has one to render.
    video_name = "preview renders a video without --icloud"
    if targets.video_preview_id and wanted(video_name):
        record(preview_case(binary, targets.video_preview_id, args.timeout, name=video_name))
    # A fully downloaded library has nothing to refuse, so the case is only
    # there when a target for it exists.
    if targets.cloud_only_id and wanted("preview refuses an iCloud-only original"):
        record(preview_refusal_case(binary, targets.cloud_only_id, args.timeout))

    if not outcomes:
        raise SystemExit(f"nothing ran: --only {args.only!r} matches no case this library can test")

    failures = [o for o in outcomes if not o.passed]
    report = {
        "binary": binary,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "asset": targets.asset_id,
        "previewAsset": targets.preview_id,
        "cloudOnlyAsset": targets.cloud_only_id,
        "videoPreviewAsset": targets.video_preview_id,
        "album": targets.album_title,
        "sharedAlbum": targets.shared_album_title,
        "folder": targets.folder_title,
        "total": len(outcomes),
        "failed": len(failures),
        "cases": [
            {
                "group": o.case.group,
                "name": o.case.name,
                "argv": o.case.argv,
                "passed": o.passed,
                "detail": o.detail,
                "seconds": round(o.seconds, 3),
            }
            for o in outcomes
        ],
    }
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n{len(outcomes) - len(failures)}/{len(outcomes)} features passed")
    for outcome in failures:
        print(f"  FAIL {outcome.case.name}: {outcome.detail}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
