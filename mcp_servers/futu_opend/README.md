# Futu OpenD adapter (local OpenAPI)

A local stdio MCP server for a Futu OpenD instance running the Futu OpenAPI
(`futu-api`): accounts, funds, positions, orders/deals (current and
historical), market snapshots, history K-lines with a local cache and quota
lookup, option chains/quotes, market state, stock filtering, and order
place/modify/cancel.

## Design

LangAlpha's existing brokerages are vendor-hosted remote MCP servers with
OAuth; their tools reach the agent through the egress relay and are governed by
`brokerage_capabilities` / `brokerage_orders`. A local OpenD has no OAuth
endpoint, no per-account vendor address, and no place in that URL-keyed registry
yet, and order approval/governance is explicitly out of scope for this pass.
So the first version is a standalone local stdio MCP server that can be added
as a local MCP server now and later registered as a built-in connector family.

| File | Role |
|---|---|
| `mcp_servers/futu_opend/adapter.py` | `FutuOpenD` client: typed calls, timeouts, error classification, `login_required` backoff, market tick rounding, idempotency-key passthrough/dedupe. No trading policy. |
| `mcp_servers/futu_opend/history_store.py` | Local history bar cache: JSONL per (code, ktype, autype) plus a coverage index; `load_bars` fetches only uncovered date ranges, `quota_status` reports remaining slots. |
| `mcp_servers/futu_opend/server.py` | stdio MCP server (`MCPServer`) exposing `futu_*` tools with `{"ok", "data"}` / `{"ok", "error"}` envelopes. |
| `mcp_servers/futu_opend/README.md` | This file. |
| `tests/unit/mcp_servers/test_futu_opend.py` | Unit tests with a fake `futu` module (no live OpenD). |

The adapter does not import `futu` at module load. `futu-api==10.11.7108`
(requires `protobuf==6.33.6`) stays out of the backend dependency graph and is
loaded lazily; a missing SDK is reported as `sdk_missing`, not a crash.

## Configuration

Environment variables (all optional):

| Variable | Default | Meaning |
|---|---|---|
| `FUTU_OPEND_HOST` | `127.0.0.1` | OpenD host |
| `FUTU_OPEND_PORT` | `11111` | OpenD port |
| `FUTU_OPEND_TIMEOUT` | `30` | Per-call timeout in seconds (outer thread bound) |
| `FUTU_OPEND_LOGIN_RETRIES` | `2` | Backoff retries for `login_required` on reads (mutations never auto-retry) |
| `FUTU_HISTORY_DIR` | `./data/futu_history` | Local history K-line cache directory (`futu_history_kline`) |
| `FUTU_HISTORY_MAX_BYTES` | `268435456` (256 MiB) | Cache size cap; oldest series are evicted first (`0` disables eviction) |
| `FUTU_TRADE_UNLOCK_PASSWORD_MD5` | unset | Trade password MD5 for `unlock_trade`; never logged, echoed or shown in `repr`; unset = no auto-unlock (reads/writes proceed as before) |

Run the server with a Python environment that has both `futu-api` and `mcp`:

```bash
uv run --no-project --with "mcp==2.4.0" --with "futu-api==10.11.7108" --with "protobuf==6.33.6" \
  python mcp_servers/futu_opend/server.py
```

or register it as a local MCP server:

```json
{
  "futu_opend": {
    "type": "stdio",
    "command": "uv",
    "args": ["run", "--no-project", "--with", "mcp==2.4.0", "--with", "futu-api==10.11.7108",
             "--with", "protobuf==6.33.6", "python", "mcp_servers/futu_opend/server.py"],
    "env": { "FUTU_OPEND_HOST": "127.0.0.1", "FUTU_OPEND_PORT": "11111" }
  }
}
```

## Tools

Read-only: `futu_list_accounts`, `futu_account_info`, `futu_positions`,
`futu_orders`, `futu_order_history`, `futu_deals`, `futu_deal_history`,
`futu_market_snapshot`, `futu_history_kl_quota`, `futu_history_kline`,
`futu_cur_kline`, `futu_option_expiration_date`, `futu_option_chain`,
`futu_option_quote`, `futu_market_state`, `futu_stock_filter`.
Mutating: `futu_place_order`, `futu_modify_order`, `futu_cancel_order`.

Envelope: `{"ok": true, "data": ...}` or
`{"ok": false, "error": {"code", "message", "retryable",
"retry_after_seconds", "ret_code"}}`.

Error codes: `sdk_missing`, `timeout`, `connection`, `login_required`,
`outcome_unknown`, `invalid_argument`, `not_found`, `unsupported`,
`quota_exhausted`, `not_subscribed`, `no_rights`, `trade_locked`, `rejected`,
`source_error`.

## Contracts and quirks

- **Trade unlock.** OpenD requires `unlock_trade(password_md5=..., is_unlock=True)`
  on the trade connection before real-money trade APIs succeed, and it keeps
  that state per connection. The adapter opens a fresh `OpenSecTradeContext`
  per call, so the unlock is performed inside that same context whenever
  `FUTU_TRADE_UNLOCK_PASSWORD_MD5` (or `OpenDConfig.unlock_password_md5`) is
  set; `FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS=1` is still the only gate for
  order tools. Auto-unlock runs on writes only (`place_order`, `modify_order`,
  `cancel_order`): read queries (`accounts`, `positions`, `orders`, `deals`)
  never unlock and never fail because the password is wrong. No password is
  hardcoded, logged, echoed in results or shown in `repr(config)`. With no
  password configured every call runs exactly as before (no hard block, REAL
  included); an OpenD "未解锁/unlock" rejection comes back as `trade_locked`,
  non-retryable, with a hint naming the env var.

  With docker compose (`--profile futu-opend`), `docker-compose.yml` passes
  `FUTU_TRADE_UNLOCK_PASSWORD_MD5` through from the shell/.env (empty when
  unset), so export it before `docker compose ... up -d futu-opend-adapter`
  to enable auto-unlock there too.
  `FutuOpenD.unlock_trade(password_md5=None, is_unlock=True)` is available for
  direct/verification use. **No `futu_unlock_trade` MCP tool** is exposed:
  unlocking one short-lived connection would not affect the next call, and
  keeping it env-only avoids handing the credential to the model.

