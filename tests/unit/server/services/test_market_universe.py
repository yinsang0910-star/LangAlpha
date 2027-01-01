def test_market_isolation():
    from src.server.services.market_universe import discover

    class Quotes:
        def stock_filter(self, market, **kwargs):
            if market == "HK":
                raise RuntimeError("limited")
            return [{"code": "US.A"}, {"code": "HK.00700"}]

        def market_snapshot(self, codes):
            return [{"code": c} for c in codes]

    codes, _, errors = discover(Quotes(), {"HK": {}, "US": {}}, ["US.B"])
    assert set(codes) == {"US.A", "US.B"} and "limited" in errors["HK"]


def test_filter_page_sdk_shape():
    from types import SimpleNamespace
    from scripts.ops.aodink_market import ScreeningOpenD
    from mcp_servers.futu_opend.adapter import OpenDConfig

    api = ScreeningOpenD(OpenDConfig.from_env())
    assert api._settle((0, (False, 2, [SimpleNamespace(stock_code="US.A")]))) == [
        {"code": "US.A", "last_page": False}
    ]
