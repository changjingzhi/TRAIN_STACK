"""交易台各面板：下单 / 账户 / 决策 / 记录 / 统计"""
from __future__ import annotations

import json

from PySide6 import QtCore, QtGui, QtWidgets

BUY_TAGS = ["零轴上方金叉", "零轴附近金叉", "零轴下方金叉(反弹)", "回调后修复",
            "突破前高", "双线向上", "红柱放大", "量能放大"]
SELL_TAGS = ["红柱连续缩短", "死叉", "跌破支撑", "达目标", "止损", "计划外"]


def _seg(options: list[str], default: str | None = None) -> tuple[QtWidgets.QWidget, callable, callable]:
    """分段控件：返回 (widget, getter, setter)"""
    box = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(2)
    group = QtWidgets.QButtonGroup(box)
    group.setExclusive(True)
    for opt in options:
        b = QtWidgets.QPushButton(opt)
        b.setCheckable(True)
        b.setFixedHeight(24)
        b.setProperty("value", opt)
        group.addButton(b)
        lay.addWidget(b)
        if default and opt == default:
            b.setChecked(True)
    lay.addStretch(1)

    def getter() -> str:
        btn = group.checkedButton()
        return btn.property("value") if btn else ""

    def setter(value: str) -> None:
        for b in group.buttons():
            b.setChecked(b.property("value") == value)

    return box, getter, setter


