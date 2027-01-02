"""Futu OpenD adapter: one thin, faithful wrapper over the local OpenD SDK.

The adapter owns only engineering contracts -- typed inputs, timeouts, error
classification, simulation-only writes and idempotency-key passthrough.

Known SDK quirks handled here:
- ``futu`` logs to stdout at import/connect time, so a stdio MCP server must
  silence it before anything is written to the protocol stream;
- the SDK's enums are plain strings, so callers pass ``trd_env``/``market``
  values verbatim;
- synchronous calls wait up to 20s internally; an outer daemon-thread timeout
  bounds connection attempts that would otherwise hang;
- ``login_required`` answers are retried with backoff for reads, never for
  order mutations (a mutation is surfaced as retryable instead);
- US prices round to 0.01 and HK prices to the HKEX spread table; the
  unrounded and rounded values are both returned.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import math
import os
import re
import sys
import threading
import time
from datetime import UTC, datetime
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 11111
_DEFAULT_TIMEOUT = 30.0
_DEFAULT_LOGIN_RETRIES = 2
_DEFAULT_BACKOFF_BASE = 0.5
_MAX_BACKOFF = 8.0


@dataclass(frozen=True)
class OpenDConfig:
    """Where OpenD listens and how long one SDK call may take."""

    host: str = _DEFAULT_HOST
    port: int = _DEFAULT_PORT
    timeout_seconds: float = _DEFAULT_TIMEOUT
    login_retries: int = _DEFAULT_LOGIN_RETRIES
    login_backoff_base: float = _DEFAULT_BACKOFF_BASE
    #: MD5 of the trade password; never logged, echoed or shown in repr.
    unlock_password_md5: str | None = field(default=None, repr=False)

    allow_real_writes: bool = False

    @classmethod
    def from_env(cls) -> OpenDConfig:
        unlock_md5 = (os.environ.get("FUTU_TRADE_UNLOCK_PASSWORD_MD5") or "").strip()
        return cls(
            host=os.environ.get("FUTU_OPEND_HOST", _DEFAULT_HOST),
            port=int(os.environ.get("FUTU_OPEND_PORT", _DEFAULT_PORT)),
            timeout_seconds=float(
                os.environ.get("FUTU_OPEND_TIMEOUT", _DEFAULT_TIMEOUT)
            ),
            login_retries=int(
                os.environ.get("FUTU_OPEND_LOGIN_RETRIES", _DEFAULT_LOGIN_RETRIES)
            ),
            unlock_password_md5=unlock_md5 or None,
        )


class FutuAdapterError(Exception):
    """One classified OpenD failure. Never leaks a raw SDK exception."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after_seconds: float | None = None,
        ret_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.ret_code = ret_code
        self.requested_at = self.returned_at = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "retry_after_seconds": self.retry_after_seconds,
            "ret_code": self.ret_code,
            **(
                {"requested_at": self.requested_at, "returned_at": self.returned_at}
                if self.requested_at
                else {}
            ),
        }


def require_write_env(
    account_id: Any, trd_env: str, *, allow_real: bool = False
) -> None:
    if (
        (trd_env != "SIMULATE" and not (allow_real is True and trd_env == "REAL"))
        or not str(account_id).isdecimal()
        or int(account_id) <= 0
    ):
        raise FutuAdapterError(
            "forbidden", "writes require an explicit verified SIMULATE account"
        )


def verify_write_account(
    account_id: Any, trd_env: str, accounts, *, allow_real: bool = False
) -> None:
    require_write_env(account_id, trd_env, allow_real=allow_real)
    if {
        a.get("trd_env") for a in accounts if str(a.get("acc_id")) == str(account_id)
    } != {trd_env}:
        raise FutuAdapterError("forbidden", "cannot verify SIMULATE account with OpenD")


def is_option(code: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:(?:US|HK)\.)?[A-Z0-9]+\d{6}[CP]\d+(?:\.\d+)?(?:\.(?:US|HK))?",
            code.upper(),
        )
    )


# --- price ticks -----------------------------------------------------------


def contract_multiplier(code: str, multiplier=None) -> float:
    if not is_option(code):
        return 1
    if multiplier in (None, "N/A", "", 0):
        return 100
    value = float(multiplier)
    if not math.isfinite(value) or value <= 0:
        raise FutuAdapterError("invalid_argument", "invalid option multiplier")
    return value


