"""撮合引擎

当前采用 FILL_MODEL_CLOSE：以当日收盘价成交（用户确认）
- 停牌不可成交
- 一字涨停买不到 / 一字跌停卖不掉
- 资金不足 / 可卖不足 直接拒单
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import (FILL_MODEL_CLOSE, FILL_MODEL_LIMIT, FILL_MODEL_NEXT_OPEN,
                      FeeConfig)
from .account import Position
from .rules import Fees, calc_fees, price_limits, round_money, round_price


@dataclass
class Bar:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    preclose: float | None = None
    tradestatus: int = 1
    is_st: int = 0
    amount: float | None = None
    pct_chg: float | None = None


@dataclass
class OrderRequest:
    side: str               # buy / sell
    qty: int
    order_type: str = "market"   # market / limit
    limit_price: float | None = None


@dataclass
class MatchResult:
    side: str
    ok: bool
    price: float = 0.0
    qty: int = 0
    gross: float = 0.0
    fees: Fees | None = None
    reason: str = ""
    note: str = ""

    @property
    def cash_delta(self) -> float:
        if not self.ok or self.fees is None:
            return 0.0
        if self.side == "buy":
            return round_money(-self.gross - self.fees.total)
        return round_money(self.gross - self.fees.total)


EPS = 0.005


def match(symbol: str, req: OrderRequest, bar: Bar, pos: Position, cash: float,
          fee_cfg: FeeConfig = FeeConfig(), fill_model: str = FILL_MODEL_CLOSE,
          slippage_bps: float = 0.0) -> MatchResult:
    def reject(reason: str) -> MatchResult:
        return MatchResult(req.side, False, reason=reason)

    if bar.tradestatus == 0:
        return reject("当日停牌，无法成交")

    preclose = bar.preclose if bar.preclose and bar.preclose > 0 else bar.close
    lim = price_limits(preclose, symbol, bool(bar.is_st))

    # 一字板：全天封死
    if req.side == "buy" and bar.low >= lim.up - EPS:
        return reject(f"一字涨停（{lim.up:.2f}），买不到")
    if req.side == "sell" and bar.high <= lim.down + EPS:
        return reject(f"一字跌停（{lim.down:.2f}），卖不掉")

    # 成交价
    base = bar.open if fill_model == FILL_MODEL_NEXT_OPEN else bar.close

    price = base
    note = ""
    if req.order_type == "limit":
        lp = req.limit_price or 0.0
        if fill_model == FILL_MODEL_LIMIT:
            if req.side == "buy":
                if bar.low > lp + EPS:
                    return reject(f"限价 {lp:.2f} 未触及（最低 {bar.low:.2f}）")
                price = min(lp, bar.open)
            else:
                if bar.high < lp - EPS:
                    return reject(f"限价 {lp:.2f} 未触及（最高 {bar.high:.2f}）")
                price = max(lp, bar.open)
            note = "限价成交"
        else:
            # close 模型 + 限价：作为"可接受价格上限/下限"校验
            if req.side == "buy" and base > lp + EPS:
                return reject(f"收盘价 {base:.2f} 高于限价 {lp:.2f}")
            if req.side == "sell" and base < lp - EPS:
                return reject(f"收盘价 {base:.2f} 低于限价 {lp:.2f}")

    if slippage_bps:
        adj = price * (1 + slippage_bps / 10000.0) if req.side == "buy" else \
            price * (1 - slippage_bps / 10000.0)
        price = round_price(adj)
        note = (note + " " if note else "") + f"含滑点 {slippage_bps:g}bp"

    price = round_price(min(max(price, lim.down), lim.up))

    gross = round_money(price * req.qty)
    fees = calc_fees(req.side, gross, fee_cfg)

    if req.side == "buy":
        if gross + fees.total > cash + 1e-6:
            return reject(f"可用资金不足（需 {gross + fees.total:,.2f}，可用 {cash:,.2f}）")
    else:
        if req.qty > pos.available_qty:
            return reject(f"可卖数量不足（可卖 {pos.available_qty}，"
                          f"T+1 冻结 {pos.frozen_qty}）")

    return MatchResult(req.side, True, price=price, qty=req.qty, gross=gross,
                       fees=fees, reason="", note=note)
