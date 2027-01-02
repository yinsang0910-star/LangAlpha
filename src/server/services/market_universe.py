"""Read-only OpenD screening. Keep each market's failure local."""


def _filters(specs):
    if not specs:
        return []
    from futu import SimpleFilter, StockField

    filters = []
    for spec in specs:
        field = SimpleFilter()
        field.is_no_filter = False
        field.stock_field = getattr(StockField, spec["stock_field"])
        field.filter_min = spec.get("filter_min")
        field.filter_max = spec.get("filter_max")
        filters.append(field)
    return filters


def stock_filter(api, market, screen):
    codes = set()
    options = dict(screen)
    options.pop("account_id", None)
    options["filter_list"] = _filters(options.get("filter_list"))
    while True:
        rows = api.stock_filter(market, **options)
        codes.update(
            r["code"] for r in rows if r["code"].startswith(market + ".")
        )
        if not rows or rows[-1].get("last_page", True):
            break
        options["begin"] = options.get("begin", 0) + len(rows)
    return sorted(codes)


def discover(api, screens, held):
    from scripts.ops.aodink_market import fetch_snapshots

    snapshots = []
    errors = {}
    for market, screen in screens.items():
        currency = {"HK": "HKD", "US": "USD"}[market]
        codes = {c for c in held if c.startswith(market + ".")}
        try:
            codes.update(stock_filter(api, market, screen))
        except Exception as exc:
            errors[market] = f"stock_filter: {exc}"
        try:
            ordered = sorted(codes)
            # OpenD allows at most 400 securities per snapshot request.
            for i in range(0, len(ordered), 400):
                batch = ordered[i : i + 400]
                for row in fetch_snapshots(batch, api):
                    if (
                        row["code"] not in batch
                        or row["currency"] != currency
                        or row["market"] != market
                    ):
                        raise ValueError(f"foreign snapshot {row['code']}")
                    snapshots.append(row)
        except Exception as exc:
            errors[market] = f"{errors.get(market, '')} market_snapshot: {exc}"
    return [s["code"] for s in snapshots], snapshots, errors