def tick_size(market: str, price: float) -> Decimal | None:
    """Smallest price increment for ``market`` at ``price``, or None if unknown.

    US equities trade in cents. HK equities follow the HKEX spread table
    (effective 2026-08-03, upper bound inclusive); other markets pass through.
    """
    m = (market or "").upper()
    if m == "US":
        return Decimal("0.01")
    if m != "HK":
        return None
    p = Decimal(str(price))
    for upper, tick in (
        (Decimal("0.25"), Decimal("0.001")),
        (Decimal("10"), Decimal("0.005")),
        (Decimal("20"), Decimal("0.01")),
        (Decimal("50"), Decimal("0.02")),
        (Decimal("100"), Decimal("0.05")),
        (Decimal("200"), Decimal("0.1")),
        (Decimal("500"), Decimal("0.2")),
        (Decimal("1000"), Decimal("0.5")),
        (Decimal("2000"), Decimal("1")),
        (Decimal("5000"), Decimal("2")),
    ):
        if p <= upper:
            return tick
    return Decimal("5")


def round_price(market: str, price: float, *, code: str = "") -> float:
    """Round ``price`` to the market's tick, half up. Unknown markets unchanged."""
    if price is None:
        return price
    if market.upper() == "HK" and is_option(code):
        return float(price)
    tick = tick_size(market, float(price))
    if tick is None:
        return float(price)
    rounded = (Decimal(str(price)) / tick).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    ) * tick
    return float(rounded)


# --- error classification ---------------------------------------------------

_TIMEOUT_HINTS = ("timeout", "超时")
_CONNECTION_HINTS = (
    "connection lost",
    "not connected",
    "connection closed",
    "connect timeout",
    "context status bad",
    "invalid connid",
    "connectionlost",
    "notconnected",
    "connectionclosed",
    "abnormal event timeout",
)
_LOGIN_HINTS = ("login_required", "login required", "未登录", "登录")
_LOCKED_HINTS = (
    "unlock_trade",
    "unlock trade",
    "trade not unlocked",
    "未解锁",
    "解锁",
    "unlock",
)
_QUOTA_HINTS = ("额度", "quota")
_NOT_SUBSCRIBED_HINTS = ("请先订阅", "未订阅", "not subscribed", "subscribe")
_NO_RIGHTS_HINTS = (
    "没有权限",
    "无权限",
    "no_rights",
    "no rights",
    "not authorized",
    "permission",
)
_UNSUPPORTED_HINTS = ("不支持", "not support", "unsupported")
_NOT_FOUND_HINTS = ("unknown stock", "未知股票", "nonexisting", "not exist", "不存在")
_INVALID_HINTS = (
    "parameter",
    "param ",
    "invalid",
    "wrong",
    "参数",
    "should be",
    "type of",
    "不能超过",
    "跨度",
    "cannot exceed",
)
_REJECT_HINTS = ("reject", "拒绝")


def classify_error(message: str, ret_code: int | None = None) -> FutuAdapterError:
    """Map an OpenD failure message onto a stable error classification."""
    text = str(message or "").strip() or "OpenD returned an error"
    lowered = text.lower()
    if any(h in lowered for h in _TIMEOUT_HINTS):
        return FutuAdapterError(
            "timeout", text, retryable=True, ret_code=ret_code, retry_after_seconds=1.0
        )
    if any(h in lowered for h in _CONNECTION_HINTS):
        return FutuAdapterError(
            "connection",
            text,
            retryable=True,
            ret_code=ret_code,
            retry_after_seconds=1.0,
        )
    if any(h in lowered for h in _LOCKED_HINTS):
        return FutuAdapterError(
            "trade_locked",
            f"{text} (set FUTU_TRADE_UNLOCK_PASSWORD_MD5 or call unlock_trade)",
            ret_code=ret_code,
        )
    if any(h in lowered for h in _LOGIN_HINTS):
        return FutuAdapterError(
            "login_required", text, retryable=True, ret_code=ret_code
        )
    if any(h in lowered for h in _UNSUPPORTED_HINTS):
        return FutuAdapterError("unsupported", text, ret_code=ret_code)
    if any(h in lowered for h in _QUOTA_HINTS):
        return FutuAdapterError("quota_exhausted", text, ret_code=ret_code)
    if any(h in lowered for h in _NOT_SUBSCRIBED_HINTS):
        return FutuAdapterError("not_subscribed", text, ret_code=ret_code)
    if any(h in lowered for h in _NO_RIGHTS_HINTS):
        return FutuAdapterError("no_rights", text, ret_code=ret_code)
    if any(h in lowered for h in _NOT_FOUND_HINTS):
        return FutuAdapterError("not_found", text, ret_code=ret_code)
    if any(h in lowered for h in _REJECT_HINTS):
        return FutuAdapterError("rejected", text, ret_code=ret_code)
    if any(h in lowered for h in _INVALID_HINTS):
        return FutuAdapterError("invalid_argument", text, ret_code=ret_code)
    return FutuAdapterError("source_error", text, ret_code=ret_code)


