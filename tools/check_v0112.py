#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v0.1.12 改进自检（离屏）：
- 本局结算弹窗（非模态 / 指标 / 导出 / 推到区间末尾自动弹出）
- 大盘数据过期提示（评估面板黄字 + 文本）
- 设置里的成交模型默认值生效、限价挂单选项已移除
- 工具栏瘦身（布局/设置收进菜单）
- 管理数据双击不再直接进入删除

    python tools/check_v0112.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtGui, QtWidgets

from quant_train import config
from quant_train.db import Database
from quant_train.downloader import INDEX_CSV_HEADER, INDEX_DEFS, index_rows, mark_index_board
from quant_train.importer import import_csv
from quant_train.service import TradingService
from quant_train.ui.main_window import MainWindow, NewSessionDialog
from quant_train.ui.settings_dialog import SettingsDialog
from quant_train.ui.theme import apply_theme

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append((name, detail))
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def synth_csv(path: Path, symbol: str, name: str, n: int = 80) -> None:
    header = ("symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
              "turnover,tradestatus,is_st,adjust,source,name,pe_ttm,pb_mrq")
    rows, d, price, i = [], datetime(2020, 1, 2), 10.0, 0
    while len(rows) < n:
        if d.weekday() < 5:
            i += 1
            o = price
            c = round(price * (1.004 if i % 6 < 4 else 0.996), 2)
            rows.append(f"{symbol},{d:%Y-%m-%d},{o:.2f},{max(o, c) * 1.01:.2f},"
                        f"{min(o, c) * 0.99:.2f},{c:.2f},1000000,10000000,"
                        f"{price:.2f},0.5,1.0,1,0,qfq,test,{name},,")
            price = c
        d += timedelta(days=1)
    path.write_text("\ufeff" + header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")


def write_index_csv(path: Path, idx, n: int = 30) -> None:
    raw, d, price, i = [], datetime(2020, 1, 2), 3000.0, 0
    while len(raw) < n:
        if d.weekday() < 5:
            i += 1
            c = round(price * (1.001 if i % 5 < 3 else 0.999), 2)
            raw.append([f"{d:%Y-%m-%d}", f"{price:.2f}", f"{max(price, c) + 1:.2f}",
                        f"{min(price, c) - 1:.2f}", f"{c:.2f}", f"{price:.2f}",
                        "1000000", "100000000", "0.1"])
            price = c
        d += timedelta(days=1)
    import csv
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(INDEX_CSV_HEADER)
        w.writerows(index_rows(idx, raw))


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="qt_v0112_"))
    db = Database(tmp / "t.db")
    csv0 = tmp / "600110.SH_1d.csv"
    synth_csv(csv0, "600110.SH", "诺德股份", 80)
    import_csv(db, csv0)
    db.save_settings({"wait_enabled": False})

    old_export_dir = config.EXPORT_DIR
    config.EXPORT_DIR = tmp / "export"
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow(db)
    win.resize(1200, 700)
    win.show()
    app.processEvents()
    svc = win.svc

    # ---------------- 工具栏瘦身 ----------------
    tb = win.findChild(QtWidgets.QToolBar)
    tb_texts = [a.text() for a in tb.actions() if a.text()]
    check("工具栏保留核心按钮",
          all(t in tb_texts for t in ("交易记录", "新建训练", "下载行情", "导出")),
          str(tb_texts))
    check("工具栏移除布局/设置按钮（保留在菜单）",
          not ({"保存布局", "载入布局", "恢复默认布局", "设置"} & set(tb_texts)),
          str(tb_texts))
    all_texts = [a.text() for a in win.findChildren(QtGui.QAction)]
    check("菜单仍保留布局与设置入口",
          "保存当前布局…" in all_texts and "全部设置…" in all_texts,
          str([t for t in all_texts if "布局" in t or "设置" in t]))

    # ---------------- 大盘过期提示 ----------------
    check("未导入指数时有引导文案",
          "更新大盘指数" in win.review_panel.lbl_market.text(),
          win.review_panel.lbl_market.text())
    idx = INDEX_DEFS[0]
    idx_csv = tmp / "000300.SH_1d.csv"
    write_index_csv(idx_csv, idx, 30)
    import_csv(db, idx_csv, default_adjust="none")
    mark_index_board(db, idx.symbol, idx.name)
    svc.invalidate_cache()
    win.refresh_all(rebuild_chart=False)
    st = svc.state()
    mkt = svc.market_index(st.cursor_date)
    check("指数落后于交易日时 market_index 标记 stale",
          mkt is not None and mkt["stale"] is True, str(mkt and mkt.get("stale")))
    market_text = win.review_panel.lbl_market.text()
    check("评估面板提示大盘数据未更新",
          "未更新" in market_text and "大盘数据未更新到" in market_text, market_text)
    check("过期提示用黄色告警",
          "#f0b90b" in win.review_panel.lbl_market.styleSheet(),
          win.review_panel.lbl_market.styleSheet())

    # ---------------- 本局结算 ----------------
    check("评估面板有结算按钮", hasattr(win.review_panel, "btn_summary"))
    win.open_session_summary()
    app.processEvents()
    summ = win._summary
    check("结算弹窗已打开且非模态",
          summ is not None and summ.isModal() is False and summ.isVisible())
    check("结算弹窗标题与收益率",
          "训练结算" in summ.lbl_title.text() and "%" in summ.lbl_return.text(),
          f"{summ.lbl_title.text()} / {summ.lbl_return.text()}")
    check("结算弹窗包含买入持有与空持仓天数",
          summ._values["buy_hold"].text().endswith("%")
          and summ._values["avg_hold"].text() == "—",
          f"{summ._values['buy_hold'].text()} / {summ._values['avg_hold'].text()}")

    # 导出 TXT（不真正打开资源管理器）
    orig_open = QtGui.QDesktopServices.openUrl
    opened: list[str] = []
    QtGui.QDesktopServices.openUrl = staticmethod(
        lambda url: (opened.append(str(url.toString())), True)[1])
    try:
        summ.btn_export.click()
        app.processEvents()
        files = list((tmp / "export").glob("**/*操作记录.txt"))
        check("结算弹窗导出操作记录 TXT",
              len(files) == 1 and files[0].stat().st_size > 100,
              f"{files} opened={opened}")
    finally:
        QtGui.QDesktopServices.openUrl = orig_open

    # 推到区间末尾自动弹出结算
    bars = svc.load_bars("600110.SH")
    sid = svc.create_session("600110.SH", start_index=60,
                             end_date=bars[62].date, warmup=20)
    svc.set_current_session(sid)
    win.gate = None
    win._gate_timer.stop()
    win.trade_bar.reset_ready()
    win.refresh_all(rebuild_chart=True)
    summ.close()
    app.processEvents()
    win.on_next_day()          # 第 61 根，未到末尾
    app.processEvents()
    check("未到末尾不自动弹结算", not summ.isVisible())
    win.on_next_day()          # 到第 62 根 = 区间末尾
    app.processEvents()
    check("推到区间末尾自动弹出结算",
          summ.isVisible() and "已结束" in summ.lbl_status.text(),
          summ.lbl_status.text())
    summ.close()

    # ---------------- 成交模型 ----------------
    db.save_settings({"fill_model": "next_open"})
    nd = NewSessionDialog(svc)
    check("新建训练读取设置里的默认成交模型",
          nd.cb_fill.currentData() == "next_open", str(nd.cb_fill.currentData()))
    check("新建训练不再提供限价挂单选项", nd.cb_fill.findData("limit") == -1)
    nd.close()
    nd.deleteLater()
    sd = SettingsDialog(db)
    check("设置页不再提供限价挂单选项", sd.cb_fill.findData("limit") == -1)
    check("设置页回显当前成交模型", sd.cb_fill.currentData() == "next_open")
    sd.close()
    sd.deleteLater()

    # ---------------- 管理数据双击不再删除 ----------------
    win.open_data_manager()
    app.processEvents()
    mgr = win._data_manager
    asked: list[str] = []
    orig_q = QtWidgets.QMessageBox.question
    QtWidgets.QMessageBox.question = staticmethod(
        lambda parent, title, text, *a, **k: (asked.append(str(title)),
                                              QtWidgets.QMessageBox.StandardButton.No)[1])
    try:
        mgr.panel.table.doubleClicked.emit(mgr.panel.table.model().index(0, 0))
        app.processEvents()
        check("管理数据双击不会触发删除确认",
              not asked and "600110.SH" in [s["symbol"] for s in svc.symbols()],
              f"asked={asked}")
    finally:
        QtWidgets.QMessageBox.question = orig_q

    win.close()
    app.processEvents()
    db.close()
    config.EXPORT_DIR = old_export_dir
    print("=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name, detail in FAIL:
        print(f"  FAIL {name} {detail}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
