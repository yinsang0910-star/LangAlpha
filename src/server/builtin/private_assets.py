"""The owner's private assets: versioned constraints, approved by the owner only."""

from __future__ import annotations

from src.packs import HttpPart, Pack, ServerPart


def _http() -> HttpPart:
    from src.server.app.private_assets import router as private_assets_router

    return HttpPart(
        routers=(
            private_assets_router,  # /api/v1/private-assets/* - proposals, approval, PIT reads, search, usage
        ),
    )


PACK = Pack(name="server.private_assets", server=ServerPart(http=_http))
