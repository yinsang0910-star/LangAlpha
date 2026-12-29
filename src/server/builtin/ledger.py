"""The broker account ledger: OpenD sync, stored snapshots and recon findings."""

from __future__ import annotations

from src.packs import HttpPart, Pack, ServerPart


def _http() -> HttpPart:
    from src.server.app.ledger import router as ledger_router

    return HttpPart(
        routers=(
            ledger_router,  # /api/v1/ledger/* - accounts, snapshots, orders, sync, findings
        ),
    )


PACK = Pack(name="server.ledger", server=ServerPart(http=_http))
