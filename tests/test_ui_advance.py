#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""UI 级回归：验证「推进下一天」绝不弹出独立窗口，且倒计时结束后自动进入下一天

    python tests/test_ui_advance.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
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
    print(f"  [{'OK' if cond else 'FAIL'}]   {name}   {detail if not cond else ''}")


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


def pump(app, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="qt_ui_"))
    csv_path = tmp / "600110.SH_1d.csv"
    csv_path.write_text(
        "\ufeffsymbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
        "turnover,tradestatus,is_st,adjust,source\n"
        + "\n".join(synth_rows(120)) + "\n", encoding="utf-8")

    db = Database(tmp / "ui.db")
    import_csv(db, csv_path)
    svc = TradingService(db)
    sid = svc.create_session("600110.SH", start_date=None, warmup=20)
    svc.set_current_session(sid)
    db.save_settings({"wait_enabled": True, "wait_seconds": 2})

    app = QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow(db)
    win.resize(1200, 700)
    win.show()
    pump(app, 0.3)

    start_date = svc.state().cursor_date
    print(f"\n起点 {start_date}，等待时长设为 2 秒")

    # ---- 第一次点击：只开始计时，不弹窗、不推进 ----
    win.on_next_day()
    pump(app, 0.2)
    check("点击后未出现模态窗口", QtWidgets.QApplication.activeModalWidget() is None,
          str(QtWidgets.QApplication.activeModalWidget()))
    check("点击后未产生新顶层窗口",
          len([w for w in QtWidgets.QApplication.topLevelWidgets() if w.isVisible()]) == 1,
          f"{[w.windowTitle() for w in QtWidgets.QApplication.topLevelWidgets() if w.isVisible()]}")
    check("按钮进入等待态", win.trade_bar.btn_next.text().startswith("等待"),
          win.trade_bar.btn_next.text())
    check("按钮被禁用", not win.trade_bar.btn_next.isEnabled())
    check("日期尚未推进", svc.state().cursor_date == start_date, svc.state().cursor_date)

    # ---- 等待期间狂点：不重置、不跳过 ----
    for _ in range(6):
        win.on_next_day()
        pump(app, 0.05)
    check("狂点后仍在等待", svc.state().cursor_date == start_date, svc.state().cursor_date)
    check("狂点后等待时长未被缩短",
          win.gate is not None and win.gate.remaining_ms() <= 2000,
          f"{win.gate.remaining_ms() if win.gate else 'None'}")

    # ---- 倒计时结束：自动推进 ----
    pump(app, 2.4)
    st_after = svc.state()
    check("倒计时结束自动进入下一天", st_after.cursor_date != start_date,
          f"{start_date} -> {st_after.cursor_date}")
    check("自动推进时仍无模态窗口",
          QtWidgets.QApplication.activeModalWidget() is None)
    check("按钮恢复常态", win.trade_bar.btn_next.text() in ("下一交易日 ▶", "已到区间末尾"),
          win.trade_bar.btn_next.text())

    # ---- 右键取消（直接调用取消逻辑，跳过菜单交互） ----
    from quant_train.gate import cancel, open_gate
    g = open_gate(db, sid, st_after.cursor_date, "2099-01-01", wait_seconds=30)
    win.gate = g
    cancel(db, g)
    win.gate = None
    check("取消后 gate 已删除",
          db.query_one("SELECT 1 FROM day_gates WHERE id=?", (g.id,)) is None)

    win.close()
    db.close()

    print("\n" + "=" * 56)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name, detail in FAIL:
        print(f"  [FAIL] {name}: {detail}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
