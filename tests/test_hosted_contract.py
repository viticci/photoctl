"""What the real CLI accepts for hosted verbs, and what it hands the host.

The client checks what argparse can check by itself: verb names, choices,
and numeric ranges. A rule that needs more than one flag (a radius needs a
centre, one folder selector at a time) belongs to the Capability Host,
which parses the same argv again in HostedInvocation.swift.

These tests drive `photoctl.cli.main` with only the socket call replaced,
so they see the argv a command line really becomes.
"""

from __future__ import annotations

import json

import pytest

from photoctl import cli
from photoctl.capability_policy import HOSTED_COMMANDS


@pytest.fixture
def sent(monkeypatch):
    """Every argv the CLI hands the broker, instead of a socket call."""
    calls: list[list[str]] = []
    monkeypatch.setattr(cli, "broker_run", lambda argv, json_mode: calls.append(argv) or 0)
    return calls


def forwarded(argv: list[str], sent: list[list[str]]) -> list[str]:
    assert cli.main(argv) == 0
    return sent[-1]


def refused(argv: list[str], sent: list[list[str]], capsys) -> dict:
    """The error a usage mistake prints. It must never reach the host."""
    assert cli.main(argv) == 2
    assert sent == []
    captured = capsys.readouterr()
    assert captured.out == ""
    return json.loads(captured.err)


# --- every verb, and where the client's own flags go ----------------------


@pytest.mark.parametrize("command", sorted(HOSTED_COMMANDS))
def test_every_hosted_verb_reaches_the_host_as_the_first_word(command, sent):
    argv = {
        "show": ["show", "1"],
        "info": ["info", "1"],
        "resources": ["resources", "1"],
        "lookup": ["lookup", "1", "2"],
    }.get(command, [command])
    assert forwarded(argv, sent) == argv


def test_flags_in_front_of_the_verb_move_behind_it(sent):
    assert forwarded(["--json", "recent", "--limit", "5"], sent) == ["recent", "--json", "--limit", "5"]


def test_the_host_never_sees_the_clients_own_flags(sent):
    argv = ["--no-color", "--json", "recent", "--no-color", "--json", "--limit", "5"]
    assert forwarded(argv, sent) == ["recent", "--json", "--limit", "5"]


def test_image_flags_are_forwarded_for_the_host_to_honour(sent):
    argv = ["show", "1", "--images", "--image-width", "512", "--zoom", "0.5,0.3", "--icloud"]
    assert forwarded(argv, sent) == argv


@pytest.mark.parametrize("command", ["show", "info", "resources"])
def test_an_asset_command_needs_an_identifier(command, sent, capsys):
    assert refused([command], sent, capsys)["code"] == "missing_argument"


def test_a_verb_with_no_text_of_its_own_refuses_text_after_the_separator(sent, capsys):
    assert refused(["recent", "--", "beach"], sent, capsys)["code"] == "invalid_argument"


# --- filters that cannot both be true -------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["recent", "--in-cloud", "--local"],
        ["recent", "--favorite", "--no-favorite"],
        ["search", "--album", "Trips", "--album-id", "26"],
    ],
)
def test_contradictory_filters_are_refused(argv, sent, capsys):
    assert refused(argv, sent, capsys)["code"] == "invalid_argument"


def test_favorites_does_not_take_date_bounds(sent, capsys):
    assert refused(["favorites", "--since", "2026-01-01"], sent, capsys)["code"] == "invalid_argument"


# --- numeric ranges -------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["recent", "--limit", "1"],
        ["recent", "--limit", "500"],
        ["recent", "--offset", "0"],
        ["recent", "--offset", "499"],
        ["albums", "--limit", "10000"],
        ["duplicates", "--limit", "200"],
    ],
)
def test_a_number_at_the_edge_of_its_range_is_accepted(argv, sent):
    assert forwarded(argv, sent) == argv


@pytest.mark.parametrize(
    "argv",
    [
        ["recent", "--limit", "0"],
        ["recent", "--limit", "501"],
        ["recent", "--limit", "abc"],
        ["recent", "--limit", ""],
        ["recent", "--offset", "500"],
        ["recent", "--offset", "nine"],
        ["albums", "--limit", "0"],
        ["albums", "--limit", "10001"],
        ["duplicates", "--limit", "201"],
        ["show", "1", "--image-width", "0"],
        ["show", "1", "--image-width", "2049"],
        ["show", "1", "--image-width", "wide"],
        ["show", "1", "--zoom", "0.5"],
        ["show", "1", "--zoom", "0.5,1.1"],
        ["show", "1", "--zoom", "-0.1,0.5"],
        ["show", "1", "--zoom", "nan,0.5"],
    ],
)
def test_a_number_outside_its_range_is_refused(argv, sent, capsys):
    assert refused(argv, sent, capsys)["code"] == "invalid_argument"


@pytest.mark.parametrize("flag", ["--limit", "--offset", "--image-width"])
def test_a_negative_number_is_a_range_error_not_a_parser_error(flag, sent, capsys):
    """A leading minus used to make argparse read the value as another flag."""
    error = refused(["recent", flag, "-5"], sent, capsys)
    assert error["code"] == "invalid_argument"
    assert "expected one argument" not in error["message"]


# --- coordinates ----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["45.4642,9.19", "0,0", "90,180", "-90,-180", "-33.8688,151.2093", "-22.9068,-43.1729"],
)
def test_a_coordinate_pair_reaches_the_host_as_typed(value, sent):
    """Every place south of the equator starts its pair with a minus.

    The client rewrites `--near -33,151` to one word for its own parser
    only. The host reads the next word, so it must still get two.
    """
    argv = ["search", "--near", value, "--radius-km", "10"]
    assert forwarded(argv, sent) == argv


@pytest.mark.parametrize(
    "value", ["45.4642", "45,9,1", "ninety,zero", "91,0", "-91,0", "0,181", "0,-181", ","]
)
def test_an_impossible_coordinate_pair_is_refused(value, sent, capsys):
    assert refused(["search", "--near", value], sent, capsys)["code"] == "invalid_argument"


def test_text_after_the_separator_is_never_rewritten(sent):
    argv = ["lookup", "--", "--near", "-33,151"]
    assert forwarded(argv, sent) == argv
