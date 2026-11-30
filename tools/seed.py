#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 data/csv 下的所有 CSV 导入主数据库，并打印行情概况

    python tools/seed.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant_train import config
from quant_train.db import Database
from quant_train.importer import import_folder


def main() -> int:
    db = Database()
    results = import_folder(db, config.CSV_DIR)
    if not results:
        print(f"{config.CSV_DIR} 下没有 CSV。先运行：python python/fetch_daily.py -s 600110.SH")
        return 1
    for r in results:
        print("-", r.summary())
        for e in r.errors[:5]:
            print("   [错误]", e)
        for w in r.warnings[:3]:
            print("   [警告]", w)

    print("\n库内行情：")
    rows = db.query(
        "SELECT symbol, adjust, COUNT(*) n, MIN(date) d0, MAX(date) d1 "
        "FROM bars GROUP BY symbol, adjust ORDER BY symbol")
    for r in rows:
        print(f"  {r['symbol']:<12} {r['adjust']:<4} {r['n']:>5} 根  {r['d0']} ~ {r['d1']}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