class OrderPanel(QtWidgets.QWidget):
    order_requested = QtCore.Signal(str, int, str, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = None
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # 资金概要
        self.lbl_cash = QtWidgets.QLabel("可用 ¥ --")
        self.lbl_equity = QtWidgets.QLabel("总资产 ¥ --")
        self.lbl_pos = QtWidgets.QLabel("持仓 --")
        self.lbl_float = QtWidgets.QLabel("浮动盈亏 --")
        for lb in (self.lbl_cash, self.lbl_equity, self.lbl_pos, self.lbl_float):
            lb.setStyleSheet("font-size: 12px;")
            lay.addWidget(lb)

        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        line.setStyleSheet("color:#232a33;")
        lay.addWidget(line)

        # 数量
        row1 = QtWidgets.QHBoxLayout()
        row1.addWidget(QtWidgets.QLabel("数量"))
        self.spin_qty = QtWidgets.QSpinBox()
        self.spin_qty.setRange(0, 100_000_000)
        self.spin_qty.setSingleStep(100)
        self.spin_qty.setValue(1000)
        row1.addWidget(self.spin_qty, 1)
        row1.addWidget(QtWidgets.QLabel("股"))
        lay.addLayout(row1)

        # 快捷仓位
        row2 = QtWidgets.QHBoxLayout()
        for label, frac in (("1/4仓", 0.25), ("1/3仓", 1 / 3), ("半仓", 0.5), ("满仓", 1.0)):
            b = QtWidgets.QPushButton(label)
            b.setFixedHeight(22)
            b.clicked.connect(lambda _=False, f=frac: self._quick_qty(f))
            row2.addWidget(b)
        lay.addLayout(row2)

        # 价格类型
        row3 = QtWidgets.QHBoxLayout()
        self.rb_market = QtWidgets.QRadioButton("市价")
        self.rb_limit = QtWidgets.QRadioButton("限价")
        self.rb_market.setChecked(True)
        self.spin_price = QtWidgets.QDoubleSpinBox()
        self.spin_price.setRange(0, 100000)
        self.spin_price.setDecimals(2)
        self.spin_price.setEnabled(False)
        self.rb_limit.toggled.connect(self.spin_price.setEnabled)
        row3.addWidget(self.rb_market)
        row3.addWidget(self.rb_limit)
        row3.addWidget(self.spin_price, 1)
        lay.addLayout(row3)

        # 操作按钮
        row4 = QtWidgets.QHBoxLayout()
        self.btn_buy = QtWidgets.QPushButton("买 入")
        self.btn_buy.setObjectName("buy")
        self.btn_buy.setMinimumHeight(34)
        self.btn_sell = QtWidgets.QPushButton("卖 出")
        self.btn_sell.setObjectName("sell")
        self.btn_sell.setMinimumHeight(34)
        self.btn_flat = QtWidgets.QPushButton("全 平")
        self.btn_flat.setObjectName("flat")
        self.btn_flat.setMinimumHeight(34)
        self.btn_buy.clicked.connect(lambda: self._emit("buy"))
        self.btn_sell.clicked.connect(lambda: self._emit("sell"))
        self.btn_flat.clicked.connect(self._flat)
        row4.addWidget(self.btn_buy, 1)
        row4.addWidget(self.btn_sell, 1)
        row4.addWidget(self.btn_flat)
        lay.addLayout(row4)

        self.lbl_hint = QtWidgets.QLabel("—")
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setObjectName("dim")
        lay.addWidget(self.lbl_hint)
        lay.addStretch(1)

    # ------------------------------------------------------------ 状态
    def update_state(self, st) -> None:
        self.state = st
        if st is None:
            return
        self.lbl_cash.setText(f"可用资金　¥ {st.cash:,.2f}")
        self.lbl_equity.setText(f"总资产　　¥ {st.equity:,.2f}")
        pos_text = f"持仓　{st.qty:,} 股"
        if st.frozen_qty:
            pos_text += f"（可卖 {st.available_qty:,}，T+1 冻结 {st.frozen_qty:,}）"
        else:
            pos_text += f"（可卖 {st.available_qty:,}）"
        self.lbl_pos.setText(pos_text)
        pnl = st.float_pnl
        color = "#f6465d" if pnl > 0 else ("#0ecb81" if pnl < 0 else "#848e9c")
        self.lbl_float.setText(
            f"浮动盈亏　<span style='color:{color}'>{pnl:+,.2f}</span>"
            f"　成本 {st.avg_cost:.2f}")
        self.lbl_float.setTextFormat(QtCore.Qt.TextFormat.RichText)
        if not self.spin_price.value():
            self.spin_price.setValue(st.bar.close)
        self.spin_qty.setMaximum(max(100, int(st.cash / max(st.bar.close, 0.01) / 100) * 100))
        self.btn_sell.setEnabled(st.available_qty > 0)
        self.btn_flat.setEnabled(st.available_qty > 0)

    def set_hint(self, text: str, ok: bool = True) -> None:
        self.lbl_hint.setText(text)
        self.lbl_hint.setStyleSheet(f"color:{'#0ecb81' if ok else '#f6465d'};")

    # ------------------------------------------------------------ 动作
    def _quick_qty(self, frac: float) -> None:
        if not self.state:
            return
        price = self.spin_price.value() or self.state.bar.close
        if price <= 0:
            return
        affordable = int(self.state.cash * frac / price / 100) * 100
        self.spin_qty.setValue(max(0, affordable))

    def _params(self) -> tuple[int, str, float]:
        qty = self.spin_qty.value()
        if self.rb_limit.isChecked():
            return qty, "limit", self.spin_price.value()
        return qty, "market", 0.0

    def _emit(self, side: str) -> None:
        qty, otype, price = self._params()
        self.order_requested.emit(side, qty, otype, price)

    def _flat(self) -> None:
        if not self.state or self.state.available_qty <= 0:
            return
        self.order_requested.emit("sell", self.state.available_qty, "market", 0.0)


class DecisionPanel(QtWidgets.QWidget):
    """MACD 交易决策面板（对齐用户交易体系）

    买入：零轴附近/上方金叉 + 双线向上 + 突破前高（趋势重新启动）
    卖出：红柱连续缩短 → 死叉 → 跌破支撑（动能衰减）
    信号由 `domain/signals.py` 自动计算，理由标签自动预勾选，可改。

    注意：**当前版本不再挂载到主窗口**（用户要求改为静默自动记录），
    信号改为下单时由 `MainWindow._signal_decision()` 自动写入决策表。
    此类保留以便随时恢复可视化面板。
    """

    RISK_OPTIONS = ["低", "中", "高"]
    HORIZON_OPTIONS = ["日内", "1-3日", "1-2周", "1月+"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.signal = None
        self.setStyleSheet("QCheckBox{font-size:10px;} QLabel{font-size:11px;}")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(3)

        # ---- 信号灯（一行两个） ----
        row_sig = QtWidgets.QHBoxLayout()
        row_sig.setSpacing(6)
        self.lbl_buy = QtWidgets.QLabel("买入　—")
        self.lbl_sell = QtWidgets.QLabel("卖出　—")
        for lb in (self.lbl_buy, self.lbl_sell):
            lb.setStyleSheet("font-size:12px; font-weight:700; color:#848e9c;")
            row_sig.addWidget(lb)
        row_sig.addStretch(1)
        lay.addLayout(row_sig)

        # ---- MACD 读数（3 行 × 2 列） ----
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(1)
        self.lbl_dif = QtWidgets.QLabel("—")
        self.lbl_dea = QtWidgets.QLabel("—")
        self.lbl_hist = QtWidgets.QLabel("—")
        self.lbl_zone = QtWidgets.QLabel("—")
        self.lbl_cross = QtWidgets.QLabel("—")
        self.lbl_dir = QtWidgets.QLabel("—")
        pairs = [("DIF", self.lbl_dif), ("DEA", self.lbl_dea), ("柱", self.lbl_hist),
                 ("位置", self.lbl_zone), ("交叉", self.lbl_cross), ("双线", self.lbl_dir)]
        for idx, (name, widget) in enumerate(pairs):
            r, c = divmod(idx, 2)
            key = QtWidgets.QLabel(name)
            key.setStyleSheet("color:#848e9c; font-size:10px;")
            widget.setStyleSheet("font-size:11px; font-family:Consolas,monospace;")
            widget.setMinimumHeight(15)
            grid.addWidget(key, r, c * 2)
            grid.addWidget(widget, r, c * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        lay.addLayout(grid)

        # ---- 依据说明（最多 2 行） ----
        self.lbl_reason = QtWidgets.QLabel("")
        self.lbl_reason.setWordWrap(True)
        self.lbl_reason.setMaximumHeight(28)
        self.lbl_reason.setStyleSheet("color:#848e9c; font-size:10px;")
        lay.addWidget(self.lbl_reason)

        # ---- 买入依据 ----
        lay.addWidget(self._section("买入依据（自动预勾选，可改）"))
        self.buy_checks: dict[str, QtWidgets.QCheckBox] = {}
        lay.addWidget(self._chip_grid(BUY_TAGS, self.buy_checks, cols=4))

        # ---- 卖出依据 ----
        lay.addWidget(self._section("卖出依据"))
        self.sell_checks: dict[str, QtWidgets.QCheckBox] = {}
        lay.addWidget(self._chip_grid(SELL_TAGS, self.sell_checks, cols=3))

        # ---- 风险 / 周期 同一行 ----
        row_rp = QtWidgets.QHBoxLayout()
        row_rp.setSpacing(4)
        row_rp.addWidget(QtWidgets.QLabel("风险"))
        w_risk, self.get_risk, self.set_risk = _seg(self.RISK_OPTIONS, "中")
        w_risk.setStyleSheet("QPushButton{padding:2px 3px; font-size:10px;}")
        row_rp.addWidget(w_risk)
        row_rp.addSpacing(6)
        row_rp.addWidget(QtWidgets.QLabel("周期"))
        w_horizon, self.get_horizon, self.set_horizon = _seg(self.HORIZON_OPTIONS, "1-3日")
        w_horizon.setStyleSheet("QPushButton{padding:2px 3px; font-size:10px;}")
        row_rp.addWidget(w_horizon, 1)
        lay.addLayout(row_rp)

        # ---- 止损 / 止盈 同一行 ----
        row_st = QtWidgets.QHBoxLayout()
        row_st.setSpacing(4)
        row_st.addWidget(QtWidgets.QLabel("止损"))
        self.sp_stop = QtWidgets.QDoubleSpinBox()
        self.sp_stop.setDecimals(2)
        self.sp_stop.setRange(0, 100000)
        self.sp_stop.setFixedHeight(22)
        row_st.addWidget(self.sp_stop, 1)
        row_st.addWidget(QtWidgets.QLabel("止盈"))
        self.sp_take = QtWidgets.QDoubleSpinBox()
        self.sp_take.setDecimals(2)
        self.sp_take.setRange(0, 100000)
        self.sp_take.setFixedHeight(22)
        row_st.addWidget(self.sp_take, 1)
        lay.addLayout(row_st)

        self.ed_note = QtWidgets.QLineEdit()
        self.ed_note.setPlaceholderText("备注（可空）")
        self.ed_note.setFixedHeight(22)
        lay.addWidget(self.ed_note)

        self.btn_save = QtWidgets.QPushButton("保存决策（不可修改）")
        self.btn_save.setFixedHeight(26)
        row_btn = QtWidgets.QHBoxLayout()
        row_btn.setSpacing(4)
        row_btn.addWidget(self.btn_save, 1)
        self.btn_export = QtWidgets.QPushButton("导出")
        self.btn_export.setFixedSize(52, 26)
        self.btn_export.setToolTip("导出决策记录（CSV）")
        row_btn.addWidget(self.btn_export)
        lay.addLayout(row_btn)

        self.lbl_saved = QtWidgets.QLabel("")
        self.lbl_saved.setObjectName("dim")
        self.lbl_saved.setStyleSheet("font-size:10px;")
        self.lbl_saved.setMaximumHeight(14)
        lay.addWidget(self.lbl_saved)

    # ------------------------------------------------------------ 构建辅助
    @staticmethod
    def _section(text: str) -> QtWidgets.QLabel:
        lb = QtWidgets.QLabel(text)
        lb.setStyleSheet("color:#848e9c; font-size:10px;")
        lb.setMaximumHeight(13)
        return lb

    def _chip_grid(self, tags: list[str], store: dict, cols: int = 2) -> QtWidgets.QWidget:
        box = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(2)
        grid.setVerticalSpacing(0)
        for i, tag in enumerate(tags):
            cb = QtWidgets.QCheckBox(tag)
            cb.setStyleSheet("font-size:10px;")
            cb.setMaximumHeight(16)
            store[tag] = cb
            grid.addWidget(cb, i // cols, i % cols)
        return box

    # ------------------------------------------------------------ 信号刷新
    def update_signal(self, sig) -> None:
        self.signal = sig
        if sig is None:
            for lb in (self.lbl_dif, self.lbl_dea, self.lbl_hist, self.lbl_zone,
                       self.lbl_cross, self.lbl_dir):
                lb.setText("—")
            self.lbl_buy.setText("买入　—")
            self.lbl_sell.setText("卖出　—")
            self.lbl_reason.setText("数据不足（至少需要 35 根 K 线）")
            return

        up, down, warn, dim = "#f6465d", "#0ecb81", "#f0b90b", "#848e9c"
        self.lbl_dif.setText(f"{sig.dif:+.4f} {'↑' if sig.dif_rising else '↓'}")
        self.lbl_dea.setText(f"{sig.dea:+.4f} {'↑' if sig.dea_rising else '↓'}")
        self.lbl_hist.setText(sig.hist_text)
        self.lbl_zone.setText(sig.zone_text)
        self.lbl_cross.setText(sig.cross_text)
        self.lbl_dir.setText("双线向上" if (sig.dif_rising and sig.dea_rising)
                             else ("双线向下" if not sig.dif_rising and not sig.dea_rising
                                   else "一上一下"))

        buy_color = {"strong": up, "medium": warn, "weak": dim, "none": dim}[sig.buy_level]
        sell_color = {"clear": down, "warn": warn, "watch": dim, "none": dim}[sig.sell_level]
        self.lbl_buy.setText(f"买入　{sig.buy_text}")
        self.lbl_buy.setStyleSheet(
            f"font-size:12px; font-weight:700; color:{buy_color};")
        self.lbl_sell.setText(f"卖出　{sig.sell_text}")
        self.lbl_sell.setStyleSheet(
            f"font-size:12px; font-weight:700; color:{sell_color};")

        tips = []
        if sig.buy_reasons:
            tips.append("买：" + "；".join(sig.buy_reasons))
        if sig.sell_reasons:
            tips.append("卖：" + "；".join(sig.sell_reasons))
        self.lbl_reason.setText("\n".join(tips))

        # 自动预勾选（用户仍可改）
        auto_buy = set()
        if sig.cross == "golden":
            auto_buy.add({"above": "零轴上方金叉", "near": "零轴附近金叉",
                          "below": "零轴下方金叉(反弹)"}[sig.zone])
        if sig.pullback_repair:
            auto_buy.add("回调后修复")
        if sig.break_high:
            auto_buy.add("突破前高")
        if sig.dif_rising and sig.dea_rising:
            auto_buy.add("双线向上")
        if sig.hist_phase == "expanding":
            auto_buy.add("红柱放大")
        if sig.volume_up:
            auto_buy.add("量能放大")
        for tag, cb in self.buy_checks.items():
            cb.setChecked(tag in auto_buy)

        auto_sell = set()
        if sig.hist_shrink_days >= 2:
            auto_sell.add("红柱连续缩短")
        if sig.cross == "dead":
            auto_sell.add("死叉")
        if sig.support_broken:
            auto_sell.add("跌破支撑")
        for tag, cb in self.sell_checks.items():
            cb.setChecked(tag in auto_sell)

    # ------------------------------------------------------------ 取值
    def payload(self, direction: str) -> dict:
        sig = self.signal
        level_to_tech = {"strong": "好", "medium": "中", "weak": "差", "none": "无"}
        snapshot = sig.to_dict() if sig else {}
        return {
            "direction": direction,
            "trend": sig.zone_text if sig else "",
            "tech": level_to_tech.get(sig.buy_level, "无") if sig else "",
            "fundamental": "不适用",
            "entry_ok": ("是" if sig and sig.cross == "golden" and sig.zone in ("above", "near")
                         else "观望"),
            "buy_tags": [t for t, cb in self.buy_checks.items() if cb.isChecked()],
            "sell_tags": [t for t, cb in self.sell_checks.items() if cb.isChecked()],
            "risk": self.get_risk(),
            "horizon": self.get_horizon(),
            "stop_price": self.sp_stop.value() or None,
            "take_price": self.sp_take.value() or None,
            "note": self.ed_note.text().strip() or None,
            "is_planned": 1,
            "snapshot_json": snapshot,
        }

    def reset(self) -> None:
        for cb in self.buy_checks.values():
            cb.setChecked(False)
        for cb in self.sell_checks.values():
            cb.setChecked(False)
        self.ed_note.clear()
        self.sp_stop.setValue(0)
        self.sp_take.setValue(0)


class TablePanel(QtWidgets.QWidget):
    """通用只读表格面板"""

    def __init__(self, headers: list[str], widths: list[int] | None = None, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        self.table = QtWidgets.QTableWidget(0, len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        if widths:
            for i, w in enumerate(widths):
                self.table.setColumnWidth(i, w)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table)

    def set_rows(self, rows: list[list[str]], colors: dict[int, str] | None = None) -> None:
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                item = QtWidgets.QTableWidgetItem(str(val))
                item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if colors and r in colors and c == 0:
                    item.setForeground(QtGui.QColor(colors[r]))
                self.table.setItem(r, c, item)


class StatsPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(3)
        self.labels: dict[str, QtWidgets.QLabel] = {}
        fields = [("initial", "初始资金"), ("equity", "总资产"), ("return_pct", "收益率"),
                  ("win_rate", "胜率"),
                  ("trades", "完成交易"), ("profit_factor", "盈亏比"), ("realized", "已实现盈亏"),
                  ("max_drawdown", "最大回撤"), ("days", "训练天数")]
        for key, title in fields:
            row = QtWidgets.QHBoxLayout()
            lb = QtWidgets.QLabel(title)
            lb.setObjectName("dim")
            lb.setFixedWidth(70)
            val = QtWidgets.QLabel("—")
            val.setStyleSheet("font-size: 13px; font-weight: 600;")
            row.addWidget(lb)
            row.addWidget(val, 1)
            lay.addLayout(row)
            self.labels[key] = val
        lay.addStretch(1)

    def update_stats(self, s: dict) -> None:
        if not s:
            return
        pf = s.get("profit_factor", 0)
        self.labels["initial"].setText(f"¥ {s.get('initial', 0):,.2f}")
        self.labels["equity"].setText(f"¥ {s.get('equity', 0):,.2f}")
        rp = s.get("return_pct", 0)
        self.labels["return_pct"].setText(f"{rp:+.2f}%")
        self.labels["return_pct"].setStyleSheet(
            f"font-size:13px; font-weight:600; color:{'#f6465d' if rp >= 0 else '#0ecb81'};")
        self.labels["win_rate"].setText(f"{s.get('win_rate', 0):.1f}%"
                                        f"（{s.get('wins', 0)}胜/{s.get('losses', 0)}负）")
        self.labels["trades"].setText(f"{s.get('trades', 0)} 笔")
        self.labels["profit_factor"].setText(
            "∞" if pf == float("inf") else f"{pf:.2f}")
        self.labels["realized"].setText(f"{s.get('realized', 0):+,.2f}")
        self.labels["max_drawdown"].setText(f"{s.get('max_drawdown', 0):.2f}%")
        self.labels["days"].setText(f"{s.get('days', 0)} 天")


class ReviewPanel(QtWidgets.QWidget):
    """当前评估：常驻面板，不弹窗

    训练闭环：
    - 先自己判断「量价状态」，保存后才会显示程序判断与是否一致（避免先看答案）
    - 程序同时给出 趋势阶段 / 均线排列 / 前期高点距离 / 价格结构，帮助判断是否追高
    - 保存当天评估之后，交易条才解锁买入
    """

    RULE_OPTIONS = ["是", "否", "部分"]
    SELL_REASONS = ["（未卖出）", "主动止盈", "主动止损", "趋势走坏被动退出", "计划外退出"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_date = ""
        self._ctx = None          # domain.market_context.MarketContext
        self._compare = ""        # 一致 / 不一致 / 未选择 / 程序无典型形态
        self._program = ""
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(3)

        # ---- 第一行：日期 + 保存状态 + 按钮 ----
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(6)
        self.lbl_date = QtWidgets.QLabel("—")
        self.lbl_date.setObjectName("dim")
        top.addWidget(self.lbl_date)
        self.lbl_saved = QtWidgets.QLabel("")
        self.lbl_saved.setObjectName("dim")
        top.addWidget(self.lbl_saved, 1)
        self.btn_save = QtWidgets.QPushButton("保存当前评估")
        self.btn_save.setFixedHeight(24)
        self.btn_save.setToolTip("保存今日评估后才能买入（每天都要先评估）")
        top.addWidget(self.btn_save)
        self.btn_export = QtWidgets.QPushButton("导出")
        self.btn_export.setFixedSize(64, 24)
        self.btn_export.setToolTip("导出决策 / 成交 / 评估 / 报告")
        top.addWidget(self.btn_export)
        lay.addLayout(top)

        # ---- 2 列紧凑表单 ----
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)

        self.cb_q1 = QtWidgets.QComboBox()
        self.cb_q1.addItems(["上涨", "震荡", "下跌", "单边趋势", "看不清"])
        self.cb_q2 = QtWidgets.QComboBox()
        self.cb_q2.addItems(["有 - 已做", "有 - 主动放弃", "没有机会"])
        self.cb_q3 = QtWidgets.QComboBox()
        self.cb_q3.addItems(["计划内执行", "临时起意", "按纪律放弃", "冲动交易", "无操作"])
        self.cb_rule = QtWidgets.QComboBox()
        self.cb_rule.addItems(self.RULE_OPTIONS)

        # 量价状态：与量价知识弹窗的 12 种形态对齐
        from ..domain.market_context import VP_CHOICES
        self.cb_vp = QtWidgets.QComboBox()
        self.cb_vp.addItems(VP_CHOICES)
        self.cb_vp.setCurrentText("看不清")
        self.cb_vp.setToolTip("先自己判断今天的量价状态；保存后显示程序判断并对照")

        self.sp_stop = QtWidgets.QDoubleSpinBox()
        self.sp_stop.setRange(0, 100000)
        self.sp_stop.setDecimals(2)
        self.sp_stop.setSuffix(" 元")
        self.sp_stop.setSpecialValueText("未设置")
        self.sp_stop.setToolTip("买入计划的止损价：明确这一笔最多能亏多少")

        self.cb_sell = QtWidgets.QComboBox()
        self.cb_sell.addItems(self.SELL_REASONS)
        self.cb_sell.setToolTip("卖出原因：区分主动止损 / 被动退出")

        self.ed_q4 = QtWidgets.QLineEdit()
        self.ed_q4.setPlaceholderText("明天要关注什么（可空）")
        for w in (self.cb_q1, self.cb_q2, self.cb_q3, self.cb_rule, self.cb_vp,
                  self.sp_stop, self.cb_sell, self.ed_q4):
            w.setFixedHeight(22)

        grid.addWidget(QtWidgets.QLabel("走势"), 0, 0)
        grid.addWidget(self.cb_q1, 0, 1)
        grid.addWidget(QtWidgets.QLabel("机会"), 0, 2)
        grid.addWidget(self.cb_q2, 0, 3)
        grid.addWidget(QtWidgets.QLabel("性质"), 1, 0)
        grid.addWidget(self.cb_q3, 1, 1)
        grid.addWidget(QtWidgets.QLabel("规则"), 1, 2)
        grid.addWidget(self.cb_rule, 1, 3)
        grid.addWidget(QtWidgets.QLabel("量价"), 2, 0)
        grid.addWidget(self.cb_vp, 2, 1, 1, 3)
        grid.addWidget(QtWidgets.QLabel("止损"), 3, 0)
        grid.addWidget(self.sp_stop, 3, 1)
        grid.addWidget(QtWidgets.QLabel("卖出"), 3, 2)
        grid.addWidget(self.cb_sell, 3, 3)
        grid.addWidget(QtWidgets.QLabel("关注"), 4, 0)
        grid.addWidget(self.ed_q4, 4, 1, 1, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        lay.addLayout(grid)

        # ---- 程序研判（盘面结构，不含量价答案） ----
        self.lbl_market = QtWidgets.QLabel("大盘：—")
        self.lbl_market.setStyleSheet("color:#848e9c; font-size:12px;")
        self.lbl_market.setWordWrap(True)
        lay.addWidget(self.lbl_market)

        self.lbl_info = QtWidgets.QLabel("")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.lbl_info.setStyleSheet("color:#848e9c; font-size:11px;")
        lay.addWidget(self.lbl_info)

        # ---- 判断对照条：我的判断 vs 程序判断 vs 结论 ----
        self.compare_bar = QtWidgets.QFrame()
        self.compare_bar.setObjectName("cmpBar")
        self.compare_bar.setAttribute(
            QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.compare_bar.setStyleSheet(
            "#cmpBar { background:#10151b; border:1px solid #2b3543; border-radius:4px; }")
        self.compare_bar.setFixedHeight(26)
        bar = QtWidgets.QHBoxLayout(self.compare_bar)
        bar.setContentsMargins(10, 2, 10, 2)
        bar.setSpacing(6)

        def _cap(text: str) -> QtWidgets.QLabel:
            lb = QtWidgets.QLabel(text)
            lb.setStyleSheet("color:#848e9c; font-size:11px;")
            return lb

        title = QtWidgets.QLabel("判断对照")
        title.setStyleSheet("color:#f0b90b; font-size:11px; font-weight:700;")
        bar.addWidget(title)
        bar.addWidget(_cap("我的判断"))
        self.lbl_cmp_mine = QtWidgets.QLabel("—")
        self.lbl_cmp_mine.setStyleSheet(
            "color:#eaecef; font-size:12px; font-weight:600;")
        bar.addWidget(self.lbl_cmp_mine)
        bar.addWidget(_cap("｜"))
        bar.addWidget(_cap("程序判断"))
        self.lbl_cmp_prog = QtWidgets.QLabel("保存后揭晓")
        self.lbl_cmp_prog.setStyleSheet(
            "color:#eaecef; font-size:12px; font-weight:600;")
        bar.addWidget(self.lbl_cmp_prog)
        bar.addWidget(_cap("｜"))
        bar.addWidget(_cap("结论"))
        self.lbl_cmp_result = QtWidgets.QLabel("待对照")
        self.lbl_cmp_result.setStyleSheet(
            "color:#848e9c; font-size:12px; font-weight:700;")
        bar.addWidget(self.lbl_cmp_result)
        bar.addStretch(1)
        lay.addWidget(self.compare_bar)

        self.cb_vp.currentTextChanged.connect(lambda _: self._update_compare_bar())
        lay.addStretch(1)
        self.reset_form()

    # ------------------------------------------------------------ 程序研判
    def set_market(self, text: str, pct: float | None = None) -> None:
        """当天大盘状态（指数行情已导入时显示）"""
        if not text:
            self.lbl_market.setText("大盘：未导入指数数据（python/fetch_index.py 下载）")
            self.lbl_market.setStyleSheet("color:#848e9c; font-size:12px;")
            return
        color = "#f6465d" if (pct or 0) >= 0 else "#0ecb81"
        self.lbl_market.setText("大盘：" + text)
        self.lbl_market.setStyleSheet(
            f"color:{color}; font-size:12px; font-weight:600;")

    def set_context(self, ctx) -> None:
        """每次刷新时调用：更新程序侧的盘面结构（不含量价答案）"""
        self._ctx = ctx
        self._render_info()

    def show_compare(self, compare: str, program: str) -> None:
        """保存评估后调用：揭晓程序判断与对照结论"""
        self._compare = compare or ""
        self._program = program or ""
        self._render_info()
        self._update_compare_bar()

    def _render_info(self) -> None:
        parts: list[str] = []
        ctx = self._ctx
        if ctx is not None:
            if ctx.trend_stage:
                parts.append(f"趋势 {ctx.trend_stage}")
            if ctx.ma_align:
                parts.append(ctx.ma_align)
            if ctx.high_note:
                parts.append(ctx.high_note)
            if ctx.price_structure:
                parts.append(ctx.price_structure)
        head = "程序研判：" + (" · ".join(parts) if parts else "数据不足")
        self.lbl_info.setText(head)

    def _update_compare_bar(self) -> None:
        """对照条：我的判断 vs 程序判断 vs 结论（保存前不揭晓答案）"""
        mine = self.cb_vp.currentText()
        mine_text = mine if mine and mine != "看不清" else "—"
        if self._compare:
            prog = self._program or "—"
            result = self._compare
            color = {"一致": "#0ecb81", "不一致": "#f6465d"}.get(result, "#f0b90b")
        else:
            prog = "保存后揭晓"
            result = "待对照"
            color = "#848e9c"
        self.lbl_cmp_mine.setText(mine_text)
        self.lbl_cmp_prog.setText(prog)
        self.lbl_cmp_result.setText(result)
        self.lbl_cmp_result.setStyleSheet(
            f"color:{color}; font-size:12px; font-weight:700;")

    # ------------------------------------------------------------ 表单状态
    def reset_form(self) -> None:
        """回到「无事发生」的初始状态：机会=没有机会、性质=无操作

        推进到新一天时调用，避免上一天的选择（计划内执行 / 有-已做）被当成默认值
        """
        self.cb_q1.setCurrentText("看不清")
        self.cb_q2.setCurrentText("没有机会")
        self.cb_q3.setCurrentText("无操作")
        self.cb_rule.setCurrentText("是")
        self.cb_vp.setCurrentText("看不清")
        self.sp_stop.setValue(0)
        self.cb_sell.setCurrentText("（未卖出）")
        self.ed_q4.clear()
        self._compare = ""
        self._program = ""
        self.lbl_saved.setText("")
        self._render_info()
        self._update_compare_bar()

    def set_date(self, trade_date: str) -> None:
        if trade_date != self.current_date:
            self.current_date = trade_date
            self.lbl_date.setText(f"评估日：{trade_date}")
            self.reset_form()

    def on_trade(self, side: str) -> None:
        """下单成功后自动填评估表单（优先按买入操作）

        只在表单还是「无事发生」默认值时才改，用户手选了其他项就不覆盖。
        买入 → 机会「有 - 已做」+ 性质「计划内执行」
        卖出 → 性质「计划内执行」
        """
        if side == "buy":
            if self.cb_q2.currentText() in ("", "没有机会"):
                self.cb_q2.setCurrentText("有 - 已做")
            if self.cb_q3.currentText() in ("", "无操作"):
                self.cb_q3.setCurrentText("计划内执行")
        elif side == "sell":
            if self.cb_q3.currentText() in ("", "无操作"):
                self.cb_q3.setCurrentText("计划内执行")

    def apply_trade_alignment(self, opportunity: str = "", nature: str = "") -> bool:
        """按「成交校准后」的评估值回填表单（服务层已写入同值）

        用于用户保存评估时手选了与成交矛盾的值：服务层会纠正，
        表单同步显示纠正后的值，避免界面与记录不一致。
        """
        changed = False
        if opportunity and self.cb_q2.currentText() != opportunity:
            self.cb_q2.setCurrentText(opportunity)
            changed = True
        if nature and self.cb_q3.currentText() != nature:
            self.cb_q3.setCurrentText(nature)
            changed = True
        return changed

    def payload(self) -> dict:
        sell_reason = self.cb_sell.currentText()
        return {
            "q1_trend": self.cb_q1.currentText(),
            "q2_opportunity": self.cb_q2.currentText(),
            "q3_json": json.dumps({"type": self.cb_q3.currentText()}, ensure_ascii=False),
            "q4_json": json.dumps({"watch": self.ed_q4.text().strip()}, ensure_ascii=False),
            "vp_user": self.cb_vp.currentText(),
            "plan_stop": self.sp_stop.value() or None,
            "sell_reason": None if sell_reason == "（未卖出）" else sell_reason,
            "rule_ok": self.cb_rule.currentText(),
            "skipped": 0,
        }
