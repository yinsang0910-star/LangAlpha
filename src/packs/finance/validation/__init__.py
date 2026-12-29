"""Five-layer validation engine and real brokerage fee model for finance.

五层验证引擎与真实费率模型（纯 Python，无表、无网络）。
"""

from src.packs.finance.validation.backtest import (
    TEMPLATE_DEFAULTS,
    run_backtest,
)
from src.packs.finance.validation.fees import (
    DEFAULT_FEE_SCHEDULE,
    FeeBreakdown,
    FeeMode,
    FeeSchedule,
    HkOptionRates,
    HkStockRates,
    UsOptionRates,
    UsStockRates,
    compute_fee,
    hk_option_fee,
    hk_option_settlement,
    hk_stock_fee,
    us_option_fee,
    us_option_settlement,
    us_stock_fee,
)
from src.packs.finance.validation.gates import (
    DEFAULT_CONFIG,
    evaluate_layers,
    merge_config,
)
from src.packs.finance.validation.metrics import (
    BootstrapCI,
    DeflatedSharpe,
    PboResult,
    block_bootstrap_ci,
    deflated_sharpe_ratio,
    max_drawdown,
    mean_return,
    pbo_cscv,
    sharpe_ratio,
    worst_tail_mean,
)

__all__ = [
    "BootstrapCI",
    "DEFAULT_CONFIG",
    "DEFAULT_FEE_SCHEDULE",
    "DeflatedSharpe",
    "FeeBreakdown",
    "FeeMode",
    "FeeSchedule",
    "HkOptionRates",
    "HkStockRates",
    "PboResult",
    "TEMPLATE_DEFAULTS",
    "UsOptionRates",
    "UsStockRates",
    "block_bootstrap_ci",
    "compute_fee",
    "deflated_sharpe_ratio",
    "evaluate_layers",
    "hk_option_fee",
    "hk_option_settlement",
    "hk_stock_fee",
    "max_drawdown",
    "mean_return",
    "merge_config",
    "pbo_cscv",
    "run_backtest",
    "sharpe_ratio",
    "us_option_fee",
    "us_option_settlement",
    "us_stock_fee",
    "worst_tail_mean",
]
