#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""导出「大盘状态」CSV：多指数合并，带每日程序研判字段

    python tools/export_market_state.py
    python tools/export_market_state.py --start 2020-01-01 --end 2025-09-30
    python tools/export_market_state.py --out data/export/大盘状态.csv

列：日期 / 指数代码 / 指数名称 / 开高低收 / 涨跌幅 / 量比 / 量价状态 /
    趋势阶段 / 均线排列 / 距前高 / 价格结构 / 成交量 / 成交额

只读取库中 board='INDEX' 的指数（由 python/fetch_index.py 入库）。
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant_train import config
from quant_train.db import Database
from quant_train.domain import market_context
from quant_train.service import TradingService

PREFERENCE = ("000300.SH", "000001.SH", "399001.SZ", "399006.SZ")
HEADER = ["日期", "指数代码", "指数名称", "开盘", "最高", "最低", "收盘",
          "涨跌幅(%)", "量比", "量价状态", "趋势阶段", "均线排列",
          "距前高(%)", "价格结构", "成交量", "成交额"]


def _fmt(value, digits: int = 2) -> str:
    if value is None:
        return ""
    return f"{float(value):.{digits}f}"


def main() -> int:
    ap = argparse.ArgumentParser(description="导出大盘状态 CSV")
    ap.add_argument("--db", default=str(config.DB_PATH), help=argparse.SUPPRESS)
    ap.add_argument("--start", default="", help="起始日期 YYYY-MM-DD（默认最早）")
    ap.add_argument("--end", default="", help="结束日期 YYYY-MM-DD（默认最新）")
    ap.add_argument("--out", default="", help="输出路径")
    args = ap.parse_args()

    db = Database(args.db)
    svc = TradingService(db)
    indexes = svc.index_symbols()
    if not indexes:
        print("库里没有指数数据：请先运行 python/fetch_index.py")
        return 1
    names = {r["symbol"]: (r["name"] or r["symbol"]) for r in indexes}
    order = ([s for s in PREFERENCE if s in names]
             + sorted(s for s in names if s not in PREFERENCE))

    rows: list[list] = []
    for sym in order:
        all_bars = svc.load_bars(sym, "none")
        start_idx = next((i for i, b in enumerate(all_bars)
                          if not args.start or b.date >= args.start), None)
        if start_idx is None:
            continue
        for i in range(start_idx, len(all_bars)):
            bar = all_bars[i]
            if args.end and bar.date > args.end:
                break
            ctx = market_context.analyze(all_bars[:i + 1])
            pct = ((bar.close / bar.preclose - 1) * 100 if bar.preclose
                   else (bar.pct_chg or 0.0))
            rows.append([
                bar.date, sym, names[sym],
                _fmt(bar.open, 4), _fmt(bar.high, 4), _fmt(bar.low, 4),
                _fmt(bar.close, 4), _fmt(pct, 2),
                _fmt(ctx.volume_ratio, 2) if ctx else "",
                ctx.vp_label if ctx else "",
                ctx.trend_stage if ctx else "",
                ctx.ma_align if ctx else "",
                (_fmt(ctx.high_distance_pct, 2)
                 if ctx and ctx.high_distance_pct is not None else ""),
                ctx.price_structure if ctx else "",
                f"{bar.volume:.0f}" if bar.volume is not None else "",
                _fmt(bar.amount, 2),
            ])
    if not rows:
        print("指定区间内没有指数数据")
        return 1
    rows.sort(key=lambda r: (r[0], order.index(r[1])))

    if args.out:
        out = Path(args.out)
    else:
        d0, d1 = rows[0][0], rows[-1][0]
        out = config.EXPORT_DIR / f"大盘状态_指数_{d0}_{d1}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)
    print(f"已导出 {len(rows):,} 行 → {out}")
    print(f"区间 {rows[0][0]} ~ {rows[-1][0]}；指数：{', '.join(order)}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