_WRITE_UNKNOWN_CODES = frozenset({"timeout", "connection"})


def _write_error(exc: FutuAdapterError, timing) -> FutuAdapterError:
    """Normalize an error raised on an order-writing path.

    A timeout or connection failure on a write is ambiguous: the SDK call may
    have been accepted before the answer was lost. It is reported as
    ``outcome_unknown``, never auto-retried, and never left retryable -- the
    caller verifies by order query using its idempotency key instead.
    """
    code = "outcome_unknown" if exc.code in _WRITE_UNKNOWN_CODES else exc.code
    error = FutuAdapterError(code, exc.message, retryable=False, ret_code=exc.ret_code)
    if timing:
        error.requested_at = timing["requested_at"]
        error.returned_at = timing.get("returned_at") or datetime.now(UTC).isoformat()
    return error


# --- SDK loading and log silencing -----------------------------------------


def _import_futu() -> Any:
    """Import ``futu`` with its stdout console logging redirected to stderr.

    The SDK's ``FTLog`` captures ``sys.stdout`` when the module is imported
    and writes connect/disconnect chatter there -- fatal for a stdio MCP
    server, whose stdout is the JSON-RPC stream.
    """
    with contextlib.redirect_stdout(sys.stderr):
        try:
            futu = importlib.import_module("futu")
        except ImportError as exc:
            raise FutuAdapterError(
                "sdk_missing",
                "futu-api is not installed in this Python environment "
                "(install futu-api==10.11.7108 with protobuf==6.33.6)",
            ) from exc
    _silence_futu_console_logging()
    return futu


def _silence_futu_console_logging() -> None:
    """Point the SDK's console logger at stderr, at WARNING and above."""
    console = logging.getLogger("FTConsoleLog")
    for handler in console.handlers:
        if hasattr(handler, "setStream"):
            try:
                handler.setStream(sys.stderr)
            except (OSError, ValueError):
                pass
    if console.handlers:
        console.setLevel(logging.WARNING)


# --- normalization helpers --------------------------------------------------


