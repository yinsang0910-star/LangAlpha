"""The brokerage connectors LangAlpha ships, and what makes each one unusual.

A brokerage is an ordinary user-tier MCP server with one thing held back from
the user: its endpoint. The address a broker's MCP server answers on is where
an OAuth token ends up, so it is named here in source rather than typed into a
form or seeded by a client — a stale build or a tampered page must not get to
answer "which host is Robinhood".

Everything past that first write is the generic catalog. Enabling one creates
the user's own row, which they can then edit, scope per workspace, disconnect,
or delete like any server they added themselves. Nothing here runs, and no row
exists, until someone turns one on.

The per-provider quirks are flags rather than sentences. The copy that explains
them is translated, so the wire carries the fact and the client owns the words.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from src.utils.hosts import canonical_host


@dataclass(frozen=True)
class Brokerage:
    """One shipped brokerage connector.

    ``name`` is the catalog row name, so it is also the identity every other
    tier keys on: the OAuth connection, the egress grant, and the row the user
    ends up owning. It must satisfy the catalog's ``NAME_RE``.
    """

    name: str
    label: str
    url: str
    # The broker's website, which is where their logo is and is almost never
    # the endpoint's host: an MCP endpoint sits on an API subdomain that has no
    # page (agent.robinhood.com) or one with no icons (api.ibkr.com). Named
    # rather than derived from ``url``, because no amount of trimming labels
    # off api.ibkr.com produces interactivebrokers.com.
    site: str
    # Stored on the row, so it reaches the agent's prompt — describe the tools,
    # not the company.
    description: str
    # The authorization server allowlists only the RFC 8252 native-app profile
    # and refuses a hosted redirect_uri at the authorize step. The refusal is
    # silent by construction (the vendor renders its own error and never
    # redirects), so only the desktop shell's loopback listener can finish one.
    native_callback_only: bool = False
    # The provider permits one connected AI platform per account and drops the
    # previous one on a new grant, which makes connecting here destructive to a
    # connection the user may still be relying on somewhere else.
    exclusive_connection: bool = False
    # A file of the broker's own art, for a broker whose site declares only a
    # mark too small to draw sharply. Asked before the site, which stays the
    # fallback if the file ever moves.
    icon: str | None = None

    @property
    def mark_sources(self) -> tuple[str, ...]:
        """Where the broker's mark is looked for, best first."""
        return (self.icon, self.site) if self.icon else (self.site,)


BROKERAGES: tuple[Brokerage, ...] = (
    Brokerage(
        name="robinhood",
        label="Robinhood",
        url="https://agent.robinhood.com/mcp/trading",
        site="robinhood.com",
        description=(
            "Robinhood brokerage account: balances, positions, order history "
            "and tax lots, instrument lookup, price alerts, saved scans, Legend "
            "chart setups, trade approval status, and order placement."
        ),
        native_callback_only=True,
        exclusive_connection=True,
    ),
    Brokerage(
        name="ibkr",
        label="Interactive Brokers",
        url="https://api.ibkr.com/v1/api/mcp-public",
        site="interactivebrokers.com",
        description=(
            "Interactive Brokers account: portfolio, positions, account "
            "performance, market data, saved screeners, live stock and "
            "single-leg option orders, and draft orders the user confirms in "
            "IBKR before anything is placed."
        ),
        exclusive_connection=True,
    ),
    Brokerage(
        name="webull",
        label="Webull",
        url="https://api.webull.com/mcp",
        site="webull.com",
        description=(
            "Webull brokerage account: balances, positions and buying power, "
            "order history, watchlists, real-time quotes, instrument reference "
            "data, fundamentals, news, and insider and institutional holdings, "
            "and draft orders for stocks, options, futures and crypto that the "
            "user confirms in the Webull app before anything is placed. Covers "
            "equities, options, futures, event contracts and crypto."
        ),
    ),
    Brokerage(
        name="moomoo",
        label="moomoo",
        url="https://mcp.moomoo.com/mcp",
        site="moomoo.com",
        # The site declares only a 32px favicon. This is the same bull as
        # moomoo's app icon, at 400px, from the CDN the site itself loads.
        icon="https://cdn.futustatic.com/moomoo_common/dist/img/mm_logo-3fce2..png",
        description=(
            "moomoo brokerage account: balances, positions, and order history, "
            "real-time quotes and order book, option chains and volatility, "
            "company fundamentals and analyst research, stock and IPO "
            "screeners, and order placement for stocks, options, futures and "
            "crypto. Covers US, Greater China, Japan and Southeast Asia."
        ),
    ),
)

