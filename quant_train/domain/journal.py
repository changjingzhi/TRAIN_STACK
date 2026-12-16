"""成交回放：已实现盈亏 + 持仓期间最大浮亏 + 持仓天数

用于决策日志 / 交易记录展示「这笔买卖赚了多少、持仓期间最深亏了多少、拿了几天」。
只依赖 K 线与成交序列，不碰数据库。
"""
from __future__ import annotations


def _field(obj, key: str, default=None):
    """同时兼容 dataclass/对象属性、dict 与 sqlite3.Row"""
    if isinstance(obj, dict):
        return obj.get(key, default)
    if hasattr(obj, key):
        return getattr(obj, key)
    try:
        return obj[key]
    except (KeyError, IndexError, TypeError):
        return default


def _fees(fill) -> float:
    return (float(_field(fill, "commission", 0) or 0)
            + float(_field(fill, "stamp_tax", 0) or 0)
            + float(_field(fill, "transfer_fee", 0) or 0))


def _index_by_date(bars) -> dict[str, int]:
    return {str(_field(b, "date")): i for i, b in enumerate(bars)}


def _low(bars, i: int) -> float:
    return float(_field(bars[i], "low", 0.0) or 0.0)


def _holding_days(entry_i: int, exit_i: int) -> int:
    """持仓天数：含开仓日与平仓日的交易日数（买入当天算第 1 天）"""
    return max(1, int(exit_i) - int(entry_i) + 1)


def _replay(bars, fills):
    """按时间顺序回放成交，逐笔产出卖出时的持仓信息

    yield (fill, qty_before, avg_cost, entry_index, exit_index, fee)
    """
    idx = _index_by_date(bars)
    qty = 0
    cost = 0.0
    entry: int | None = None
    last = len(bars) - 1 if bars else 0
    for f in fills:
        side = str(_field(f, "side", ""))
        q = int(_field(f, "qty", 0) or 0)
        price = float(_field(f, "price", 0) or 0)
        fee = _fees(f)
        i = idx.get(str(_field(f, "trade_date", "")), last)
        if side == "buy":
            if qty <= 0:
                entry = i
            qty += q
            cost += price * q + fee
            continue
        if qty <= 0:
            continue
        avg = cost / qty
        yield f, qty, avg, (entry if entry is not None else i), i, fee
        closed = min(q, qty)
        cost -= avg * closed
        qty -= closed
        if qty <= 0:
            qty, cost, entry = 0, 0.0, None


def closed_trade_info(bars, fills) -> dict[int, dict]:
    """{卖出成交 id: {pnl, pnl_pct, max_float_loss, max_float_loss_pct, avg_cost,
    entry_date, exit_date, holding_days}}

    - pnl：该笔卖出的已实现盈亏（已扣卖出费用）
    - max_float_loss：从开仓到卖出当天，按每日最低价计算的最深浮亏（负数或 0）
    - holding_days：从开仓到卖出当天的交易日数（含开仓日与平仓日）
    """
    out: dict[int, dict] = {}
    dates = [str(_field(b, "date")) for b in bars]
    for f, qty, avg, entry, exit_i, fee in _replay(bars, fills):
        price = float(_field(f, "price", 0) or 0)
        q = int(_field(f, "qty", 0) or 0)
        closed = min(q, qty)
        pnl = (price - avg) * closed - fee
        lo = min((_low(bars, k) for k in range(entry, exit_i + 1)), default=avg)
        mfl = (lo - avg) * closed
        fid = int(_field(f, "id", 0) or 0)
        out[fid] = {
            "pnl": pnl,
            "pnl_pct": (pnl / (avg * closed) * 100) if avg * closed else 0.0,
            "max_float_loss": mfl,
            "max_float_loss_pct": (lo / avg - 1) * 100 if avg else 0.0,
            "avg_cost": avg,
            "entry_date": dates[entry] if 0 <= entry < len(dates) else "",
            "exit_date": str(_field(f, "trade_date", "")),
            "holding_days": _holding_days(entry, exit_i),
        }
    return out


def holding_info(bars, fills) -> dict | None:
    """当前仍持有的仓位：成本、开仓日、持仓期间最大浮亏、持仓天数（按已揭示 K 线）"""
    idx = _index_by_date(bars)
    qty = 0
    cost = 0.0
    entry: int | None = None
    for f in fills:
        side = str(_field(f, "side", ""))
        q = int(_field(f, "qty", 0) or 0)
        price = float(_field(f, "price", 0) or 0)
        fee = _fees(f)
        if side == "buy":
            if qty <= 0:
                entry = idx.get(str(_field(f, "trade_date", "")), 0)
            qty += q
            cost += price * q + fee
        elif qty > 0:
            avg = cost / qty
            closed = min(q, qty)
            cost -= avg * closed
            qty -= closed
            if qty <= 0:
                qty, cost, entry = 0, 0.0, None
    if qty <= 0 or not bars:
        return None
    avg = cost / qty
    i = len(bars) - 1
    j0 = entry if entry is not None else 0
    lo = min((_low(bars, k) for k in range(j0, i + 1)), default=avg)
    return {
        "qty": qty,
        "avg_cost": avg,
        "entry_date": str(_field(bars[j0], "date")),
        "max_float_loss": (lo - avg) * qty,
        "max_float_loss_pct": (lo / avg - 1) * 100 if avg else 0.0,
        "low": lo,
        "holding_days": _holding_days(j0, i),
    }


def average_holding_days(bars, fills) -> float | None:
    """已平仓交易的平均持仓天数；尚无平仓交易返回 None"""
    infos = closed_trade_info(bars, fills)
    if not infos:
        return None
    days = [int(v.get("holding_days", 0) or 0) for v in infos.values()]
    return sum(days) / len(days)
