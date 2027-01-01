# futu-opend

The local Futu OpenD MCP server (`mcp_servers/futu_opend/`) behind a loopback
streamable-HTTP wrapper (`python -m src.server.futu_opend_adapter`), the same
shape as `alternative_data`'s Monid adapter: the wrapper listens on
`127.0.0.1:7783` beside the backend and the egress relay dials it. OpenD itself
is reached through `FUTU_OPEND_HOST` / `FUTU_OPEND_PORT` (defaults
`127.0.0.1:11111`), read by the adapter process, never by the agent.

The read tools stay on the sandbox path. The three order tools
(`futu_place_order`, `futu_modify_order`, `futu_cancel_order`) are governed by
finance as a brokerage member (`futu`): they bind directly, so every call
becomes an order attempt the user approves through the order gate and the
relay admits only with the one execution token the approved attempt mints. The
sandbox wrappers do not carry them and the relay refuses a sandbox caller.

The server is declared with `auth: "futu_adapter"` (finance's credential
kind). When `FUTU_OPEND_ADAPTER_TOKEN` is set in the backend's environment the
relay sends it on every call as `Authorization: Bearer <token>`, and the
adapter (which reads the same variable) refuses any request without it. Leave
it unset and reads work with no token, as before.

The adapter registers the order tools only when both
`FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS=1` and `FUTU_OPEND_ADAPTER_TOKEN` are
set; the flag alone leaves them off and logs a warning. The token is what
keeps a local process on the loopback port from calling a write around the
approval flow. With the tools off, discovery lists the sixteen read tools and
no direct order tool is bound.

Use `trd_env=SIMULATE` and the exact `account_id` from `futu_list_accounts`.
Simulation placements use the owner's active order policies. A policy may
require confirmation or deny placement. REAL writes remain blocked.
The plugin list reports the adapter status from `GET /status` on port 7783.
Use the same token in the backend and adapter environments, and restart the
adapter after changing the order switch. A running adapter does not establish
that OpenD is signed in or that a ledger snapshot is current.

Run it with `uv run --with "futu-api==10.11.7108" --with "protobuf==6.33.6"
python -m src.server.futu_opend_adapter`, or in compose with the opt-in profile
(`docker compose --profile futu-opend up -d futu-opend-adapter`), which fetches
`futu-api` on first start rather than baking it into the backend image.
