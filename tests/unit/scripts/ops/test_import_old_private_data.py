"""Mapping, merging, trimming and idempotency decision of the old-Aodink importer.

Pure mapping over small JSONL fixtures plus the create/approve/skip decision;
the SQL round-trip is covered by ``tests/integration/test_import_old_private_data_db.py``.
"""

from __future__ import annotations

import json

from scripts.ops import import_old_private_data as script


def _write(path, rows):
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def _fixture(tmp_path):
    _write(
        tmp_path / "trading_principles.jsonl",
        [
            {
                "principle_id": "p1",
                "content": "单标的仓位不超过三成；不加杠杆。",
                "enabled": 1,
                "created_at": "2026-11-28T07:41:54Z",
                "updated_at": "2026-11-28T07:41:54Z",
                "kind": "clause",
                "record": None,
            }
        ],
    )
    _write(
        tmp_path / "strategy_parameters.jsonl",
        [
            {
                "class": "trend",
                "value": '{"band": 0.01}',
                "updated_at": "2026-01-01T00:00:00Z",
            },
            {
                "class": "trend",
                "value": '{"band": 0.02}',
                "updated_at": "2026-12-22T10:00:00Z",
            },
            {
                "class": "fixed",
                "value": '{"enabled": true}',
                "updated_at": "2026-01-01T00:00:00Z",
            },
        ],
    )
    _write(
        tmp_path / "trading_rule_thresholds.jsonl",
        [{"rule": "stop_loss", "value": "-0.20", "updated_at": "2026-11-25T01:03:27Z"}],
    )
    _write(
        tmp_path / "strategy_allocations.jsonl",
        [
            {
                "version": 1,
                "account_key": '["1","SIMULATE","N/A"]',
                "market": "HK",
                "currency": "HKD",
                "strategy": "trend",
                "session_day": "2026-12-28",
                "created": 1.0,
                "expires": 2.0,
                "parameters": '{"n": 8}',
                "deferred": 0,
            }
        ],
    )
    _write(
        tmp_path / "research_parameter_versions.jsonl",
        [
            {
                "version_id": "v1",
                "work_id": "w1",
                "subject_kind": "preset",
                "subject_id": "HK.02800-trend",
                "parameters": '{"lookback_days": 21}',
                "parameters_sha256": "abc",
                "before": "null",
                "after": '{"lookback_days": 21}',
                "parent_version_id": None,
                "reason": "先声明参数",
                "basis": "D-089",
                "created_at": "2026-12-01T00:00:00Z",
            }
        ],
    )
    _write(
        tmp_path / "private_cases.jsonl",
        [
            {
                "id": "private_cases:1",
                "revision": 1,
                "observed": "2026-12-26T12:08:06Z",
                "code": "US.AGNC",
                "rule": "breakout",
                "payload": json.dumps(
                    {
                        "code": "US.AGNC",
                        "rule": "breakout",
                        "estimated_net_pnl": "0.67",
                        "reason": None,
                        "work_id": "w9",
                        "operation_id": "op9",
                        "entry": {
                            "at": "2026-12-21",
                            "price": "8.065",
                            "quantity": "16",
                        },
                        "exit": {
                            "at": "2026-12-21",
                            "average_price": "8.12",
                            "quantity": "16",
                        },
                    }
                ),
            }
        ],
    )
    _write(
        tmp_path / "holding_rationale.jsonl",
        [
            {
                "record_id": "hr-closed",
                "kind": "closed_holding_review",
                "work_id": "w2",
                "binding": "b",
                "value": json.dumps({"review": {"code": "US.AGNQ"}}),
            },
            {
                "record_id": "hr1",
                "kind": "strategy_fill",
                "work_id": "w2",
                "binding": "b",
                "value": json.dumps(
                    {
                        "account_key": '["1","SIMULATE","N/A"]',
                        "code": "US.AAPL",
                        "rule": "fixed",
                        "side": "BUY",
                        "session_day": "2026-12-08",
                        "entry": "351.33",
                        "filled_at": "2026-12-08T14:36:24+00:00",
                        "filled_quantity": 45,
                        "stop_price": "281.064",
                        "target_price": "420",
                        "basis": {"name": "fixed", "stored": '{"positions": []}'},
                        "assessment": {"state": "tracking", "reason": None},
                        "huge": ["x" * 2000] * 100,
                    }
                ),
            },
        ],
    )
    _write(
        tmp_path / "strategy_reviews.jsonl",
        [
            {
                "review_id": "sr1",
                "work_id": "w3",
                "value": json.dumps(
                    {
                        "kind": "simulation_close",
                        "state": "sampled",
                        "created_at": "2026-12-28T08:35:08Z",
                        "observation": {"assessment": "0 笔模拟成交"},
                    }
                ),
            }
        ],
    )
    _write(
        tmp_path / "execution_reports.jsonl",
        [
            {
                "report_id": "er1",
                "operation_id": "op1",
                "binding": json.dumps({"code": "US.SPY", "instruction": "降低权重"}),
                "value": json.dumps(
                    {
                        "report_id": "er1",
                        "code": "US.SPY",
                        "status": "pending_confirmation",
                        "instruction": "降低权重",
                        "created_at": "2026-11-28T07:43:11Z",
                    }
                ),
            }
        ],
    )
    _write(
        tmp_path / "execution_reviews.jsonl",
        [
            {
                "review_id": "evr1",
                "report_id": "er1",
                "value": json.dumps(
                    {
                        "review_id": "evr1",
                        "code": "HK.02800",
                        "verdict": "wrong",
                        "direction": "偏多",
                        "trigger": "expiry",
                        "created_at": "2026-12-04T00:30:03Z",
                        "one_line_reason": "方向判断未成立",
                        "falsification_conditions": ["条件一", "条件二"],
                    }
                ),
            }
        ],
    )
    _write(
        tmp_path / "research_judgments.jsonl",
        [
            {
                "judgment_id": "j1",
                "plan_id": "pl1",
                "decision": "watch",
                "reasons": "集中度过高，维持 watch",
                "created_at": "2026-11-25T01:26:03+00:00",
                "confidence": "0.62",
            },
            {
                "judgment_id": "j-ctrl",
                "plan_id": "pl1",
                "decision": "watch",
                "reasons": "受控样本：验证到期路径，不构成交易建议。",
                "created_at": "2026-11-25T02:00:00+00:00",
                "confidence": "0.50",
                "event_id": "evt-ctrl",
                "citations": "[]",
            },
            {
                # No marker text: controlled by sharing the controlled event.
                "judgment_id": "j-event",
                "plan_id": "pl1",
                "decision": "watch",
                "reasons": "后次判断：按观察窗执行。",
                "created_at": "2026-11-25T03:00:00+00:00",
                "confidence": "0.50",
                "event_id": "evt-ctrl",
                "citations": "[]",
            },
            {
                # No marker text and its own event: reaches control via citation.
                "judgment_id": "j-cite",
                "plan_id": "pl1",
                "decision": "watch",
                "reasons": "后次判断：按观察窗执行。",
                "created_at": "2026-11-25T04:00:00+00:00",
                "confidence": "0.50",
                "event_id": None,
                "citations": json.dumps([{"kind": "review", "id": "j-event"}]),
            },
            {
                # No marker text, reached through previous_judgment_id.
                "judgment_id": "j-prev",
                "plan_id": "pl1",
                "decision": "watch",
                "reasons": "后次判断：按观察窗执行。",
                "created_at": "2026-11-25T05:00:00+00:00",
                "confidence": "0.50",
                "event_id": None,
                "previous_judgment_id": "j-ctrl",
                "citations": "[]",
            },
            {
                # No relation, caught by the broader marker text alone.
                "judgment_id": "j-text",
                "plan_id": "pl1",
                "decision": "watch",
                "reasons": "后次判断：不构成交易建议。",
                "created_at": "2026-11-25T06:00:00+00:00",
                "confidence": "0.50",
                "event_id": None,
                "citations": "[]",
            },
        ],
    )
    _write(
        tmp_path / "review_judgment_learning.jsonl",
        [
            {
                "judgment_id": "j2",
                "work_id": "w4",
                "event_review_id": "evr1",
                "candidate_id": "c1",
                "asset_id": "a1",
                "revision": 1,
                "applicability": '{"conditions":[],"domains":[],"symbols":["HK.02800"]}',
                "at": "2026-11-26T11:59:36Z",
            },
            {
                "judgment_id": "j-ctrl",
                "work_id": "w5",
                "event_review_id": "evr2",
                "candidate_id": "c2",
                "asset_id": "a2",
                "revision": 1,
                "applicability": '{"conditions":[],"domains":[],"symbols":["HK.02800"]}',
                "at": "2026-11-27T11:59:36Z",
            },
            {
                "judgment_id": "j-cite",
                "work_id": "w6",
                "event_review_id": "evr3",
                "candidate_id": "c3",
                "asset_id": "a3",
                "revision": 1,
                "applicability": '{"conditions":[],"domains":[],"symbols":["HK.02800"]}',
                "at": "2026-11-28T11:59:36Z",
            },
        ],
    )
    _write(
        tmp_path / "seed_trials.jsonl",
        [
            {
                "operation_id": "st1",
                "adoption_id": "ad1",
                "account_key": '["1","SIMULATE","N/A"]',
                "receipt": json.dumps(
                    {
                        "code": "US.MU",
                        "rule": "trend",
                        "admission": "net_expectancy_decile",
                        "net_at_freeze": "0.0037",
                        "hold_sessions": 1,
                        "rank": 1,
                        "pool_size": 1,
                        "frozen_at": "2026-12-28T13:30:56+00:00",
                        "seed_id": "s1",
                    }
                ),
            }
        ],
    )
    _write(
        tmp_path / "living_seeds.jsonl",
        [
            {
                "seed_id": "s1",
                "state": "pending",
                "confirmation_operation": "None",
                "value": json.dumps(
                    {
                        "seed_id": "s1",
                        "code": "HK.01810",
                        "direction": "up",
                        "state": "pending",
                        "thesis": "短期动量可能延续",
                        "framework": "仅观察",
                        "context": "不构成建议",
                        "backtest": {
                            "rule": {"kind": "event_window", "hold_sessions": 5}
                        },
                        "suggestion": {"text": "建议 prune"},
                        "baseline_quote": {"price": 24.88},
                        "last_quote": {"price": 24.1},
                        "resolution": {
                            "baseline_quote": {"price": 24.88},
                            "previous_quote": {"price": 24.28},
                            "at": "2026-12-11T01:00:08Z",
                        },
                        "review": {
                            "qualification": {
                                "cases": [
                                    {
                                        "baseline_quote": {"price": 24.88},
                                        "verdict": "wrong",
                                    }
                                ]
                            }
                        },
                        "condition": {"price": 24.2},
                        "created_at": "2026-12-08T02:01:38Z",
                        "due_at": "2026-12-13T02:01:38Z",
                        "revision": 3,
                    }
                ),
            },
            {
                "seed_id": "s-draft",
                "state": "draft",
                "value": json.dumps(
                    {
                        "seed_id": "s-draft",
                        "code": "HK.00700",
                        "direction": "up",
                        "state": "draft",
                        "thesis": "草稿假设",
                        "suggestion": {"text": "继续观察"},
                    }
                ),
            },
            {
                "seed_id": "s-shell",
                "state": "insufficient",
                "value": json.dumps(
                    {
                        "seed_id": "s-shell",
                        "code": "HK.09988",
                        "state": "insufficient",
                        "thesis": "",
                        "framework": "",
                        "context": "",
                    }
                ),
            },
        ],
    )


