#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""验证「下载行情」弹窗：入口 / 1~5 只限制 / 后台线程不卡主界面 / 完成后自动导入股票池

不联网：用假的 baostock 下载函数替换 `download_symbol`，重点验证界面与线程接线。

    python tools/check_download.py
"""
from __future__ import annotations

import csv
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtCore, QtGui, QtWidgets

from quant_train.db import Database
from quant_train.downloader import (INDEX_CSV_HEADER, INDEX_DEFS, DownloadResult,
                                    history_rows, index_rows, write_daily_csv)
from quant_train.importer import import_csv
from quant_train.service import TradingService
from quant_train.ui import download_dialog as dlg_mod
from quant_train.ui.main_window import MainWindow, NewSessionDialog
from quant_train.ui.theme import apply_theme

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append((name, detail))
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def synth_csv(path: Path, symbol: str, name: str, n: int = 80) -> None:
    """生成一只已有股票的合成 CSV（用于建立初始股票池）"""
    header = ("symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
              "turnover,tradestatus,is_st,adjust,source,name,pe_ttm,pb_mrq")
    rows, d, price, i = [], datetime(2020, 1, 2), 10.0, 0
    while len(rows) < n:
        if d.weekday() < 5:
            i += 1
            o = price
            c = round(price * (1.006 if i % 5 < 3 else 0.994), 2)
            rows.append(f"{symbol},{d:%Y-%m-%d},{o:.2f},{max(o, c) * 1.01:.2f},"
                        f"{min(o, c) * 0.99:.2f},{c:.2f},1000000,10000000,"
                        f"{price:.2f},0.5,1.0,1,0,qfq,test,{name},,")
            price = c
        d += timedelta(days=1)
    path.write_text("\ufeff" + header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")


def fake_history_rows(symbol: str, name: str, n: int = 45) -> list[list[str]]:
    raw, d, price, i = [], datetime(2020, 1, 2), 20.0, 0
    while len(raw) < n:
        if d.weekday() < 5:
            i += 1
            c = round(price * (1.008 if i % 4 < 2 else 0.992), 2)
            raw.append([f"{d:%Y-%m-%d}", "", f"{price:.2f}",
                        f"{max(price, c) + 0.10:.2f}", f"{min(price, c) - 0.10:.2f}",
                        f"{c:.2f}", f"{price:.2f}", "1000000", "10000000",
                        "2", "1.0", "1", "0.5", "0"])
            price = c
        d += timedelta(days=1)
    return history_rows(symbol, name, raw)


class FakeSession:
    def __enter__(self):
        return object()

    def __exit__(self, *exc):
        return False


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="qt_dl_ui_"))
    db = Database(tmp / "t.db")
    csv0 = tmp / "600110.SH_1d.csv"
    synth_csv(csv0, "600110.SH", "诺德股份", 80)
    import_csv(db, csv0)
    svc = TradingService(db)

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow(db)
    win.resize(1200, 700)
    win.show()
    app.processEvents()

    # ---------------- 入口 / 默认值 ----------------
    action_texts = [a.text() for a in win.findChildren(QtGui.QAction)]
    check("工具栏与菜单有「下载行情」入口",
          "下载行情" in action_texts and "下载行情…" in action_texts,
          str([t for t in action_texts if "下载" in t]))
    win.open_download_dialog()
    app.processEvents()
    dlg = win._download
    check("打开下载弹窗", dlg is not None)
    check("非模态（不阻塞训练）", dlg.isModal() is False)
    d1 = db.query_one("SELECT MAX(date) AS d FROM bars WHERE symbol='600110.SH'")["d"]
    check("默认区间与股票池一致",
          dlg.ed_start.date().toString("yyyy-MM-dd") == "2020-01-02"
          and dlg.ed_end.date().toString("yyyy-MM-dd") == d1,
          f"{dlg.ed_start.date().toString('yyyy-MM-dd')} ~ "
          f"{dlg.ed_end.date().toString('yyyy-MM-dd')} vs {d1}")
    # 用临时目录，避免测试污染 data/csv
    dlg.outdir = tmp / "csv"

    # ---------------- 输入校验 ----------------
    warnings: list[str] = []
    orig_warn = QtWidgets.QMessageBox.warning
    QtWidgets.QMessageBox.warning = staticmethod(
        lambda parent, title, text: (warnings.append(str(text)),
                                     QtWidgets.QMessageBox.StandardButton.Ok)[1])
    try:
        dlg.ed_codes.setPlainText("600036 000001 600519 600110 000002 000004")
        dlg.start_download()
        check("超过 5 只：拒绝且不启动下载",
              dlg._worker is None and warnings and "最多" in warnings[-1],
              str(warnings[-1:]))
        dlg.ed_codes.setPlainText("600036 abc")
        dlg.start_download()
        check("非法代码：拒绝且不启动下载",
              dlg._worker is None and warnings and "无法识别" in warnings[-1],
              str(warnings[-1:]))
        dlg.ed_codes.setPlainText("600519")
        dlg.ed_start.setDate(QtCore.QDate(2024, 1, 1))
        dlg.ed_end.setDate(QtCore.QDate(2023, 1, 1))
        dlg.start_download()
        check("结束日期早于开始：拒绝",
              dlg._worker is None and warnings and "早于" in warnings[-1],
              str(warnings[-1:]))
    finally:
        QtWidgets.QMessageBox.warning = orig_warn

    # ---------------- 假下载：后台线程 + 自动导入 ----------------
    names = {"600519.SH": "贵州茅台", "000858.SZ": "五粮液", "000333.SZ": "美的集团"}
    calls: list[str] = []

    def fake_download(bs, symbol, start, end, outdir=None):
        calls.append(symbol)
        time.sleep(0.15)              # 模拟网络耗时
        sym_rows = fake_history_rows(symbol, names.get(symbol, "测试股票"), 45)
        path = Path(outdir) / f"{symbol}_1d.csv"
        body = write_daily_csv(path, sym_rows)
        return DownloadResult(symbol=symbol, name=names.get(symbol, "测试股票"),
                              path=str(path), rows=len(body),
                              start=body[0][1], end=body[-1][1])

    index_calls: list[str] = []

    def fake_index_download(bs, idx, start, end, outdir=None):
        index_calls.append(idx.symbol)
        time.sleep(0.05)
        raw, d, price, i = [], datetime(2020, 1, 2), 3000.0, 0
        while len(raw) < 80:
            if d.weekday() < 5:
                i += 1
                c = round(price * (1.001 if i % 5 < 3 else 0.999), 2)
                raw.append([f"{d:%Y-%m-%d}", f"{price:.2f}",
                            f"{max(price, c) + 1:.2f}", f"{min(price, c) - 1:.2f}",
                            f"{c:.2f}", f"{price:.2f}", "1000000", "100000000", "0.1"])
                price = c
            d += timedelta(days=1)
        body = index_rows(idx, raw)
        path = Path(outdir) / f"{idx.symbol}_1d.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(INDEX_CSV_HEADER)
            w.writerows(body)
        return DownloadResult(symbol=idx.symbol, name=idx.name, path=str(path),
                              rows=len(body), added=len(body), start=body[0][1],
                              end=body[-1][1], kind="index")

    orig_session, orig_download = dlg_mod.BaostockSession, dlg_mod.download_symbol
    orig_index_download = dlg_mod.download_index_symbol
    dlg_mod.BaostockSession = FakeSession
    dlg_mod.download_symbol = fake_download
    dlg_mod.download_index_symbol = fake_index_download
    try:
        dlg.ed_codes.setPlainText("600519 000858")
        dlg.ed_start.setDate(QtCore.QDate(2020, 1, 2))
        dlg.ed_end.setDate(QtCore.QDate(2020, 6, 30))
        win.open_data_manager()
        app.processEvents()
        check("下载前管理数据只有 1 只",
              win._data_manager.panel.table.rowCount() == 1,
              str(win._data_manager.panel.table.rowCount()))

        dlg.btn_start.click()
        app.processEvents()
        check("点击开始后进入后台下载", dlg.is_running())
        check("下载中禁用开始、启用取消",
              not dlg.btn_start.isEnabled() and dlg.btn_cancel.isEnabled())

        ticks: list[int] = []
        timer = QtCore.QTimer()
        timer.setInterval(20)
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start()
        deadline = time.time() + 15
        while (dlg.is_running() or dlg._worker is not None) and time.time() < deadline:
            app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        timer.stop()
        for _ in range(5):
            app.processEvents()

        check("后台下载期间主界面事件循环持续响应", len(ticks) >= 3,
              f"ticks={len(ticks)}")
        pool = {s["symbol"] for s in svc.symbols()}
        check("下载完成自动导入股票池（2 只）",
              {"600519.SH", "000858.SZ"} <= pool, str(sorted(pool)))
        log_text = dlg.log.toPlainText()
        check("日志记录下载与导入结果", log_text.count("已导入股票池") == 2, log_text)
        check("进度条走完", dlg.prg.value() == 2, str(dlg.prg.value()))
        check("弹窗显示完成汇总",
              "下载完成" in dlg.lbl_status.text()
              and "成功导入 2 只" in dlg.lbl_status.text(), dlg.lbl_status.text())
        check("主窗口状态栏提示结果",
              "成功导入 2 只" in win.status_label.text()
              and "股票池现有 3 只" in win.status_label.text(),
              win.status_label.text())
        check("交易条显示完成提示",
              "成功导入 2 只" in win.trade_bar.lbl_hint.text(),
              win.trade_bar.lbl_hint.text())
        check("管理数据窗口自动刷新为 3 只",
              win._data_manager.panel.table.rowCount() == 3,
              str(win._data_manager.panel.table.rowCount()))
        check("下载结束后控件恢复可用",
              dlg.btn_start.isEnabled() and not dlg.btn_cancel.isEnabled()
              and dlg.ed_codes.isEnabled())

        # ---------------- 关闭弹窗不打断后台下载 ----------------
        dlg.ed_codes.setPlainText("000333")
        dlg.btn_start.click()
        app.processEvents()
        dlg.close()
        app.processEvents()
        check("关闭弹窗后下载仍在后台进行",
              not dlg.isVisible() and dlg.is_running())
        deadline = time.time() + 15
        while (dlg.is_running() or dlg._worker is not None) and time.time() < deadline:
            app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        for _ in range(5):
            app.processEvents()
        check("弹窗隐藏期间完成下载并自动导入",
              "000333.SZ" in {s["symbol"] for s in svc.symbols()}
              and "成功导入 1 只" in win.status_label.text(),
              win.status_label.text())
        win.open_download_dialog()
        app.processEvents()
        check("重新打开弹窗复用实例并保留日志",
              win._download is dlg and "000333.SZ" in dlg.log.toPlainText())
        dlg.close()
        app.processEvents()

        # 新导入的股票出现在「新建训练」标的列表里
        nd = NewSessionDialog(svc)
        picked = [s["symbol"] for s in nd._symbols]
        check("新建训练选股列表包含新导入股票",
              {"600519.SH", "000858.SZ", "000333.SZ"} <= set(picked), str(picked))
        nd.close()
        nd.deleteLater()

        # ---------------- 更新大盘指数（后台线程 + 自动导入 + 标记 INDEX） ----------------
        win.open_download_dialog()
        app.processEvents()
        check("更新前未导入指数", not svc.index_symbols(), str(svc.index_symbols()))
        dlg.btn_index.click()
        app.processEvents()
        check("点击更新大盘指数后进入后台线程",
              dlg.is_running() and not dlg.btn_index.isEnabled()
              and not dlg.btn_start.isEnabled())
        deadline = time.time() + 15
        while (dlg.is_running() or dlg._index_worker is not None) and time.time() < deadline:
            app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        for _ in range(5):
            app.processEvents()
        check("四个指数增量更新并入库",
              len(index_calls) == len(INDEX_DEFS) and len(svc.index_symbols()) == 4,
              f"{index_calls} / {svc.index_symbols()}")
        check("指数不入训练股票池",
              not ({x.symbol for x in INDEX_DEFS} & {s["symbol"] for s in svc.symbols()}),
              str([s["symbol"] for s in svc.symbols()]))
        check("指数日志与汇总正确",
              "大盘指数更新完成" in dlg.log.toPlainText()
              and "成功 4 个" in dlg.lbl_status.text(), dlg.lbl_status.text())
        check("主窗口提示指数更新完成",
              "大盘指数更新完成" in win.status_label.text(), win.status_label.text())
        check("指数日期标签已刷新",
              "大盘指数已入库到" in dlg.lbl_index.text()
              and "2020-" in dlg.lbl_index.text(), dlg.lbl_index.text())
        mkt_text = win.review_panel.lbl_market.text()
        check("更新后评估面板显示当天大盘（非过期）",
              "沪深300" in mkt_text and "未更新" not in mkt_text, mkt_text)
        check("指数更新结束后控件恢复可用",
              dlg.btn_index.isEnabled() and dlg.btn_start.isEnabled())
    finally:
        dlg_mod.BaostockSession = orig_session
        dlg_mod.download_symbol = orig_download
        dlg_mod.download_index_symbol = orig_index_download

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
