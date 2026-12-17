"""会话编排：把领域层、数据库、等待机制串起来

所有对外动作（下单 / 推进 / 决策 / 统计）都在这里开事务，保证：
- UI 只读状态，不直接写库
- 一次动作要么整体成功，要么整体回滚
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import (DEFAULT_FEE, DEFAULT_FILL_MODEL, FILL_MODEL_CLOSE,
                     FILL_MODEL_NEXT_OPEN, FeeConfig)
from .db import Database
from .domain import account, journal, market_context
from .domain.matcher import Bar, MatchResult, OrderRequest, match
from .domain.rules import (check_lot, max_buyable_qty, price_limits, round_money,
                           round_price)
from .domain.signals import SignalResult, evaluate as evaluate_signal

# 大盘指数优先级：沪深300 → 上证指数 → 深证成指 → 创业板指
INDEX_PREFERENCE = ("000300.SH", "000001.SH", "399001.SZ", "399006.SZ")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _replay_closed_trades(fills: list[dict]) -> list[dict]:
    """按时间顺序回放成交（移动加权成本），逐笔卖出计算已实现盈亏

    口径与 stats() 完全一致：
    - 买入成本含成交额、佣金、过户费
    - 卖出盈亏 = (卖价 − 成本价) × 股数 − 佣金 − 印花税 − 过户费
    返回 [{fill_id, pnl, trade_date, created_at}]（每笔卖出平仓一条）。
    """
    qty = 0
    avg = 0.0
    out: list[dict] = []
    for f in fills:
        if f["side"] == "buy":
            new_qty = qty + f["qty"]
            cost = avg * qty + f["gross"] + f["commission"] + f["transfer_fee"]
            avg = cost / new_qty if new_qty else 0.0
            qty = new_qty
        else:
            pnl = ((f["price"] - avg) * f["qty"]
                   - (f["commission"] + f["stamp_tax"] + f["transfer_fee"]))
            out.append({
                "fill_id": int(f["id"]),
                "pnl": float(pnl),
                "trade_date": f["trade_date"],
                "created_at": f.get("created_at") or "",
            })
            qty = max(0, qty - f["qty"])
            if qty == 0:
                avg = 0.0
    return out


def _date_of(raw) -> date | None:
    """从 ISO 时间字符串里取日期（YYYY-MM-DD）；无法解析返回 None"""
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _summarize_trades(rows: list[dict]) -> dict:
    """胜率汇总：笔数 / 胜 / 负 / 胜率 / 平均持仓天数 / 已实现盈亏

    无交易的窗口 win_rate 为 None；无持仓天数数据时 avg_holding_days 为 None。
    """
    trades = len(rows)
    wins = sum(1 for r in rows if r["win"])
    losses = trades - wins
    holds = [float(r["holding_days"]) for r in rows
             if r.get("holding_days") is not None]
    return {
        "trades": trades,
        "wins": wins,
        "losses": losses,
        "win_rate": (wins / trades * 100) if trades else None,
        "avg_holding_days": (sum(holds) / len(holds)) if holds else None,
        "realized": round_money(sum(r["pnl"] for r in rows)),
    }


@dataclass
class SessionState:
    session_id: int
    symbol: str
    adjust: str
    dates: list[str]
    cursor_index: int
    cursor_date: str
    bar: Bar
    cash: float
    qty: int
    available_qty: int
    frozen_qty: int
    avg_cost: float
    market_value: float
    equity: float
    float_pnl: float
    return_pct: float
    initial_cash: float
    realized_pnl: float
    at_end: bool
    progress: tuple[int, int]     # (当前第几天, 总天数)
    start_index: int = 0
    warmup: int = 60
    name: str = ""                # 标的名称（如「平安银行」）
    est_price: float = 0.0        # 撮合估计成交价（已考虑涨跌停钳价）
    max_buy_qty: int = 0          # 当前可用资金满仓能买多少股（含手续费）


class TradingService:
    def __init__(self, db: Database):
        self.db = db
        self._bars_cache: dict[tuple[str, str], list[Bar]] = {}

    # ------------------------------------------------------------ 基础查询
    def symbols(self) -> list[dict]:
        """可训练标的（不含指数）"""
        rows = self.db.query(
            """SELECT b.symbol AS symbol, COUNT(*) AS n, MIN(b.date) AS d0,
                      MAX(b.date) AS d1, COALESCE(i.name, '') AS name
               FROM bars b LEFT JOIN instruments i ON i.symbol = b.symbol
               WHERE COALESCE(i.board, '') <> 'INDEX'
               GROUP BY b.symbol ORDER BY b.symbol""")
        return [dict(r) for r in rows]

    def index_symbols(self) -> list[dict]:
        rows = self.db.query(
            """SELECT symbol, COALESCE(name, symbol) AS name FROM instruments
               WHERE board='INDEX' ORDER BY symbol""")
        return [dict(r) for r in rows]

    def index_range(self) -> tuple[str, str]:
        """已导入大盘指数的日期范围；没有指数返回 ('', '')"""
        row = self.db.query_one(
            """SELECT MIN(b.date) AS d0, MAX(b.date) AS d1 FROM bars b
               JOIN instruments i ON i.symbol = b.symbol
               WHERE i.board = 'INDEX'""")
        if not row:
            return "", ""
        return (row["d0"] or ""), (row["d1"] or "")

    def symbol_name(self, symbol: str) -> str:
        """标的名称：查 instruments；没有或等于代码时返回空串"""
        row = self.db.query_one("SELECT name FROM instruments WHERE symbol=?", (symbol,))
        name = (row["name"] or "").strip() if row else ""
        return "" if name == symbol else name

    def display_symbol(self, symbol: str) -> str:
        """「代码 名称」形式的展示文本"""
        name = self.symbol_name(symbol)
        return f"{symbol} {name}".strip()

    def available_range(self, symbol: str, adjust: str = "qfq") -> tuple[str, str, int]:
        row = self.db.query_one(
            "SELECT MIN(date) d0, MAX(date) d1, COUNT(*) n FROM bars WHERE symbol=? AND adjust=?",
            (symbol, adjust))
        if not row or not row["n"]:
            return ("", "", 0)
        return (row["d0"], row["d1"], int(row["n"]))

    def date_by_trading_days(self, symbol: str, start_date: str, days: int,
                             adjust: str = "qfq") -> str | None:
        """从 start_date 起第 days 个交易日的日期（含起始日当天）

        新建训练时用「训练长度（月）× 21 个交易日」推算结束日期；
        超出已有行情时收敛到最后一个交易日，由调用方校验区间。
        """
        bars = self.load_bars(symbol, adjust)
        idx = next((i for i, b in enumerate(bars) if b.date >= start_date), None)
        if idx is None:
            return None
        j = min(idx + max(0, int(days) - 1), len(bars) - 1)
        return bars[j].date

    def load_bars(self, symbol: str, adjust: str = "qfq") -> list[Bar]:
        key = (symbol, adjust)
        if key in self._bars_cache:
            return self._bars_cache[key]
        rows = self.db.query(
            """SELECT date, open, high, low, close, volume, preclose, pct_chg,
                      tradestatus, is_st, amount
               FROM bars WHERE symbol=? AND adjust=? ORDER BY date""", (symbol, adjust))
        bars = [Bar(date=r["date"], open=r["open"], high=r["high"], low=r["low"],
                    close=r["close"], volume=r["volume"], preclose=r["preclose"],
                    pct_chg=r["pct_chg"], tradestatus=r["tradestatus"] or 1,
                    is_st=r["is_st"] or 0, amount=r["amount"]) for r in rows]
        self._bars_cache[key] = bars
        return bars

    def invalidate_cache(self) -> None:
        self._bars_cache.clear()

    # ------------------------------------------------------------ 数据管理
    def symbol_overview(self) -> list[dict]:
        """已导入数据概览：代码 / 名称 / K 线数 / 区间 / 训练局数 / 导入批次"""
        rows = self.db.query(
            """SELECT b.symbol AS symbol, COALESCE(i.name, '') AS name,
                      COALESCE(i.board, '') AS board,
                      COUNT(*) AS n, MIN(b.date) AS d0, MAX(b.date) AS d1,
                      GROUP_CONCAT(DISTINCT b.adjust) AS adjusts,
                      (SELECT COUNT(*) FROM sessions s WHERE s.symbol = b.symbol) AS sessions,
                      (SELECT COUNT(*) FROM import_batches ib
                        WHERE ib.symbol = b.symbol) AS batches
               FROM bars b LEFT JOIN instruments i ON i.symbol = b.symbol
               GROUP BY b.symbol ORDER BY b.symbol""")
        return [dict(r) for r in rows]

    def warmup_date(self, symbol: str, warmup: int, adjust: str = "qfq") -> str:
        """最早可用作训练起点的日期：它之前至少有 warmup 根 K 线

        新建训练时开始日期不能早于这个日期，否则起点之前没有历史可看，
        图上只剩一两根 K 线（会被拉得很宽）。
        """
        row = self.db.query_one(
            "SELECT date FROM bars WHERE symbol=? AND adjust=? ORDER BY date LIMIT 1 OFFSET ?",
            (symbol, adjust, max(0, int(warmup))))
        return row["date"] if row else ""

    def default_start_date(self, symbol: str, warmup: int, days: int = 250,
                           adjust: str = "qfq") -> str:
        """默认训练起点：取倒数第 days 根，且保证前面至少有 warmup 根历史"""
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM bars WHERE symbol=? AND adjust=?", (symbol, adjust))
        n = int(row["n"]) if row else 0
        if n <= 0:
            return ""
        lo = max(0, min(int(warmup), n - 3))
        idx = max(lo, n - max(1, int(days)))
        r2 = self.db.query_one(
            "SELECT date FROM bars WHERE symbol=? AND adjust=? ORDER BY date LIMIT 1 OFFSET ?",
            (symbol, adjust, idx))
        return r2["date"] if r2 else ""

    def delete_symbol(self, symbol: str) -> dict:
        """删除一只标的的全部行情与关联训练记录（不可恢复）"""
        sids = [int(r["id"]) for r in self.db.query(
            "SELECT id FROM sessions WHERE symbol=?", (symbol,))]
        n_bars = self.db.query_one(
            "SELECT COUNT(*) AS n FROM bars WHERE symbol=?", (symbol,))["n"]
        with self.db.tx() as conn:
            for sid in sids:
                for table in ("orders", "fills", "decisions", "reviews",
                              "equity_snapshots", "cash_ledger", "day_gates",
                              "positions"):
                    conn.execute(f"DELETE FROM {table} WHERE session_id=?", (sid,))
                conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
            conn.execute("DELETE FROM bars WHERE symbol=?", (symbol,))
            conn.execute("DELETE FROM instruments WHERE symbol=?", (symbol,))
            conn.execute("DELETE FROM import_batches WHERE symbol=?", (symbol,))
        cur = self.db.kv_get("current_session")
        if cur in sids:
            self.db.kv_set("current_session", None)
        self.invalidate_cache()
        return {"symbol": symbol, "bars": int(n_bars), "sessions": len(sids)}

    def delete_symbols(self, symbols: list[str]) -> dict:
        """批量删除多只标的（管理数据窗口使用），返回合计结果"""
        done = [self.delete_symbol(s) for s in symbols]
        return {
            "symbols": done,
            "bars": sum(int(r["bars"]) for r in done),
            "sessions": sum(int(r["sessions"]) for r in done),
        }

    def import_batches(self, limit: int = 200) -> list[dict]:
        rows = self.db.query(
            """SELECT * FROM import_batches ORDER BY id DESC LIMIT ?""", (limit,))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 会话
    def create_session(self, symbol: str, *, start_date: str | None = None,
                       end_date: str | None = None, initial_cash: float | None = None,
                       adjust: str = "qfq", name: str | None = None,
                       fill_model: str = FILL_MODEL_CLOSE,
                       fee: FeeConfig = DEFAULT_FEE,
                       start_index: int | None = None,
                       warmup: int = 60) -> int:
        bars = self.load_bars(symbol, adjust)
        if not bars:
            raise ValueError(f"{symbol} 没有可用行情，请先导入 CSV")
        if start_index is not None:
            idx0 = max(0, min(int(start_index), len(bars) - 3))
        elif start_date:
            idx0 = next((i for i, b in enumerate(bars) if b.date >= start_date), 0)
        else:
            idx0 = 0
        # 起点之前至少留 warmup 根历史（数据足够时）；否则图上只剩一两根 K 线，
        # 会被拉伸成「很大一根」。老调用方传 start_index=0 时也不再出现这种情况。
        keep = int(warmup or 0)
        if keep > 0 and len(bars) >= keep + 3:
            idx0 = max(idx0, keep)
        if end_date:
            idx1 = max((i for i, b in enumerate(bars) if b.date <= end_date), default=len(bars) - 1)
        else:
            idx1 = len(bars) - 1
        if idx1 <= idx0 + 1:
            raise ValueError("区间内数据太少（至少需要 2 个交易日）")

        settings = self.db.settings()
        cash = float(initial_cash if initial_cash is not None else settings["initial_cash"])
        sid = self.db.execute(
            """INSERT INTO sessions(name, symbol, adjust, start_date, end_date, cursor_date,
                                    start_index, cursor_index, warmup, initial_cash, fee_json,
                                    slippage_bps, fill_model, status, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?, 'active', ?)""",
            (name or f"{symbol} 训练", symbol, adjust, bars[idx0].date, bars[idx1].date,
             bars[idx0].date, idx0, idx0, int(warmup), cash,
             json.dumps(fee.as_dict()), fee.slippage_bps, fill_model, _now()))
        with self.db.tx() as conn:
            conn.execute(
                """INSERT INTO cash_ledger(session_id, trade_date, type, delta, balance_after,
                                           ref_id, memo, created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (sid, bars[idx0].date, "init", cash, cash, None, "初始资金", _now()))
            conn.execute(
                """INSERT INTO positions(session_id, symbol, qty, available_qty, frozen_qty,
                                         frozen_date, avg_cost, realized_pnl, updated_at)
                   VALUES(?,?,0,0,0,NULL,0,0,?)""", (sid, symbol, _now()))
        self.db.kv_set("current_session", sid)
        self._snapshot(sid, bars[idx0].date)
        return sid

    def current_session_id(self) -> int | None:
        sid = self.db.kv_get("current_session")
        if sid is None:
            return None
        row = self.db.query_one("SELECT id FROM sessions WHERE id=?", (sid,))
        return sid if row else None

    def create_random_session(self, *, warmup: int = 60, min_days: int = 60,
                             initial_cash: float | None = None, adjust: str = "qfq",
                             seed: int | None = None,
                             fill_model: str = FILL_MODEL_CLOSE) -> int:
        """随机训练：随机标的 + 随机起点

        warmup = 起点前可见的 K 线根数（约 1/2/3 个月 = 20/40/60）
        min_days = 起点后至少有多少天可训练
        """
        rnd = random.Random(seed)
        pool: list[tuple[str, list[Bar]]] = []
        for s in self.symbols():
            bars = self.load_bars(s["symbol"], adjust)
            if len(bars) >= warmup + min_days + 2:
                pool.append((s["symbol"], bars))
        if not pool:
            raise ValueError(
                f"可用行情不足：需要每只至少 {warmup + min_days + 2} 根 K 线，请先多导入一些数据")
        symbol, bars = rnd.choice(pool)
        lo = warmup
        hi = len(bars) - min_days - 1
        start_idx = rnd.randint(lo, max(lo, hi))
        return self.create_session(
            symbol, start_index=start_idx, adjust=adjust, warmup=warmup,
            initial_cash=initial_cash, fill_model=fill_model,
            name=f"随机训练 {symbol} {bars[start_idx].date}")

    def set_current_session(self, sid: int) -> None:
        self.db.kv_set("current_session", sid)

    def sessions(self) -> list[dict]:
        rows = self.db.query("SELECT * FROM sessions ORDER BY id DESC")
        return [dict(r) for r in rows]

    def _session_row(self, sid: int | None = None):
        sid = sid or self.current_session_id()
        if sid is None:
            return None
        return self.db.query_one("SELECT * FROM sessions WHERE id=?", (sid,))

    def _fee_cfg(self, row) -> FeeConfig:
        try:
            d = json.loads(row["fee_json"] or "{}")
        except ValueError:
            d = {}
        base = DEFAULT_FEE.as_dict()
        base.update({k: v for k, v in d.items() if v is not None})
        return FeeConfig(**base)

    # ------------------------------------------------------------ 状态
    def state(self) -> SessionState | None:
        row = self._session_row()
        if row is None:
            return None
        bars = self.load_bars(row["symbol"], row["adjust"])
        idx = int(row["cursor_index"])
        idx = max(0, min(idx, len(bars) - 1))
        bar = bars[idx]
        cash = account.cash_balance(self.db, row["id"])
        pos = account.load_position(self.db, row["id"], row["symbol"])
        mv = round_money(pos.qty * bar.close)
        equity = round_money(cash + mv)
        initial = float(row["initial_cash"])
        end_idx = max((i for i, b in enumerate(bars) if b.date <= row["end_date"]),
                      default=len(bars) - 1)
        start_idx = int(row["start_index"] or 0)
        cfg = self._fee_cfg(row)
        # 满仓可买量按「撮合后的实际成交价」估算（跳空超涨跌停时会被钳价）
        fill_model = row["fill_model"] or DEFAULT_FILL_MODEL
        base_price = bar.open if fill_model == FILL_MODEL_NEXT_OPEN else bar.close
        preclose = bar.preclose if bar.preclose and bar.preclose > 0 else bar.close
        lim = price_limits(preclose, row["symbol"], bool(bar.is_st))
        est_price = round_price(min(max(base_price, lim.down), lim.up))
        return SessionState(
            session_id=row["id"], symbol=row["symbol"], adjust=row["adjust"],
            dates=[b.date for b in bars], cursor_index=idx, cursor_date=bar.date, bar=bar,
            cash=cash, qty=pos.qty, available_qty=pos.available_qty,
            frozen_qty=pos.frozen_qty, avg_cost=pos.avg_cost, market_value=mv,
            equity=equity,
            float_pnl=round_money((bar.close - pos.avg_cost) * pos.qty) if pos.qty else 0.0,
            return_pct=(equity / initial - 1) * 100 if initial else 0.0,
            initial_cash=initial, realized_pnl=pos.realized_pnl,
            at_end=idx >= end_idx,
            progress=(idx - start_idx + 1, end_idx - start_idx + 1),
            start_index=start_idx,
            warmup=int(row["warmup"] or 60),
            name=self.symbol_name(row["symbol"]),
            est_price=est_price,
            max_buy_qty=max_buyable_qty(cash, est_price, cfg,
                                        float(row["slippage_bps"] or 0)),
        )

    def visible_bars(self) -> list[Bar]:
        row = self._session_row()
        if row is None:
            return []
        bars = self.load_bars(row["symbol"], row["adjust"])
        return bars[: int(row["cursor_index"]) + 1]

    def signal(self) -> SignalResult | None:
        """当前 K 线序列的 MACD 信号（仅用已揭示数据）"""
        return evaluate_signal(self.visible_bars())

    def market_context(self):
        """当前交易日的量价状态 / 趋势阶段 / 均线排列 / 价格结构（程序侧）"""
        return market_context.analyze(self.visible_bars())

    def market_index(self, trade_date: str | None = None) -> dict | None:
        """当天的大盘状态：优先沪深300，其次上证/深证/创业板

        只使用已导入的指数日线（board='INDEX'），并按交易日截断到当天。
        """
        row = self._session_row()
        if trade_date is None:
            trade_date = row["cursor_date"] if row else None
        if not trade_date:
            return None
        infos = {r["symbol"]: r["name"] for r in self.index_symbols()}
        order = [s for s in INDEX_PREFERENCE if s in infos]
        order += [s for s in sorted(infos) if s not in order]
        for sym in order:
            bars = [b for b in self.load_bars(sym, "none") if b.date <= trade_date]
            if len(bars) < 20:
                continue
            cur = bars[-1]
            stale = cur.date != trade_date
            pre = cur.preclose or (bars[-2].close if len(bars) >= 2 else cur.close)
            pct = (cur.close / pre - 1) * 100 if pre else 0.0
            ctx = market_context.analyze(bars)
            name = infos.get(sym) or sym
            parts = [f"{name} {pct:+.2f}% ({cur.date})"]
            if stale:
                parts.append(f"⚠ 大盘数据未更新到 {trade_date}（请到「下载行情」更新大盘指数）")
            if ctx is not None:
                parts.append(ctx.trend_stage)
                parts.append(ctx.ma_align)
                parts.append(f"{ctx.vp_volume}（量比 {ctx.volume_ratio:.2f}）")
                parts.append(ctx.vp_label)
            return {
                "symbol": sym, "name": name, "date": cur.date,
                "as_of": cur.date, "stale": stale,
                "close": cur.close, "pct_chg": round(pct, 2),
                "trend_stage": ctx.trend_stage if ctx else "",
                "ma_align": ctx.ma_align if ctx else "",
                "vp_label": ctx.vp_label if ctx else "",
                "volume_state": ctx.vp_volume if ctx else "",
                "volume_ratio": ctx.volume_ratio if ctx else 0.0,
                "text": " · ".join(parts),
            }
        return None

    def has_review(self, trade_date: str | None = None,
                   sid: int | None = None) -> bool:
        """当天是否已完成「当前评估」（买入的前置条件）"""
        row = self._session_row(sid)
        if row is None:
            return False
        date = trade_date or row["cursor_date"]
        return self.db.query_one(
            "SELECT 1 FROM reviews WHERE session_id=? AND trade_date=? LIMIT 1",
            (row["id"], date)) is not None

    def review_for(self, trade_date: str, sid: int | None = None) -> dict | None:
        row = self._session_row(sid)
        if row is None:
            return None
        r = self.db.query_one(
            "SELECT * FROM reviews WHERE session_id=? AND trade_date=? "
            "ORDER BY id DESC LIMIT 1", (row["id"], trade_date))
        return dict(r) if r else None

    # ------------------------------------------------------------ 下单
    def place_order(self, side: str, qty: int, *, order_type: str = "market",
                    limit_price: float | None = None,
                    decision: dict | None = None) -> tuple[MatchResult, int | None]:
        row = self._session_row()
        if row is None:
            return MatchResult(side, False, reason="没有进行中的训练会话"), None
        st = self.state()
        if st is None:
            return MatchResult(side, False, reason="会话状态异常"), None

        pos = account.load_position(self.db, row["id"], row["symbol"])
        err = check_lot(qty, side, pos.available_qty if side == "sell" else pos.qty)
        # 卖出：优先用可卖数量校验；持仓不足以整手时允许清仓
        if err and side == "sell" and qty == pos.qty:
            err = None
        req = OrderRequest(side=side, qty=qty, order_type=order_type, limit_price=limit_price)
        cfg = self._fee_cfg(row)

        now = _now()
        if err:
            result = MatchResult(side, False, reason=err)
        else:
            result = match(row["symbol"], req, st.bar, pos, st.cash, cfg,
                           row["fill_model"] or DEFAULT_FILL_MODEL,
                           float(row["slippage_bps"] or 0))

        decision_id = None
        if decision:
            decision_id = self.save_decision(decision, session_id=row["id"],
                                             trade_date=st.cursor_date)

        with self.db.tx() as conn:
            order_id = conn.execute(
                """INSERT INTO orders(session_id, intent_date, side, order_type, qty,
                                      limit_price, fill_price, gross, status, reject_reason,
                                      decision_id, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (row["id"], st.cursor_date, side, order_type, qty, limit_price,
                 result.price if result.ok else None, result.gross if result.ok else None,
                 "filled" if result.ok else "rejected",
                 result.reason or None, decision_id, now)).lastrowid

            if result.ok and result.fees is not None:
                fill_id = conn.execute(
                    """INSERT INTO fills(order_id, session_id, trade_date, side, price, qty,
                                         gross, commission, stamp_tax, transfer_fee,
                                         slippage_cost, created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (order_id, row["id"], st.cursor_date, side, result.price, result.qty,
                     result.gross, result.fees.commission, result.fees.stamp_tax,
                     result.fees.transfer_fee, 0.0, now)).lastrowid
                if side == "buy":
                    account.apply_buy(self.db, row["id"], st.cursor_date, row["symbol"],
                                      result.price, result.qty, result.fees, fill_id, now)
                else:
                    account.apply_sell(self.db, row["id"], st.cursor_date, row["symbol"],
                                       result.price, result.qty, result.fees, fill_id, now)
                # 手续费也要进账本（已含在 buy/sell 的净额里），此处不再重复记账
            if result.ok:
                conn.execute(
                    "UPDATE orders SET decision_id=? WHERE id=?",
                    (decision_id, order_id))
        self._snapshot(row["id"], st.cursor_date)
        if result.ok:
            # 成交后立即校准当天评估，避免出现「买了却记录没有机会 / 无操作」
            self._sync_review_after_fill(row["id"], st.cursor_date)
        return result, order_id

    # ------------------------------------------------------------ 决策
    def save_decision(self, payload: dict, *, session_id: int, trade_date: str) -> int:
        cols = ("direction", "trend", "tech", "fundamental", "entry_ok", "buy_tags",
                "sell_tags", "risk", "horizon", "stop_price", "take_price", "note",
                "is_planned", "snapshot_json", "vp_label", "trend_stage",
                "high_distance", "ma_align", "price_structure", "sell_reason",
                "market_state")
        vals = []
        for c in cols:
            v = payload.get(c)
            if c in ("buy_tags", "sell_tags") and v is not None:
                v = json.dumps(v, ensure_ascii=False)
            if c == "snapshot_json" and v is not None:
                v = json.dumps(v, ensure_ascii=False, default=str)
            vals.append(v)
        sql = f"INSERT INTO decisions(session_id, trade_date, {', '.join(cols)}, created_at) " \
              f"VALUES(?,?,{','.join('?' * len(cols))},?)"
        return self.db.execute(sql, [session_id, trade_date, *vals, _now()])

    def save_review(self, payload: dict, *, session_id: int, trade_date: str) -> int:
        """保存/覆盖当日评估（同一天重复保存视为更新）

        保存前先与当天实际成交对齐：有成交时机会不能是「没有机会」、
        性质不能是「无操作」，保证交易记录与每日判断一致。
        """
        if not payload.get("skipped"):
            # 「跳过未评估」的记录不参与对齐，保持原样
            payload, _ = self.align_review_with_fills(
                payload, session_id=session_id, trade_date=trade_date)
        values = (payload.get("q1_trend"), payload.get("q2_opportunity"),
                  payload.get("q3_json"), payload.get("q4_json"),
                  payload.get("q5_score"), payload.get("vp_user"),
                  payload.get("vp_program"), payload.get("ctx_json"),
                  payload.get("plan_stop"), payload.get("sell_reason"),
                  payload.get("rule_ok"), payload.get("market_json"),
                  payload.get("skipped", 0))
        existing = self.db.query_one(
            "SELECT id FROM reviews WHERE session_id=? AND trade_date=? ORDER BY id DESC LIMIT 1",
            (session_id, trade_date))
        if existing:
            self.db.conn.execute(
                """UPDATE reviews SET q1_trend=?, q2_opportunity=?, q3_json=?, q4_json=?,
                                      q5_score=?, vp_user=?, vp_program=?, ctx_json=?,
                                      plan_stop=?, sell_reason=?, rule_ok=?, market_json=?,
                                      skipped=?
                   WHERE id=?""",
                (*values, existing["id"]))
            self.db.conn.commit()
            return int(existing["id"])
        return self.db.execute(
            """INSERT INTO reviews(session_id, trade_date, q1_trend, q2_opportunity,
                                   q3_json, q4_json, q5_score, vp_user, vp_program,
                                   ctx_json, plan_stop, sell_reason, rule_ok, market_json,
                                   skipped, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (session_id, trade_date, *values, _now()))

    # ------------------------------------------------------------ 评估一致性
    def _fill_sides(self, session_id: int, trade_date: str) -> set[str]:
        """当天已成交的方向集合（buy / sell）"""
        rows = self.db.query(
            "SELECT DISTINCT side FROM fills WHERE session_id=? AND trade_date=?",
            (session_id, trade_date))
        return {str(r["side"]) for r in rows}

    @staticmethod
    def _align_review_payload(payload: dict, sides: set[str]) -> tuple[dict, list[str]]:
        """按成交方向修正评估默认值，返回 (修正后 payload, 修正说明)

        只修正默认 / 空值，不覆盖用户明确选择的其它选项：
        - 当天有买入成交：机会「没有机会」→「有 - 已做」
        - 当天有任意成交：性质「无操作」→「计划内执行」
        """
        if not sides:
            return payload, []
        out = dict(payload)
        fixes: list[str] = []
        q2 = str(out.get("q2_opportunity") or "")
        if "buy" in sides and q2 in ("", "没有机会"):
            out["q2_opportunity"] = "有 - 已做"
            fixes.append("机会→有 - 已做")
        q3 = ""
        try:
            v = json.loads(out.get("q3_json") or "{}")
        except (TypeError, ValueError):
            v = {}
        if isinstance(v, dict):
            q3 = str(v.get("type") or "")
        if q3 in ("", "无操作"):
            out["q3_json"] = json.dumps({"type": "计划内执行"}, ensure_ascii=False)
            fixes.append("性质→计划内执行")
        return out, fixes

    def align_review_with_fills(self, payload: dict, *, session_id: int,
                                trade_date: str) -> tuple[dict, list[str]]:
        """让「当前评估」与实际成交一致（供保存评估 / 下单后同步调用）"""
        return self._align_review_payload(
            payload, self._fill_sides(session_id, trade_date))

    def _sync_review_after_fill(self, session_id: int, trade_date: str) -> int | None:
        """成交后把当天已保存的评估校准过来（当天没保存评估则不动）"""
        row = self.db.query_one(
            "SELECT * FROM reviews WHERE session_id=? AND trade_date=? "
            "ORDER BY id DESC LIMIT 1", (session_id, trade_date))
        if row is None or row["skipped"]:
            return None
        payload, fixes = self.align_review_with_fills(
            {"q2_opportunity": row["q2_opportunity"], "q3_json": row["q3_json"]},
            session_id=session_id, trade_date=trade_date)
        if not fixes:
            return None
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE reviews SET q2_opportunity=?, q3_json=? WHERE id=?",
                (payload["q2_opportunity"], payload["q3_json"], row["id"]))
        return int(row["id"])

    def reconcile_reviews(self, session_id: int | None = None) -> int:
        """修正历史数据：有成交却记成「没有机会 / 无操作」的评估

        启动时调用一次，把旧训练局也校正到与成交一致；返回修正条数。
        session_id 为空时检查全部训练局。
        """
        if session_id is None:
            sids = [int(r["id"]) for r in self.db.query("SELECT id FROM sessions")]
        else:
            sids = [int(session_id)]
        fixed = 0
        for sid in sids:
            sides_map: dict[str, set[str]] = {}
            for f in self.db.query(
                    "SELECT DISTINCT trade_date, side FROM fills WHERE session_id=?", (sid,)):
                sides_map.setdefault(str(f["trade_date"]), set()).add(str(f["side"]))
            if not sides_map:
                continue
            for r in self.db.query(
                    "SELECT * FROM reviews WHERE session_id=? "
                    "AND COALESCE(skipped, 0)=0", (sid,)):
                payload, fixes = self._align_review_payload(
                    {"q2_opportunity": r["q2_opportunity"], "q3_json": r["q3_json"]},
                    sides_map.get(str(r["trade_date"]), set()))
                if not fixes:
                    continue
                self.db.conn.execute(
                    "UPDATE reviews SET q2_opportunity=?, q3_json=? WHERE id=?",
                    (payload["q2_opportunity"], payload["q3_json"], r["id"]))
                fixed += 1
        if fixed:
            self.db.conn.commit()
        return fixed

    def decisions(self, limit: int = 200) -> list[dict]:
        row = self._session_row()
        if row is None:
            return []
        rows = self.db.query(
            "SELECT * FROM decisions WHERE session_id=? ORDER BY trade_date DESC, id DESC LIMIT ?",
            (row["id"], limit))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 推进
    def advance(self) -> tuple[bool, str]:
        row = self._session_row()
        if row is None:
            return False, "没有进行中的训练会话"
        bars = self.load_bars(row["symbol"], row["adjust"])
        idx = int(row["cursor_index"])
        end_idx = max((i for i, b in enumerate(bars) if b.date <= row["end_date"]),
                      default=len(bars) - 1)
        if idx >= end_idx:
            return False, "已经到区间最后一天"

        new_idx = idx + 1
        new_date = bars[new_idx].date
        with self.db.tx() as conn:
            account.unfreeze_for_new_day(self.db, row["id"], row["symbol"], new_date, _now())
            conn.execute("UPDATE sessions SET cursor_index=?, cursor_date=? WHERE id=?",
                         (new_idx, new_date, row["id"]))
        self._snapshot(row["id"], new_date)
        return True, f"已进入 {new_date}"

    def _snapshot(self, sid: int, date: str) -> None:
        row = self.db.query_one("SELECT * FROM sessions WHERE id=?", (sid,))
        if row is None:
            return
        bars = self.load_bars(row["symbol"], row["adjust"])
        idx = int(row["cursor_index"])
        if not (0 <= idx < len(bars)):
            return
        bar = bars[idx]
        cash = account.cash_balance(self.db, sid)
        pos = account.load_position(self.db, sid, row["symbol"])
        mv = round_money(pos.qty * bar.close)
        self.db.conn.execute(
            """INSERT INTO equity_snapshots(session_id, date, cash, market_value, equity)
               VALUES(?,?,?,?,?)
               ON CONFLICT(session_id, date) DO UPDATE SET
                 cash=excluded.cash, market_value=excluded.market_value, equity=excluded.equity""",
            (sid, date, cash, mv, round_money(cash + mv)))
        self.db.conn.commit()

    # ------------------------------------------------------------ 统计
    def stats(self, sid: int | None = None) -> dict:
        row = self._session_row(sid)
        if row is None:
            return {}
        sid = row["id"]
        fills = self._all_fills(sid)
        closed = _replay_closed_trades(fills)
        wins = [t["pnl"] for t in closed if t["pnl"] > 0]
        losses = [t["pnl"] for t in closed if t["pnl"] <= 0]

        snaps = [dict(r) for r in self.db.query(
            "SELECT * FROM equity_snapshots WHERE session_id=? ORDER BY date", (sid,))]
        peak = 0.0
        max_dd = 0.0
        for s in snaps:
            peak = max(peak, s["equity"])
            if peak > 0:
                max_dd = max(max_dd, (peak - s["equity"]) / peak * 100)

        equity = snaps[-1]["equity"] if snaps else float(row["initial_cash"])
        total_trades = len(wins) + len(losses)
        gross_win = sum(wins)
        gross_loss = -sum(losses)
        return {
            "trades": total_trades,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": (len(wins) / total_trades * 100) if total_trades else 0.0,
            "avg_win": (gross_win / len(wins)) if wins else 0.0,
            "avg_loss": (gross_loss / len(losses)) if losses else 0.0,
            "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else (
                float("inf") if gross_win > 0 else 0.0),
            "realized": round_money(sum(wins) + sum(losses)),
            "equity": round_money(equity),
            "initial": float(row["initial_cash"]),
            "return_pct": (equity / float(row["initial_cash"]) - 1) * 100,
            "max_drawdown": max_dd,
            "days": len(snaps),
        }

    def win_rate_stats(self, today: date | str | None = None) -> dict:
        """全部训练局的胜率统计（按实际操作日期分自然日）

        - 总胜率：所有训练局的已平仓（卖出）交易合并，胜 = 扣费后盈亏 > 0
        - 近 5/10/20 日：以 today（默认今天）为终点、含当天的自然日窗口
        - 操作日期取卖出成交的 fills.created_at 日期；缺失时回退训练局 created_at
        - 无交易的窗口 win_rate 为 None（界面显示「—」）
        """
        if today is None:
            as_of = date.today()
        elif isinstance(today, datetime):
            as_of = today.date()
        elif isinstance(today, date):
            as_of = today
        else:
            as_of = date.fromisoformat(str(today)[:10])

        records: list[dict] = []
        for srow in self.db.query(
                "SELECT id, symbol, adjust, created_at FROM sessions ORDER BY id"):
            sid = int(srow["id"])
            fills = self._all_fills(sid)
            if not fills:
                continue
            bars = self.load_bars(srow["symbol"], srow["adjust"])
            # 持仓天数：按卖出成交 id 关联（与「平均持仓天数」同一口径，含开仓日与平仓日）
            info_map = journal.closed_trade_info(bars, fills) if bars else {}
            sym_name = self.symbol_name(srow["symbol"])
            fallback = _date_of(srow["created_at"])
            for t in _replay_closed_trades(fills):
                day = _date_of(t["created_at"]) or fallback
                if day is None:
                    continue
                info = info_map.get(t["fill_id"]) or {}
                records.append({
                    "session_id": sid,
                    "symbol": srow["symbol"],
                    "name": sym_name,
                    "date": day,
                    "pnl": t["pnl"],
                    "win": t["pnl"] > 0,
                    "trade_date": t["trade_date"],
                    "holding_days": info.get("holding_days"),
                })

        windows: dict[int, dict] = {}
        for n in (5, 10, 20):
            start = as_of - timedelta(days=n - 1)
            sel = [r for r in records if start <= r["date"] <= as_of]
            windows[n] = {
                "days": n,
                "start": start.isoformat(),
                "end": as_of.isoformat(),
                **_summarize_trades(sel),
            }

        # 每日明细按「操作日期 + 股票」分组（一天做了多只股票时分开显示）
        buckets: dict[tuple[date, str], list[dict]] = {}
        for r in records:
            buckets.setdefault((r["date"], r["symbol"]), []).append(r)
        keys = sorted(buckets, key=lambda k: k[1])
        keys.sort(key=lambda k: k[0], reverse=True)       # 日期倒序、同日内按代码
        daily = [{
            "date": d.isoformat(),
            "symbol": sym,
            "name": buckets[(d, sym)][0]["name"] or "",
            **_summarize_trades(buckets[(d, sym)]),
        } for d, sym in keys]
        return {
            "as_of": as_of.isoformat(),
            "sessions": len({r["session_id"] for r in records}),
            "days": len(daily),
            "total": _summarize_trades(records),
            "windows": windows,
            "daily": daily,
        }

    def trade_history(self, limit: int = 500) -> list[dict]:
        row = self._session_row()
        if row is None:
            return []
        rows = self.db.query(
            """SELECT f.*, o.order_type, o.decision_id
               FROM fills f LEFT JOIN orders o ON o.id = f.order_id
               WHERE f.session_id=? ORDER BY f.trade_date DESC, f.id DESC LIMIT ?""",
            (row["id"], limit))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 交易回放
    def _all_fills(self, sid: int) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT * FROM fills WHERE session_id=? ORDER BY trade_date, id", (sid,))]

    def closed_trade_info(self, sid: int | None = None) -> dict[int, dict]:
        """{卖出成交 id: 盈亏 / 持仓期间最大浮亏 / 持仓天数}"""
        row = self._session_row(sid)
        if row is None:
            return {}
        bars = self.load_bars(row["symbol"], row["adjust"])
        return journal.closed_trade_info(bars, self._all_fills(row["id"]))

    def holding_risk(self, sid: int | None = None) -> dict | None:
        """当前持仓：最大浮亏 + 持仓天数（开仓以来按最低价 / 已揭示 K 线）"""
        row = self._session_row(sid)
        if row is None:
            return None
        bars = self.load_bars(row["symbol"], row["adjust"])
        if not bars:
            return None
        upto = int(row["cursor_index"]) + 1
        return journal.holding_info(bars[:upto], self._all_fills(row["id"]))

    def avg_holding_days(self, sid: int | None = None) -> float | None:
        """已平仓交易的平均持仓天数；尚无平仓交易返回 None"""
        row = self._session_row(sid)
        if row is None:
            return None
        bars = self.load_bars(row["symbol"], row["adjust"])
        return journal.average_holding_days(bars, self._all_fills(row["id"]))

    def session_summary(self, sid: int | None = None) -> dict | None:
        """一局训练的结算汇总：业绩指标 + 买入持有对比 + 平均持仓天数"""
        row = self._session_row(sid)
        if row is None:
            return None
        bars = self.load_bars(row["symbol"], row["adjust"])
        if not bars:
            return None
        st = self.stats(row["id"])
        idx0 = max(0, min(int(row["start_index"] or 0), len(bars) - 1))
        idx = max(0, min(int(row["cursor_index"] or 0), len(bars) - 1))
        end_idx = max((i for i, b in enumerate(bars) if b.date <= row["end_date"]),
                      default=len(bars) - 1)
        c0 = bars[idx0].close
        buy_hold = ((bars[idx].close / c0 - 1) * 100) if c0 else 0.0
        return {
            "id": int(row["id"]),
            "name": row["name"] or "",
            "symbol": row["symbol"],
            "stock_name": self.symbol_name(row["symbol"]),
            "start_date": row["start_date"],
            "end_date": row["end_date"],
            "cursor_date": row["cursor_date"],
            "at_end": idx >= end_idx,
            "progress": (idx - idx0 + 1, end_idx - idx0 + 1),
            "initial_cash": float(row["initial_cash"]),
            "fill_model": row["fill_model"] or DEFAULT_FILL_MODEL,
            "created_at": row["created_at"] or "",
            "buy_hold_pct": buy_hold,
            "avg_holding_days": self.avg_holding_days(row["id"]),
            **st,
        }
