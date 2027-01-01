"""CLI entry points for rotation_run.py and trial_run.py: argument parsing."""

from __future__ import annotations

from datetime import date

import pytest

from scripts.ops import rotation_run, trial_run


def test_rotation_parser_parses_codes_dates_and_defaults():
    args = rotation_run.build_parser().parse_args(
        [
            "--owner-id",
            "owner-1",
            "--symbols",
            "hk.00700, us.aapl",
            "--as-of",
            "2026-12-30",
            "--current",
            "HK.00700",
        ]
    )
    assert args.owner_id == "owner-1"
    assert args.symbols == ["HK.00700", "US.AAPL"]
    assert args.as_of == date(2026, 12, 30)
    assert args.current == ["HK.00700"]
    assert args.days is None
    assert args.config is None
    assert args.trigger == "script"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["--owner-id", "o", "--symbols", " , ", "--as-of", "2026-12-30"],
            "expected at least one code",
        ),
        (
            ["--owner-id", "o", "--symbols", "HK.00700", "--as-of", "30/12/2026"],
            "invalid date",
        ),
        (["--symbols", "HK.00700", "--as-of", "2026-12-30"], "--owner-id"),
        (["--owner-id", "o", "--symbols", "HK.00700"], "--as-of"),
    ],
)
def test_rotation_parser_errors_are_clear(argv, message, capsys):
    with pytest.raises(SystemExit) as exc:
        rotation_run.build_parser().parse_args(argv)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_rotation_main_rejects_non_positive_days(capsys):
    with pytest.raises(SystemExit) as exc:
        rotation_run.main(
            [
                "--owner-id",
                "o",
                "--symbols",
                "HK.00700",
                "--as-of",
                "2026-12-30",
                "--days",
                "0",
            ]
        )
    assert exc.value.code == 2
    assert "--days must be at least 1" in capsys.readouterr().err


def test_rotation_load_config_errors_are_clear(tmp_path):
    missing = tmp_path / "missing.json"
    with pytest.raises(ValueError, match="cannot read"):
        rotation_run._load_config(str(missing))
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        rotation_run._load_config(str(bad))
    wrong = tmp_path / "wrong.json"
    wrong.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        rotation_run._load_config(str(wrong))


def test_trial_parser_requires_owner_and_trial_id(capsys):
    args = trial_run.build_parser().parse_args(
        ["--owner-id", "owner-1", "--trial-id", "trial-1"]
    )
    assert (args.owner_id, args.trial_id) == ("owner-1", "trial-1")
    with pytest.raises(SystemExit) as exc:
        trial_run.build_parser().parse_args(["--owner-id", "owner-1"])
    assert exc.value.code == 2
    assert "--trial-id" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_historical_rotation_never_calls_current_snapshot(monkeypatch):
    monkeypatch.setattr(
        rotation_run, "fetch_snapshots", lambda *_: pytest.fail("live quote requested")
    )
    args = rotation_run.build_parser().parse_args(
        ["--owner-id", "o", "--symbols", "HK.00700", "--as-of", "2020-01-03"]
    )
    with pytest.raises(ValueError, match="historical snapshot unavailable"):
        await rotation_run.run(args, adapter=object())
