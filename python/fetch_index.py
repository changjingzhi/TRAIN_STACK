# -*- coding: utf-8 -*-
"""下载大盘指数日线并导入数据库（默认：沪深300 / 上证指数 / 深证成指 / 创业板指）

    python python/fetch_index.py
    python python/fetch_index.py --start 2020-01-01 --end 2025-09-30
    python python/fetch_index.py --only 000300.SH

指数以 board='INDEX' 入库，**不会**被「新建训练 / 随机训练」当作可交易标的，
只在底部「当前评估」里显示当天大盘状态（优先沪深300）。

依赖：baostock、pandas；网络不可用时先用 stock_downloader 下载再导入。
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import baostock as bs

from quant_train import config
from quant_train.db import Database
from quant_train.importer import import_csv


@dataclass(frozen=True)
class IndexDef:
    bs_code: str      # baostock 代码
    symbol: str       # 库内代码
    name: str


INDEXES: tuple[IndexDef, ...] = (
    IndexDef("sh.000300", "000300.SH", "沪深300"),
    IndexDef("sh.000001", "000001.SH", "上证指数"),
    IndexDef("sz.399001", "399001.SZ", "深证成指"),
    IndexDef("sz.399006", "399006.SZ", "创业板指"),
)

CSV_HEADER = ("symbol,date,open,high,low,close,volume,amount,preclose,"
              "pct_chg,adjust,source,name,is_st,tradestatus")


def _query(idx: IndexDef, start: str, end: str) -> list[list[str]]:
    rs = bs.query_history_k_data_plus(
        idx.bs_code,
        "date,open,high,low,close,preclose,volume,amount,pctChg",
        start_date=start, end_date=end, frequency="d", adjustflag="3")
    if rs.error_code != "0":
        raise RuntimeError(f"{idx.bs_code} 查询失败：{rs.error_msg}")
    rows: list[list[str]] = []
    while rs.error_code == "0" and rs.next():
        rows.append(rs.get_row_data())
    return rows


def _write_csv(idx: IndexDef, rows: list[list[str]], outdir: Path) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / f"{idx.symbol}_1d.csv"
    lines = [CSV_HEADER]
    for d, o, h, l, c, pre, vol, amt, pct in rows:
        if not c:
            continue
        lines.append(",".join([
            idx.symbol, d, o, h, l, c, vol or "0", amt or "", pre or "",
            pct or "", "none", "baostock_index", idx.name, "0", "1",
        ]))
    path.write_text("\ufeff" + "\n".join(lines) + "\n", encoding="utf-8")
    return path


def _mark_index(db: Database, idx: IndexDef) -> None:
    with db.tx() as conn:
        conn.execute(
            "UPDATE instruments SET board='INDEX', name=?, market='index' WHERE symbol=?",
            (idx.name, idx.symbol))


def main() -> int:
    ap = argparse.ArgumentParser(description="下载大盘指数日线并入库")
    ap.add_argument("--start", default="2020-01-01")
    ap.add_argument("--end", default="2025-09-30")
    ap.add_argument("--only", default="", help="只下载某个代码，如 000300.SH")
    ap.add_argument("--outdir", default=str(config.CSV_DIR))
    args = ap.parse_args()

    targets = [x for x in INDEXES if not args.only or x.symbol == args.only]
    if not targets:
        print(f"未知代码：{args.only}；可选：{', '.join(x.symbol for x in INDEXES)}")
        return 1

    db = Database()
    outdir = Path(args.outdir)
    closed = False
    try:
        lg = bs.login()
        if lg.error_code != "0":
            print(f"baostock 登录失败：{lg.error_msg}")
            return 1
        total = 0
        for idx in targets:
            rows = _query(idx, args.start, args.end)
            if not rows:
                print(f"  [跳过] {idx.name}（{idx.symbol}）无数据，检查 --end 是否为真实交易日")
                continue
            path = _write_csv(idx, rows, outdir)
            res = import_csv(db, path, default_adjust="none")
            if res.errors and not res.rows_ok:
                print(f"  [失败] {idx.name}：{res.errors[0]}")
                continue
            _mark_index(db, idx)
            total += res.rows_ok
            print(f"  [OK] {idx.name}（{idx.symbol}）{res.rows_ok:,} 根  "
                  f"{res.date_min} ~ {res.date_max}")
        bs.logout()
        closed = True
        print(f"完成：共 {total:,} 根指数 K 线已入库（board=INDEX）")
        return 0 if total else 1
    finally:
        if not closed:
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    raise SystemExit(main())
