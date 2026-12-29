# futu-opend

The local Futu OpenD MCP server (`mcp_servers/futu_opend/`) behind a loopback
streamable-HTTP wrapper (`python -m src.server.futu_opend_adapter`), the same
shape as `alternative_data`'s Monid adapter: the wrapper listens on
`127.0.0.1:7783` beside the backend and the egress relay dials it. OpenD itself
is reached through `FUTU_OPEND_HOST` / `FUTU_OPEND_PORT` (defaults
`127.0.0.1:11111`), read by the adapter process, never by the agent.

Only the read tools are offered (`tools` in `plugin.json`). The three order
tools (`futu_place_order`, `futu_modify_order`, `futu_cancel_order`) are
withheld until they can run on the governed direct path: a sandbox tool call is
not one interceptable event and carries no execution token, so offering them
here would bypass the order approval flow. The adapter does not register them
either unless `FUTU_OPEND_ADAPTER_ENABLE_ORDER_TOOLS=1` is set (the loopback
server has no credential of its own, so a local process could otherwise call
them directly).

Run it with `uv run --with "futu-api==10.11.7108" --with "protobuf==6.33.6"
python -m src.server.futu_opend_adapter`, or in compose with the opt-in profile
(`docker compose --profile futu-opend up -d futu-opend-adapter`), which fetches
`futu-api` on first start rather than baking it into the backend image.
