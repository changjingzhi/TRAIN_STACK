#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""胜率统计自检（离屏）：
- 工具栏 / 视图菜单入口
- 胜率统计弹窗（非模态 / 总胜率 / 近5·10·20日 / 趋势 / 每日明细）
- 打开时随 refresh_all 自动刷新、跨训练局汇总
- 空数据占位、Esc 关闭

    python tools/check_win_stats.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtCore, QtGui, QtWidgets

from quant_train.db import Database
from quant_train.importer import import_csv
from quant_train.service import TradingService
from quant_train.ui.main_window import MainWindow
from quant_train.ui.theme import apply_theme
from quant_train.ui.win_rate_dialog import WinRateDialog

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append((name, detail))
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def alt_csv(path: Path, n: int = 40) -> None:
    """收盘价 10.00 / 10.50 交替（偶数根 10.00、奇数根 10.50）"""
    header = ("symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
              "turnover,tradestatus,is_st,adjust,source,name")
    rows, d, i = [], datetime(2024, 1, 2), 0
    while len(rows) < n:
        if d.weekday() < 5:
            close = 10.00 if i % 2 == 0 else 10.50
            pre = 10.50 if i % 2 == 0 and i > 0 else 10.00
            rows.append(
                f"600110.SH,{d:%Y-%m-%d},{close:.2f},{close * 1.01:.2f},"
                f"{close * 0.99:.2f},{close:.2f},1000000,10000000,{pre:.2f},"
                f"{(close / pre - 1) * 100:.2f},1.0,1,0,qfq,test,诺德股份")
            i += 1
        d += timedelta(days=1)
    path.write_text("\ufeff" + header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="qt_winstats_"))
    db = Database(tmp / "t.db")
    csv0 = tmp / "600110.SH_1d.csv"
    alt_csv(csv0, 40)
    import_csv(db, csv0)
    db.save_settings({"wait_enabled": False})
    svc = TradingService(db)

    # ---- 准备数据：1 局 4 笔平仓（2 胜 2 负），操作日期分散 ---- 
    sid1 = svc.create_session("600110.SH", initial_cash=100000, warmup=0)

    def goto(idx: int) -> None:
        while svc.state().cursor_index < idx:
            svc.advance()

    for bi, si in ((0, 1), (2, 3), (5, 6), (7, 8)):
        goto(bi)
        svc.place_order("buy", 1000)
        goto(si)
        svc.place_order("sell", 1000)
    sells = [dict(r) for r in db.query(
        "SELECT id FROM fills WHERE session_id=? AND side='sell' "
        "ORDER BY trade_date, id", (sid1,))]
    today = date.today()
    offsets = [0, 6, 8, 15]     # W1 今天、W2 -6、L1 -8、L2 -15
    db.conn.executemany(
        "UPDATE fills SET created_at=? WHERE id=?",
        [(f"{(today - timedelta(days=off)).isoformat()}T10:00:00", s["id"])
         for s, off in zip(sells, offsets)])
    db.conn.commit()
    svc.set_current_session(sid1)

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow(db)
    win.resize(1200, 700)
    win.show()
    app.processEvents()

    # ---------------- 入口 ----------------
    tb = win.findChild(QtWidgets.QToolBar)
    tb_texts = [a.text() for a in tb.actions() if a.text()]
    check("工具栏有「胜率统计」入口", "胜率统计" in tb_texts, str(tb_texts))
    all_texts = [a.text() for a in win.findChildren(QtGui.QAction)]
    check("视图菜单有「胜率统计…」入口", "胜率统计…" in all_texts,
          str([t for t in all_texts if "胜率" in t]))

    # ---------------- 弹窗 ----------------
    win.open_win_stats()
    app.processEvents()
    dlg = win._win_stats
    check("胜率统计弹窗已打开且非模态",
          dlg is not None and dlg.isModal() is False and dlg.isVisible())
    check("总胜率显示 50.0%（2 胜 / 2 负）",
          dlg.lbl_total_rate.text() == "50.0%"
          and "2 胜 / 2 负" in dlg.lbl_total_detail.text()
          and "共 4 笔" in dlg.lbl_total_detail.text(),
          f"{dlg.lbl_total_rate.text()} / {dlg.lbl_total_detail.text()}")
    check("总平均持仓天数显示 2.0 天",
          dlg.lbl_total_hold.text() == "平均持仓 2.0 天", dlg.lbl_total_hold.text())
    w = dlg._win_cards
    check("近 5 日 = 100.0%（1 笔）",
          w[5]["rate"].text() == "100.0%" and "1 笔" in w[5]["detail"].text(),
          f"{w[5]['rate'].text()} / {w[5]['detail'].text()}")
    check("近 10 日 = 66.7%（3 笔 2 胜）",
          w[10]["rate"].text() == "66.7%" and "2 胜 / 1 负" in w[10]["detail"].text(),
          f"{w[10]['rate'].text()} / {w[10]['detail'].text()}")
    check("近 20 日 = 50.0%（4 笔 2 胜）",
          w[20]["rate"].text() == "50.0%" and "4 笔" in w[20]["detail"].text(),
          f"{w[20]['rate'].text()} / {w[20]['detail'].text()}")
    check("三个窗口都显示平均持仓天数",
          all(w[n]["hold"].text() == "均持 2.0 天" for n in (5, 10, 20)),
          str({n: w[n]["hold"].text() for n in (5, 10, 20)}))
    check("日期区间显示",
          bool(w[5]["range"].text()) and "~" in w[5]["range"].text(),
          w[5]["range"].text())
    check("趋势提示：近5日 vs 近20日 提升",
          "提升" in dlg.lbl_trend.text() and "+50.0" in dlg.lbl_trend.text()
          and "#f6465d" in dlg.lbl_trend.styleSheet(),
          f"{dlg.lbl_trend.text()} / {dlg.lbl_trend.styleSheet()}")
    headers = [dlg.table.horizontalHeaderItem(c).text()
                for c in range(dlg.table.columnCount())]
    check("每日明细表头含股票与平均持仓天数",
          "股票" in headers and "平均持仓天数" in headers, str(headers))
    check("每日明细 4 行且首行为今天 1 胜",
          dlg.table.rowCount() == 4
          and dlg.table.item(0, 0).text() == today.isoformat()
          and "600110.SH" in dlg.table.item(0, 1).text()
          and "诺德股份" in dlg.table.item(0, 1).text()
          and dlg.table.item(0, 2).text() == "1"
          and dlg.table.item(0, 5).text() == "100.0%"
          and dlg.table.item(0, 6).text() == "2.0 天"
          and dlg.table.item(0, 7).text().startswith("+"),
          f"{dlg.table.rowCount()} / "
          f"{[(dlg.table.item(0, c).text() if dlg.table.rowCount() else '')
             for c in range(len(headers))]}")

    # ---------------- 自动刷新 + 跨训练局 ----------------
    sid2 = svc.create_session("600110.SH", start_index=20, initial_cash=100000, warmup=0)
    svc.place_order("buy", 1000)      # bar20 close 10.00
    svc.advance()                     # bar21 close 10.50
    svc.place_order("sell", 1000)     # 胜，created_at = 今天
    win.refresh_all(rebuild_chart=False)
    app.processEvents()
    check("弹窗打开时 refresh_all 自动刷新（5 笔 3 胜 60.0%）",
          dlg.lbl_total_rate.text() == "60.0%"
          and "3 胜 / 2 负" in dlg.lbl_total_detail.text()
          and "共 5 笔" in dlg.lbl_total_detail.text(),
          f"{dlg.lbl_total_rate.text()} / {dlg.lbl_total_detail.text()}")
    check("跨训练局汇总：2 局 / 4 天",
          "2 局" in dlg.lbl_total_detail.text()
          and "4 天" in dlg.lbl_total_detail.text(),
          dlg.lbl_total_detail.text())
    check("近 5 日更新为 2 笔 2 胜",
          w[5]["rate"].text() == "100.0%" and "2 笔" in w[5]["detail"].text(),
          f"{w[5]['rate'].text()} / {w[5]['detail'].text()}")
    check("每日明细今天更新为 2 笔",
          dlg.table.item(0, 2).text() == "2" and dlg.table.item(0, 3).text() == "2"
          and dlg.table.item(0, 6).text() == "2.0 天",
          f"{dlg.table.item(0, 2).text()} / {dlg.table.item(0, 3).text()} / "
          f"{dlg.table.item(0, 6).text()}")
    check("刷新后平均持仓仍为 2.0 天",
          dlg.lbl_total_hold.text() == "平均持仓 2.0 天", dlg.lbl_total_hold.text())

    # ---------------- 空数据占位 ----------------
    dlg2 = WinRateDialog()
    dlg2.set_data({
        "as_of": "2026-12-17", "sessions": 0, "days": 0,
        "total": {"trades": 0, "wins": 0, "losses": 0, "win_rate": None,
                  "avg_holding_days": None, "realized": 0.0},
        "windows": {n: {"days": n, "start": "2026-12-13", "end": "2026-12-17",
                        "trades": 0, "wins": 0, "losses": 0, "win_rate": None,
                        "avg_holding_days": None, "realized": 0.0}
                    for n in (5, 10, 20)},
        "daily": [],
    })
    check("空数据：总胜率 — / 空状态提示",
          dlg2.lbl_total_rate.text() == "—"
          and dlg2.lbl_total_hold.text() == "平均持仓 —"
          and dlg2.table.isHidden() is True
          and dlg2.lbl_empty.isHidden() is False,
          f"{dlg2.lbl_total_rate.text()} table_hidden={dlg2.table.isHidden()}")
    check("空数据：走势提示暂无", "暂无" in dlg2.lbl_trend.text(), dlg2.lbl_trend.text())
    dlg2.deleteLater()

    # ---------------- Esc 关闭 ----------------
    ev = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_Escape,
                         QtCore.Qt.KeyboardModifier.NoModifier)
    dlg.keyPressEvent(ev)
    app.processEvents()
    check("Esc 关闭胜率统计弹窗", not dlg.isVisible())

    win.close()
    app.processEvents()
    db.close()
    print("=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name, detail in FAIL:
        print(f"  FAIL {name} {detail}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
