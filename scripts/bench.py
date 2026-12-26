#!/usr/bin/env python3
"""Measure PhotoCTL command latency against the installed host.

Read-only. Every case below is a command that only reads the Photos
library. The script never writes to Photos and never changes the
install.

Usage
    uv run python scripts/bench.py                  # warm, 5 reps
    uv run python scripts/bench.py --reps 3
    uv run python scripts/bench.py --json out.json
    uv run python scripts/bench.py --cold           # restart host first

Output is a table of min / median / p90 / max wall-clock seconds per
case, plus the JSON payload size the command produced.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_REPS = 5
CASE_TIMEOUT = 120.0

# (group, label, argv-after-photoctl). `{asset}`, `{filename}` and `{album}`
# are filled from the library being measured; see `library_targets`.
CASES: tuple[tuple[str, str, list[str]], ...] = (
    ("client", "version", ["version"]),
    ("client", "splash", ["splash", "--json"]),
    ("client", "completion", ["completion", "zsh"]),
    ("client", "capabilities", ["capabilities", "--json"]),
    ("client", "doctor", ["doctor", "--json"]),
    ("client", "doctor --for-agent", ["doctor", "--for-agent", "--json"]),
    ("catalog", "stats", ["stats", "--json"]),
    ("catalog", "albums (all)", ["albums", "--json"]),
    ("catalog", "albums --kind user", ["albums", "--json", "--kind", "user"]),
    ("catalog", "albums --kind smart", ["albums", "--json", "--kind", "smart"]),
    ("catalog", "albums --kind shared", ["albums", "--json", "--kind", "shared"]),
    ("catalog", "folders", ["folders", "--json"]),
    ("assets", "recent --limit 1", ["recent", "--json", "--limit", "1"]),
    ("assets", "recent --limit 25", ["recent", "--json", "--limit", "25"]),
    ("assets", "recent --limit 100", ["recent", "--json", "--limit", "100"]),
    ("assets", "recent --limit 500", ["recent", "--json", "--limit", "500"]),
    ("assets", "recent --offset 400", ["recent", "--json", "--limit", "25", "--offset", "400"]),
    ("assets", "recent --type video", ["recent", "--json", "--limit", "25", "--type", "video"]),
    ("assets", "recent --days 30", ["recent", "--json", "--limit", "25", "--days", "30"]),
    ("assets", "favorites --limit 25", ["favorites", "--json", "--limit", "25"]),
    ("assets", "favorites --limit 500", ["favorites", "--json", "--limit", "500"]),
    ("search", "search filename hit", ["search", "{filename}", "--json"]),
    ("search", "search filename miss", ["search", "ZZ_NO_SUCH_FILE_ZZ", "--json"]),
    ("search", "search --album", ["search", "--album-id", "{album}", "--json", "--limit", "25"]),
    ("search", "search --near", ["search", "--near", "45.4642,9.1900", "--radius-km", "25", "--json", "--limit", "25"]),
    ("search", "search --subtype live", ["search", "--json", "--subtype", "live", "--limit", "25"]),
    # A subtype with no matches never fills its window, so it walks the whole
    # scan cap. That is the honest worst case for a filtered browse; the
    # `live` case above stops after a few rows and hides it.
    (
        "search",
        "search --subtype spatial",
        ["search", "--json", "--subtype", "spatial", "--limit", "25"],
    ),
    ("one", "show", ["show", "{asset}", "--json"]),
    ("one", "info", ["info", "{asset}", "--json"]),
    ("one", "resources", ["resources", "{asset}", "--json"]),
)


@dataclass
class Result:
    group: str
    label: str
    argv: list[str]
    samples: list[float] = field(default_factory=list)
    returncode: int | None = None
    stdout_bytes: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.returncode == 0

    def quantile(self, q: float) -> float:
        if not self.samples:
            return float("nan")
        ordered = sorted(self.samples)
        index = min(int(round(q * (len(ordered) - 1))), len(ordered) - 1)
        return ordered[index]

    def summary(self) -> dict[str, object]:
        return {
            "group": self.group,
            "label": self.label,
            "argv": self.argv,
            "returncode": self.returncode,
            "ok": self.ok,
            "error": self.error,
            "stdoutBytes": self.stdout_bytes,
            "reps": len(self.samples),
            "min": round(min(self.samples), 4) if self.samples else None,
            "median": round(statistics.median(self.samples), 4) if self.samples else None,
            "p90": round(self.quantile(0.9), 4) if self.samples else None,
            "max": round(max(self.samples), 4) if self.samples else None,
        }


def resolve_binary(explicit: str | None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("PHOTOCTL_BIN")
    if env:
        return env
    for folder in (".local/bin", "bin"):
        installed = Path.home() / folder / "photoctl"
        if installed.exists():
            return str(installed)
    found = shutil.which("photoctl")
    if found:
        return found
    raise SystemExit("photoctl not found: pass --bin or set PHOTOCTL_BIN")


def run_case(binary: str, argv: list[str], reps: int) -> Result:
    result = Result(group="", label="", argv=argv)
    for _ in range(reps):
        started = time.perf_counter()
        try:
            completed = subprocess.run(
                [binary, *argv],
                capture_output=True,
                text=True,
                timeout=CASE_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            result.error = f"timeout after {CASE_TIMEOUT:.0f}s"
            return result
        result.samples.append(time.perf_counter() - started)
        result.returncode = completed.returncode
        result.stdout_bytes = len(completed.stdout)
        if completed.returncode != 0:
            result.error = (completed.stderr or completed.stdout).strip()[:200]
            return result
    return result


def restart_host(binary: str) -> None:
    subprocess.run(
        [binary, "permissions", "restart-host"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    time.sleep(2.0)


def library_profile(binary: str) -> dict[str, object]:
    completed = subprocess.run(
        [binary, "stats", "--json"], capture_output=True, text=True, timeout=120
    )
    if completed.returncode != 0:
        return {"error": completed.stderr.strip()[:200]}
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {"error": "stats did not return JSON"}


def library_targets(binary: str) -> dict[str, str]:
    """The newest asset, its filename, and one user album, as the cases name them.

    A library without one of them leaves that name out, and the cases
    that need it are skipped.
    """

    def read(argv: list[str]) -> object:
        completed = subprocess.run([binary, *argv], capture_output=True, text=True, timeout=CASE_TIMEOUT)
        try:
            return json.loads(completed.stdout)
        except json.JSONDecodeError:
            return None

    targets: dict[str, str] = {}
    recent = read(["recent", "--json", "--limit", "1"])
    if isinstance(recent, list) and recent and isinstance(recent[0], dict):
        targets["asset"] = str(recent[0].get("id"))
        if recent[0].get("originalFilename"):
            targets["filename"] = Path(str(recent[0]["originalFilename"])).stem
    albums = read(["albums", "--json", "--kind", "user", "--limit", "1"])
    listed = albums.get("albums") if isinstance(albums, dict) else None
    if isinstance(listed, list) and listed and isinstance(listed[0], dict):
        targets["album"] = str(listed[0].get("id"))
    return targets


def format_table(results: list[Result]) -> str:
    width = max(len(r.label) for r in results)
    lines = [
        f"{'case'.ljust(width)}  {'min':>8} {'median':>8} {'p90':>8} {'max':>8}  {'bytes':>8}  status"
    ]
    lines.append("-" * len(lines[0]))
    group = None
    for result in results:
        if result.group != group:
            group = result.group
            lines.append(f"[{group}]")
        summary = result.summary()
        status = "ok" if result.ok else (result.error or f"exit {result.returncode}")
        if result.samples:
            numbers = (
                f"{summary['min']:>8.3f} {summary['median']:>8.3f} "
                f"{summary['p90']:>8.3f} {summary['max']:>8.3f}"
            )
        else:
            numbers = " " * 35
        lines.append(
            f"{result.label.ljust(width)}  {numbers}  {summary['stdoutBytes']:>8}  {status}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PhotoCTL latency benchmark (read-only)")
    parser.add_argument("--bin", help="photoctl binary (default: ~/.local/bin/photoctl)")
    parser.add_argument("--reps", type=int, default=DEFAULT_REPS, help="samples per case")
    parser.add_argument("--json", dest="json_path", help="write the full report here")
    parser.add_argument("--cold", action="store_true", help="restart the host before each group")
    parser.add_argument("--only", help="run only cases whose label contains this text")
    args = parser.parse_args(argv)

    binary = resolve_binary(args.bin)
    cases = [c for c in CASES if not args.only or args.only in c[1]]
    if not cases:
        raise SystemExit(f"no cases match {args.only!r}")

    profile = library_profile(binary)
    targets = library_targets(binary)
    results: list[Result] = []
    seen_groups: set[str] = set()
    for group, label, template in cases:
        try:
            case_argv = [item.format_map(targets) for item in template]
        except KeyError as missing:
            print(f"  {label}: skipped (this library has no {missing.args[0]})", file=sys.stderr, flush=True)
            continue
        if args.cold and group not in seen_groups:
            restart_host(binary)
            seen_groups.add(group)
        result = run_case(binary, case_argv, args.reps)
        result.group = group
        result.label = label
        results.append(result)
        print(f"  {label}: {result.summary()['median']}s", file=sys.stderr, flush=True)

    if not results:
        raise SystemExit("nothing was measured: every case was skipped")

    report = {
        "binary": binary,
        "reps": args.reps,
        "cold": args.cold,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "library": profile,
        "cases": [r.summary() for r in results],
    }
    print()
    print(format_table(results))
    failures = [r for r in results if not r.ok]
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nwrote {args.json_path}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
