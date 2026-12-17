"""主窗口：可拖拽面板交易台"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .. import APP_TITLE, config
from ..db import Database
from ..domain import account
from ..domain.market_context import compare_vp
from ..exporter import export_operations_txt, session_export_dir
from ..importer import import_csv
from ..service import TradingService
from .chart import ChartPanel
from .data_manager_dialog import DataManagerDialog
from .download_dialog import DownloadDialog
from .knowledge_dialog import KnowledgeDialog
from .panels import ReviewPanel, TablePanel
from .records_dialog import RecordsDialog
from .session_summary_dialog import SessionSummaryDialog
from .settings_dialog import SettingsDialog, ask_wait_seconds
from .theme import DARK_QSS, dark_titlebar
from .tradebar import TradeBar
from .win_rate_dialog import WinRateDialog

# 默认布局版本：改动默认面板尺寸/面板集合时 +1，使旧的状态缓存失效一次
LAYOUT_VERSION = 6


def _json_key(raw, key: str) -> str:
    """从 q3_json/q4_json 这类字段里取一个键值，兼容旧数据"""
    if not raw:
        return ""
    try:
        v = json.loads(raw)
    except (TypeError, ValueError):
        return str(raw)
    return str(v.get(key) or "") if isinstance(v, dict) else str(raw)


# ------------------------------------------------------------------ 标的选择
class SymbolPicker(QtWidgets.QWidget):
    """标的搜索 + 列表：代码/名称模糊过滤，列表里点选

    库里标的多了以后纯下拉一屏几十条很难找；这里保留列表做辅助，
    但可以先输入代码片段 / 名称关键字把范围缩小。
    """

    changed = QtCore.Signal()

    def __init__(self, symbols: list[dict], parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.ed_search = QtWidgets.QLineEdit()
        self.ed_search.setPlaceholderText("搜索代码 / 名称，如 600036、平安、银行")
        self.ed_search.setClearButtonEnabled(True)
        lay.addWidget(self.ed_search)
        self.list = QtWidgets.QListWidget()
        self.list.setAlternatingRowColors(True)
        self.list.setMinimumHeight(150)
        self.list.setMaximumHeight(210)
        self.list.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self._symbols = symbols
        for s in symbols:
            name = f" {s['name']}" if s.get("name") and s["name"] != s["symbol"] else ""
            item = QtWidgets.QListWidgetItem(
                f"{s['symbol']}{name}　{s['n']} 根　{s['d0']} ~ {s['d1']}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, s["symbol"])
            self.list.addItem(item)
        lay.addWidget(self.list, 1)
        self.ed_search.textChanged.connect(self._filter)
        self.list.currentItemChanged.connect(self._on_current)
        self.list.itemDoubleClicked.connect(lambda *_: self._on_current())
        if symbols:
            self.list.setCurrentRow(0)

    def _filter(self, text: str) -> None:
        tokens = [t for t in (text or "").strip().lower().split() if t]
        first = None
        for i, s in enumerate(self._symbols):
            item = self.list.item(i)
            hay = f"{s['symbol']} {s.get('name') or ''}".lower()
            hit = all(t in hay for t in tokens)
            item.setHidden(not hit)
            if hit and first is None:
                first = item
        if first is not None:
            cur = self.list.currentItem()
            if cur is None or cur.isHidden():
                self.list.setCurrentItem(first)      # 自动选中第一条匹配
        elif tokens:
            self.list.setCurrentItem(None)

    def _on_current(self, *_a) -> None:
        self.changed.emit()

    def current_symbol(self) -> str | None:
        item = self.list.currentItem()
        if item is None or item.isHidden():
            return None
        return item.data(QtCore.Qt.ItemDataRole.UserRole)

    def set_current_symbol(self, symbol: str) -> None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.data(QtCore.Qt.ItemDataRole.UserRole) == symbol:
                item.setHidden(False)
                self.list.setCurrentItem(item)
                self.list.scrollToItem(item)
                return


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
        self.cb_mode.addItem("指定标的（自选代码与日期）", "manual")
        self.cb_mode.addItem("随机训练（随机标的 + 随机起点）", "random")
        # 「随机训练」按钮进来时直接用随机模式、不显示模式选择；「新建训练」默认指定标的
        self.cb_mode.setCurrentIndex(1 if force_random else 0)
        if not force_random:
            lay.addRow("训练模式", self.cb_mode)

        self.cb_warmup = QtWidgets.QComboBox()
        for label, days in self.WARMUP_CHOICES:
            self.cb_warmup.addItem(label, days)
        self.cb_warmup.setCurrentIndex(1)   # 默认 2 个月
        lay.addRow("起始K线数", self.cb_warmup)
        hint = QtWidgets.QLabel("起点之前只显示这么多根历史，之后的行情逐步推进")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        lay.addRow("", hint)

        # 训练长度：按月折算（每月 21 个交易日）；指定标的模式也可「自定义」按结束日期
        self.cb_len = QtWidgets.QComboBox()
        for m in range(1, 25):
            self.cb_len.addItem(f"{m} 个月（约 {m * 21} 个交易日）", m)
        self.cb_len.addItem("自定义（按结束日期）", 0)
        random_mode = self.cb_mode.currentData() == "random"
        self.cb_len.setCurrentIndex(2 if random_mode else self.cb_len.count() - 1)
        self.cb_len.setToolTip(
            "指定标的：选月份后按交易日自动计算结束日期；选「自定义」可手选结束日期\n"
            "随机训练：起点之后至少保留这么多交易日")
        lay.addRow("训练长度", self.cb_len)

        # 标的选择：搜索框 + 列表（库里标的多了纯下拉很难找）
        self._symbols = svc.symbols()
        self._sym_index = {s["symbol"]: s for s in self._symbols}
        self.picker = SymbolPicker(self._symbols)
        lay.addRow("标的", self.picker)

        self.ed_start = QtWidgets.QDateEdit()
        self.ed_start.setCalendarPopup(True)
        self.ed_start.setDisplayFormat("yyyy-MM-dd")
        self.ed_start.setToolTip("点击右侧日历图标选择开始日期\n"
                                 "最早只能选到「之前仍保留起始K线数」的那一天")
        self.ed_end = QtWidgets.QDateEdit()
        self.ed_end.setCalendarPopup(True)
        self.ed_end.setDisplayFormat("yyyy-MM-dd")
        self.ed_end.setToolTip("点击右侧日历图标选择结束日期")
        self.picker.changed.connect(self._on_symbol_changed)
        lay.addRow("开始日期", self.ed_start)
        lay.addRow("结束日期", self.ed_end)
        # 随机训练用不到的控件（标的选择 / 日期），切到随机模式时整行隐藏
        self._manual_rows = [self.picker, self.ed_start, self.ed_end]
        self._on_symbol_changed()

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
        cur_fill = svc.db.settings().get("fill_model", config.DEFAULT_FILL_MODEL)
        idx_fill = self.cb_fill.findData(cur_fill)
        self.cb_fill.setCurrentIndex(idx_fill if idx_fill >= 0 else 0)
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
        self.cb_len.currentIndexChanged.connect(self._apply_length)
        self.cb_warmup.currentIndexChanged.connect(self._on_warmup_changed)
        self.ed_start.dateChanged.connect(lambda _: self._apply_length())
        self._sync_mode()
        if not force_random:
            self.picker.ed_search.setFocus()

    def _set_rows_visible(self, widgets: list, visible: bool) -> None:
        """QFormLayout 里成对隐藏 label + 控件（找不到 label 时只隐藏控件）"""
        lay = self.layout()
        for w in widgets:
            w.setVisible(visible)
            label = lay.labelForField(w) if lay is not None else None
            if isinstance(label, QtWidgets.QLabel):
                label.setVisible(visible)

    def _sync_mode(self) -> None:
        random_mode = self.cb_mode.currentData() == "random"
        # 随机训练的标的是随机抽的，完全不显示「标的 / 开始日期 / 结束日期」三行
        self._set_rows_visible(self._manual_rows, not random_mode)
        if random_mode and self._length_months() <= 0:
            self.cb_len.setCurrentIndex(2)      # 随机模式不能用「自定义」→ 默认 3 个月
        label = self.layout().labelForField(self.cb_len)
        if isinstance(label, QtWidgets.QLabel):
            label.setText("随机训练长度" if random_mode else "训练长度")
        self._apply_length()

    def _length_months(self) -> int:
        """当前选择的训练长度（月）；「自定义」返回 0"""
        try:
            return int(self.cb_len.currentData() or 0)
        except (TypeError, ValueError):
            return 0

    def _apply_length(self) -> None:
        """指定标的模式：按月份自动推算结束日期；自定义时交还用户填写"""
        if not hasattr(self, "ed_end"):
            return
        months = self._length_months()
        if self.cb_mode.currentData() == "random":
            self.ed_end.setEnabled(False)
            if months <= 0:                     # 随机模式不能用「自定义」
                self.cb_len.setCurrentIndex(2)
            return
        self.ed_end.setEnabled(months <= 0)
        if months <= 0:
            return
        sym = self.picker.current_symbol()
        if not sym:
            return
        start = self.ed_start.date().toString("yyyy-MM-dd")
        end = self.svc.date_by_trading_days(sym, start, months * 21)
        if not end:
            return
        d = QtCore.QDate.fromString(end, "yyyy-MM-dd")
        if d.isValid() and d > self.ed_start.date():
            self.ed_end.blockSignals(True)
            self.ed_end.setDate(d)
            self.ed_end.blockSignals(False)

    def _warmup_days(self) -> int:
        try:
            return int(self.cb_warmup.currentData() or 0)
        except (TypeError, ValueError):
            return 0

    def _min_start_date(self, sym: str) -> QtCore.QDate:
        """开始日期下限：保证起点之前还留着「起始K线数」那么多历史"""
        s = self._sym_index.get(sym) or {}
        raw = self.svc.warmup_date(sym, self._warmup_days()) or s.get("d0", "")
        d = QtCore.QDate.fromString(str(raw), "yyyy-MM-dd")
        if not d.isValid():
            d = QtCore.QDate.fromString(str(s.get("d0", "")), "yyyy-MM-dd")
        return d

    def _on_symbol_changed(self) -> None:
        """换标的：日期限定在该标的行情内，起点默认取最近约 250 个交易日

        默认起点以前是标的最早一天，导致开局只揭开 1 根 K 线、图上是一根巨大的蜡烛；
        现在默认落在数据后段，并保证起点前仍有「起始K线数」根历史。
        """
        sym = self.picker.current_symbol()
        if not sym:
            return
        s = self._sym_index.get(sym) or {}
        d1 = QtCore.QDate.fromString(str(s.get("d1", "")), "yyyy-MM-dd")
        if not d1.isValid():
            return
        dmin = self._min_start_date(sym)
        if not dmin.isValid():
            dmin = QtCore.QDate.fromString(str(s.get("d0", "")), "yyyy-MM-dd")
        raw = self.svc.default_start_date(sym, self._warmup_days(), 250) or s.get("d0", "")
        start = QtCore.QDate.fromString(str(raw), "yyyy-MM-dd")
        if not start.isValid() or start < dmin:
            start = dmin
        for ed in (self.ed_start, self.ed_end):
            ed.blockSignals(True)
            ed.setDateRange(dmin, d1)
            ed.blockSignals(False)
        self.ed_start.blockSignals(True)
        self.ed_start.setDate(start)
        self.ed_start.blockSignals(False)
        self.ed_end.blockSignals(True)
        self.ed_end.setDate(d1)
        self.ed_end.blockSignals(False)
        self._apply_length()

    def _on_warmup_changed(self) -> None:
        """起始K线数变化：抬高开始日期的下限，历史不够的日期不再可选"""
        sym = self.picker.current_symbol()
        if not sym:
            return
        dmin = self._min_start_date(sym)
        if not dmin.isValid():
            return
        self.ed_start.blockSignals(True)
        self.ed_start.setMinimumDate(dmin)
        if self.ed_start.date() < dmin:
            self.ed_start.setDate(dmin)
        self.ed_start.blockSignals(False)
        self._apply_length()

    def accept(self) -> None:
        if self.cb_mode.currentData() == "manual":
            if not self.picker.current_symbol():
                QtWidgets.QMessageBox.warning(
                    self, "未选择标的",
                    "请先在搜索框输入代码 / 名称，再在下面的列表里点选一只标的。")
                return
            if self.ed_end.date() <= self.ed_start.date():
                QtWidgets.QMessageBox.warning(
                    self, "日期无效",
                    "结束日期必须晚于开始日期。\n"
                    "若已选择训练长度，请换一个更早的开始日期或更短的长度，"
                    "或把「训练长度」改为「自定义」后手动选结束日期。")
                return
        super().accept()

    def values(self) -> dict:
        return {
            "mode": self.cb_mode.currentData(),
            "warmup": int(self.cb_warmup.currentData()),
            "min_days": (self._length_months() or 3) * 21,
            "symbol": self.picker.current_symbol(),
            "start_date": self.ed_start.date().toString("yyyy-MM-dd"),
            "end_date": self.ed_end.date().toString("yyyy-MM-dd"),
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
        self._knowledge: KnowledgeDialog | None = None
        self._data_manager: DataManagerDialog | None = None
        self._download: DownloadDialog | None = None
        self._summary: SessionSummaryDialog | None = None
        self._win_stats: WinRateDialog | None = None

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
        # 旧训练局里「买了却记成没有机会 / 无操作」的评估，启动时一次性校正
        self._fixed_reviews = self.svc.reconcile_reviews()
        self.refresh_all(rebuild_chart=True)
        self._restore_gate()
        if self._fixed_reviews:
            self.status_label.setText(
                f"已自动校正 {self._fixed_reviews} 条与成交不一致的评估记录")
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
        self.review_panel.btn_summary.clicked.connect(lambda: self.open_session_summary())
        self.review_panel.btn_export.clicked.connect(self.on_export_txt)

        self.positions_table = TablePanel(
            ["持仓", "数值"], [110, 120])

        self.dock_pos = self._dock("持仓", self.positions_table, "dock_pos",
                                   QtCore.Qt.DockWidgetArea.LeftDockWidgetArea)
        self.dock_review = self._dock("当前评估", self.review_panel, "dock_review",
                                      QtCore.Qt.DockWidgetArea.BottomDockWidgetArea)

        # 左栏只留持仓（250），底部只留当前评估（高度刚好放下表单），其余全给 K 线图
        self.resizeDocks([self.dock_pos], [250], QtCore.Qt.Orientation.Horizontal)
        self.resizeDocks([self.dock_review], [242], QtCore.Qt.Orientation.Vertical)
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
        bar.addAction(act("评估记录", lambda: self.open_records("reviews"),
                          "打开评估记录窗口"))
        bar.addAction(act("决策日志", lambda: self.open_records("decisions"),
                          "打开决策日志窗口（含成交价与盈亏）"))
        bar.addAction(act("量价知识", self.open_knowledge,
                          "复习量价关系：12 种典型形态与优先级"))
        bar.addAction(act("胜率统计", self.open_win_stats,
                          "查看总胜率与近 5/10/20 日胜率（按操作日期，全部训练局）"))
        bar.addSeparator()

        bar.addAction(act("新建训练", self.on_new_session))
        bar.addAction(act("随机训练", self.on_random_session))
        bar.addAction(act("下载行情", self.open_download_dialog,
                          "输入 1~5 只股票代码后台下载日线，完成后自动导入股票池"))
        bar.addAction(act("导入 CSV", self.on_import))
        bar.addAction(act("管理数据", self.open_data_manager,
                          "查看 / 删除已导入的行情数据"))
        bar.addSeparator()
        bar.addAction(act("刷新", lambda: self.refresh_all(rebuild_chart=True)))

        bar.addSeparator()
        bar.addAction(act("导出", self.on_export_txt))

        m_file = self.menuBar().addMenu("文件")
        m_file.addAction(act("新建训练…", self.on_new_session))
        m_file.addAction(act("随机训练…", self.on_random_session))
        m_file.addAction(act("下载行情…", self.open_download_dialog))
        m_file.addAction(act("导入 CSV…", self.on_import))
        m_file.addAction(act("管理导入数据…", self.open_data_manager))
        m_file.addSeparator()
        m_file.addAction(act("导出操作记录（TXT）", self.on_export_txt))
        m_file.addAction(act("打开导出目录", lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl.fromLocalFile(str(config.EXPORT_DIR)))))
        m_file.addAction(act("打开数据目录", lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl.fromLocalFile(str(config.DATA_DIR)))))
        m_file.addSeparator()
        m_file.addAction(act("退出", self.close))

        m_view = self.menuBar().addMenu("视图")
        for d in (self.dock_pos, self.dock_review):
            m_view.addAction(d.toggleViewAction())
        m_view.addSeparator()
        m_view.addAction(act("交易记录…", lambda: self.open_records("trades")))
        m_view.addAction(act("评估记录…", lambda: self.open_records("reviews")))
        m_view.addAction(act("决策日志…", lambda: self.open_records("decisions")))
        m_view.addAction(act("量价知识…", self.open_knowledge))
        m_view.addAction(act("本局结算…", lambda: self.open_session_summary()))
        m_view.addAction(act("胜率统计…", self.open_win_stats))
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
        if self._win_stats is not None and self._win_stats.isVisible():
            self._win_stats.set_data(self.svc.win_rate_stats())
        # 买入前置条件：当天已完成「当前评估」
        assessed = bool(st is not None and self.svc.has_review(st.cursor_date))
        self.trade_bar.update_state(st, stats, assessed=assessed)
        self._refresh_positions(st)
        self._refresh_trades()
        self._refresh_reviews()
        self._refresh_decisions()

        if st is None:
            self.chart_panel.set_series([])
            self.chart_panel.set_pnl(0.0, 0.0)
            self.review_panel.set_context(None)
            self.status_label.setText(
                "尚未创建训练：点击「新建训练」或先用「下载行情」/「导入 CSV」添加数据")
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
        self.review_panel.set_context(self.svc.market_context())
        mkt = self.svc.market_index(st.cursor_date)
        self.review_panel.set_market(mkt["text"] if mkt else "",
                                     mkt["pct_chg"] if mkt else None,
                                     stale=bool(mkt and mkt.get("stale")))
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
        risk = self.svc.holding_risk()
        mfl = "—"
        hold_days = "—"
        if st.qty > 0 and risk:
            mfl = f"{risk['max_float_loss']:+,.2f} ({risk['max_float_loss_pct']:+.2f}%)"
            hold_days = f"{int(risk.get('holding_days') or 0)} 天"
        avg_days = self.svc.avg_holding_days()
        avg_days_text = "—" if avg_days is None else f"{avg_days:.1f} 天"
        rows = [
            ["标的", sym_text],
            ["持仓数量", f"{st.qty:,}"],
            ["可卖数量", f"{st.available_qty:,}"],
            ["T+1 冻结", f"{st.frozen_qty:,}"],
            ["成本价", f"{st.avg_cost:.2f}"],
            ["现价", f"{st.bar.close:.2f}"],
            ["市值", f"{st.market_value:,.2f}"],
            ["浮动盈亏", f"{st.float_pnl:+,.2f}"],
            ["最大浮亏", mfl],
            ["持仓天数", hold_days],
            ["平均持仓天数", avg_days_text],
            ["可用资金", f"{st.cash:,.2f}"],
            ["已实现盈亏", f"{st.realized_pnl:+,.2f}"],
        ]
        self.positions_table.set_rows(rows)

    def _refresh_trades(self) -> None:
        rows, colors = [], {}
        closed = self.svc.closed_trade_info()
        for i, f in enumerate(self.svc.trade_history(limit=200)):
            pnl = closed.get(int(f["id"] or 0))
            pnl_text = "—"
            if f["side"] == "sell" and pnl:
                pnl_text = f"{pnl['pnl']:+,.2f} ({pnl['pnl_pct']:+.2f}%)"
            rows.append([
                f["trade_date"], "买入" if f["side"] == "buy" else "卖出",
                f"{f['price']:.2f}", f"{f['qty']:,}", f"{f['gross']:,.2f}",
                f"{(f['commission'] + f['stamp_tax'] + f['transfer_fee']):,.2f}",
                pnl_text,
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
            nature = "跳过" if r["skipped"] else _json_key(r["q3_json"], "type")
            out.append([
                r["trade_date"], r["q1_trend"] or "", r["q2_opportunity"] or "",
                nature, r["vp_user"] or "", r["vp_program"] or "",
                compare_vp(r["vp_user"], r["vp_program"]),
                _json_key(r["q4_json"], "watch"), r["rule_ok"] or "",
            ])
        dlg = self._records.get("reviews")
        if dlg is not None:
            dlg.set_rows(out)

    def _refresh_decisions(self) -> None:
        sid = self.svc.current_session_id()
        if sid is None:
            return
        closed = self.svc.closed_trade_info()
        rows = self.db.query(
            """SELECT d.*, f.id AS fill_id, f.side AS fill_side,
                      f.price AS fill_price, f.qty AS fill_qty
               FROM decisions d
               LEFT JOIN orders o ON o.decision_id = d.id
               LEFT JOIN fills f ON f.order_id = o.id
               WHERE d.session_id=?
               ORDER BY d.trade_date DESC, d.id DESC LIMIT 300""", (sid,))
        out = []
        for d in rows:
            try:
                tags = json.loads(d["buy_tags"] or "[]")
            except ValueError:
                tags = []
            try:
                tags += json.loads(d["sell_tags"] or "[]")
            except ValueError:
                pass
            price = f"{d['fill_price']:.2f}" if d["fill_price"] else ""
            qty = f"{d['fill_qty']:,}" if d["fill_qty"] else ""
            pnl_text = ""
            if d["fill_side"] == "sell":
                info = closed.get(int(d["fill_id"] or 0))
                if info:
                    pnl_text = f"{info['pnl']:+,.2f}"
            planned = "—" if d["is_planned"] is None else ("是" if d["is_planned"] else "否")
            out.append([
                d["trade_date"],
                {"buy": "买入", "sell": "卖出", "observe": "观察"}.get(
                    d["direction"] or "", d["direction"] or ""),
                price, qty, pnl_text,
                d["vp_label"] or d["trend"] or "", d["trend_stage"] or "",
                d["ma_align"] or "", d["market_state"] or "",
                d["risk"] or "", d["horizon"] or "",
                f"{d['stop_price']:.2f}" if d["stop_price"] else "", planned,
                "、".join(tags),
            ])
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
                self, "没有数据",
                "请先点工具栏「下载行情」下载 1~5 只股票（完成后自动导入），"
                "或用「导入 CSV」导入已有 CSV。")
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
        """导入日线 CSV：一次可选 1~10 个文件（多选后逐个导入并汇总结果）

        再多的批量入库请直接用 `python tools/seed.py`：在 UI 线程里一次导入
        几十上百个文件会把程序卡死，所以这里限制单批最多 10 个。
        """
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "选择 CSV 文件（1~10 个，可多选）", str(config.CSV_DIR), "CSV 文件 (*.csv)")
        if not paths:
            return
        if len(paths) > 10:
            QtWidgets.QMessageBox.information(
                self, "一次最多 10 个",
                f"共选择了 {len(paths)} 个文件，本次只导入前 10 个。\n"
                "更多文件请分批导入，或用 python tools/seed.py 批量入库。")
            paths = paths[:10]
        lines: list[str] = []
        ok_n = fail_n = 0
        for p in paths:
            try:
                res = import_csv(self.db, p)
            except Exception as exc:                     # noqa: BLE001 - 单个文件失败不影响其它
                lines.append(f"✗ {Path(p).name}：{exc}")
                fail_n += 1
                continue
            if res.ok:
                ok_n += 1
                lines.append(f"✓ {Path(p).name}　{res.summary()}")
            else:
                fail_n += 1
                lines.append(f"✗ {Path(p).name}　{res.summary()}")
            for e in res.errors[:2]:
                lines.append(f"    {e}")
            for w in res.warnings[:2]:
                lines.append(f"    ! {w}")
        self.svc.invalidate_cache()
        head = f"共 {len(paths)} 个文件：成功 {ok_n} 个，失败 {fail_n} 个"
        QtWidgets.QMessageBox.information(self, "导入结果", "\n".join([head, ""] + lines))
        self.refresh_all(rebuild_chart=True)

    def on_order(self, side: str, qty: int) -> None:
        st = self.svc.state()
        if st is None:
            return
        # 训练规则：每天先完成「当前评估」，才允许买入
        if side == "buy" and not self.svc.has_review(st.cursor_date):
            self.trade_bar.set_hint("请先在「当前评估」完成并保存今日评估，之后才能买入", False)
            self.review_panel.cb_vp.setFocus()
            return
        result, order_id = self.svc.place_order(
            side, qty, order_type="market", decision=self._signal_decision(side, st))
        if result.ok:
            self.trade_bar.set_hint(
                f"{'买入' if side == 'buy' else '卖出'}成交 {result.qty:,} 股 "
                f"@ {result.price:.2f}　费用 {result.fees.total:,.2f}", True)
            # 评估表单跟着操作走（买入 → 有-已做 / 计划内执行）
            self.review_panel.on_trade(side)
            # service.place_order 已把当天评估按成交同步，这里同步保存状态文案
            row = self.svc.review_for(st.cursor_date)
            if row is not None:
                self.review_panel.lbl_saved.setText(
                    f"已保存当前评估 #{row['id']}（{st.cursor_date}，已按成交同步）")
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
        ctx = self.svc.market_context()
        review = self.svc.review_for(st.cursor_date)
        mkt = self.svc.market_index(st.cursor_date)
        if ctx is not None:
            snap["market"] = ctx.to_dict()
        if mkt is not None:
            snap["index_market"] = mkt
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
            "vp_label": ctx.vp_label if ctx else None,
            "trend_stage": ctx.trend_stage if ctx else None,
            "high_distance": ctx.high_distance_pct if ctx else None,
            "ma_align": ctx.ma_align if ctx else None,
            "price_structure": ctx.price_structure if ctx else None,
            "sell_reason": (review.get("sell_reason") if side == "sell" and review else None),
            "market_state": mkt["text"] if mkt else None,
        }
        if side == "buy" and review:
            if review.get("plan_stop"):
                payload["stop_price"] = review.get("plan_stop")
            if review.get("rule_ok") == "否":
                payload["is_planned"] = 0
        payload["buy_tags" if side == "buy" else "sell_tags"] = tags
        return payload

    # ------------------------------------------------------------ 记录窗口
    def open_records(self, kind: str) -> "RecordsDialog | None":
        """左上角按钮：非模态弹窗查看交易记录 / 评估记录 / 决策日志"""
        spec = {
            "trades": ("交易记录",
                       ["日期", "方向", "价格", "数量", "成交额", "费用", "盈亏", "类型"],
                       [82, 42, 58, 56, 84, 60, 96, 50], self._refresh_trades),
            "reviews": ("评估记录",
                        ["日期", "走势", "机会", "性质", "量价(我)", "量价(程序)",
                         "对照", "关注", "规则"],
                        [82, 60, 84, 72, 108, 108, 56, 110, 40], self._refresh_reviews),
            "decisions": ("决策日志",
                          ["日期", "方向", "价格", "数量", "盈亏", "量价(程序)",
                           "趋势阶段", "均线", "大盘", "风险", "周期", "止损", "规则", "理由"],
                          [82, 42, 56, 56, 72, 106, 78, 78, 150, 38, 52, 54, 42, 140],
                          self._refresh_decisions),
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

    def open_data_manager(self) -> None:
        """管理已导入数据：查看每只标的的条数与区间，可删除"""
        if self._data_manager is None:
            self._data_manager = DataManagerDialog(self.svc, self)
            self._data_manager.data_changed.connect(self._on_data_changed)
        self._data_manager.refresh()
        self._data_manager.show()
        self._data_manager.raise_()
        self._data_manager.activateWindow()

    def _on_data_changed(self) -> None:
        self._ensure_session()
        self.refresh_all(rebuild_chart=True)

    def open_download_dialog(self) -> None:
        """下载行情：输入 1~5 只代码后台下载（baostock），完成后自动导入股票池"""
        if self._download is None:
            self._download = DownloadDialog(self.db, self.svc, self)
            self._download.data_imported.connect(self._on_download_imported)
            self._download.status_message.connect(self._on_download_status)
            self._download.batch_finished.connect(self._on_download_finished)
        self._download.sync_pool_range()
        self._download.show()
        self._download.raise_()
        self._download.activateWindow()

    def _on_download_imported(self, symbol: str) -> None:
        """单只导入成功：仅失效缓存并刷新数据管理窗口，不打断当前训练"""
        self.svc.invalidate_cache()
        if self._data_manager is not None and self._data_manager.isVisible():
            self._data_manager.refresh()

    def _on_download_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _on_download_finished(self, info: dict) -> None:
        """下载批次结束：刷新数据列表；首次入库时自动开一局，不打断正在进行的训练"""
        self.svc.invalidate_cache()
        if self._data_manager is not None:
            self._data_manager.refresh()
        is_index = info.get("kind") == "index"
        if not is_index and self.svc.current_session_id() is None and info.get("imported"):
            self._ensure_session()
            self.refresh_all(rebuild_chart=True)
        elif is_index and self.svc.current_session_id() is not None and info.get("imported"):
            self.refresh_all(rebuild_chart=False)   # 刷新当天大盘显示
        text = info.get("summary") or "下载结束"
        if not is_index and info.get("imported"):
            text += f"　股票池现有 {len(self.svc.symbols())} 只"
        self.status_label.setText(text)
        ok = bool(info.get("imported")) and not info.get("failed") and not info.get("fatal")
        self.trade_bar.set_hint(text, ok)

    def open_session_summary(self, session_id: int | None = None) -> None:
        """本局结算：收益率 / 胜率 / 最大回撤 / 买入持有对比（非模态）"""
        sid = session_id if session_id is not None else self.svc.current_session_id()
        if sid is None:
            QtWidgets.QMessageBox.information(self, "没有训练", "请先新建一局训练。")
            return
        if self._summary is None:
            self._summary = SessionSummaryDialog(self.svc, self)
            self._summary.export_requested.connect(self.export_session_txt)
        self._summary.set_session(int(sid))
        self._summary.show()
        self._summary.raise_()
        self._summary.activateWindow()

    def open_knowledge(self) -> None:
        """「量价知识」按钮：打开量价关系速查弹窗（复习用，可一边看 K 线一边翻）"""
        if self._knowledge is None:
            self._knowledge = KnowledgeDialog(self)
        self._knowledge.show()
        self._knowledge.raise_()
        self._knowledge.activateWindow()

    def open_win_stats(self) -> None:
        """胜率统计：全部训练局的总胜率 + 近 5/10/20 日胜率（按实际操作日期）"""
        if self._win_stats is None:
            self._win_stats = WinRateDialog(self)
        self._win_stats.set_data(self.svc.win_rate_stats())
        self._win_stats.show()
        self._win_stats.raise_()
        self._win_stats.activateWindow()

    # ------------------------------------------------------------ 导出
    def on_export_txt(self) -> None:
        """唯一的导出入口：当前训练局的操作记录 TXT（决策 + 成交 + 评估）"""
        st = self.svc.state()
        if st is None:
            QtWidgets.QMessageBox.information(self, "没有训练", "请先新建一局训练。")
            return
        self.export_session_txt(st.session_id)

    def export_session_txt(self, session_id: int) -> None:
        """导出指定训练局的操作记录 TXT（直接写入目录，不弹对话框）"""
        row = self.db.query_one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if row is None:
            QtWidgets.QMessageBox.warning(self, "导出失败", f"训练局 #{session_id} 不存在")
            return
        name = self.svc.symbol_name(row["symbol"])
        name_part = f"_{name}" if name else ""
        target = session_export_dir(self.db, session_id)
        path = target / (f"{row['symbol']}{name_part}_{row['cursor_date']}"
                         f"_s{session_id}_操作记录.txt")
        try:
            p = export_operations_txt(self.db, session_id,
                                      self.svc.stats(session_id), path)
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(self, "导出失败", str(exc))
            return
        msg = f"已导出操作记录：{p}"
        self.status_label.setText(msg)
        self.trade_bar.set_hint(msg, True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(target)))

    def on_save_review(self) -> None:
        """保存「当前评估」：写入我的量价判断 + 程序判断对照，并解锁当日买入"""
        st = self.svc.state()
        if st is None:
            return
        payload = self.review_panel.payload()
        # 当天已成交时，机会/性质不能记成「没有机会 / 无操作」
        payload, fixes = self.svc.align_review_with_fills(
            payload, session_id=st.session_id, trade_date=st.cursor_date)
        if fixes:
            q3_text = ""
            try:
                q3_text = str(json.loads(payload.get("q3_json") or "{}")
                              .get("type") or "")
            except (TypeError, ValueError):
                q3_text = ""
            self.review_panel.apply_trade_alignment(
                payload.get("q2_opportunity") or "", q3_text)
        ctx = self.svc.market_context()
        if ctx is not None:
            payload["vp_program"] = ctx.vp_label
            payload["ctx_json"] = json.dumps(ctx.to_dict(), ensure_ascii=False)
        mkt = self.svc.market_index(st.cursor_date)
        if mkt is not None:
            payload["market_json"] = json.dumps(mkt, ensure_ascii=False)
        rid = self.svc.save_review(payload,
                                   session_id=st.session_id,
                                   trade_date=st.cursor_date)
        cmp_text = compare_vp(payload.get("vp_user"), payload.get("vp_program") or "")
        self.review_panel.show_compare(cmp_text, payload.get("vp_program") or "")
        saved = f"已保存当前评估 #{rid}（{st.cursor_date}）"
        if fixes:
            saved += "；今日已有成交，已同步 " + "、".join(fixes)
        self.review_panel.lbl_saved.setText(saved)
        self._refresh_reviews()
        # 解锁买入 + 刷新持仓最大浮亏等派生信息
        self.refresh_all(rebuild_chart=False)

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
        # 推到区间最后一天：自动弹出本局结算（非模态，可关掉继续看）
        st = self.svc.state()
        if ok and st is not None and st.at_end:
            self.open_session_summary(st.session_id)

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
        """默认布局尺寸：左栏 250，底部当前评估 242，其余空间给 K 线"""
        self.resizeDocks([self.dock_pos], [250], QtCore.Qt.Orientation.Horizontal)
        bottom = [self.dock_review] if self.dock_review.isVisible() else []
        if bottom:
            self.resizeDocks(bottom[:1], [242], QtCore.Qt.Orientation.Vertical)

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
        self.resizeDocks([self.dock_review], [242], QtCore.Qt.Orientation.Vertical)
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
        if self._download is not None:
            self._download.shutdown()
        s = self._settings()
        s.setValue("geometry", self.saveGeometry())
        s.setValue("state", self.saveState())
        s.setValue("layout_version", LAYOUT_VERSION)
        if self.gate is not None and self.gate.status == "counting":
            from ..gate import persist
            persist(self.db, self.gate)
        super().closeEvent(event)
