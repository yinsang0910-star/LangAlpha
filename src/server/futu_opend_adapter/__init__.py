"""The Futu OpenD adapter: the local stdio MCP server on loopback HTTP.

The egress relay dials it beside the backend (`127.0.0.1:7783/mcp`) for the
``futu_opend`` bundle, which is how a local OpenD reaches the agent through
the relay without the computer ever seeing the OpenD address. It serves the
exact tool surface `mcp_servers/futu_opend/server.py` declares; the tools
themselves and their ``{"ok", "data"}` envelopes are unchanged.

Run it with ``python -m src.server.futu_opend_adapter``. OpenD is reached at
``FUTU_OPEND_HOST`` / ``FUTU_OPEND_PORT`` (default ``127.0.0.1:11111``).
"""