def _clean(value: Any) -> Any:
    """JSON-safe scalar/container conversion; NaN and Infinity become None."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _clean(value.item())
        except (ValueError, TypeError):
            pass
    if hasattr(value, "tolist"):
        try:
            return _clean(value.tolist())
        except (ValueError, TypeError):
            pass
    return str(value)


def _records(data: Any) -> list[dict[str, Any]]:
    """Convert a futu DataFrame (or already-list payload) to clean records."""
    if data is None or isinstance(data, str):
        return []
    if hasattr(data, "empty") and hasattr(data, "to_dict"):
        if data.empty:
            return []
        data = data.to_dict(orient="records")
    if isinstance(data, dict):
        return [_clean(data)]
    if isinstance(data, Iterable):
        return [
            _clean(dict(row)) if not isinstance(row, dict) else _clean(row)
            for row in data
        ]
    return []


def _market_of(code: str, fallback: str | None = None) -> str | None:
    prefix, _, suffix = code.partition(".")
    return suffix if suffix in ("US", "HK") else (prefix if suffix else fallback)


class FutuOpenD:
    """Synchronous OpenD client. One context per call; nothing retained."""

    def __init__(
        self,
        config: OpenDConfig | None = None,
        *,
        futu_module: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or OpenDConfig.from_env()
        self._futu_module = futu_module
        self._sleep = sleep

    # -- plumbing ----------------------------------------------------------

    def _futu(self) -> Any:
        if self._futu_module is None:
            self._futu_module = _import_futu()
        return self._futu_module

    def _run_bounded(self, fn: Callable[[], Any]) -> Any:
        """Run ``fn`` on a daemon thread, failing with ``timeout`` after config."""
        box: dict[str, Any] = {}

        def target() -> None:
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised on caller
                box["error"] = exc

        thread = threading.Thread(target=target, name="futu-opend-call", daemon=True)
        thread.start()
        thread.join(self.config.timeout_seconds)
        if thread.is_alive():
            # shortcut: a timed-out SDK call cannot be killed from Python and
            # keeps its thread until the SDK's own 20s wait returns.
            raise FutuAdapterError(
                "timeout",
                f"OpenD call exceeded {self.config.timeout_seconds}s",
                retryable=True,
                retry_after_seconds=1.0,
            )
        if "error" in box:
            exc = box["error"]
            if isinstance(exc, FutuAdapterError):
                raise exc
            raise classify_error(f"{type(exc).__name__}: {exc}") from exc
        return box.get("value")

    def _trade_call(
        self,
        market: str,
        invoke: Callable[[Any], Any],
        *,
        read_only: bool = True,
        auto_unlock: bool = True,
        write_account: tuple[int, str] | None = None,
        timing: dict | None = None,
    ) -> list[dict[str, Any]]:
        futu = self._futu()
        attempts = self.config.login_retries if read_only else 0

        def once() -> Any:
            def in_ctx() -> Any:
                ctx = futu.OpenSecTradeContext(
                    filter_trdmarket=market,
                    host=self.config.host,
                    port=self.config.port,
                    security_firm="N/A",
                )
                try:
                    if write_account is not None:
                        verify_write_account(
                            *write_account,
                            self._settle(ctx.get_acc_list()),
                            allow_real=self.config.allow_real_writes,
                        )
                    # OpenD keeps unlock state per connection, so unlock inside
                    # the same context the call runs on. Writes only: a bad
                    # password must not break read queries.
                    if (
                        auto_unlock
                        and not read_only
                        and self.config.unlock_password_md5
                    ):
                        self._unlock_ctx(ctx, self.config.unlock_password_md5)
                    if timing is None:
                        return invoke(ctx)
                    timing["requested_at"] = datetime.now(UTC).isoformat()
                    try:
                        return invoke(ctx)
                    finally:
                        timing["returned_at"] = datetime.now(UTC).isoformat()
                finally:
                    ctx.close()

            return self._run_bounded(in_ctx)

        for attempt in range(attempts + 1):
            try:
                return self._settle(once())
            except FutuAdapterError as exc:
                if exc.code != "login_required" or attempt >= attempts:
                    if exc.code == "login_required":
                        exc.retry_after_seconds = min(
                            self.config.login_backoff_base * (2**attempt), _MAX_BACKOFF
                        )
                    raise
                self._sleep(
                    min(self.config.login_backoff_base * (2**attempt), _MAX_BACKOFF)
                )
        raise AssertionError("unreachable")  # pragma: no cover

    def _quote_call(
        self,
        invoke: Callable[[Any], Any],
        *,
        settle: Callable[[Any], Any] | None = None,
    ) -> Any:
        futu = self._futu()
        settle_fn = settle or self._settle

        def once() -> Any:
            def in_ctx() -> Any:
                ctx = futu.OpenQuoteContext(
                    host=self.config.host, port=self.config.port
                )
                try:
                    return invoke(ctx)
                finally:
                    ctx.close()

            return self._run_bounded(in_ctx)

        for attempt in range(self.config.login_retries + 1):
            try:
                return settle_fn(once())
            except FutuAdapterError as exc:
                if exc.code != "login_required" or attempt >= self.config.login_retries:
                    if exc.code == "login_required":
                        exc.retry_after_seconds = min(
                            self.config.login_backoff_base * (2**attempt), _MAX_BACKOFF
                        )
                    raise
                self._sleep(
                    min(self.config.login_backoff_base * (2**attempt), _MAX_BACKOFF)
                )
        raise AssertionError("unreachable")  # pragma: no cover

    def _settle_payload(self, result: Any) -> Any:
        if not isinstance(result, tuple) or len(result) < 2:
            raise FutuAdapterError(
                "source_error", f"unexpected OpenD return: {result!r}"
            )
        ret, data = result[0], result[1]
        if ret != 0:
            raise classify_error(
                str(data), ret_code=int(ret) if isinstance(ret, int) else None
            )
        return data

    def _settle(self, result: Any) -> list[dict[str, Any]]:
        return _records(self._settle_payload(result))

    @staticmethod
    def _int(value: Any, name: str) -> int:
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise FutuAdapterError(
                "invalid_argument", f"{name} must be an integer"
            ) from exc

    @staticmethod
    def _require(value: Any, name: str) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            raise FutuAdapterError("invalid_argument", f"{name} is required")
        return str(value)

    def _unlock_ctx(self, ctx: Any, password_md5: str) -> None:
        res = ctx.unlock_trade(password_md5=password_md5, is_unlock=True)
        if not isinstance(res, tuple) or len(res) < 2:
            raise FutuAdapterError("source_error", f"unexpected OpenD return: {res!r}")
        ret, data = res[0], res[1]
        if ret != 0:
            raise classify_error(
                str(data), ret_code=int(ret) if isinstance(ret, int) else None
            )

    def unlock_trade(
        self,
        password_md5: str | None = None,
        *,
        is_unlock: bool = True,
        market: str = "N/A",
    ) -> dict[str, Any]:
        """Unlock (or lock) trade on a fresh trade context with the password MD5.

        The MD5 comes from the argument or ``FUTU_TRADE_UNLOCK_PASSWORD_MD5``;
        it is never echoed, logged or put into an error. OpenD keeps unlock
        state per connection. Only authorized writes with ``trd_env == "REAL"``
        and a configured MD5 use ``auto_unlock``. SIMULATE writes and reads
        never unlock automatically.
        """
        md5 = (password_md5 or self.config.unlock_password_md5 or "").strip()
        if not md5:
            raise FutuAdapterError(
                "invalid_argument",
                "unlock password MD5 is not configured: set "
                "FUTU_TRADE_UNLOCK_PASSWORD_MD5",
            )
        self._trade_call(
            market,
            lambda ctx: ctx.unlock_trade(password_md5=md5, is_unlock=bool(is_unlock)),
            read_only=False,
            auto_unlock=False,
        )
        return {"unlocked": bool(is_unlock)}

    # -- accounts / reads --------------------------------------------------

    def list_accounts(self) -> list[dict[str, Any]]:
        """All accounts OpenD exposes, across every market."""
        rows = self._trade_call("N/A", lambda ctx: ctx.get_acc_list())
        keep = (
            "acc_id",
            "trd_env",
            "acc_type",
            "sim_acc_type",
            "security_firm",
            "trdmarket_auth",
            "acc_status",
            "acc_role",
        )
        return [{k: row.get(k) for k in keep if k in row} for row in rows]

    def account_info(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        currency: str | None = None,
        asset_category: str | None = None,
        refresh_cache: bool = False,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "trd_env": str(trd_env),
            "acc_id": self._int(account_id, "account_id"),
            "refresh_cache": bool(refresh_cache),
        }
        if currency:
            kwargs["currency"] = currency
        if asset_category:
            kwargs["asset_category"] = asset_category
        rows = self._trade_call(market, lambda ctx: ctx.accinfo_query(**kwargs))
        return rows[0] if rows else {}

    def positions(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        code: str = "",
        refresh_cache: bool = False,
    ) -> list[dict[str, Any]]:
        return self._trade_call(
            market,
            lambda ctx: ctx.position_list_query(
                code=code,
                trd_env=str(trd_env),
                acc_id=self._int(account_id, "account_id"),
                refresh_cache=bool(refresh_cache),
            ),
        )

    def orders(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        order_id: str = "",
        status_filter_list: Sequence[str] | None = None,
        code: str = "",
        start: str = "",
        end: str = "",
        refresh_cache: bool = False,
    ) -> list[dict[str, Any]]:
        return self._trade_call(
            market,
            lambda ctx: ctx.order_list_query(
                order_id=order_id,
                status_filter_list=list(status_filter_list or ()),
                code=code,
                start=start,
                end=end,
                trd_env=str(trd_env),
                acc_id=self._int(account_id, "account_id"),
                refresh_cache=bool(refresh_cache),
            ),
        )

    def order_history(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        start: str,
        end: str,
        status_filter_list: Sequence[str] | None = None,
        code: str = "",
    ) -> list[dict[str, Any]]:
        self._require(start, "start")
        self._require(end, "end")
        return self._trade_call(
            market,
            lambda ctx: ctx.history_order_list_query(
                status_filter_list=list(status_filter_list or ()),
                code=code,
                start=start,
                end=end,
                trd_env=str(trd_env),
                acc_id=self._int(account_id, "account_id"),
            ),
        )

    def order_fees(
        self, account_id: int, trd_env: str, market: str, order_ids: Sequence[str]
    ) -> list[dict[str, Any]]:
        return self._trade_call(
            market,
            lambda ctx: ctx.order_fee_query(
                order_id_list=list(order_ids),
                trd_env=trd_env,
                acc_id=self._int(account_id, "account_id"),
            ),
        )

    def deals(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        code: str = "",
        refresh_cache: bool = False,
    ) -> list[dict[str, Any]]:
        return self._trade_call(
            market,
            lambda ctx: ctx.deal_list_query(
                code=code,
                trd_env=str(trd_env),
                acc_id=self._int(account_id, "account_id"),
                refresh_cache=bool(refresh_cache),
            ),
        )

    def deal_history(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        start: str,
        end: str,
        code: str = "",
    ) -> list[dict[str, Any]]:
        self._require(start, "start")
        self._require(end, "end")
        return self._trade_call(
            market,
            lambda ctx: ctx.history_deal_list_query(
                code=code,
                start=start,
                end=end,
                trd_env=str(trd_env),
                acc_id=self._int(account_id, "account_id"),
            ),
        )

    def market_snapshot(self, codes: Sequence[str]) -> list[dict[str, Any]]:
        requested = [str(c) for c in codes if str(c).strip()]
        if not requested:
            raise FutuAdapterError("invalid_argument", "codes is required")
        return self._quote_call(lambda ctx: ctx.get_market_snapshot(requested))

    # -- history, options, screeners ---------------------------------------

    def history_kl_quota(self, detail: bool = True) -> dict[str, Any]:
        """History-K-line quota for this account: used, remain, and detail rows.

        OpenD counts quota per symbol per week; a symbol already `used` this
        week costs nothing to request again.
        """
        data = self._quote_call(
            lambda ctx: ctx.get_history_kl_quota(get_detail=bool(detail)),
            settle=self._settle_payload,
        )
        used, remain, rows = (
            data if isinstance(data, tuple) and len(data) >= 3 else (None, None, ())
        )
        return {
            "used": _clean(used),
            "remain": _clean(remain),
            "detail": _records(rows) if detail else [],
        }

    def history_kline(
        self,
        code: str,
        start: str,
        end: str,
        ktype: str = "K_DAY",
        autype: str = "QFQ",
        *,
        page_size: int = 1000,
    ) -> list[dict[str, Any]]:
        """All bars in [start, end], following OpenD's page key to the end.

        ``autype`` is case-insensitive (``QFQ`` -> OpenD's ``qfq``).
        """
        code = self._require(code, "code")
        self._require(start, "start")
        self._require(end, "end")
        max_count = max(1, min(self._int(page_size, "page_size"), 1000))

        def fetch(ctx: Any) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            page_key: Any = None
            seen: set[Any] = set()
            while True:
                res = ctx.request_history_kline(
                    code=code,
                    start=start,
                    end=end,
                    ktype=str(ktype),
                    autype=str(autype).lower(),
                    max_count=max_count,
                    page_req_key=page_key,
                )
                if not isinstance(res, tuple) or len(res) < 2:
                    raise FutuAdapterError(
                        "source_error", f"unexpected OpenD return: {res!r}"
                    )
                ret, data = res[0], res[1]
                if ret != 0:
                    raise classify_error(
                        str(data), ret_code=int(ret) if isinstance(ret, int) else None
                    )
                rows.extend(_records(data))
                page_key = res[2] if len(res) > 2 else None
                if not page_key or page_key in seen:
                    return rows
                seen.add(page_key)

        return self._quote_call(fetch, settle=lambda value: value)

    def cur_kline(
        self,
        code: str,
        num: int = 100,
        ktype: str = "K_DAY",
        autype: str = "QFQ",
    ) -> list[dict[str, Any]]:
        """Most recent ``num`` bars (max 1000); subscribes for this call only.

        A failed subscription is reported as its classified error, not hidden
        behind the later unsubscribed read error.
        """
        code = self._require(code, "code")
        count = max(1, min(self._int(num, "num"), 1000))

        def fetch(ctx: Any) -> Any:
            sub = ctx.subscribe([code], [str(ktype)])
            if isinstance(sub, tuple) and len(sub) >= 2 and sub[0] != 0:
                raise classify_error(
                    str(sub[1]),
                    ret_code=int(sub[0]) if isinstance(sub[0], int) else None,
                )
            return ctx.get_cur_kline(
                code=code,
                num=count,
                ktype=str(ktype),
                autype=str(autype).lower(),
            )

        return self._quote_call(fetch)

    def option_expiration_date(
        self,
        code: str,
        start: str | None = None,
        end: str | None = None,
        *,
        index_option_type: str = "NORMAL",
    ) -> list[dict[str, Any]]:
        """Option expiry dates for an underlying, optionally filtered to [start, end].

        OpenD returns the whole expiry list; start/end filter strike_time here.
        """
        code = self._require(code, "code")
        rows = self._quote_call(
            lambda ctx: ctx.get_option_expiration_date(
                code=code, index_option_type=str(index_option_type)
            )
        )
        return [
            row
            for row in rows
            if (not start or str(row.get("strike_time", "")) >= start)
            and (not end or str(row.get("strike_time", "")) <= end)
        ]

    def option_chain(
        self,
        code: str,
        start: str | None = None,
        end: str | None = None,
        option_type: str = "ALL",
        *,
        index_option_type: str = "NORMAL",
    ) -> list[dict[str, Any]]:
        """Option chain contracts for an underlying; start/end are expiry dates."""
        code = self._require(code, "code")
        return self._quote_call(
            lambda ctx: ctx.get_option_chain(
                code=code,
                index_option_type=str(index_option_type),
                start=start,
                end=end,
                option_type=str(option_type),
            )
        )

    def option_quote(self, legs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Quotes for option legs ``{"code", "action", "quantity"}`` (action BUY/SELL)."""
        if not legs:
            raise FutuAdapterError("invalid_argument", "legs is required")
        futu = self._futu()
        parsed = []
        for leg in legs:
            row = leg if isinstance(leg, dict) else {}
            obj = futu.OptionStrategyLeg()
            obj.code = self._require(row.get("code"), "legs[].code")
            obj.action = self._require(row.get("action") or "BUY", "legs[].action")
            try:
                obj.quantity = float(row.get("quantity", 1))
            except (TypeError, ValueError) as exc:
                raise FutuAdapterError(
                    "invalid_argument", "legs[].quantity must be a number"
                ) from exc
            if obj.quantity <= 0:
                raise FutuAdapterError(
                    "invalid_argument", "legs[].quantity must be positive"
                )
            parsed.append(obj)
        return self._quote_call(lambda ctx: ctx.get_option_quote(parsed))

    def market_state(self, codes: Sequence[str]) -> list[dict[str, Any]]:
        """Trading state of each market for the given securities."""
        requested = [str(c) for c in codes if str(c).strip()]
        if not requested:
            raise FutuAdapterError("invalid_argument", "codes is required")
        return self._quote_call(lambda ctx: ctx.get_market_state(requested))

    def stock_filter(
        self,
        market: str,
        *,
        filter_list: Sequence[Any] | None = None,
        plate_code: str | None = None,
        begin: int = 0,
        num: int = 200,
    ) -> list[dict[str, Any]]:
        """OpenD stock screener (get_stock_filter) over a market or plate."""
        market = self._require(market, "market")
        kwargs: dict[str, Any] = {
            "market": market,
            "filter_list": list(filter_list or ()),
            "begin": self._int(begin, "begin"),
            "num": self._int(num, "num"),
        }
        if plate_code:
            kwargs["plate_code"] = plate_code
        return self._quote_call(lambda ctx: ctx.get_stock_filter(**kwargs))

    # -- orders ------------------------------------------------------------

    def place_order(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        code: str,
        trd_side: str,
        qty: float,
        price: float | None = None,
        order_type: str = "NORMAL",
        time_in_force: str = "DAY",
        remark: str | None = None,
        idempotency_key: str | None = None,
        fill_outside_rth: bool = False,
        session: str = "N/A",
    ) -> dict[str, Any]:
        """Place one order. The account must match the requested environment.

        An ``idempotency_key`` is written to Futu's ``remark`` field unchanged
        (the field is the only caller-controlled string OpenD keeps with an
        order) and echoed back. OpenD cannot filter orders by remark, so before
        sending, today's orders for this account/market are scanned for that
        key: a match returns the existing order with ``deduplicated: true`` and
        sends nothing. A failed scan sends nothing either.

        Writes never retry automatically; a timeout or connection failure comes
        back as ``outcome_unknown`` for the caller to verify by order query.
        """
        timing = {}
        try:
            self._require(code, "code")
            self._require(trd_side, "trd_side")
            require_write_env(
                account_id, trd_env, allow_real=self.config.allow_real_writes
            )
            requested_price = float(price) if price is not None else 0.0
            effective_market = _market_of(code, market) or market
            rounded_price = round_price(effective_market, requested_price, code=code)
            order_remark = idempotency_key if idempotency_key is not None else remark
            if idempotency_key:
                existing = [
                    row
                    for row in self.orders(
                        account_id,
                        trd_env,
                        market,
                        refresh_cache=True,
                    )
                    if row.get("remark") == idempotency_key
                ]
                if existing:
                    return {
                        "orders": existing,
                        "requested_price": requested_price,
                        "price": existing[0].get("price", rounded_price),
                        "idempotency_key": idempotency_key,
                        "deduplicated": True,
                    }
            rows = self._trade_call(
                market,
                lambda ctx: ctx.place_order(
                    price=rounded_price,
                    qty=float(qty),
                    code=code,
                    trd_side=str(trd_side),
                    order_type=str(order_type),
                    trd_env=str(trd_env),
                    acc_id=self._int(account_id, "account_id"),
                    remark=order_remark,
                    time_in_force=str(time_in_force),
                    fill_outside_rth=bool(fill_outside_rth),
                    session=str(session),
                ),
                read_only=False,
                timing=timing,
                write_account=(account_id, trd_env),
                auto_unlock=trd_env == "REAL",
            )
            return {
                "orders": rows,
                **timing,
                "requested_price": requested_price,
                "price": rounded_price,
                "idempotency_key": idempotency_key,
                "deduplicated": False,
            }
        except FutuAdapterError as exc:
            raise _write_error(exc, timing) from exc

    def modify_order(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        order_id: str,
        qty: float = 0,
        price: float | None = 0,
        op: str = "NORMAL",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        timing = {}
        try:
            self._require(order_id, "order_id")
            require_write_env(
                account_id, trd_env, allow_real=self.config.allow_real_writes
            )
            requested_price = float(price) if price is not None else 0.0
            code = ""
            if market.upper() == "HK" and requested_price and op != "CANCEL":
                orders = self.orders(account_id, trd_env, market, order_id=order_id)
                code = next(
                    (
                        str(r["code"])
                        for r in orders
                        if str(r.get("order_id")) == str(order_id) and r.get("code")
                    ),
                    "",
                )
                self._require(code, "order code")
            rounded_price = round_price(market, requested_price, code=code)
            rows = self._trade_call(
                market,
                lambda ctx: ctx.modify_order(
                    modify_order_op=str(op),
                    order_id=str(order_id),
                    qty=float(qty),
                    price=rounded_price,
                    trd_env=str(trd_env),
                    acc_id=self._int(account_id, "account_id"),
                ),
                read_only=False,
                timing=timing,
                write_account=(account_id, trd_env),
                auto_unlock=trd_env == "REAL",
            )
            return {
                "orders": rows,
                **timing,
                "op": op,
                "requested_price": requested_price,
                "price": rounded_price,
                "idempotency_key": idempotency_key,
            }
        except FutuAdapterError as exc:
            raise _write_error(exc, timing) from exc

    def cancel_order(
        self,
        account_id: int,
        trd_env: str,
        market: str,
        *,
        order_id: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self.modify_order(
            account_id,
            trd_env,
            market,
            order_id=order_id,
            op="CANCEL",
            idempotency_key=idempotency_key,
        )