_BY_NAME: dict[str, Brokerage] = {b.name: b for b in BROKERAGES}


#: The built-in Futu OpenD adapter's loopback endpoint (finance's
#: ``futu_opend`` bundle). It is not a shipped catalog brokerage -- no OAuth
#: row is created for it -- but it is the ``futu`` member of the brokerage
#: family, so its order tools are governed the same way.
FUTU_ADAPTER_MEMBER = "futu"
FUTU_ADAPTER_URL = "http://127.0.0.1:7783/mcp"


def _endpoint(url: str) -> tuple[str, str, int, str] | None:
    """``url`` as (scheme, host, port, path), normalized for identity checks.

    Scheme and host are case-folded, loopback names collapse to ``127.0.0.1``,
    the default port is filled in, dot segments and repeated slashes resolve,
    and the trailing slash, query and fragment do not change the endpoint.
    Credentials in the userinfo are refused: they never belong to the adapter.
    """
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or parts.username or parts.password:
        return None
    host = (parts.hostname or "").rstrip(".").lower()
    if host in ("localhost", "::1"):
        host = "127.0.0.1"
    if not host:
        return None
    path = posixpath.normpath(unquote(parts.path or "/"))
    path = "/" + re.sub(r"/+", "/", path).lstrip("/")
    path = path.lower()
    return scheme, host, port or (443 if scheme == "https" else 80), path


_FUTU_ENDPOINT = _endpoint(FUTU_ADAPTER_URL)


def is_futu_adapter_url(url: str | None) -> bool:
    """Whether ``url`` names the local Futu OpenD adapter's endpoint."""
    if not isinstance(url, str):
        return False
    endpoint = _endpoint(url)
    return endpoint is not None and endpoint == _FUTU_ENDPOINT


def brokerage_by_name(name: str) -> Brokerage | None:
    """The shipped definition for a catalog name, or None if it is not ours."""
    return _BY_NAME.get(name)


def _host_of(url: str | None) -> str | None:
    # The host as a resolver looks it up, so every spelling of a broker's
    # host is that broker; one with no such form is none of them.
    if not url:
        return None
    try:
        return canonical_host(urlsplit(url).hostname)
    except ValueError:
        return None


_BY_HOST: dict[str, Brokerage] = {
    host: b for b in BROKERAGES if (host := _host_of(b.url))
}


def brokerage_for_url(url: str | None) -> Brokerage | None:
    """The brokerage a server address belongs to, matched on host.

    Host and not the whole URL, the same join the client makes: the row is the
    user's to edit once it exists, and a sibling path on the vendor's host is
    still that vendor. The two answers have to agree, because the page draws a
    row wearing whatever this says it is and the connect enforces the same
    vendor's rules on it.

    Name is the wrong question here even though it is the identity everywhere
    else. A user can own two rows at one vendor -- the shipped row plus their
    own, or one repointed onto the other's host -- and the constraint that
    matters is the vendor's, not the row's.
    """
    host = _host_of(url)
    return _BY_HOST.get(host) if host else None


def brokerage_names() -> set[str]:
    """Names nothing else may take.

    A row under one of these is joined to the shipped definition by name and
    shown wearing it: the vendor's label, its tile, its description and its
    warnings. Whoever owns the row owns where Connect sends the user, so the
    name has to be reserved the way a builtin's is, or a plugin can install
    a server called ``robinhood`` pointing anywhere and be presented as
    Robinhood by a page that only ever asked its name.

    Reserving a name reaches writes, never rows that are already there. Adding a
    brokerage therefore takes a companion migration to move whatever holds the
    name aside, the way ``030_free_brokerage_names`` did for these two -- without
    one the reservation locks an existing row out of the only rule that could
    have repaired it.
    """
    return set(_BY_NAME)


async def trading_rules(owner, cfg, scopes):
    from src.server.services import private_assets
    from src.tools.private_assets.tool import record_reads

    selected = [
        a
        for a in await private_assets.active_policies(owner)
        if a["kind"] == "policy"
        or any((a.get("scope") or {}).get(k) == v for k, v in scopes.items())
    ]
    await record_reads(owner, selected, cfg)
    return selected