def _by_table(items, table):
    return [it for it in items if it.source_table == table]


def test_every_mapped_table_becomes_an_item(tmp_path):
    _fixture(tmp_path)
    items = script.build_items(tmp_path)
    assert {it.source_table for it in items} == set(script.SOURCE_TABLES)
    assert all(it.title.strip() and it.source_id for it in items)
    kinds = {it.source_table: it.kind for it in items}
    assert kinds == {
        "trading_principles": "principle",
        "strategy_parameters": "parameter",
        "trading_rule_thresholds": "parameter_threshold",
        "strategy_allocations": "note",
        "research_parameter_versions": "note",
        "private_cases": "review",
        "holding_rationale": "review",
        "strategy_reviews": "review",
        "execution_reports": "review",
        "execution_reviews": "review",
        "research_judgments": "review",
        "review_judgment_learning": "review",
        "seed_trials": "hypothesis",
        "living_seeds": "hypothesis",
    }


def test_specific_mappings(tmp_path):
    _fixture(tmp_path)
    items = script.build_items(tmp_path)

    p = _by_table(items, "trading_principles")[0]
    assert p.source_id == "p1"
    assert p.body == "单标的仓位不超过三成；不加杠杆。"
    assert p.structured["enabled"] is True
    assert p.structured["kind"] == "clause"
    assert p.evidence == [
        {"source": "aodink", "table": "trading_principles", "id": "p1"}
    ]

    # Same class merges to the newest updated_at; one asset per strategy.
    params = {it.source_id: it for it in _by_table(items, "strategy_parameters")}
    assert set(params) == {"trend", "fixed"}
    assert params["trend"].structured["parameters"] == {"band": 0.02}

    threshold = _by_table(items, "trading_rule_thresholds")[0]
    assert threshold.kind == "parameter_threshold"
    assert threshold.structured["value"] == "-0.20"

    alloc = _by_table(items, "strategy_allocations")[0]
    assert alloc.structured["parameters"] == {"n": 8}
    assert alloc.source_id.startswith("trend:v1:HK:2026-12-28:")

    rp = _by_table(items, "research_parameter_versions")[0]
    assert rp.structured["before"] is None
    assert rp.structured["after"] == {"lookback_days": 21}

    case = _by_table(items, "private_cases")[0]
    assert case.structured["payload"]["code"] == "US.AGNC"
    assert {
        "source": "aodink",
        "table": "private_cases",
        "id": "private_cases:1",
        "work_id": "w9",
        "operation_id": "op9",
    } in case.evidence

    hr = _by_table(items, "holding_rationale")
    assert [it.source_id for it in hr] == ["hr1"]
    assert "US.AAPL" in hr[0].title and "fixed" in hr[0].title

    judgment = {it.source_id: it for it in _by_table(items, "research_judgments")}
    assert judgment["j1"].candidate is False
    for sid in ("j-ctrl", "j-event", "j-cite", "j-prev", "j-text"):
        assert judgment[sid].candidate is True, sid

    learning = {it.source_id: it for it in _by_table(items, "review_judgment_learning")}
    assert learning["j2"].candidate is False
    assert learning["j-ctrl"].candidate is True
    assert learning["j-cite"].candidate is True

    seeds = {it.source_id: it for it in _by_table(items, "living_seeds")}
    assert set(seeds) == {"s1", "s-draft"}  # empty insufficient shell dropped
    seed = seeds["s1"]
    assert seed.structured["code"] == "HK.01810"
    assert seed.structured["rule"] == {"kind": "event_window", "hold_sessions": 5}
    assert seed.structured["status"] == "pending"
    assert seed.candidate is False
    assert "短期动量可能延续" in seed.body
    assert "baseline_quote" not in json.dumps(seed.structured)
    assert "last_quote" not in json.dumps(seed.structured)
    assert seeds["s-draft"].candidate is True

    trial = _by_table(items, "seed_trials")[0]
    assert trial.kind == "hypothesis"
    assert trial.structured["receipt"]["code"] == "US.MU"
    assert "US.MU" in trial.title

    assert learning["j2"].structured["applicability"]["symbols"] == ["HK.02800"]