- **`trd_env` is verbatim.** `REAL` / `SIMULATE` are passed exactly as given;
  the adapter has no allow/deny policy and does not default or rewrite it.
  Callers decide which accounts may trade.
- **Idempotency key.** `place_order` writes `idempotency_key` unchanged into
  OpenD's `remark` field (the only caller-controlled string OpenD keeps with
  an order) and echoes it back. OpenD's `order_list_query` has no remark
  filter, so before sending, `place_order` reads today's orders for that
  account/market and scans their `remark` locally: a matching row returns the
  existing order with `deduplicated: true` and sends nothing. If that scan
  fails, nothing is sent and the error is returned. `modify_order` /
  `cancel_order` have no remark field in OpenD, so they cannot be deduplicated
  locally; their key is echoed for correlation only.
- **Write outcomes are never retryable.** `place_order`, `modify_order` and
  `cancel_order` never retry automatically. Any timeout or connection failure
  on a write is ambiguous (the order may already have been accepted before the
  answer was lost), so it is reported as `outcome_unknown` with
  `retryable: false`; the error envelope echoes `idempotency_key` for the
  caller to verify with `futu_orders` / `futu_order_history` before deciding
  whether to try again. Other write errors (including `login_required`) are
  also `retryable: false`.
- **Tick rounding.** US prices round to `0.01`; HK prices round to the HKEX
  spread table; other markets pass through. `place_order` and `modify_order`
  return both `requested_price` and the rounded `price`.
- **Timeouts.** The SDK has a hard 20s sync wait and can hang on connect. Each
  call runs on a daemon thread bounded by `FUTU_OPEND_TIMEOUT`. A timed-out
  thread cannot be killed and may still complete in OpenD; that is why a
  timed-out write is `outcome_unknown` and never retried.
- **`login_required` backoff.** Reads (trade and quote) retry with exponential
  backoff (base 0.5s, capped at 8s); an exhausted read carries
  `retryable: true` and `retry_after_seconds`. Order mutations never auto-retry
  and are always `retryable: false`.
- **Stdout silence.** `futu`'s `FTLog` writes console logs to stdout at
  import/connect time. Import is wrapped with a stdout→stderr redirect and the
  `FTConsoleLog` handlers are pointed at stderr (WARNING level), so the stdio
  JSON-RPC stream stays clean. Verified against local OpenD: the adapter's
  stdout carries only its own printed output; no `FTLog` line appears there.

## History K-lines and local cache

- **Quota is the caller's business.** The adapter reports `used` / `remain` /
  `detail` from `get_history_kl_quota(get_detail=True)` and enforces nothing.
- **`history_kline(code, start, end, ktype, autype)`** (`autype` accepts
  `QFQ`/`HFQ`/`NONE` and is lowercased for OpenD) follows OpenD's
  `page_req_key` until exhausted, requesting at most 1000 bars per page
  (OpenD's cap), and returns `list[dict]`.
- **`cur_kline(code, num, ktype, autype)`** subscribes the symbol on the
  call's quote context (OpenD requires a subscription for `get_cur_kline`) and
  clamps `num` to 1..1000; a failed subscribe is reported as its classified
  error instead of the later unsubscribed read error.
- **`option_expiration_date(code, start, end)`** — OpenD has no date parameter
  here; `start`/`end` filter `strike_time` inclusively. **`option_chain`**
  takes expiry dates as `start`/`end` (expired chains cannot be queried; the
  window is at most 30 days, enforced by OpenD). **`option_quote(legs)`** takes
  `{"code", "action", "quantity"}` per leg.
- **Local cache** (`history_store.py`): one JSONL file per
  `(code, ktype, autype)` in `FUTU_HISTORY_DIR`, keyed with normalized parts
  (`code`/`ktype` upper, `autype` lower; only `[A-Za-z0-9._-]` allowed and no
  `..`, so a name can never escape the cache directory), deduplicated on
  `(code, ktype, time_key)` and sorted by `time_key`; a `*.coverage.json`
  records fetched date ranges so `load_bars` requests only the gaps.
  - Only completed past ranges that returned data become coverage: today,
    future dates and empty answers are never marked covered and are requested
    again next time.
  - A damaged JSONL/coverage file is treated as absent and rebuilt from OpenD
    instead of raising.
  - Writes use a unique temp name (`mkstemp`) then atomic replace.
  - Files are evicted oldest-first once total bytes exceed
    `FUTU_HISTORY_MAX_BYTES` (default 256 MiB; `0` disables).
  - `futu_history_kline` uses this cache; a symbol already `used` in OpenD's
    weekly quota costs nothing to re-request, and a cached range costs no
    request at all.

## Not in this version

- Parquet storage (JSONL is used; swap in Parquet if bar volume grows).
- History K-line subscription limit enforcement / auth policy — belongs to
  the private-assets governance layer, not this adapter.
- Brokerage governance / order approval (`brokerage_capabilities`,
  `order_governance`) and brokerage catalog registration — next item.
- Simulated accounts do not support deal queries in OpenD
  (`模拟交易不支持成交数据` → `unsupported`).
