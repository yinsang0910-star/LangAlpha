"""Daily simulated-account review, one currency and one snapshot interval."""

from datetime import date, datetime, time, timedelta, UTC
import asyncio
import hashlib
from math import isclose, isfinite, fsum
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from market_protocol.symbology import market_home
from src.server.services.rotation_review import compare_rotation
from src.server.services.rotation import _code_market, latest_closed


_CURRENCIES = {"HK": "HKD", "US": "USD", "CN": "CNY"}


def _market(code):
    if code.startswith(("SH.", "SZ.", "BJ.", "CN.")):
        return "CN"
    return _code_market(code, {})


def _snapshot_currency(snapshot):
    markets = set(snapshot.get("markets") or [])
    if len(markets) > 1:
        raise ValueError("ambiguous account markets")
    inferred = _CURRENCIES.get(next(iter(markets), None))
    currency = snapshot.get("currency")
    if currency in (None, "", "N/A"):
        return inferred
    if inferred and currency != inferred:
        raise ValueError("account currency conflict")
    return currency


def _review_kind(losses, delta, thresholds):
    negative = thresholds.get("negative_pnl")
    positive = thresholds.get("positive_pnl")
    if losses or (negative is not None and delta < negative):
        return "review_case"
    if positive is not None and delta > positive:
        return "hypothesis"
    return None


def attribution(comparison, benchmark_return, net_pnl):
    beta = comparison["initial_equity"] * benchmark_return
    passive = comparison["pnl_b"]
    timing = comparison["gross_diff"]
    parts = dict(
        beta=beta,
        selection=passive - beta,
        timing=timing,
        execution=net_pnl - passive - timing,
    )
    if not all(map(isfinite, parts.values())) or not isclose(
        fsum(parts.values()), net_pnl, abs_tol=1e-8, rel_tol=0
    ):
        raise ValueError("unreconciled attribution")
    return parts


def alerts_for(orders, findings, runs):
    events = [
        f"成交 {o['code']} {o['filled_qty']} @ {o['avg_price']} · {o['order_id']}"
        for o in orders
        if o["filled_qty"]
    ]
    events.extend(f"对账差异 {f['kind']} · {f['finding_id']}" for f in findings)
    for run in runs:
        summary = run["summary"] or {}
        events.extend(
            f"撤单失败 {item['order_id']}" for item in summary.get("cancel_errors", [])
        )
        risk = summary.get("risk", {})
        if risk.get("block_all") or risk.get("block_opens"):
            events.append(f"熔断触发 · {run['id']}")
    return events