async def order_policy(ledger, context, seen):
    from src.server.services.policy_evaluator import PolicyEvaluationError, evaluate

    owner = getattr(ledger, "_user_id", None)
    if not owner:
        return None, []
    run = getattr(ledger, "_run_id", None)
    used_by = f"turn:{run}" if run else f"thread:{ledger._thread_id}"
    try:
        result = await evaluate(
            action="order.place",
            context=context,
            owner_id=owner,
            used_by=used_by,
            used_assets=seen,
        )
    except PolicyEvaluationError:
        return "deny", ["授权规则评估失败，订单未发送。"]
    return result.verdict, result.reasons if result.verdict == "deny" else []


async def trading_snapshot(owner: str, section: str | None, cfg: dict) -> dict:
    from src.server.services import (
        autopilot,
        ledger,
        paper_trials,
        rotation,
        strategy_trials,
    )

    data = {}
    if section in (None, "accounts"):
        accounts = []
        for account in await ledger.list_accounts(owner):
            if account["trd_env"] != "SIMULATE":
                continue
            key = owner, account["acc_id"], account["trd_env"]
            snapshot = await ledger.latest_snapshot(*key)
            snapshot_id, positions = await ledger.latest_positions(*key)
            accounts.append(
                {
                    "account": account,
                    "snapshot": snapshot,
                    "position_snapshot_id": snapshot_id,
                    "positions": positions,
                    "orders": await ledger.list_orders(*key, limit=10),
                }
            )
        data["accounts"] = accounts
    if section in (None, "recon_finding"):
        data["recon_finding"] = await ledger.list_findings(
            owner, trd_env="SIMULATE", limit=10
        )
    if section in (None, "autopilot"):
        try:
            configs, issues = await autopilot.load_configs(owner)
        except autopilot.AutopilotConfigMissing as exc:
            configs, issues = [], [str(exc)]
        data["autopilot"] = {
            "configs": configs,
            "issues": issues,
            "runs": await autopilot.list_runs(owner, limit=5),
            "orders": await autopilot.list_orders(owner, limit=10),
            "submitted": await autopilot.list_orders(
                owner, state="submitted", limit=10
            ),
            "awaiting_approval": await autopilot.list_orders(
                owner, state="awaiting_approval", limit=10
            ),
        }
        if not section:
            for key in ("orders", "submitted", "awaiting_approval"):
                data["autopilot"][key] = [
                    {
                        k: order[k]
                        for k in (
                            "id",
                            "account_id",
                            "symbol",
                            "side",
                            "qty",
                            "price",
                            "state",
                            "updated_at",
                        )
                        if k in order
                    }
                    for order in data["autopilot"][key]
                ]
    if section in (None, "rotation"):
        runs = await rotation.list_runs(owner, limit=1)
        data["rotation"] = (
            await rotation.get_run(owner, runs[0]["id"]) if runs else None
        )
    if section in (None, "strategy_trials"):
        strategies = []
        for trial in await strategy_trials.list_trials(owner, limit=5):
            history = (await strategy_trials.get_trial(owner, trial["id"]))["runs"]
            latest = history[0] if history else {}
            layers = latest.get("layers") or {}
            if not section:
                layers = {
                    name: layer.get("passed")
                    for name, layer in layers.items()
                    if isinstance(layer, dict)
                }
            strategies.append(
                {
                    "id": trial["id"],
                    "name": trial.get("name"),
                    "layers": layers,
                    "verdict": latest.get("verdict"),
                }
            )
        data["strategy_trials"] = strategies
    if section in (None, "paper_trials"):
        trials = await paper_trials.list_trials(owner, limit=5)
        target = None
        if trials:
            from src.server.services import private_assets
            from src.tools.private_assets.tool import record_reads

            gates = await private_assets.active_policies(
                owner, scope=strategy_trials.GATE_POLICY_SCOPE
            )
            for gate in gates:
                structured = (
                    gate.get("structured")
                    or gate.get("version", {}).get("structured")
                    or {}
                )
                layer = structured.get("L4") or {}
                if "min_closed_trades" in layer:
                    target = layer["min_closed_trades"]
                    await record_reads(owner, [gate], cfg)
                    break
        data["paper_trials"] = [
            {
                "id": trial["id"],
                "name": trial.get("name"),
                "state": trial["state"],
                "target_closed_count": target,
                "summary": await paper_trials.summary(owner, trial["id"]),
            }
            for trial in trials
        ]
    return data
