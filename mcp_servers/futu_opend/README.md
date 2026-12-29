# Futu OpenD adapter (local OpenAPI)

A local stdio MCP server for a Futu OpenD instance running the Futu OpenAPI
(`futu-api`). First version: accounts, funds, positions, orders/deals (current
and historical), market snapshots, and order place/modify/cancel.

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
| `mcp_servers/futu_opend/adapter.py` | `FutuOpenD` client: typed calls, timeouts, error classification, `login_required` backoff, market tick rounding, idempotency-key passthrough. No trading policy. |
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
`futu_market_snapshot`.
Mutating: `futu_place_order`, `futu_modify_order`, `futu_cancel_order`.

Envelope: `{"ok": true, "data": ...}` or
`{"ok": false, "error": {"code", "message", "retryable",
"retry_after_seconds", "ret_code"}}`.

Error codes: `sdk_missing`, `timeout`, `connection`, `login_required`,
`invalid_argument`, `not_found`, `unsupported`, `rejected`, `source_error`.

## Contracts and quirks

- **`trd_env` is verbatim.** `REAL` / `SIMULATE` are passed exactly as given;
  the adapter has no allow/deny policy and does not default or rewrite it.
  Callers decide which accounts may trade.
- **Idempotency key.** `place_order` writes `idempotency_key` unchanged into
  OpenD's `remark` field (the only caller-controlled string OpenD keeps with
  an order) and echoes it back. `modify_order` / `cancel_order` have no remark
  field in OpenD; their key is echoed for correlation only.
- **Tick rounding.** US prices round to `0.01`; HK prices round to the HKEX
  spread table; other markets pass through. `place_order` and `modify_order`
  return both `requested_price` and the rounded `price`.
- **Timeouts.** The SDK has a hard 20s sync wait and can hang on connect. Each
  call runs on a daemon thread bounded by `FUTU_OPEND_TIMEOUT`.
- **`login_required` backoff.** Reads retry with exponential backoff (base
  0.5s, capped at 8s); order mutations never auto-retry and are surfaced with
  `retryable: true` and `retry_after_seconds`.
- **Stdout silence.** `futu`'s `FTLog` writes console logs to stdout at
  import/connect time. Import is wrapped with a stdout→stderr redirect and the
  `FTConsoleLog` handlers are pointed at stderr, so the stdio JSON-RPC stream
  stays clean.

## Not in this version

- Historical K-line bars (weekly quota; local cache does not count).
- Unlock-trade credentials: if OpenD requires unlocking trade for a real order,
  the caller unlocks it in OpenD; the adapter never handles passwords.
- Brokerage governance / order approval (`brokerage_capabilities`,
  `order_governance`) and brokerage catalog registration — next item.
- Simulated accounts do not support deal queries in OpenD
  (`模拟交易不支持成交数据` → `unsupported`).