async def daily_review(
    owner_id,
    *,
    account_id,
    market,
    day,
    thread_id,
    rotation_id,
    benchmark_return=None,
    benchmark,
    prices_start=None,
    prices_end=None,
    comparison,
    thresholds=None,
):
    from src.server.database import ledger, rotation, paper_trials as paper_db
    from src.server.database.conversation.threads_read import get_thread_owner_id
    from src.server.database.pool import get_db_connection
    from src.server.database.runs.hook_jobs import HookJob
    from src.server.database.runs.outbox import enqueue_hooks
    from src.server.services import paper_trials, strategy_trials

    thresholds = thresholds or {}
    currency = _CURRENCIES[market]
    zone = ZoneInfo(market_home(market.lower())[1])
    start = datetime.combine(date.fromisoformat(day), time.min, zone)
    day = start.date().isoformat()
    calendar, last = latest_closed(market, datetime.now(UTC))
    if start.date() > last or not calendar.is_trading_day(start.date()):
        raise ValueError("review requires a closed session")
    end = start + timedelta(days=1)
    if await get_thread_owner_id(thread_id) != owner_id or _market(benchmark) != market:
        raise ValueError("thread owner or benchmark market mismatch")
    run = await rotation.get_run(owner_id, rotation_id)
    if not run or run["status"] != "done":
        raise ValueError("missing completed rotation")
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as cur:

        async def rows(sql, params):
            await cur.execute(sql, params)
            return await cur.fetchall()

        prior = calendar.previous_session(start.date())
        prior_close = datetime.fromtimestamp(
            calendar.session_close_ms(prior) / 1000, zone
        )
        session_open = datetime.fromtimestamp(
            calendar.session_open_ms(start.date()) / 1000, zone
        )
        session_close = datetime.fromtimestamp(
            calendar.session_close_ms(start.date()) / 1000, zone
        )

        async def snapshot(after, before, *, earliest=False):
            order = "ASC" if earliest else "DESC"
            result = await rows(
                f"""SELECT s.snapshot_id,s.cash,s.total_assets,s.observed_at,s.currency,a.markets
                FROM broker_snapshot s LEFT JOIN broker_account a USING (owner_id,acc_id,trd_env)
                WHERE s.owner_id=%s AND s.acc_id=%s AND s.trd_env='SIMULATE'
                AND s.observed_at>=%s AND s.observed_at<%s
                ORDER BY s.observed_at {order},s.snapshot_id {order} LIMIT 1""",
                (owner_id, account_id, after, before),
            )
            return result[0] if result else None

        opening = await snapshot(prior_close, start)
        if opening is None:
            opening = await snapshot(start, session_open, earliest=True)
        closing = await snapshot(session_close, end)
        if not opening or not closing:
            raise ValueError("missing daily close snapshots")
        if any(_snapshot_currency(s) != currency for s in (opening, closing)):
            raise ValueError("missing same-currency snapshot")
        t0, t1 = opening["observed_at"], closing["observed_at"]
        if not start <= run["created_at"] <= t1 <= datetime.now(UTC):
            raise ValueError("rotation outside review interval")
        bounds = (owner_id, account_id, t0, t1)
        orders = await rows(
            """SELECT order_id,code,filled_qty,avg_price FROM broker_order WHERE owner_id=%s AND acc_id=%s AND trd_env='SIMULATE' AND COALESCE(updated_at,created_at)>%s AND COALESCE(updated_at,created_at)<=%s""",
            bounds,
        )
        fills = await rows(
            """SELECT id::text,symbol,side,dealt_qty,price,dealt_avg_price,actual_fee,multiplier FROM autopilot_order
            WHERE owner_id=%s AND account_id=%s AND trd_env='SIMULATE' AND filled_at>%s AND filled_at<=%s AND dealt_qty>0""",
            (owner_id, str(account_id), t0, t1),
        )
        findings = await rows(
            """SELECT finding_id,kind FROM recon_finding WHERE owner_id=%s AND acc_id=%s AND trd_env='SIMULATE' AND created_at>%s AND created_at<=%s""",
            bounds,
        )
        runs = await rows(
            """SELECT id,summary FROM autopilot_run WHERE owner_id=%s AND summary->>'rotation_run_id'=%s AND finished_at>%s AND finished_at<=%s""",
            (owner_id, rotation_id, t0, t1),
        )
        trades = await rows(
            """SELECT p.id::text,p.paper_trial_id::text,p.net_return,p.fees,p.note FROM paper_trade p JOIN paper_trial t ON t.id=p.paper_trial_id WHERE t.owner_id=%s AND t.account_id=%s AND p.market=%s AND p.exit_time>%s AND p.exit_time<=%s""",
            (owner_id, str(account_id), market, t0, t1),
        )
    positions = await ledger.list_snapshot_positions(owner_id, opening["snapshot_id"])
    ending = await ledger.list_snapshot_positions(owner_id, closing["snapshot_id"])
    if any(
        p["currency"] not in (None, "", "N/A", currency) or _market(p["code"]) != market
        for p in [*positions, *ending]
    ) or any(_market(o["code"]) != market for o in orders):
        raise ValueError("mixed currency account")
    actions = [a for a in run["items"] if _market(a["code"]) == market]
    needed = {p["code"] for p in positions if p["qty"]} | {
        a["code"] for a in actions if a["action"] == "enter"
    }
    if prices_start is None and prices_end is None and benchmark_return is None:
        from scripts.ops.aodink_market import fetch_daily_bars

        codes = needed | {benchmark}
        data = await asyncio.to_thread(
            fetch_daily_bars, sorted(codes), start=prior, end=start.date(), as_of=t1
        )
        prices_start = {}
        prices_end = {}
        for code in codes:
            closes = {bar["date"]: bar.get("close") for bar in data.get(code, [])}
            prices_start[code] = closes.get(prior.isoformat())
            prices_end[code] = closes.get(day)
    if prices_start is None or prices_end is None:
        raise ValueError("supply both price maps together")
    if benchmark_return is None:
        needed.add(benchmark)
    missing = [
        code
        for code in sorted(needed)
        if not prices_start.get(code) or not prices_end.get(code)
    ]
    if missing:
        return dict(
            status="skipped",
            day=day,
            market=market,
            reason="缺少前收或当日收盘价，跳过归因",
            missing=missing,
        )
    if benchmark_return is None:
        benchmark_return = prices_end[benchmark] / prices_start[benchmark] - 1
    result = compare_rotation(
        {p["code"]: float(p["qty"]) for p in positions if p["qty"]},
        actions,
        prices_start,
        prices_end,
        float(opening["cash"]),
        **comparison,
    )
    if not isclose(
        result["initial_equity"],
        float(opening["total_assets"]),
        rel_tol=0,
        abs_tol=0.005,
    ):
        raise ValueError("opening valuation mismatch")
    net = float(closing["total_assets"] - opening["total_assets"])
    parts = attribution(result, benchmark_return, net)
    events = alerts_for(orders, findings, runs)
    loss_limit = thresholds.get("loss_return")
    losses = [
        t["id"]
        for t in trades
        if loss_limit is not None
        and paper_trials._eligible_close(t)
        and t["net_return"] < loss_limit
    ]
    scope = {"account": str(account_id), "day": day, "market": market}
    evidence = [
        {
            "rotation_run": rotation_id,
            "snapshots": [opening["snapshot_id"], closing["snapshot_id"]],
            "orders": [o["order_id"] for o in orders],
            "paper_trades": [t["id"] for t in trades],
            "autopilot_runs": [str(r["id"]) for r in runs],
        }
    ]
    fill_costs = []
    for fill in fills:
        if _market(fill["symbol"]) != market:
            raise ValueError("mixed currency fill")
        slip = None
        if fill["dealt_avg_price"] is not None and fill["price"] and fill["multiplier"]:
            sign = 1 if fill["side"].lower() == "buy" else -1
            slip = (
                sign
                * (float(fill["dealt_avg_price"]) - float(fill["price"]))
                * float(fill["dealt_qty"])
                * float(fill["multiplier"])
            )
        fill_costs.append(
            dict(
                order=fill["id"],
                fee=float(fill["actual_fee"])
                if fill["actual_fee"] is not None
                else None,
                slippage_vs_limit=slip,
            )
        )
    report = dict(
        fill_costs=fill_costs,
        **scope,
        currency=currency,
        benchmark=benchmark,
        benchmark_return=benchmark_return,
        net_pnl=net,
        attribution=parts,
        estimated_fees=result["costs_a"] if result["net_diff"] is not None else None,
        net_diff=result["net_diff"],
        losses=losses,
        alerts=events,
        evidence=evidence,
    )
    title = f"{day} {market} 模拟盘复盘"
    body = f"{currency} 净损益 {net:+.2f}，基准 {parts['beta']:+.2f}，选股 {parts['selection']:+.2f}，择时 {parts['timing']:+.2f}，执行及未解释差额 {parts['execution']:+.2f}。"
    jobs = []
    for i, message in enumerate([body, *events]):
        event_key = hashlib.sha256(message.encode()).hexdigest() if i else "summary"
        jobs.append(
            HookJob(
                hook_type="daily_review",
                idempotency_key=f"review:{owner_id}:{account_id}:{market}:{day}:{event_key}",
                payload=dict(
                    owner_id=owner_id,
                    title="高优先级 · " + title if i else title,
                    body=message,
                    report=report if not i else None,
                ),
            )
        )
    async with get_db_connection() as conn, conn.transaction():
        await enqueue_hooks(conn, thread_id=thread_id, jobs=jobs)
    for tid in {t["paper_trial_id"] for t in trades}:
        await paper_trials.review_due(
            owner_id, await paper_db.get_trial(owner_id, tid), paper_db
        )
    delta = parts["timing"] + parts["execution"]
    kind = _review_kind(losses, delta, thresholds)
    if kind:
        await strategy_trials.propose_once(
            owner_id,
            scope,
            kind=kind,
            title=title,
            body=body,
            structured=report,
            evidence=evidence,
        )
    return report


async def deliver_notice(job):
    from src.server.contracts.notices import Notice, SettleNews
    from src.server.ports.thread_lifecycle_feed import (
        build_notification_event,
        publish_user_event_strict,
    )

    payload = job["payload"]
    news = SettleNews(
        Notice("automation", payload["title"], payload["body"]), "automation"
    )
    event = build_notification_event(
        thread_id=str(job["conversation_thread_id"]),
        workspace_id=None,
        run_id=str(job["hook_outbox_id"]),
        run_seq=None,
        status="completed",
        interrupt_reason=None,
        news=news,
    )
    await publish_user_event_strict(payload["owner_id"], event)
