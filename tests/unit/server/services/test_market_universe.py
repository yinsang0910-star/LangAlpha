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


def test_real_filter_wire_bounds():
    import pytest

    pytest.importorskip("futu")
    from futu.common.pb.Qot_StockFilter_pb2 import BaseFilter
    from src.server.services.market_universe import _filters

    request = BaseFilter()
    (field,) = _filters([dict(stock_field="CUR_PRICE", filter_min=2, filter_max=8)])
    field.fill_request_pb(request)
    wire = BaseFilter.FromString(request.SerializeToString())
    assert wire.HasField("isNoFilter") and wire.isNoFilter is False
    assert wire.HasField("filterMin") and wire.filterMin == 2
    assert wire.HasField("filterMax") and wire.filterMax == 8
