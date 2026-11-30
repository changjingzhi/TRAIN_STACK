"""A 股规则：板块识别 / 涨跌停 / 费用 / 手数校验"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from ..config import BOARD_LIMITS, FeeConfig, LOT_SIZE, ST_GEM_LIMIT


def _d(x: float) -> Decimal:
    return Decimal(str(x))


def round_price(x: float) -> float:
    """价格四舍五入到分（A 股涨跌停价用 ROUND_HALF_UP，不能用 Python 的银行家舍入）"""
    return float(_d(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def round_money(x: float) -> float:
    return float(_d(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def board_of(symbol: str, is_st: bool = False) -> str:
    """按代码前缀判定板块"""
    code = symbol.split(".")[0].strip()
    if code.startswith(("300", "301")):
        return "GEM"
    if code.startswith(("688", "689")):
        return "STAR"
    if code.startswith(("8", "4", "920")):
        return "BSE"
    if is_st:
        return "ST"
    return "MAIN"


def limit_pct_of(symbol: str, is_st: bool) -> float:
    b = board_of(symbol, is_st)
    if b in ("GEM", "STAR") and is_st:
        return ST_GEM_LIMIT
    return BOARD_LIMITS[b]


@dataclass(frozen=True)
class PriceLimits:
    limit_pct: float
    up: float
    down: float


def price_limits(preclose: float, symbol: str, is_st: bool = False) -> PriceLimits:
    """涨跌停价。preclose 必须是真实前收（未复权）。"""
    pct = limit_pct_of(symbol, is_st)
    return PriceLimits(
        limit_pct=pct,
        up=round_price(preclose * (1 + pct)),
        down=round_price(preclose * (1 - pct)),
    )


@dataclass(frozen=True)
class Fees:
    commission: float
    stamp_tax: float
    transfer_fee: float

    @property
    def total(self) -> float:
        return round_money(self.commission + self.stamp_tax + self.transfer_fee)


def calc_fees(side: str, gross: float, cfg: FeeConfig = FeeConfig()) -> Fees:
    """side: buy / sell"""
    commission = max(cfg.commission_min, gross * cfg.commission_rate) if gross > 0 else 0.0
    stamp = gross * cfg.stamp_tax_rate if side == "sell" else 0.0
    transfer = gross * cfg.transfer_fee_rate
    return Fees(round_money(commission), round_money(stamp), round_money(transfer))


def check_lot(qty: int, side: str, holding: int = 0) -> str | None:
    """返回错误信息，None 表示通过"""
    if qty <= 0:
        return "数量必须大于 0"
    if side == "buy":
        if qty % LOT_SIZE != 0:
            return f"买入数量必须是 {LOT_SIZE} 股整数倍"
    else:
        if qty > holding:
            return "卖出数量超过持仓"
        # 卖出允许零股：仅当为零股清仓时
        if qty % LOT_SIZE != 0 and qty != holding:
            return "卖出零股只允许一次性清仓"
    return None
