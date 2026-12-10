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
        self._max_buy = 0
        self._assessed = True      # 当天是否已完成「当前评估」（买入前置条件）
        self._base_hint = ""
        self._hint_timer = QtCore.QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.setInterval(4000)
        self._hint_timer.timeout.connect(self._restore_hint)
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
        self.btn_half = QtWidgets.QPushButton("半仓")
        self.btn_buy.setObjectName("buy")
        self.btn_sell.setObjectName("sell")
        self.btn_flat.setObjectName("flat")
        for b in (self.btn_buy, self.btn_sell, self.btn_flat, self.btn_half):
            b.setFixedSize(64, 28)
        self.btn_buy.setToolTip("按当前可用资金全仓买入（尾数不足一手舍弃）")
        self.btn_half.setToolTip("买入全仓一半的数量")
        self.btn_sell.setToolTip("卖出全部可卖数量（T+1 冻结部分不可卖）")
        self.btn_flat.setToolTip("清掉全部可卖持仓")
        self.btn_buy.clicked.connect(self._buy_full)
        self.btn_half.clicked.connect(self._buy_half)
        self.btn_sell.clicked.connect(self._sell_all)
        self.btn_flat.clicked.connect(self._flat)
        row.addWidget(self.btn_buy)
        row.addWidget(self.btn_sell)
        row.addWidget(self.btn_flat)
        row.addWidget(self.btn_half)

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
    def update_state(self, st, stats: dict | None = None,
                     assessed: bool | None = None) -> None:
        self.state = st
        if assessed is not None:
            self._assessed = bool(assessed)
        if st is None:
            for c in (self.cell_pos, self.cell_equity, self.cell_win,
                      self.cell_return, self.cell_pnl):
                c.set_value("—")
            for b in (self.btn_buy, self.btn_sell, self.btn_flat, self.btn_half,
                      self.btn_next):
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
        self._max_buy = int(getattr(st, "max_buy_qty", 0) or 0)
        if self._max_buy <= 0:      # 兜底（老状态对象）：粗算，不含费用
            self._max_buy = int(st.cash / max(st.bar.close, 0.01) / 100) * 100
        # 买入双门禁：①今日已保存评估 ②资金够一手
        can_buy = self._assessed and self._max_buy > 0
        self.btn_buy.setEnabled(can_buy)
        self.btn_half.setEnabled(can_buy and self._max_buy >= 200)
        # 常驻提示：现在的资金能买多少 / 能卖多少
        est = float(getattr(st, "est_price", 0) or st.bar.close)
        if not self._assessed:
            self.set_base_hint("请先完成并保存今日评估 → 才能买入")
        elif st.available_qty > 0:
            self.set_base_hint(f"可用 ¥{st.cash:,.2f}　持仓 {st.available_qty:,} 股可卖"
                               f"　成本 {st.avg_cost:.2f}")
        else:
            self.set_base_hint(f"可用 ¥{st.cash:,.2f} ÷ 成交价 {est:.2f} → "
                               f"全仓可买 {self._max_buy:,} 股（已扣手续费）")
        self._at_end = st.at_end
        self._sync_next()

    # ------------------------------------------------------------ 下单
    def _buy_full(self) -> None:
        """买入 = 全仓（用 service 精算好的最大可买量）"""
        if not self._assessed:
            self.set_hint("请先在「当前评估」保存今日评估，之后才能买入", False)
            return
        qty = int(self._max_buy)
        if qty <= 0:
            self.set_hint("可用资金不足一手（100 股）", False)
            return
        self.order_requested.emit("buy", qty)

    def _buy_half(self) -> None:
        """半仓买入：全仓可买量的一半（按整手向下取）"""
        if not self._assessed:
            self.set_hint("请先在「当前评估」保存今日评估，之后才能买入", False)
            return
        qty = int(self._max_buy // 2 // 100 * 100)
        if qty <= 0:
            self.set_hint("可用资金不足半仓（100 股）", False)
            return
        self.order_requested.emit("buy", qty)

    def _sell_all(self) -> None:
        st = self.state
        if st is not None and st.available_qty > 0:
            self.order_requested.emit("sell", st.available_qty)
        else:
            self.set_hint("当前没有可卖持仓（T+1 冻结中）", False)

    def _flat(self) -> None:
        """平仓 = 清掉全部可卖持仓"""
        self._sell_all()

    # ------------------------------------------------------------ 提示 / 推进按钮
    def _apply_hint(self, text: str, ok: bool = True) -> None:
        self.lbl_hint.setText(text)
        self.lbl_hint.setStyleSheet(
            f"color:{'#0ecb81' if ok else '#f6465d'}; font-size:11px;")

    def set_base_hint(self, text: str) -> None:
        """常驻提示（资金 / 可买可卖）；临时提示未过期时暂不覆盖"""
        self._base_hint = text
        if not self._hint_timer.isActive():
            self._apply_hint(text, True)

    def _restore_hint(self) -> None:
        self._apply_hint(self._base_hint, True)

    def set_hint(self, text: str, ok: bool = True, transient: bool = True) -> None:
        """下单结果等临时提示，4 秒后自动回退到常驻提示"""
        self._apply_hint(text, ok)
        if transient:
            self._hint_timer.start()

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
