#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""验证「交易记录 / 复盘记录 / 决策日志」弹窗：能打开、有数据、可复用、关闭后重开仍是同一实例

    python tools/check_records.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtWidgets

from quant_train.db import Database
from quant_train.importer import import_csv
from quant_train.service import TradingService
from quant_train.ui.main_window import MainWindow
from quant_train.ui.theme import apply_theme

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append((name, detail))
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def synth_rows(n: int) -> list[str]:
    from datetime import datetime, timedelta
    rows, d, price = [], datetime(2023, 1, 2), 10.0
    i = 0
    while len(rows) < n:
        if d.weekday() < 5:
            i += 1
            o = price
            c = round(price * (1.004 if i % 7 < 4 else 0.995), 2)
            rows.append(f"600110.SH,{d:%Y-%m-%d},{o:.2f},{max(o, c)*1.01:.2f},"
                        f"{min(o, c)*0.99:.2f},{c:.2f},{1_000_000+i*100},10000000,"
                        f"{price:.2f},1.0,1.0,1,0,qfq,test")
            price = c
        d += timedelta(days=1)
    return rows


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="qt_rec_"))
    db = Database(tmp / "t.db")
    csv = tmp / "600110.SH_1d.csv"
    rows = synth_rows(80)
    csv.write_text("\ufeffsymbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
                   "turnover,tradestatus,is_st,adjust,source\n" + "\n".join(rows) + "\n",
                   encoding="utf-8")
    import_csv(db, csv)
    svc = TradingService(db)
    sid = svc.create_session("600110.SH", start_index=60, warmup=45)
    svc.set_current_session(sid)
    db.save_settings({"wait_enabled": False})

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow(db)
    win.resize(1200, 700)
    win.show()
    app.processEvents()

    # 先保存当日评估（新规则：不评估不能买入），再买入
    win.on_save_review()
    app.processEvents()
    win.on_next_day()
    app.processEvents()
    win.on_save_review()
    app.processEvents()
    win.on_order("buy", 1000)
    app.processEvents()
    win.on_next_day()
    app.processEvents()
    win.on_save_review()
    app.processEvents()

    for kind, label in (("trades", "交易记录"), ("reviews", "评估记录"), ("decisions", "决策日志")):
        dlg = win.open_records(kind)
        app.processEvents()
        check(f"{label} 窗口已创建", dlg is not None)
        check(f"{label} 非模态", dlg.isModal() is False)
        n = dlg.table.table.rowCount()
        check(f"{label} 有数据行", n >= 1, f"rows={n}")
        info = dlg.lbl_info.text()
        check(f"{label} 显示条数", "共" in info and str(n) in info, info)
        dlg.close()
        app.processEvents()
        dlg2 = win.open_records(kind)
        check(f"{label} 重开复用同一实例", dlg2 is dlg)

    # 刷新按钮不崩溃
    d = win.open_records("trades")
    d.btn_refresh.click()
    app.processEvents()
    check("刷新按钮可用", d.table.table.rowCount() >= 1)

    win.close()
    db.close()
    print("=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name, detail in FAIL:
        print(f"  FAIL {name} {detail}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
