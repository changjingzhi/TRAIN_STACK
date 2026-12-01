"""主窗口：可拖拽面板交易台"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .. import APP_TITLE, config
from ..db import Database
from ..domain import account
from ..exporter import (export_all, export_decisions, export_decisions_txt,
                        export_reviews, export_session_report, export_trades,
                        session_export_dir)
from ..importer import import_csv, import_folder
from ..service import TradingService
from .chart import ChartPanel
from .panels import ReviewPanel, TablePanel
from .records_dialog import RecordsDialog
from .settings_dialog import SettingsDialog, ask_wait_seconds
from .theme import DARK_QSS, dark_titlebar
from .tradebar import TradeBar

# 默认布局版本：改动默认面板尺寸/面板集合时 +1，使旧的状态缓存失效一次
LAYOUT_VERSION = 3


# ------------------------------------------------------------------ 新建会话
class NewSessionDialog(QtWidgets.QDialog):
    """新建训练：支持「随机训练」与「指定标的」两种模式"""

    WARMUP_CHOICES = [("1 个月（20 根）", 20), ("2 个月（40 根）", 40), ("3 个月（60 根）", 60)]

    def __init__(self, svc: TradingService, parent=None, force_random: bool = False):
        super().__init__(parent)
        self.svc = svc
        self.setWindowTitle("新建训练")
        self.setMinimumWidth(460)
        dark_titlebar(self)
        lay = QtWidgets.QFormLayout(self)
        lay.setSpacing(8)

        self.cb_mode = QtWidgets.QComboBox()
        self.cb_mode.addItem("随机训练（随机标的 + 随机起点）", "random")
        self.cb_mode.addItem("指定标的（自选代码与日期）", "manual")
        if force_random:
            self.cb_mode.setCurrentIndex(0)
        lay.addRow("训练模式", self.cb_mode)

        self.cb_warmup = QtWidgets.QComboBox()
        for label, days in self.WARMUP_CHOICES:
            self.cb_warmup.addItem(label, days)
        self.cb_warmup.setCurrentIndex(1)   # 默认 2 个月
        lay.addRow("起始K线数", self.cb_warmup)
        hint = QtWidgets.QLabel("随机模式下：起点之前只显示这么多根历史，之后的行情逐步推进")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        lay.addRow("", hint)

        self.sp_days = QtWidgets.QSpinBox()
        self.sp_days.setRange(10, 2000)
        self.sp_days.setValue(60)
        self.sp_days.setSuffix(" 个交易日")
        lay.addRow("随机训练长度", self.sp_days)

        self.cb_symbol = QtWidgets.QComboBox()
        self._symbols = svc.symbols()
        for s in self._symbols:
            name = f" {s['name']}" if s.get("name") and s["name"] != s["symbol"] else ""
            self.cb_symbol.addItem(f"{s['symbol']}{name}　{s['n']} 根　{s['d0']} ~ {s['d1']}",
                                   s["symbol"])
        lay.addRow("标的", self.cb_symbol)

        self.ed_start = QtWidgets.QLineEdit()
        self.ed_end = QtWidgets.QLineEdit()
        if self._symbols:
            self.ed_start.setText(self._symbols[0]["d0"])
            self.ed_end.setText(self._symbols[0]["d1"])
        self.cb_symbol.currentIndexChanged.connect(self._sync_range)
        lay.addRow("开始日期", self.ed_start)
        lay.addRow("结束日期", self.ed_end)

        self.sp_cash = QtWidgets.QDoubleSpinBox()
        self.sp_cash.setRange(1000, 1e9)
        self.sp_cash.setDecimals(0)
        self.sp_cash.setSingleStep(10000)
        self.sp_cash.setGroupSeparatorShown(True)
        self.sp_cash.setSuffix(" 元")
        self.sp_cash.setValue(float(svc.db.settings().get("initial_cash", config.INITIAL_CASH)))
        cash_row = QtWidgets.QHBoxLayout()
        cash_row.setSpacing(4)
        cash_row.addWidget(self.sp_cash, 1)
        for label, amount in (("10 万", 100_000), ("50 万", 500_000),
                              ("100 万", 1_000_000), ("1000 万", 10_000_000)):
            b = QtWidgets.QPushButton(label)
            b.setFixedSize(62, 24)
            b.clicked.connect(lambda _=False, a=amount: self.sp_cash.setValue(a))
            cash_row.addWidget(b)
        lay.addRow("初始资金", cash_row)

        self.cb_fill = QtWidgets.QComboBox()
        self.cb_fill.addItem("当日收盘价成交（当前）", "close")
        self.cb_fill.addItem("次日开盘价成交", "next_open")
        self.cb_fill.addItem("限价挂单成交", "limit")
        lay.addRow("成交模型", self.cb_fill)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        btns.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText("开始训练")
        btns.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText("取消")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addRow(btns)

        self.cb_mode.currentIndexChanged.connect(self._sync_mode)
        self._sync_mode()

    def _sync_mode(self) -> None:
        random_mode = self.cb_mode.currentData() == "random"
        for w in (self.sp_days, self.cb_warmup):
            w.setEnabled(True)
        self.cb_symbol.setEnabled(not random_mode)
        self.ed_start.setEnabled(not random_mode)
        self.ed_end.setEnabled(not random_mode)
        self.sp_days.setEnabled(random_mode)

    def _sync_range(self) -> None:
        i = self.cb_symbol.currentIndex()
        if 0 <= i < len(self._symbols):
            self.ed_start.setText(self._symbols[i]["d0"])
            self.ed_end.setText(self._symbols[i]["d1"])

    def values(self) -> dict:
        return {
            "mode": self.cb_mode.currentData(),
            "warmup": int(self.cb_warmup.currentData()),
            "min_days": int(self.sp_days.value()),
            "symbol": self.cb_symbol.currentData(),
            "start_date": self.ed_start.text().strip() or None,
            "end_date": self.ed_end.text().strip() or None,
            "initial_cash": self.sp_cash.value(),
            "fill_model": self.cb_fill.currentData(),
        }


# ------------------------------------------------------------------ 主窗口
class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, db: Database | None = None):
        super().__init__()
        self.db = db or Database()
        self.svc = TradingService(self.db)
        self.gate = None
        self._gate_timer = QtCore.QTimer(self)
        self._gate_timer.setInterval(250)
        self._gate_timer.timeout.connect(self._tick_gate)
        self._gate_persist_at = 0.0
        self._pending_advance = False
        self._records: dict[str, RecordsDialog] = {}

        self.setWindowTitle(f"{APP_TITLE}  v{__import__('quant_train').__version__}")
        self.resize(1240, 700)
        self.setStyleSheet(DARK_QSS)

        self._build_central()
        self._build_docks()
        self._build_actions()
        self._restore_layout()
        self._fit_to_screen()
        dark_titlebar(self)
        self._ensure_session()
        self.refresh_all(rebuild_chart=True)
        self._restore_gate()
    # ------------------------------------------------------------ 构建
    def _build_central(self) -> None:
        self.chart_panel = ChartPanel()

        self.trade_bar = TradeBar()
        self.trade_bar.order_requested.connect(self.on_order)
        self.trade_bar.next_day_requested.connect(self.on_next_day)
        self.trade_bar.reset_requested.connect(
            lambda: self.chart_panel.chart.reset_view())
        self.trade_bar.btn_next.setToolTip(
            "点击后需等待设定的秒数，倒计时结束自动进入下一交易日\n"
            "右键可修改等待时长 / 取消本次等待")
        self.trade_bar.btn_next.setContextMenuPolicy(
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.trade_bar.btn_next.customContextMenuRequested.connect(self._gate_menu)

        central = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.chart_panel, 1)
        lay.addWidget(self.trade_bar, 0)
        self.setCentralWidget(central)
        self.chart_panel.btn_reset.clicked.connect(
            lambda: self.chart_panel.chart.reset_view())

    def _dock(self, title: str, widget: QtWidgets.QWidget, name: str,
              area: QtCore.Qt.DockWidgetArea, scroll: bool = True) -> QtWidgets.QDockWidget:
        d = QtWidgets.QDockWidget(title, self)
        d.setObjectName(name)
        if scroll:
            sa = QtWidgets.QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            if area in (QtCore.Qt.DockWidgetArea.LeftDockWidgetArea,
                        QtCore.Qt.DockWidgetArea.RightDockWidgetArea):
                sa.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                sa.setMinimumWidth(250)
            sa.setWidget(widget)
            d.setWidget(sa)
        else:
            d.setWidget(widget)
        d.setFeatures(QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetMovable
                      | QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetFloatable
                      | QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(area, d)
        return d

    def _build_docks(self) -> None:
        self.review_panel = ReviewPanel()
        self.review_panel.btn_save.clicked.connect(self.on_save_review)
        self.review_panel.btn_export.clicked.connect(self.on_export_menu)

        self.positions_table = TablePanel(
            ["持仓", "数值"], [110, 120])

        self.dock_pos = self._dock("持仓", self.positions_table, "dock_pos",
                                   QtCore.Qt.DockWidgetArea.LeftDockWidgetArea)
        self.dock_review = self._dock("每日复盘", self.review_panel, "dock_review",
                                      QtCore.Qt.DockWidgetArea.BottomDockWidgetArea)

        # 左栏只留持仓（250），底部只留每日复盘（高度刚好放下表单），其余全给 K 线图
        self.resizeDocks([self.dock_pos], [250], QtCore.Qt.Orientation.Horizontal)
        self.resizeDocks([self.dock_review], [122], QtCore.Qt.Orientation.Vertical)
        self.setMinimumSize(1024, 600)

    def _build_actions(self) -> None:
        bar = self.addToolBar("主操作")
        bar.setObjectName("mainToolBar")
        bar.setMovable(False)

        def act(text: str, slot, tip: str = "") -> QtGui.QAction:
            a = QtGui.QAction(text, self)
            a.triggered.connect(slot)
            if tip:
                a.setStatusTip(tip)
            return a

        bar.addAction(act("交易记录", lambda: self.open_records("trades"),
                          "打开交易记录窗口"))
        bar.addAction(act("复盘记录", lambda: self.open_records("reviews"),
                          "打开复盘记录窗口"))
        bar.addAction(act("决策日志", lambda: self.open_records("decisions"),
                          "打开决策日志窗口"))
        bar.addSeparator()

        bar.addAction(act("新建训练", self.on_new_session))
        bar.addAction(act("随机训练", self.on_random_session))
        bar.addAction(act("导入 CSV", self.on_import))
        bar.addAction(act("批量导入目录", self.on_import_folder))
        bar.addSeparator()
        bar.addAction(act("刷新", lambda: self.refresh_all(rebuild_chart=True)))

        bar.addSeparator()
        bar.addAction(act("导出", self.on_export_menu))
        bar.addAction(act("保存布局", self.on_save_layout))
        bar.addAction(act("载入布局", self.on_load_layout))
        bar.addAction(act("恢复默认布局", self.on_reset_layout))
        bar.addAction(act("设置", self.on_settings))

        m_file = self.menuBar().addMenu("文件")
        m_file.addAction(act("新建训练…", self.on_new_session))
        m_file.addAction(act("随机训练…", self.on_random_session))
        m_file.addAction(act("导入 CSV…", self.on_import))
        m_file.addAction(act("批量导入目录…", self.on_import_folder))
        m_file.addSeparator()
        m_export = m_file.addMenu("导出")
        m_export.addAction(act("决策记录（TXT）…", lambda: self.on_export("decisions_txt")))
        m_export.addAction(act("决策记录（CSV）…", lambda: self.on_export("decisions")))
        m_export.addAction(act("交易记录（CSV）…", lambda: self.on_export("trades")))
        m_export.addAction(act("每日复盘（CSV）…", lambda: self.on_export("reviews")))
        m_export.addAction(act("本次训练报告（Markdown）…", lambda: self.on_export("report")))
        m_export.addSeparator()
        m_export.addAction(act("全部导出到文件夹…", lambda: self.on_export("all")))
        m_export.addAction(act("一键归档到「标的/日期」目录", self.on_archive))
        m_file.addAction(act("打开数据目录", lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl.fromLocalFile(str(config.DATA_DIR)))))
        m_file.addSeparator()
        m_file.addAction(act("退出", self.close))

        m_view = self.menuBar().addMenu("视图")
        for d in (self.dock_pos, self.dock_review):
            m_view.addAction(d.toggleViewAction())
        m_view.addSeparator()
        m_view.addAction(act("交易记录…", lambda: self.open_records("trades")))
        m_view.addAction(act("复盘记录…", lambda: self.open_records("reviews")))
        m_view.addAction(act("决策日志…", lambda: self.open_records("decisions")))
        m_view.addSeparator()
        m_view.addAction(act("保存当前布局…", self.on_save_layout))
        m_view.addAction(act("载入已存布局…", self.on_load_layout))
        m_view.addAction(act("恢复默认布局", self.on_reset_layout))

        m_set = self.menuBar().addMenu("设置")
        m_set.addAction(act("等待时长…", self.on_wait_settings))
        m_set.addSeparator()
        m_set.addAction(act("全部设置…", self.on_settings))

        self.status_label = QtWidgets.QLabel("就绪")
        self.statusBar().addWidget(self.status_label, 1)

    def _ensure_session(self) -> None:
        """首次启动无会话时，自动用最近 250 个交易日开一局，避免空屏"""
        if self.svc.current_session_id() is not None:
            return
        symbols = self.svc.symbols()
        if not symbols:
            return
        sym = symbols[0]["symbol"]
        bars = self.svc.load_bars(sym)
        if len(bars) < 30:
            return
        start = bars[-250].date if len(bars) > 250 else bars[0].date
        try:
            sid = self.svc.create_session(sym, start_date=start)
            self.svc.set_current_session(sid)
        except Exception:
            pass

    def _restore_gate(self) -> None:
        """启动时恢复未完成的等待：关闭软件期间不计时"""
        sid = self.svc.current_session_id()
        if sid is None:
            return
        from ..gate import current_gate
        g = current_gate(self.db, sid)
        if g is None:
            return
        st = self.svc.state()
        if st is None or g.to_date != (st.dates[st.cursor_index + 1]
                                      if st.cursor_index + 1 < len(st.dates) else ""):
            return
        self.gate = g
        self._gate_persist_at = 0.0
        if g.ready:
            self._do_advance()
        else:
            self._pending_advance = True
            self.trade_bar.set_countdown(g.remaining_seconds())
            self._gate_timer.start()

    # ------------------------------------------------------------ 刷新
    def refresh_all(self, rebuild_chart: bool = True) -> None:
        st = self.svc.state()
        stats = self.svc.stats()
        self.trade_bar.update_state(st, stats)
        self._refresh_positions(st)
        self._refresh_trades()
        self._refresh_reviews()
        self._refresh_decisions()

        if st is None:
            self.chart_panel.set_series([])
            self.chart_panel.set_pnl(0.0, 0.0)
            self.status_label.setText("尚未创建训练：点击「新建训练」或先「导入 CSV」")
            return

        bars = self.svc.visible_bars()
        if rebuild_chart:
            markers = self._markers(st, bars)
            visible_from = max(0, st.start_index - st.warmup)
            self.chart_panel.set_series(
                bars, markers, st.avg_cost if st.qty else None,
                visible_from=visible_from, hold_from=self._hold_start(markers))
        # 图表右上角的浮动盈亏框（买入后出现、卖出后隐藏）
        pnl = st.float_pnl
        cost_value = st.avg_cost * st.qty
        pnl_pct = (pnl / cost_value * 100) if cost_value else 0.0
        self.chart_panel.set_pnl(pnl, pnl_pct, holding=st.qty > 0,
                                 qty=st.qty, cost=st.avg_cost)
        self.review_panel.set_date(st.cursor_date)
        chg = ((st.bar.close / st.bar.preclose - 1) * 100) if st.bar.preclose else 0.0
        title_name = f" {st.name}" if st.name else ""
        self.setWindowTitle(
            f"{st.symbol}{title_name}　{st.cursor_date}　{st.bar.close:.2f}　{chg:+.2f}%　"
            f"第 {st.progress[0]}/{st.progress[1]} 天　|　{APP_TITLE}")
        computed, actual, same = account.reconcile(self.db, st.session_id)
        flag = "对账正常" if same else f"⚠ 对账异常 {computed:.2f} vs {actual:.2f}"
        self.status_label.setText(
            f"{st.symbol}{title_name} · {st.cursor_date} · 权益 ¥{st.equity:,.2f} · "
            f"收益率 {st.return_pct:+.2f}% · {flag}"
            + ("　【已到区间末尾】" if st.at_end else ""))

    def _markers(self, st, bars) -> list[dict]:
        """把成交记录转成图上标注：开仓 / 平仓 + 该笔平仓的盈亏

        按时间顺序用移动加权成本回放：
          买入 → 累计持仓与含费成本，标注「开仓: 价格」
          卖出 → 用当前均价算已实现盈亏，标注「平仓: 价格 / 盈亏: 金额 (百分比)」
        与参考软件一致，盈亏红字为盈、绿字为亏（A股习惯）。
        """
        idx_by_date = {b.date: i for i, b in enumerate(bars)}
        fills = sorted(self.svc.trade_history(limit=400),
                       key=lambda f: (f["trade_date"], f["id"]))
        out: list[dict] = []
        pos_qty = 0
        pos_cost = 0.0      # 含买入费用的持仓总成本
        for f in fills:
            i = idx_by_date.get(f["trade_date"])
            qty = int(f["qty"] or 0)
            price = float(f["price"] or 0.0)
            fee = float((f["commission"] or 0) + (f["stamp_tax"] or 0)
                        + (f["transfer_fee"] or 0))
            if f["side"] == "buy":
                pos_qty += qty
                pos_cost += qty * price + fee
                item = {"side": "buy", "price": price, "qty": qty,
                        "label": f"开仓: {price:.3f}"}
            else:
                if pos_qty <= 0:
                    continue
                avg = pos_cost / pos_qty
                closed = min(qty, pos_qty)
                pnl = (price - avg) * closed - fee
                pct = (pnl / (avg * closed) * 100) if avg * closed else 0.0
                pos_cost -= avg * closed
                pos_qty -= closed
                item = {"side": "sell", "price": price, "pnl": pnl, "pnl_pct": pct,
                        "qty": closed,
                        "label": f"平仓: {price:.3f}\n盈亏: {pnl:,.2f} ({pct:+.2f}%)"}
            if i is None:
                continue
            item["index"] = i
            out.append(item)
        out.sort(key=lambda m: m["index"])
        return out

    def _hold_start(self, markers: list[dict]) -> int | None:
        """当前持仓区间的起始 K 线序号（空仓返回 None）"""
        pos = 0
        start = None
        for m in markers:
            qty = int(m.get("qty") or 0)
            if m["side"] == "buy":
                if pos <= 0:
                    start = m["index"]
                pos += qty
            else:
                pos -= qty
                if pos <= 0:
                    pos = 0
                    start = None
        return start

    def _refresh_positions(self, st) -> None:
        if st is None:
            self.positions_table.set_rows([])
            return
        sym_text = f"{st.symbol} {st.name}".strip() if st.name else st.symbol
        rows = [
            ["标的", sym_text],
            ["持仓数量", f"{st.qty:,}"],
            ["可卖数量", f"{st.available_qty:,}"],
            ["T+1 冻结", f"{st.frozen_qty:,}"],
            ["成本价", f"{st.avg_cost:.2f}"],
            ["现价", f"{st.bar.close:.2f}"],
            ["市值", f"{st.market_value:,.2f}"],
            ["浮动盈亏", f"{st.float_pnl:+,.2f}"],
            ["可用资金", f"{st.cash:,.2f}"],
            ["已实现盈亏", f"{st.realized_pnl:+,.2f}"],
        ]
        self.positions_table.set_rows(rows)

    def _refresh_trades(self) -> None:
        rows, colors = [], {}
        for i, f in enumerate(self.svc.trade_history(limit=200)):
            rows.append([
                f["trade_date"], "买入" if f["side"] == "buy" else "卖出",
                f"{f['price']:.2f}", f"{f['qty']:,}", f"{f['gross']:,.2f}",
                f"{(f['commission'] + f['stamp_tax'] + f['transfer_fee']):,.2f}",
                "限价" if f.get("order_type") == "limit" else "市价",
            ])
            colors[i] = "#f6465d" if f["side"] == "buy" else "#0ecb81"
        dlg = self._records.get("trades")
        if dlg is not None:
            dlg.set_rows(rows, colors)

    def _refresh_reviews(self) -> None:
        sid = self.svc.current_session_id()
        if sid is None:
            return
        rows = self.db.query(
            "SELECT * FROM reviews WHERE session_id=? ORDER BY trade_date DESC LIMIT 200", (sid,))
        out = []
        for r in rows:
            out.append([r["trade_date"], r["q1_trend"], r["q2_opportunity"],
                        "跳过" if r["skipped"] else r["q3_json"] or "", f"{r['q5_score']} 分"])
        dlg = self._records.get("reviews")
        if dlg is not None:
            dlg.set_rows(out)

    def _refresh_decisions(self) -> None:
        out = []
        for d in self.svc.decisions(limit=200):
            try:
                tags = json.loads(d["buy_tags"] or "[]")
            except ValueError:
                tags = []
            out.append([d["trade_date"], d["direction"] or "", d["trend"] or "",
                        d["tech"] or "", d["fundamental"] or "", d["risk"] or "",
                        d["horizon"] or "", "、".join(tags)])
        dlg = self._records.get("decisions")
        if dlg is not None:
            dlg.set_rows(out)

    # ------------------------------------------------------------ 动作
    def on_new_session(self) -> None:
        self._open_session_dialog(force_random=False)

    def on_random_session(self) -> None:
        self._open_session_dialog(force_random=True)

    def _open_session_dialog(self, force_random: bool) -> None:
        if not self.svc.symbols():
            QtWidgets.QMessageBox.information(
                self, "没有数据", "请先「导入 CSV」或运行 python/fetch_daily.py 下载行情。")
            return
        dlg = NewSessionDialog(self.svc, self, force_random=force_random)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        try:
            v = dlg.values()
            if v["mode"] == "random":
                sid = self.svc.create_random_session(
                    warmup=v["warmup"], min_days=v["min_days"],
                    initial_cash=v["initial_cash"], fill_model=v["fill_model"])
            else:
                sid = self.svc.create_session(
                    v["symbol"], start_date=v["start_date"], end_date=v["end_date"],
                    initial_cash=v["initial_cash"], fill_model=v["fill_model"],
                    warmup=v["warmup"])
            self.svc.set_current_session(sid)
            self.gate = None
            self._gate_timer.stop()
            self.trade_bar.reset_ready()
            self.refresh_all(rebuild_chart=True)
            st = self.svc.state()
            self.status_label.setText(
                f"已创建训练 #{sid}　{st.symbol} {st.name}　起点 {st.cursor_date}　"
                f"起始K线 {st.warmup} 根　可用 {st.progress[1]} 天")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "创建失败", str(exc))

    def on_import(self) -> None:
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "选择 CSV 文件", str(config.CSV_DIR), "CSV 文件 (*.csv)")
        if not paths:
            return
        msgs = []
        for p in paths:
            res = import_csv(self.db, p)
            msgs.append(res.summary() + ("\n  " + "\n  ".join(res.errors[:5]) if res.errors else "")
                        + ("\n  ! " + "\n  ! ".join(res.warnings[:3]) if res.warnings else ""))
        self.svc.invalidate_cache()
        QtWidgets.QMessageBox.information(self, "导入结果", "\n\n".join(msgs))
        self.refresh_all(rebuild_chart=True)

    def on_import_folder(self) -> None:
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "选择 CSV 目录",
                                                            str(config.CSV_DIR))
        if not folder:
            return
        results = import_folder(self.db, folder)
        self.svc.invalidate_cache()
        ok = sum(1 for r in results if r.ok)
        detail = "\n".join(r.summary() for r in results[:20])
        QtWidgets.QMessageBox.information(
            self, "批量导入", f"共 {len(results)} 个文件，成功 {ok} 个\n\n{detail}")
        self.refresh_all(rebuild_chart=True)

    def on_order(self, side: str, qty: int) -> None:
        st = self.svc.state()
        if st is None:
            return
        result, order_id = self.svc.place_order(
            side, qty, order_type="market", decision=self._signal_decision(side, st))
        if result.ok:
            self.trade_bar.set_hint(
                f"{'买入' if side == 'buy' else '卖出'}成交 {result.qty:,} 股 "
                f"@ {result.price:.2f}　费用 {result.fees.total:,.2f}", True)
        else:
            self.trade_bar.set_hint(f"未成交：{result.reason}", False)
        self.refresh_all(rebuild_chart=True)

    def _signal_decision(self, side: str, st) -> dict:
        """无面板：下单时自动把当时的 MACD 信号写进决策记录（供导出/复盘）"""
        sig = self.svc.signal()
        if sig is None:
            return {}
        tags: list[str] = []
        if sig.cross == "golden":
            tags.append({"above": "零轴上方金叉", "near": "零轴附近金叉",
                         "below": "零轴下方金叉(反弹)"}[sig.zone])
        if sig.pullback_repair:
            tags.append("回调后修复")
        if sig.break_high:
            tags.append("突破前高")
        if sig.dif_rising and sig.dea_rising:
            tags.append("双线向上")
        if sig.hist_phase == "expanding":
            tags.append("红柱放大")
        if sig.volume_up:
            tags.append("量能放大")
        if sig.hist_shrink_days >= 2:
            tags.append("红柱连续缩短")
        if sig.cross == "dead":
            tags.append("死叉")
        if sig.support_broken:
            tags.append("跌破支撑")

        snap = sig.to_dict()
        snap.update({"order_date": st.cursor_date, "order_price": st.bar.close,
                     "cash": st.cash, "qty": st.qty, "avg_cost": st.avg_cost})
        payload = {
            "direction": side,
            "trend": sig.zone_text,
            "tech": {"strong": "好", "medium": "中", "weak": "差",
                     "none": "无"}[sig.buy_level],
            "fundamental": "不适用",
            "entry_ok": ("是" if sig.cross == "golden" and sig.zone in ("above", "near")
                         else "观望"),
            "buy_tags": None,
            "sell_tags": None,
            "risk": "中",
            "horizon": "1-3日",
            "is_planned": 1,
            "snapshot_json": snap,
        }
        payload["buy_tags" if side == "buy" else "sell_tags"] = tags
        return payload

    # ------------------------------------------------------------ 记录窗口
    def open_records(self, kind: str) -> "RecordsDialog | None":
        """左上角按钮：非模态弹窗查看交易记录 / 复盘记录 / 决策日志"""
        spec = {
            "trades": ("交易记录",
                       ["日期", "方向", "价格", "数量", "成交额", "费用", "类型"],
                       [86, 44, 62, 62, 88, 62, 52], self._refresh_trades),
            "reviews": ("复盘记录",
                        ["日期", "走势", "机会", "性质", "打分"],
                        [86, 70, 84, 76, 50], self._refresh_reviews),
            "decisions": ("决策日志",
                          ["日期", "方向", "趋势", "技术", "基本面", "风险", "周期", "理由"],
                          [86, 44, 46, 44, 56, 44, 58, 160], self._refresh_decisions),
        }
        if kind not in spec:
            return None
        title, headers, widths, refresh = spec[kind]
        dlg = self._records.get(kind)
        if dlg is None:
            dlg = RecordsDialog(title, headers, widths, refresh, self)
            self._records[kind] = dlg
        refresh()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    # ------------------------------------------------------------ 导出
    def on_export_menu(self) -> None:
        st = self.svc.state()
        if st is None:
            QtWidgets.QMessageBox.information(self, "没有训练", "请先新建一局训练。")
            return
        menu = QtWidgets.QMenu(self)
        items = [
            ("决策记录（TXT，可直接看）…", "decisions_txt"),
            ("决策记录（CSV，可进 Excel）…", "decisions"),
            ("交易记录（CSV）…", "trades"),
            ("每日复盘（CSV）…", "reviews"),
            ("本次训练报告（Markdown）…", "report"),
        ]
        actions = {}
        for text, kind in items:
            a = menu.addAction(text)
            actions[a] = kind
        menu.addSeparator()
        a_all = menu.addAction("全部导出到文件夹…")
        a_archive = menu.addAction("一键归档到「标的/日期」目录（不弹窗）")
        chosen = menu.exec(QtGui.QCursor.pos())
        if chosen is None:
            return
        if chosen is a_all:
            self.on_export("all")
        elif chosen is a_archive:
            self.on_archive()
        elif chosen in actions:
            self.on_export(actions[chosen])

    def on_archive(self) -> None:
        """直接归档到 data/export/{代码_名称}/{当日日期}/，不弹对话框"""
        st = self.svc.state()
        if st is None:
            QtWidgets.QMessageBox.information(self, "没有训练", "请先新建一局训练。")
            return
        target = session_export_dir(self.db, st.session_id)
        try:
            files = export_all(self.db, st.session_id, target.parent, self.svc.stats())
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "归档失败", str(exc))
            return
        msg = f"已归档 {len(files)} 个文件到 {target}"
        self.status_label.setText(msg)
        self.trade_bar.set_hint(msg, True)

    def on_export(self, kind: str) -> None:
        st = self.svc.state()
        if st is None:
            QtWidgets.QMessageBox.information(self, "没有训练", "请先新建一局训练。")
            return
        sid = st.session_id
        # 默认目录：data/export/{代码_名称}/{当日日期}/
        export_dir = session_export_dir(self.db, sid)
        name_part = f"_{st.name}" if st.name else ""
        tag = f"{st.symbol}{name_part}_{st.cursor_date}_s{sid}"

        if kind == "all":
            folder = QtWidgets.QFileDialog.getExistingDirectory(
                self, "选择导出文件夹", str(export_dir))
            if not folder:
                return
            try:
                files = export_all(self.db, sid, folder, self.svc.stats())
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, "导出失败", str(exc))
                return
            self.status_label.setText(f"已导出 {len(files)} 个文件到 {folder}")
            QtWidgets.QMessageBox.information(
                self, "导出完成",
                f"已按「标的 / 日期」建目录：\n{folder}\n\n已生成：\n"
                + "\n".join(str(p) for p in files))
            return

        spec = {
            "decisions_txt": ("决策记录 TXT", f"{tag}_决策.txt", "文本文件 (*.txt)",
                              export_decisions_txt),
            "decisions": ("决策记录", f"{tag}_决策.csv", "CSV 文件 (*.csv)", export_decisions),
            "trades": ("交易记录", f"{tag}_成交.csv", "CSV 文件 (*.csv)", export_trades),
            "reviews": ("每日复盘", f"{tag}_复盘.csv", "CSV 文件 (*.csv)", export_reviews),
            "report": ("训练报告", f"{tag}_报告.md", "Markdown 文件 (*.md)", None),
        }
        if kind not in spec:
            return
        title, default, flt, fn = spec[kind]
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, f"导出{title}", str(export_dir / default), flt)
        if not path:
            return
        try:
            if kind == "report":
                p = export_session_report(self.db, sid, self.svc.stats(), path)
                msg = f"已导出训练报告：{p}"
            else:
                n = fn(self.db, sid, path)
                msg = f"已导出 {n} 条{title}：{path}"
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.status_label.setText(msg)
        self.trade_bar.set_hint(msg, True)

    def on_save_review(self) -> None:
        st = self.svc.state()
        if st is None:
            return
        rid = self.svc.save_review(self.review_panel.payload(),
                                   session_id=st.session_id,
                                   trade_date=st.cursor_date)
        self.review_panel.lbl_saved.setText(f"已保存复盘 #{rid}（{st.cursor_date}）")
        self._refresh_reviews()

    def on_next_day(self) -> None:
        """不弹窗：点击后开始计时，倒计时结束自动进入下一天"""
        st = self.svc.state()
        if st is None or st.at_end:
            return
        settings = self.db.settings()
        if not settings.get("wait_enabled", True):
            self._do_advance()
            return

        wait_s = int(settings.get("wait_seconds", config.DEFAULT_WAIT_SECONDS))
        next_date = (st.dates[st.cursor_index + 1]
                     if st.cursor_index + 1 < len(st.dates) else st.cursor_date)

        gate = self.gate
        if gate is None or gate.to_date != next_date or gate.status != "counting":
            from ..gate import open_gate
            gate = open_gate(self.db, st.session_id, st.cursor_date, next_date, wait_s)
            self.gate = gate
            self._pending_advance = True
            self._gate_persist_at = 0.0
            self._gate_timer.start()
            self.trade_bar.set_countdown(gate.remaining_seconds())
            self.status_label.setText(
                f"复盘并思考 {wait_s} 秒，倒计时结束自动进入 {next_date}（右键按钮可取消）")
            return

        # 已在等待中：点击无效，只提示，不重置也不跳过
        self.trade_bar.set_countdown(gate.remaining_seconds())
        self.status_label.setText(f"还需等待 {gate.remaining_seconds()} 秒")

    def _gate_menu(self, pos) -> None:
        """右键「下一交易日」：随时可改等待时长；等待中可取消"""
        counting = self.gate is not None and self.gate.status == "counting"
        menu = QtWidgets.QMenu(self)
        act_wait = menu.addAction("等待时长设置…")
        menu.addSeparator()
        act_cancel = menu.addAction("取消本次等待")
        act_cancel.setEnabled(counting)
        chosen = menu.exec(self.trade_bar.btn_next.mapToGlobal(pos))
        if chosen is act_wait:
            self.on_wait_settings()
            return
        if chosen is act_cancel and counting:
            from ..gate import cancel
            cancel(self.db, self.gate)
            self.gate = None
            self._pending_advance = False
            self._gate_timer.stop()
            self.trade_bar.reset_ready()
            self.status_label.setText("已取消本次推进（再点需重新计时）")

    def _do_advance(self) -> None:
        from ..gate import close as gate_close
        if self.gate is not None:
            try:
                gate_close(self.db, self.gate)
            except Exception:
                pass
            self.gate = None
        self._gate_timer.stop()
        self.trade_bar.reset_ready()
        ok, msg = self.svc.advance()
        self.refresh_all(rebuild_chart=True)
        self.status_label.setText(msg if ok else msg)

    def _tick_gate(self) -> None:
        g = self.gate
        if g is None or g.status != "counting":
            self._gate_timer.stop()
            return
        if g.ready:
            self._gate_timer.stop()
            from ..gate import persist
            persist(self.db, g)
            if self._pending_advance:
                self._pending_advance = False
                self._do_advance()
            return
        self.trade_bar.set_countdown(g.remaining_seconds())
        now = QtCore.QDateTime.currentMSecsSinceEpoch() / 1000.0
        if now - self._gate_persist_at > 3:
            self._gate_persist_at = now
            from ..gate import persist
            persist(self.db, g)

    # ------------------------------------------------------------ 布局
    def _settings(self) -> QtCore.QSettings:
        return QtCore.QSettings("QuantTrain", "TradingDesk")

    def _fit_to_screen(self) -> None:
        """确保窗口不超出屏幕可用区域（否则底部面板会被截断）"""
        scr = self.screen() or QtGui.QGuiApplication.primaryScreen()
        if scr is None:
            return
        avail = scr.availableGeometry()
        w = min(self.width(), avail.width())
        h = min(self.height(), avail.height())
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        rect = self.frameGeometry()
        if rect.right() > avail.right() or rect.bottom() > avail.bottom() \
                or rect.left() < avail.left() or rect.top() < avail.top():
            self.move(max(avail.left(), 0) + 8, max(avail.top(), 0) + 8)

    def _apply_default_sizes(self) -> None:
        """默认布局尺寸：左栏 250，底部复盘区 88，其余空间给 K 线"""
        self.resizeDocks([self.dock_pos], [250], QtCore.Qt.Orientation.Horizontal)
        bottom = [self.dock_review] if self.dock_review.isVisible() else []
        if bottom:
            self.resizeDocks(bottom[:1], [88], QtCore.Qt.Orientation.Vertical)

    def _restore_layout(self) -> None:
        s = self._settings()
        geo = s.value("geometry")
        state = s.value("state")
        ver = int(s.value("layout_version", 0) or 0)
        if geo is not None:
            self.restoreGeometry(geo)
        if state is not None and ver == LAYOUT_VERSION:
            self.restoreState(state)
        else:
            # 默认布局改版：本次用新默认尺寸，下次启动再恢复用户自定义
            self._apply_default_sizes()

    def on_save_layout(self) -> None:
        name, ok = QtWidgets.QInputDialog.getText(self, "保存布局", "布局名称：",
                                                  text=f"布局-{date.today():%m%d}")
        if not ok or not name.strip():
            return
        self.db.conn.execute(
            """INSERT INTO layouts(name, state_blob, geometry_blob, updated_at)
               VALUES(?,?,?,datetime('now','localtime'))
               ON CONFLICT(name) DO UPDATE SET
                 state_blob=excluded.state_blob, geometry_blob=excluded.geometry_blob,
                 updated_at=excluded.updated_at""",
            (name.strip(), bytes(self.saveState()), bytes(self.saveGeometry())))
        self.db.conn.commit()
        self.status_label.setText(f"布局「{name}」已保存")

    def on_load_layout(self) -> None:
        rows = self.db.query("SELECT * FROM layouts ORDER BY updated_at DESC")
        if not rows:
            QtWidgets.QMessageBox.information(self, "没有布局", "还没有保存过布局。")
            return
        items = [r["name"] for r in rows]
        name, ok = QtWidgets.QInputDialog.getItem(self, "载入布局", "选择布局：", items, 0, False)
        if not ok:
            return
        row = next(r for r in rows if r["name"] == name)
        if row["state_blob"]:
            self.restoreState(bytes(row["state_blob"]))
        if row["geometry_blob"]:
            self.restoreGeometry(bytes(row["geometry_blob"]))
        self.status_label.setText(f"已载入布局「{name}」")

    def on_reset_layout(self) -> None:
        for d in (self.dock_pos,):
            d.setFloating(False)
            self.addDockWidget(QtCore.Qt.DockWidgetArea.LeftDockWidgetArea, d)
        for d in (self.dock_review,):
            d.setFloating(False)
            self.addDockWidget(QtCore.Qt.DockWidgetArea.BottomDockWidgetArea, d)
            d.show()
        self.resizeDocks([self.dock_pos], [250], QtCore.Qt.Orientation.Horizontal)
        self.resizeDocks([self.dock_review], [122], QtCore.Qt.Orientation.Vertical)
        self.status_label.setText("已恢复默认布局")

    def on_settings(self) -> None:
        dlg = SettingsDialog(self.db, self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        v = dlg.apply()
        state = "开启" if v["wait_enabled"] else "关闭"
        self.status_label.setText(
            f"设置已保存：等待{state}，时长 {v['wait_seconds']} 秒"
            f"（成交模型仅影响之后新建的训练）")
        self.refresh_all(rebuild_chart=False)

    def on_wait_settings(self) -> None:
        v = ask_wait_seconds(self.db, self)
        if v is not None:
            self.status_label.setText(f"等待时长已设为 {v} 秒")

    # ------------------------------------------------------------ 关闭
    def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
        s = self._settings()
        s.setValue("geometry", self.saveGeometry())
        s.setValue("state", self.saveState())
        s.setValue("layout_version", LAYOUT_VERSION)
        if self.gate is not None and self.gate.status == "counting":
            from ..gate import persist
            persist(self.db, self.gate)
        super().closeEvent(event)