def test_large_payloads_are_trimmed(tmp_path):
    _fixture(tmp_path)
    items = script.build_items(tmp_path)
    hr = _by_table(items, "holding_rationale")[0]
    assert len(json.dumps(hr.structured, ensure_ascii=False)) < 40_000
    assert len(hr.body) <= script.MAX_BODY
    assert all(len(it.title) <= script.MAX_TITLE for it in items)


def test_filters_by_table_and_kind(tmp_path):
    _fixture(tmp_path)
    only = script.build_items(tmp_path, tables=["trading_principles", "seed_trials"])
    assert {it.source_table for it in only} == {"trading_principles", "seed_trials"}
    reviews = script.build_items(tmp_path, kinds=["review"])
    assert reviews and all(it.kind == "review" for it in reviews)


def test_action_decision_is_idempotent():
    assert script._action(None, as_candidate=False) == "create"
    assert script._action(None, as_candidate=True) == "create"
    # Candidate left from an earlier --as-candidate run: skip, never duplicate.
    candidate = {"asset_id": "a", "approved": False}
    assert script._action(candidate, as_candidate=True) == "skip"
    assert script._action(candidate, as_candidate=False) == "approve"
    # Already approved: always skip.
    approved = {"asset_id": "a", "approved": True}
    assert script._action(approved, as_candidate=False) == "skip"
    assert script._action(approved, as_candidate=True) == "skip"


