"""CLI entry point for aodink_autopilot.py: argument parsing."""

from __future__ import annotations

import pytest

from scripts.ops import aodink_autopilot


def test_parser_parses_each_mode_and_defaults():
    parser = aodink_autopilot.build_parser()
    once = parser.parse_args(["--owner-id", "owner-1", "--once"])
    assert once.owner_id == "owner-1"
    assert once.once is True
    assert once.interval == 300
    assert once.dry_run is False

    loop = parser.parse_args(
        ["--owner-id", "owner-1", "--loop", "--interval", "60", "--dry-run"]
    )
    assert loop.loop is True
    assert loop.interval == 60
    assert loop.dry_run is True

    approve = parser.parse_args(
        ["--owner-id", "owner-1", "--approve", "11111111-1111-1111-1111-111111111111"]
    )
    assert approve.approve == "11111111-1111-1111-1111-111111111111"

    reject = parser.parse_args(["--owner-id", "owner-1", "--reject", "abc"])
    assert reject.reject == "abc"

    reconcile = parser.parse_args(["--owner-id", "owner-1", "--reconcile", "abc"])
    assert reconcile.reconcile == "abc"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--once"], "--owner-id"),
        (["--owner-id", "o"], "one of the arguments"),
        (["--owner-id", "o", "--once", "--loop"], "not allowed with"),
        (["--owner-id", "o", "--once", "--interval", "0"], "--interval must be at least 1"),
        (["--owner-id", "o", "--loop", "--interval", "abc"], "invalid integer"),
    ],
)
def test_parser_errors_are_clear(argv, message, capsys):
    parser = aodink_autopilot.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(argv)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_main_rejects_dry_run_with_approve_or_reject(capsys):
    for flag in ("--approve", "--reject", "--reconcile"):
        with pytest.raises(SystemExit) as exc:
            aodink_autopilot.main(
                ["--owner-id", "owner-1", flag, "some-id", "--dry-run"]
            )
        assert exc.value.code == 2
        assert "--dry-run cannot be combined" in capsys.readouterr().err
