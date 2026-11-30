# -*- coding: utf-8 -*-
"""只读查看数据库概况（不影响正在运行的程序）"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
db = ROOT / "data" / "quant_train.db"
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
print("db:", db)
for t in ("bars", "sessions", "orders", "fills", "decisions", "reviews"):
    try:
        n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        print(f"  {t:<10} {n}")
    except sqlite3.Error as exc:
        print(f"  {t:<10} ERR {exc}")

print("\n当前会话:")
for r in con.execute("SELECT id, symbol, start_date, end_date, cursor_date, initial_cash, "
                     "status FROM sessions ORDER BY id DESC LIMIT 5"):
    print(f"  #{r['id']} {r['symbol']} 起点{r['start_date']} 现在{r['cursor_date']} "
          f"资金{r['initial_cash']:,.0f} {r['status']}")

print("\n最近成交:")
for r in con.execute("SELECT session_id, trade_date, side, price, qty FROM fills "
                     "ORDER BY id DESC LIMIT 10"):
    print(f"  s{r['session_id']} {r['trade_date']} {r['side']} {r['price']} x {r['qty']}")
con.close()
