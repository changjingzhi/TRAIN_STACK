"""交易操作条：对齐原软件的底部一行操作 + 数据条

原软件布局（截图实证）：
    买入  卖出  平仓  0.0
    仓位 | 资产总值 | 胜率 | 收益率 | 盈亏

本控件保持同样的信息顺序与紧凑尺寸，只把「下一交易日」并入右端。
"""
from __future__ import annotations

from PySide6 import QtCore, QtWidgets


class StatCell(QtWidgets.QWidget):
    """一个数据格：上数值、下标签（boxed=True 时带外框，用于突出盈亏）"""

    def __init__(self, title: str, parent=None, boxed: bool = False):
        super().__init__(parent)
        self._boxed = boxed
        if boxed:
            self.setObjectName("statbox")
            self.setStyleSheet(
                "#statbox { background:#141c26; border:2px solid #2b3543;"
                " border-radius:5px; }")
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 2 if boxed else 0, 0, 2 if boxed else 0)
        lay.setSpacing(1)
        self.lbl_value = QtWidgets.QLabel("—")
        self.lbl_value.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_value.setStyleSheet(
            "font-size:14px; font-weight:700; color:#eaecef;"
            "font-family:Consolas,'JetBrains Mono',monospace;")
        self.lbl_title = QtWidgets.QLabel(title)
        self.lbl_title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_title.setStyleSheet("font-size:11px; color:#848e9c;")
        lay.addWidget(self.lbl_value)
        lay.addWidget(self.lbl_title)

    def set_value(self, text: str, color: str = "#eaecef") -> None:
        self.lbl_value.setText(text)
        self.lbl_value.setStyleSheet(
            f"font-size:14px; font-weight:700; color:{color};"
            "font-family:Consolas,'JetBrains Mono',monospace;")

    def set_box_color(self, color: str) -> None:
        """带框时根据盈亏调整描边色"""
        if not self._boxed:
            return
        self.setStyleSheet(
            f"#statbox {{ background:#141c26; border:2px solid {color};"
            " border-radius:5px; }")


