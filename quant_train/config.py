"""全局配置与路径"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
CSV_DIR = DATA_DIR / "csv"
DB_PATH = DATA_DIR / "quant_train.db"
LAYOUT_DIR = DATA_DIR / "layouts"
EXPORT_DIR = DATA_DIR / "export"     # 导出根目录：{代码_名称}/{当日日期}/

for _p in (DATA_DIR, CSV_DIR, LAYOUT_DIR, EXPORT_DIR):
    _p.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- 交易默认参数


@dataclass(frozen=True)
class FeeConfig:
    """A 股费用（可配置，默认取现行标准）"""

    commission_rate: float = 0.00025   # 佣金 万 2.5
    commission_min: float = 5.0        # 最低 5 元
    stamp_tax_rate: float = 0.0005     # 印花税 0.05%，仅卖出
    transfer_fee_rate: float = 0.00001  # 过户费 0.001%，双向
    slippage_bps: float = 0.0          # 滑点（基点），默认 0

    def as_dict(self) -> dict:
        return {
            "commission_rate": self.commission_rate,
            "commission_min": self.commission_min,
            "stamp_tax_rate": self.stamp_tax_rate,
            "transfer_fee_rate": self.transfer_fee_rate,
            "slippage_bps": self.slippage_bps,
        }


DEFAULT_FEE = FeeConfig()

# 成交模型
FILL_MODEL_CLOSE = "close"          # 当日收盘价成交（当前采用）
FILL_MODEL_NEXT_OPEN = "next_open"  # 次日开盘价成交
FILL_MODEL_LIMIT = "limit"          # 限价挂单

DEFAULT_FILL_MODEL = FILL_MODEL_CLOSE

# 板块涨跌幅限制
BOARD_LIMITS: dict[str, float] = {
    "MAIN": 0.10,     # 主板 60/00
    "GEM": 0.20,      # 创业板 300/301
    "STAR": 0.20,     # 科创板 688/689
    "BSE": 0.30,      # 北交所 8xx/4xx
    "ST": 0.05,       # ST 主板 5%
}
ST_GEM_LIMIT = 0.20   # 创业板/科创板 ST 仍为 20%

LOT_SIZE = 100        # 一手 100 股

# 时间推进限制
WAIT_OPTIONS = [10, 30, 60, 120]   # 秒
DEFAULT_WAIT_SECONDS = 30

INITIAL_CASH = 100_000.0


def default_settings() -> dict:
    return {
        "wait_seconds": DEFAULT_WAIT_SECONDS,
        "wait_enabled": True,
        "fill_model": DEFAULT_FILL_MODEL,
        "initial_cash": INITIAL_CASH,
        "max_position_pct": 1.0,     # 单票最大仓位
        "color_scheme": "cn",        # cn = 红涨绿跌
        "adjust": "qfq",
    }
