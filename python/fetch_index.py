# -*- coding: utf-8 -*-
"""下载大盘指数日线并导入数据库（默认：沪深300 / 上证指数 / 深证成指 / 创业板指）

    # 全量（默认）：按 --start ~ --end 重新下载并覆盖 CSV
    python python/fetch_index.py --start 2020-01-01 --end 2025-09-30

    # 增量：从已有 CSV 的最后日期之后继续下载，并与历史行合并
    python python/fetch_index.py --incremental --end 2025-09-30

    # 只处理一个指数
    python python/fetch_index.py --incremental --only 000300.SH

指数以 board='INDEX' 入库，**不会**被「新建训练 / 随机训练」当作可交易标的，
只在底部「当前评估」里显示当天大盘状态（优先沪深300）。

增量模式以 `--outdir` 下已有 `{代码}_1d.csv` 的最后日期为起点（与 fetch_daily 一致），
下载结果会与已有历史行合并后写回同一个 CSV；CSV 不存在时按 `--start` 全量下载，
保证留档文件完整。

依赖：baostock、pandas；网络不可用时先用 stock_downloader 下载再导入。
"""
from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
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


def _read_existing(path: Path) -> dict[str, list[str]]:
    """读取已有指数 CSV：{日期: 行}；文件不存在 / 无表头时返回空"""
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None) or []
        if "date" not in header:
            return {}
        di = header.index("date")
        rows: dict[str, list[str]] = {}
        for raw in reader:
            if len(raw) > di and raw[di]:
                rows[raw[di]] = raw
        return rows


def _to_csv_rows(idx: IndexDef, rows: list[list[str]]) -> list[list[str]]:
    out: list[list[str]] = []
    for d, o, h, l, c, pre, vol, amt, pct in rows:
        if not c:
            continue
        out.append([idx.symbol, d, o, h, l, c, vol or "0", amt or "", pre or "",
                    pct or "", "none", "baostock_index", idx.name, "0", "1"])
    return out


def _write_csv(idx: IndexDef, rows: list[list[str]], outdir: Path, *,
               merge_existing: bool = False) -> tuple[Path, int, int]:
    """写指数 CSV；merge_existing=True 时与已有文件按日期合并

    返回 (文件路径, 新增行数, 合并后总行数)。
    """
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / f"{idx.symbol}_1d.csv"
    data = _read_existing(path) if merge_existing else {}
    before = len(data)
    for r in _to_csv_rows(idx, rows):
        data[r[1]] = r
    ordered = [data[k] for k in sorted(data)]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER.split(","))
        w.writerows(ordered)
    return path, len(data) - before, len(ordered)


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
    ap.add_argument("--db", default=str(config.DB_PATH), help=argparse.SUPPRESS)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--incremental", action="store_true",
                      help="增量下载：从已有 CSV 的最后一根之后继续，并与历史行合并")
    mode.add_argument("--full", action="store_true",
                      help="全量下载（默认）：按 --start ~ --end 重新下载并覆盖 CSV")
    args = ap.parse_args()
    incremental = bool(args.incremental)

    targets = [x for x in INDEXES if not args.only or x.symbol == args.only]
    if not targets:
        print(f"未知代码：{args.only}；可选：{', '.join(x.symbol for x in INDEXES)}")
        return 1

    db = Database(args.db)
    outdir = Path(args.outdir)
    closed = False
    had_error = False
    done = 0
    total = 0
    try:
        lg = bs.login()
        if lg.error_code != "0":
            print(f"baostock 登录失败：{lg.error_msg}")
            return 1
        for idx in targets:
            path = outdir / f"{idx.symbol}_1d.csv"
            existing = _read_existing(path)
            begin = args.start
            if incremental and existing:
                last = max(existing)
                begin = (datetime.strptime(last, "%Y-%m-%d")
                         + timedelta(days=1)).strftime("%Y-%m-%d")

            if begin > args.end:
                # 已是最新：把已有 CSV 同步入库，确保 DB 完整且 board=INDEX
                if not existing:
                    print(f"  [跳过] {idx.name}（{idx.symbol}）本地无 CSV，"
                          f"请先执行全量下载（--full）")
                    had_error = True
                    continue
                res = import_csv(db, path, default_adjust="none")
                if res.errors and not res.rows_ok:
                    print(f"  [失败] {idx.name}：{res.errors[0]}")
                    had_error = True
                    continue
                _mark_index(db, idx)
                done += 1
                print(f"  [最新] {idx.name}（{idx.symbol}）已到 {max(existing)}，"
                      f"已同步入库 {res.rows_ok:,} 行")
                continue

            rows = _query(idx, begin, args.end)
            if not rows:
                if incremental and existing:
                    # 起点到 --end 之间没有新交易日（跨周末 / 节假日）→ 视为已最新
                    res = import_csv(db, path, default_adjust="none")
                    if res.errors and not res.rows_ok:
                        print(f"  [失败] {idx.name}：{res.errors[0]}")
                        had_error = True
                        continue
                    _mark_index(db, idx)
                    done += 1
                    print(f"  [最新] {idx.name}（{idx.symbol}）已到 {max(existing)}"
                          f"（{begin} ~ {args.end} 无新交易日）")
                    continue
                print(f"  [跳过] {idx.name}（{idx.symbol}）{begin} ~ {args.end} 无数据，"
                      f"检查 --end 是否为真实交易日")
                had_error = True
                continue
            path, added, total_rows = _write_csv(
                idx, rows, outdir, merge_existing=incremental)
            res = import_csv(db, path, default_adjust="none")
            if res.errors and not res.rows_ok:
                print(f"  [失败] {idx.name}：{res.errors[0]}")
                had_error = True
                continue
            _mark_index(db, idx)
            done += 1
            total += added
            print(f"  [OK] {idx.name}（{idx.symbol}）新增 {added:,} 根，"
                  f"共 {total_rows:,} 根  {res.date_min} ~ {res.date_max}")
        bs.logout()
        closed = True
        print(f"完成：本次新增 {total:,} 根指数 K 线已入库（board=INDEX）")
        return 0 if done and not had_error else 1
    finally:
        if not closed:
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    raise SystemExit(main())