def test_unknown_kinds_raise(tmp_path):
    _fixture(tmp_path)
    try:
        script.build_items(tmp_path, kinds=["review", "bogus"])
    except ValueError as exc:
        assert "bogus" in str(exc)
    else:
        raise AssertionError("unknown kind did not raise")


def test_owner_id_is_required():
    import asyncio

    try:
        asyncio.run(script._resolve_owner(""))
    except SystemExit:
        pass
    else:
        raise AssertionError("empty owner_id did not raise")


def test_malformed_json_line_is_skipped(tmp_path):
    _fixture(tmp_path)
    with (tmp_path / "trading_principles.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("{not json\n")
    items = script.build_items(tmp_path, tables=["trading_principles"])
    assert len(items) == 1


def test_one_bad_item_does_not_abort_batch(tmp_path, monkeypatch):
    import asyncio

    _fixture(tmp_path)
    items = script.build_items(tmp_path, tables=["trading_principles", "seed_trials"])
    bad = items[0]

    async def fake_existing(owner_id, scope):
        if scope["source_table"] == bad.source_table:
            raise RuntimeError("boom")
        return None

    monkeypatch.setattr(script, "_existing_asset", fake_existing)

    stats = asyncio.run(script.import_items("u1", items, dry_run=True))
    assert stats["principle"]["failed"] == 1
    assert stats["hypothesis"]["create"] == 1


def test_candidate_item_stays_skip_when_existing_candidate(monkeypatch):
    import asyncio

    item = script.Item(
        source_table="research_judgments",
        source_id="j-ctrl",
        kind="review",
        title="t",
        body="b",
        structured={},
        evidence=[],
        candidate=True,
    )

    async def fake_existing(owner_id, scope):
        return {"asset_id": "a", "approved": False}

    monkeypatch.setattr(script, "_existing_asset", fake_existing)
    stats = asyncio.run(script.import_items("u1", [item], dry_run=True))
    assert stats["review"] == {
        "create": 0,
        "candidate": 0,
        "approve": 0,
        "skip": 1,
        "failed": 0,
    }
