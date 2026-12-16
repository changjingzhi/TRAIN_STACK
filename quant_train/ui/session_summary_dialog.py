"""训练结算弹窗：查看本局业绩汇总（非模态深色卡片）

显示收益率 / 总资产 / 胜率 / 盈亏比 / 最大回撤 / 平均持仓天数，
以及「同期买入持有」对比与超额收益；推到区间末尾时自动弹出。
"""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from ..service import TradingService
from .records_dialog import DIALOG_QSS, DialogHeader

FILL_NAMES = {
    "close": "当日收盘价成交",
    "next_open": "次日开盘价成交",
    "limit": "限价挂单成交（旧）",
}

SUMMARY_EXTRA_QSS = """
QFrame#sumCard { background:#10151b; border:1px solid #232a33; border-radius:4px; }
QLabel#sumTitle { color:#848e9c; font-size:11px; }
QLabel#sumValue { color:#eaecef; font-size:13px; font-weight:600; }
"""


class SessionSummaryDialog(QtWidgets.QDialog):
    """本局结算（非模态）：不影响继续看盘 / 交易"""

    export_requested = QtCore.Signal(int)

    def __init__(self, svc: TradingService, parent=None):
        super().__init__(parent)
        self.svc = svc
        self.session_id: int | None = None
        self._values: dict[str, QtWidgets.QLabel] = {}

        self.setWindowTitle("训练结算")
        self.setObjectName("sessionSummary")
        self.resize(560, 430)
        self.setModal(False)
        self.setWindowFlags(QtCore.Qt.WindowType.Window
                            | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet(DIALOG_QSS + SUMMARY_EXTRA_QSS)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        pal = self.palette()
        for role, color in (
            (QtGui.QPalette.ColorRole.Window, "#0b0e11"),
            (QtGui.QPalette.ColorRole.Base, "#0d1218"),
            (QtGui.QPalette.ColorRole.AlternateBase, "#10151b"),
            (QtGui.QPalette.ColorRole.WindowText, "#eaecef"),
            (QtGui.QPalette.ColorRole.Text, "#eaecef"),
            (QtGui.QPalette.ColorRole.ButtonText, "#eaecef"),
        ):
            pal.setColor(role, QtGui.QColor(color))
        self.setPalette(pal)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        # -------- 标题行 --------
        self.header = DialogHeader(self)
        bar = QtWidgets.QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 8, 6)
        bar.setSpacing(8)
        self.lbl_title = QtWidgets.QLabel("训练结算")
        self.lbl_title.setObjectName("dlgTitle")
        bar.addWidget(self.lbl_title)
        self.lbl_sub = QtWidgets.QLabel("")
        self.lbl_sub.setObjectName("dim")
        bar.addWidget(self.lbl_sub)
        bar.addStretch(1)
        btn_close = QtWidgets.QPushButton("关闭")
        btn_close.setFixedSize(58, 22)
        btn_close.clicked.connect(self.close)
        bar.addWidget(btn_close)
        root.addWidget(self.header)

        body = QtWidgets.QVBoxLayout()
        body.setContentsMargins(12, 10, 12, 10)
        body.setSpacing(8)
        root.addLayout(body)

        # -------- 顶部：收益率 + 状态 --------
        hero = QtWidgets.QFrame()
        hero.setObjectName("sumCard")
        hero.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        hl = QtWidgets.QHBoxLayout(hero)
        hl.setContentsMargins(12, 8, 12, 8)
        hl.setSpacing(12)
        left = QtWidgets.QVBoxLayout()
        left.setSpacing(0)
        cap = QtWidgets.QLabel("本局收益率")
        cap.setObjectName("sumTitle")
        left.addWidget(cap)
        self.lbl_return = QtWidgets.QLabel("—")
        self.lbl_return.setStyleSheet("font-size:24px; font-weight:700;")
        left.addWidget(self.lbl_return)
        hl.addLayout(left)
        hl.addStretch(1)
        right = QtWidgets.QVBoxLayout()
        right.setSpacing(2)
        self.lbl_status = QtWidgets.QLabel("—")
        self.lbl_status.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight
                                     | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.lbl_status.setStyleSheet("font-size:13px; font-weight:600;")
        right.addWidget(self.lbl_status)
        self.lbl_symbol = QtWidgets.QLabel("—")
        self.lbl_symbol.setObjectName("dim")
        self.lbl_symbol.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight
                                     | QtCore.Qt.AlignmentFlag.AlignVCenter)
        right.addWidget(self.lbl_symbol)
        hl.addLayout(right)
        body.addWidget(hero)

        # -------- 指标网格（4 列：指标 / 数值 / 指标 / 数值） --------
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        body.addLayout(grid)
        fields = [
            ("initial", "初始资金"), ("equity", "总资产"),
            ("win_rate", "胜率"), ("trades", "完成交易"),
            ("pf", "盈亏比"), ("realized", "已实现盈亏"),
            ("max_dd", "最大回撤"), ("avg_hold", "平均持仓天数"),
            ("buy_hold", "同期买入持有"), ("excess", "超额收益"),
            ("range", "训练区间"), ("cursor", "当前日期"),
            ("days", "已推进天数"), ("fill", "成交模型"),
        ]
        for i, (key, title) in enumerate(fields):
            row, col = divmod(i, 2)
            card = QtWidgets.QFrame()
            card.setObjectName("sumCard")
            card.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
            v = QtWidgets.QVBoxLayout(card)
            v.setContentsMargins(10, 5, 10, 5)
            v.setSpacing(1)
            cap = QtWidgets.QLabel(title)
            cap.setObjectName("sumTitle")
            val = QtWidgets.QLabel("—")
            val.setObjectName("sumValue")
            val.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            v.addWidget(cap)
            v.addWidget(val)
            grid.addWidget(card, row, col * 2)
            grid.setColumnStretch(col * 2, 1)
            self._values[key] = val

        tip = QtWidgets.QLabel(
            "超额收益 = 本局收益率 − 同期买入持有涨跌幅；买入持有按起点收盘价到当前收盘价计算。")
        tip.setObjectName("dim")
        tip.setWordWrap(True)
        body.addWidget(tip)
        body.addStretch(1)

        # -------- 底部按钮 --------
        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(8)
        self.btn_export = QtWidgets.QPushButton("导出操作记录 TXT")
        self.btn_export.setFixedHeight(26)
        self.btn_export.clicked.connect(self._on_export)
        btns.addWidget(self.btn_export)
        btns.addStretch(1)
        btn_close2 = QtWidgets.QPushButton("关闭")
        btn_close2.setFixedHeight(26)
        btn_close2.clicked.connect(self.close)
        btns.addWidget(btn_close2)
        body.addLayout(btns)

    # ------------------------------------------------------------ 数据
    def set_session(self, session_id: int | None = None) -> None:
        sid = session_id if session_id is not None else self.svc.current_session_id()
        self.session_id = sid
        data = self.svc.session_summary(sid) if sid is not None else None
        if data is None:
            self.lbl_title.setText("训练结算")
            self.lbl_sub.setText("")
            self.lbl_return.setText("—")
            self.lbl_status.setText("暂无训练")
            self.lbl_symbol.setText("")
            for lbl in self._values.values():
                lbl.setText("—")
            return

        name = data.get("stock_name") or ""
        display = f"{data['symbol']} {name}".strip()
        self.lbl_title.setText(f"训练结算 · #{data['id']}")
        self.lbl_sub.setText(data.get("name") or "")
        self.lbl_symbol.setText(display)
        cur, total = data.get("progress", (0, 0))
        if data.get("at_end"):
            self.lbl_status.setText(f"已结束 · 第 {cur}/{total} 天")
            self.lbl_status.setStyleSheet(
                "font-size:13px; font-weight:600; color:#f0b90b;")
        else:
            self.lbl_status.setText(f"进行中 · 第 {cur}/{total} 天")
            self.lbl_status.setStyleSheet(
                "font-size:13px; font-weight:600; color:#eaecef;")

        rp = float(data.get("return_pct") or 0.0)
        self.lbl_return.setText(f"{rp:+.2f}%")
        self.lbl_return.setStyleSheet(
            "font-size:24px; font-weight:700; color:%s;"
            % ("#f6465d" if rp >= 0 else "#0ecb81"))

        def money(v) -> str:
            return f"¥ {float(v or 0):,.2f}"

        def colored(key: str, text: str, val: float) -> None:
            lbl = self._values[key]
            lbl.setText(text)
            lbl.setStyleSheet(
                "font-weight:600; color:%s;" % ("#f6465d" if val >= 0 else "#0ecb81"))

        self._values["initial"].setText(money(data.get("initial", data.get("initial_cash"))))
        self._values["equity"].setText(money(data.get("equity")))
        self._values["win_rate"].setText(
            f"{data.get('win_rate', 0):.1f}%（{data.get('wins', 0)} 胜 / "
            f"{data.get('losses', 0)} 负）")
        self._values["trades"].setText(f"{data.get('trades', 0)} 笔")
        pf = data.get("profit_factor", 0)
        self._values["pf"].setText("∞" if pf == float("inf") else f"{pf:.2f}")
        realized = float(data.get("realized") or 0.0)
        colored("realized", f"{realized:+,.2f}", realized)
        self._values["max_dd"].setText(f"{data.get('max_drawdown', 0):.2f}%")
        avg = data.get("avg_holding_days")
        self._values["avg_hold"].setText("—" if avg is None else f"{avg:.1f} 天")
        bh = float(data.get("buy_hold_pct") or 0.0)
        colored("buy_hold", f"{bh:+.2f}%", bh)
        excess = rp - bh
        colored("excess", f"{excess:+.2f}%", excess)
        self._values["range"].setText(f"{data.get('start_date', '')} ~ {data.get('end_date', '')}")
        self._values["cursor"].setText(str(data.get("cursor_date") or ""))
        self._values["days"].setText(f"{data.get('days', 0)} 天")
        self._values["fill"].setText(FILL_NAMES.get(data.get("fill_model") or "",
                                                    data.get("fill_model") or ""))
        self.btn_export.setEnabled(True)

    def _on_export(self) -> None:
        if self.session_id is not None:
            self.export_requested.emit(int(self.session_id))

    def keyPressEvent(self, ev: QtGui.QKeyEvent) -> None:
        if ev.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)