class TradeBar(QtWidgets.QWidget):
    order_requested = QtCore.Signal(str, int)
    next_day_requested = QtCore.Signal()
    reset_requested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = None
        self._at_end = False
        self._countdown: int | None = None
        self._ready_text: str | None = None
        self.setObjectName("tradebar")
        self.setAutoFillBackground(True)
        self.setStyleSheet(
            "#tradebar { background:#0d1218; border-top:1px solid #232a33; }")

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 6)
        root.setSpacing(4)

        # ---------- 数据条 ----------
        stats = QtWidgets.QHBoxLayout()
        stats.setSpacing(0)
        self.cell_pos = StatCell("仓位")
        self.cell_equity = StatCell("资产总值")
        self.cell_win = StatCell("胜率")
        self.cell_return = StatCell("收益率")
        self.cell_pnl = StatCell("盈亏", boxed=True)
        for i, cell in enumerate((self.cell_pos, self.cell_equity, self.cell_win,
                                  self.cell_return, self.cell_pnl)):
            if i:
                sep = QtWidgets.QFrame()
                sep.setFrameShape(QtWidgets.QFrame.Shape.VLine)
                sep.setStyleSheet("color:#232a33;")
                stats.addWidget(sep)
            stats.addWidget(cell, 1)
        root.addLayout(stats)

        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        line.setStyleSheet("color:#1c232c;")
        root.addWidget(line)

        # ---------- 操作条 ----------
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)

        self.btn_buy = QtWidgets.QPushButton("买入")
        self.btn_sell = QtWidgets.QPushButton("卖出")
        self.btn_flat = QtWidgets.QPushButton("平仓")
        self.btn_buy.setObjectName("buy")
        self.btn_sell.setObjectName("sell")
        self.btn_flat.setObjectName("flat")
        for b in (self.btn_buy, self.btn_sell, self.btn_flat):
            b.setFixedSize(64, 28)
        self.btn_buy.clicked.connect(lambda: self._emit("buy"))
        self.btn_sell.clicked.connect(lambda: self._emit("sell"))
        self.btn_flat.clicked.connect(self._flat)
        row.addWidget(self.btn_buy)
        row.addWidget(self.btn_sell)
        row.addWidget(self.btn_flat)

        self.spin_qty = QtWidgets.QSpinBox()
        self.spin_qty.setRange(0, 100_000_000)
        self.spin_qty.setSingleStep(100)
        self.spin_qty.setValue(1000)
        self.spin_qty.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin_qty.setFixedSize(88, 28)
        self.spin_qty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.spin_qty.setStyleSheet(
            "font-family:Consolas,monospace; font-size:13px;")
        self._syncing = False
        self._user_set = False
        self._last_key = None
        self._max_buy = 0
        self.spin_qty.valueChanged.connect(self._qty_changed)
        row.addWidget(self.spin_qty)

        for label, frac in (("半仓", 0.5), ("满仓", 1.0)):
            b = QtWidgets.QPushButton(label)
            b.setFixedSize(46, 28)
            b.clicked.connect(lambda _=False, f=frac: self._quick_qty(f))
            row.addWidget(b)

        self.lbl_hint = QtWidgets.QLabel("")
        self.lbl_hint.setStyleSheet("color:#848e9c; font-size:11px;")
        row.addWidget(self.lbl_hint, 1)

        self.btn_reset = QtWidgets.QPushButton("重置")
        self.btn_reset.setObjectName("flat")
        self.btn_reset.setFixedSize(56, 28)
        self.btn_reset.setToolTip("重置图表（显示最新位置）")
        self.btn_reset.clicked.connect(self.reset_requested.emit)
        row.addWidget(self.btn_reset)

        self.btn_next = QtWidgets.QPushButton("下一交易日 ▶")
        self.btn_next.setObjectName("next")
        self.btn_next.setFixedHeight(30)
        self.btn_next.setMinimumWidth(132)
        self.btn_next.clicked.connect(self.next_day_requested.emit)
        row.addWidget(self.btn_next)

        root.addLayout(row)

    # ------------------------------------------------------------ 状态
    def update_state(self, st, stats: dict | None = None) -> None:
        self.state = st
        if st is None:
            for c in (self.cell_pos, self.cell_equity, self.cell_win,
                      self.cell_return, self.cell_pnl):
                c.set_value("—")
            for b in (self.btn_buy, self.btn_sell, self.btn_flat, self.btn_next):
                b.setEnabled(False)
            return

        pos_pct = (st.market_value / st.equity * 100) if st.equity else 0.0
        up, down = "#f6465d", "#0ecb81"
        self.cell_pos.set_value(f"{pos_pct:.1f}%")
        self.cell_equity.set_value(f"{st.equity:,.2f}")
        stats = stats or {}
        self.cell_win.set_value(f"{stats.get('win_rate', 0.0):.1f}%")
        rp = st.return_pct
        self.cell_return.set_value(f"{rp:+.2f}%", up if rp >= 0 else down)
        pnl = st.equity - st.initial_cash
        self.cell_pnl.set_value(f"{pnl:+,.2f}", up if pnl >= 0 else down)
        self.cell_pnl.set_box_color(up if pnl >= 0 else down)

        self.btn_buy.setEnabled(True)
        self.btn_sell.setEnabled(st.available_qty > 0)
        self.btn_flat.setEnabled(st.available_qty > 0)
        # 满仓可买量：service 已按当前资金 + 佣金/过户费/滑点精算
        max_buy = int(getattr(st, "max_buy_qty", 0) or 0)
        if max_buy <= 0:      # 兜底（老状态对象）：粗算，不含费用
            max_buy = int(st.cash / max(st.bar.close, 0.01) / 100) * 100
        # 数量上限：能买多少 与 可卖多少 取大，两个方向都能用
        # 注意：改上限时可能被动改值，需要屏蔽"用户手动改过"的判定
        self._syncing = True
        self.spin_qty.setMaximum(max(0, max_buy, st.available_qty))
        self._syncing = False
        self._max_buy = max_buy
        # 换股/换局时重置默认值：默认就是「仓位最大值」（满仓 或 全部持仓）
        key = (st.session_id, st.symbol)
        if key != self._last_key:
            self._last_key = key
            self._user_set = False
        self.set_full_qty(max_buy if st.available_qty == 0 else st.available_qty)
        self._at_end = st.at_end
        self._sync_next()

    # ------------------------------------------------------------ 数量
    def _qty_changed(self, _value: int) -> None:
        if not self._syncing:
            self._user_set = True

    def set_full_qty(self, qty: int) -> None:
        """把数量设成「仓位最大值」——用户手动改过就不再覆盖"""
        if self._user_set:
            return
        self._syncing = True
        self.spin_qty.setValue(max(0, int(qty)))
        self._syncing = False

    def _quick_qty(self, frac: float) -> None:
        """快捷仓位：满仓 = 现有可用资金扣完手续费能买的最大股数"""
        st = self.state
        if st is None:
            return
        price = st.bar.close
        if price <= 0:
            return
        full = int(getattr(st, "max_buy_qty", 0) or self._max_buy or 0)
        if full <= 0:                     # 兜底：不含费用粗算
            full = int(st.cash / price // 100) * 100
        qty = full if frac >= 1.0 else int(full * frac // 100) * 100
        self._syncing = True
        self.spin_qty.setValue(max(0, qty))
        self._syncing = False
        self._user_set = True
        label = "满仓" if frac >= 1.0 else ("半仓" if frac >= 0.5 else "快速")
        est = float(getattr(st, "est_price", 0) or price)
        hold = st.available_qty
        tail = f"；持仓 {hold:,} 股可卖" if hold > 0 else ""
        self.set_hint(
            f"{label}：可用 ¥{st.cash:,.2f} ÷ 成交价 {est:.2f} → 最多 {full:,} 股"
            f"（已扣手续费）{tail}", True)

    def _emit(self, side: str) -> None:
        self.order_requested.emit(side, self.spin_qty.value())

    def _flat(self) -> None:
        if self.state and self.state.available_qty > 0:
            self.order_requested.emit("sell", self.state.available_qty)

    # ------------------------------------------------------------ 提示 / 推进按钮
    def set_hint(self, text: str, ok: bool = True) -> None:
        self.lbl_hint.setText(text)
        self.lbl_hint.setStyleSheet(
            f"color:{'#0ecb81' if ok else '#f6465d'}; font-size:11px;")

    def set_next_enabled(self, enabled: bool) -> None:
        """外部控制（保留接口）：True=正常，False=区间末尾"""
        self._at_end = not enabled
        self._sync_next()

    def set_countdown(self, seconds: int | None) -> None:
        """Gate 打开时显示剩余秒数；None 表示恢复常态"""
        self._countdown = seconds
        if seconds is not None:
            self._ready_text = None
        self._sync_next()

    def set_ready(self, next_date: str) -> None:
        """倒计时结束：按钮变为可点击的「进入下一天」"""
        self._countdown = None
        self._ready_text = next_date
        self._sync_next()

    def reset_ready(self) -> None:
        self._countdown = None
        self._ready_text = None
        self._sync_next()

    def _sync_next(self) -> None:
        if self._countdown is not None:
            self.btn_next.setText(f"等待 {self._countdown}s…")
            self.btn_next.setEnabled(False)
        elif self._ready_text:
            self.btn_next.setText(f"进入 {self._ready_text} ▶")
            self.btn_next.setEnabled(True)
        elif self._at_end:
            self.btn_next.setText("已到区间末尾")
            self.btn_next.setEnabled(False)
        else:
            self.btn_next.setText("下一交易日 ▶")
            self.btn_next.setEnabled(True)
