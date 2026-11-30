"""账户与持仓：现金流唯一经由 cash_ledger，期末可对账"""
from __future__ import annotations

from dataclasses import dataclass

from ..db import Database
from .rules import Fees, round_money


@dataclass
class Position:
    symbol: str
    qty: int = 0
    available_qty: int = 0
    frozen_qty: int = 0
    frozen_date: str | None = None
    avg_cost: float = 0.0
    realized_pnl: float = 0.0


def load_position(db: Database, session_id: int, symbol: str) -> Position:
    row = db.query_one(
        "SELECT * FROM positions WHERE session_id = ? AND symbol = ?", (session_id, symbol)
    )
    if row is None:
        return Position(symbol)
    return Position(
        symbol=row["symbol"],
        qty=row["qty"],
        available_qty=row["available_qty"],
        frozen_qty=row["frozen_qty"],
        frozen_date=row["frozen_date"],
        avg_cost=row["avg_cost"],
        realized_pnl=row["realized_pnl"],
    )


def save_position(db: Database, session_id: int, pos: Position, now: str) -> None:
    db.conn.execute(
        """INSERT INTO positions(session_id, symbol, qty, available_qty, frozen_qty,
                                 frozen_date, avg_cost, realized_pnl, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?)
           ON CONFLICT(session_id, symbol) DO UPDATE SET
             qty=excluded.qty, available_qty=excluded.available_qty,
             frozen_qty=excluded.frozen_qty, frozen_date=excluded.frozen_date,
             avg_cost=excluded.avg_cost, realized_pnl=excluded.realized_pnl,
             updated_at=excluded.updated_at""",
        (session_id, pos.symbol, pos.qty, pos.available_qty, pos.frozen_qty,
         pos.frozen_date, pos.avg_cost, pos.realized_pnl, now),
    )


def cash_balance(db: Database, session_id: int) -> float:
    row = db.query_one(
        "SELECT balance_after FROM cash_ledger WHERE session_id = ? ORDER BY id DESC LIMIT 1",
        (session_id,),
    )
    if row is not None:
        return float(row["balance_after"])
    srow = db.query_one("SELECT initial_cash FROM sessions WHERE id = ?", (session_id,))
    return float(srow["initial_cash"]) if srow else 0.0


def _append_ledger(db: Database, session_id: int, date: str, type_: str,
                   delta: float, balance: float, ref_id: int | None,
                   memo: str, now: str) -> None:
    db.conn.execute(
        """INSERT INTO cash_ledger(session_id, trade_date, type, delta, balance_after,
                                   ref_id, memo, created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (session_id, date, type_, round_money(delta), round_money(balance), ref_id, memo, now),
    )


def apply_buy(db: Database, session_id: int, date: str, symbol: str,
              price: float, qty: int, fees: Fees, fill_id: int | None, now: str) -> Position:
    """买入：现金减少（含费用），持仓增加并冻结至下一交易日（T+1）"""
    gross = round_money(price * qty)
    total_cost = round_money(gross + fees.total)
    pos = load_position(db, session_id, symbol)
    new_qty = pos.qty + qty
    # 成本价摊入买入费用，贴近券商"摊薄成本"
    new_cost = ((pos.avg_cost * pos.qty) + total_cost) / new_qty if new_qty else 0.0
    pos.qty = new_qty
    pos.avg_cost = round(new_cost, 4)
    pos.frozen_qty += qty
    pos.frozen_date = date
    save_position(db, session_id, pos, now)
    bal = cash_balance(db, session_id) - total_cost
    _append_ledger(db, session_id, date, "buy", -total_cost, bal, fill_id,
                   f"买入 {symbol} {qty}@{price:.2f} 费{fees.total:.2f}", now)
    return pos


def apply_sell(db: Database, session_id: int, date: str, symbol: str,
               price: float, qty: int, fees: Fees, fill_id: int | None, now: str) -> Position:
    """卖出：现金增加（扣费用），持仓减少并结转已实现盈亏"""
    gross = round_money(price * qty)
    net = round_money(gross - fees.total)
    pos = load_position(db, session_id, symbol)
    pos.realized_pnl = round_money(pos.realized_pnl + (price - pos.avg_cost) * qty - fees.total)
    pos.qty = max(0, pos.qty - qty)
    pos.available_qty = max(0, pos.available_qty - qty)
    if pos.qty == 0:
        pos.avg_cost = 0.0
    save_position(db, session_id, pos, now)
    bal = cash_balance(db, session_id) + net
    _append_ledger(db, session_id, date, "sell", net, bal, fill_id,
                   f"卖出 {symbol} {qty}@{price:.2f} 费{fees.total:.2f}", now)
    return pos


def unfreeze_for_new_day(db: Database, session_id: int, symbol: str,
                         new_date: str, now: str) -> None:
    """T+1：跨日解冻"""
    pos = load_position(db, session_id, symbol)
    if pos.frozen_qty > 0 and (pos.frozen_date is None or new_date > pos.frozen_date):
        pos.available_qty += pos.frozen_qty
        pos.frozen_qty = 0
        pos.frozen_date = None
        save_position(db, session_id, pos, now)


def reconcile(db: Database, session_id: int) -> tuple[float, float, bool]:
    """对账：账本是唯一真相，init 行已包含初始资金

    返回 (账本 delta 之和, 最后一行的 balance_after, 是否一致)
    """
    rows = db.query("SELECT delta FROM cash_ledger WHERE session_id = ? ORDER BY id", (session_id,))
    computed = round_money(sum(float(r["delta"]) for r in rows))
    actual = cash_balance(db, session_id)
    return (computed, actual, abs(computed - actual) < 0.01)
