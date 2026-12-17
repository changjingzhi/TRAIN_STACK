"""胜率统计弹窗：全部训练局的总胜率 + 近 5/10/20 日胜率（按实际操作日期）

工具栏「胜率统计」/ 菜单 视图 → 胜率统计… 打开。
外观与记录 / 结算弹窗一致：**无边框深色卡片**（非模态，可一边看盘一边开着）。
"""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from .records_dialog import DIALOG_QSS, DialogHeader

UP = "#f6465d"       # 盈 / 提升（A 股红涨）
DOWN = "#0ecb81"     # 亏 / 下降
DIM = "#848e9c"
TEXT = "#eaecef"
MUTED = "#5b6675"

WIN_STATS_QSS = """
QFrame#wrCard { background:#10151b; border:1px solid #232a33; border-radius:4px; }
QLabel#wrCap { color:#848e9c; font-size:11px; }
QLabel#wrValue { color:#eaecef; font-size:13px; font-weight:600; }
QTableWidget { color:#eaecef; background:#0d1218; alternate-background-color:#10151b;
               gridline-color:#1e252f; border:1px solid #232a33; }
QHeaderView::section { background:#151a21; color:#848e9c; border:none;
                       border-right:1px solid #232a33; border-bottom:1px solid #232a33;
                       padding:4px; }
"""

TABLE_HEADERS = ["操作日期", "股票", "平仓笔数", "胜", "负", "胜率",
                 "平均持仓天数", "已实现盈亏"]
TABLE_WIDTHS = [96, 130, 68, 38, 38, 68, 88]


class WinRateDialog(QtWidgets.QDialog):
    """胜率统计（非模态）：总胜率 + 近 5/10/20 日 + 每日明细"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("胜率统计")
        self.setObjectName("winRateStats")
        self.resize(740, 590)
        self.setModal(False)
        self.setWindowFlags(QtCore.Qt.WindowType.Window
                            | QtCore.Qt.WindowType.FramelessWindowHint)

        self.setStyleSheet(DIALOG_QSS + WIN_STATS_QSS)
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

        # -------- 标题行（可拖动 + 关闭） --------
        self.header = DialogHeader(self)
        bar = QtWidgets.QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 8, 6)
        bar.setSpacing(8)
        lbl_title = QtWidgets.QLabel("胜率统计")
        lbl_title.setObjectName("dlgTitle")
        bar.addWidget(lbl_title)
        self.lbl_sub = QtWidgets.QLabel("按实际操作日期 · 全部训练局")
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

        # -------- 顶部：总胜率 --------
        hero = self._card()
        hl = QtWidgets.QHBoxLayout(hero)
        hl.setContentsMargins(12, 8, 12, 8)
        hl.setSpacing(12)
        left = QtWidgets.QVBoxLayout()
        left.setSpacing(0)
        cap = QtWidgets.QLabel("总胜率（全部训练局）")
        cap.setObjectName("wrCap")
        left.addWidget(cap)
        self.lbl_total_rate = QtWidgets.QLabel("—")
        self.lbl_total_rate.setStyleSheet(
            f"font-size:26px; font-weight:700; color:{TEXT};")
        left.addWidget(self.lbl_total_rate)
        hl.addLayout(left)
        hl.addStretch(1)
        right = QtWidgets.QVBoxLayout()
        right.setSpacing(2)
        self.lbl_total_detail = QtWidgets.QLabel("—")
        self.lbl_total_detail.setObjectName("wrCap")
        self.lbl_total_detail.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        right.addWidget(self.lbl_total_detail)
        self.lbl_total_realized = QtWidgets.QLabel("—")
        self.lbl_total_realized.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        right.addWidget(self.lbl_total_realized)
        self.lbl_total_hold = QtWidgets.QLabel("—")
        self.lbl_total_hold.setObjectName("wrCap")
        self.lbl_total_hold.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        right.addWidget(self.lbl_total_hold)
        hl.addLayout(right)
        body.addWidget(hero)

        # -------- 近 5 / 10 / 20 日 --------
        wrow = QtWidgets.QHBoxLayout()
        wrow.setSpacing(8)
        self._win_cards: dict[int, dict[str, QtWidgets.QLabel]] = {}
        for n in (5, 10, 20):
            card = self._card()
            v = QtWidgets.QVBoxLayout(card)
            v.setContentsMargins(10, 6, 10, 6)
            v.setSpacing(1)
            cap = QtWidgets.QLabel(f"近 {n} 日")
            cap.setObjectName("wrCap")
            rate = QtWidgets.QLabel("—")
            rate.setStyleSheet(f"font-size:20px; font-weight:700; color:{MUTED};")
            detail = QtWidgets.QLabel("无平仓交易")
            detail.setObjectName("wrCap")
            hold = QtWidgets.QLabel("")
            hold.setObjectName("wrCap")
            rng = QtWidgets.QLabel("")
            rng.setObjectName("wrCap")
            v.addWidget(cap)
            v.addWidget(rate)
            v.addWidget(detail)
            v.addWidget(hold)
            v.addWidget(rng)
            wrow.addWidget(card, 1)
            self._win_cards[n] = {"rate": rate, "detail": detail,
                                  "hold": hold, "range": rng}
        body.addLayout(wrow)

        # -------- 趋势判断 --------
        self.lbl_trend = QtWidgets.QLabel("近期趋势：暂无数据")
        self.lbl_trend.setStyleSheet(f"color:{DIM}; font-size:12px;")
        self.lbl_trend.setWordWrap(True)
        body.addWidget(self.lbl_trend)

        # -------- 每日明细（按操作日期 + 股票） --------
        lbl_daily = QtWidgets.QLabel("每日明细（按操作日期 · 股票）")
        lbl_daily.setObjectName("wrCap")
        body.addWidget(lbl_daily)
        self.table = QtWidgets.QTableWidget(0, len(TABLE_HEADERS))
        self.table.setHorizontalHeaderLabels(TABLE_HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setFont(QtGui.QFont("Microsoft YaHei UI", 8))
        self.table.verticalHeader().setDefaultSectionSize(24)
        for i, w in enumerate(TABLE_WIDTHS):
            self.table.setColumnWidth(i, w)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setMinimumHeight(140)
        body.addWidget(self.table, 1)

        self.lbl_empty = QtWidgets.QLabel(
            "还没有已平仓交易。\n完成「买入 → 推进 → 卖出」后，这里会按操作日期显示每日胜率与盈亏。")
        self.lbl_empty.setObjectName("dim")
        self.lbl_empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setWordWrap(True)
        body.addWidget(self.lbl_empty, 1)
        self.lbl_empty.setVisible(False)

        tip = QtWidgets.QLabel(
            "口径：胜率按已平仓（卖出）交易统计，扣费后盈亏 > 0 记为胜；日期取实际操作（卖出成交）的日期；"
            "近 5/10/20 日以今天为终点，含当天的自然日窗口。")
        tip.setObjectName("dim")
        tip.setWordWrap(True)
        body.addWidget(tip)

    @staticmethod
    def _card() -> QtWidgets.QFrame:
        card = QtWidgets.QFrame()
        card.setObjectName("wrCard")
        card.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        return card

    # ------------------------------------------------------------ 数据
    def set_data(self, data: dict | None) -> None:
        data = data or {}
        as_of = str(data.get("as_of") or "")
        sub = "按实际操作日期 · 全部训练局"
        if as_of:
            sub += f" · 截至 {as_of}"
        self.lbl_sub.setText(sub)

        total = data.get("total") or {}
        trades = int(total.get("trades") or 0)
        if trades:
            rate = float(total.get("win_rate") or 0.0)
            self.lbl_total_rate.setText(f"{rate:.1f}%")
            self.lbl_total_rate.setStyleSheet(
                f"font-size:26px; font-weight:700; color:{TEXT};")
            self.lbl_total_detail.setText(
                f"{int(total.get('wins') or 0)} 胜 / {int(total.get('losses') or 0)} 负 · "
                f"共 {trades} 笔平仓 · {int(data.get('sessions') or 0)} 局 · "
                f"{int(data.get('days') or 0)} 天")
            realized = float(total.get("realized") or 0.0)
            color = UP if realized > 0 else (DOWN if realized < 0 else DIM)
            self.lbl_total_realized.setText(
                f"累计已实现盈亏 {realized:+,.2f}")
            self.lbl_total_realized.setStyleSheet(
                f"color:{color}; font-size:12px; font-weight:600;")
            avg_hold = total.get("avg_holding_days")
            self.lbl_total_hold.setText(
                "平均持仓 —" if avg_hold is None else f"平均持仓 {float(avg_hold):.1f} 天")
        else:
            self.lbl_total_rate.setText("—")
            self.lbl_total_rate.setStyleSheet(
                f"font-size:26px; font-weight:700; color:{MUTED};")
            self.lbl_total_detail.setText("还没有已平仓交易")
            self.lbl_total_realized.setText("—")
            self.lbl_total_realized.setStyleSheet(f"color:{DIM}; font-size:12px;")
            self.lbl_total_hold.setText("平均持仓 —")

        windows = data.get("windows") or {}
        for n in (5, 10, 20):
            w = windows.get(n) or {}
            card = self._win_cards[n]
            t = int(w.get("trades") or 0)
            start = str(w.get("start") or "")
            end = str(w.get("end") or "")
            card["range"].setText(
                f"{start[5:]} ~ {end[5:]}" if len(start) >= 10 and len(end) >= 10 else "")
            if t:
                rate = float(w.get("win_rate") or 0.0)
                card["rate"].setText(f"{rate:.1f}%")
                card["rate"].setStyleSheet(
                    f"font-size:20px; font-weight:700; color:{TEXT};")
                card["detail"].setText(
                    f"{int(w.get('wins') or 0)} 胜 / {int(w.get('losses') or 0)} 负 · "
                    f"{t} 笔")
                hold = w.get("avg_holding_days")
                card["hold"].setText(
                    "均持 —" if hold is None else f"均持 {float(hold):.1f} 天")
            else:
                card["rate"].setText("—")
                card["rate"].setStyleSheet(
                    f"font-size:20px; font-weight:700; color:{MUTED};")
                card["detail"].setText("无平仓交易")
                card["hold"].setText("")

        self._set_trend(trades, windows)
        self._set_daily(data.get("daily") or [])

    def _set_trend(self, trades: int, windows: dict) -> None:
        w5 = windows.get(5) or {}
        w20 = windows.get(20) or {}
        t5 = int(w5.get("trades") or 0)
        t20 = int(w20.get("trades") or 0)
        if t5 and t20:
            r5 = float(w5.get("win_rate") or 0.0)
            r20 = float(w20.get("win_rate") or 0.0)
            diff = r5 - r20
            if diff > 0.05:
                arrow, color, word = "↑", UP, "提升"
            elif diff < -0.05:
                arrow, color, word = "↓", DOWN, "下滑"
            else:
                arrow, color, word = "→", DIM, "持平"
            self.lbl_trend.setText(
                f"近期趋势：近 5 日 {r5:.1f}% vs 近 20 日 {r20:.1f}%　"
                f"{diff:+.1f} 个百分点 {arrow} {word}")
            self.lbl_trend.setStyleSheet(
                f"color:{color}; font-size:12px; font-weight:600;")
        elif trades:
            self.lbl_trend.setText(
                "近期趋势：暂无足够历史对比（近 5 日或近 20 日无平仓交易）")
            self.lbl_trend.setStyleSheet(f"color:{DIM}; font-size:12px;")
        else:
            self.lbl_trend.setText("近期趋势：暂无数据")
            self.lbl_trend.setStyleSheet(f"color:{DIM}; font-size:12px;")

    def _set_daily(self, daily: list[dict]) -> None:
        self.table.setVisible(bool(daily))
        self.lbl_empty.setVisible(not daily)
        self.table.setRowCount(len(daily))
        for r, row in enumerate(daily):
            rate = row.get("win_rate")
            rate_txt = "—" if rate is None else f"{float(rate):.1f}%"
            pnl = float(row.get("realized") or 0.0)
            hold = row.get("avg_holding_days")
            hold_txt = "—" if hold is None else f"{float(hold):.1f} 天"
            stock = f"{row.get('symbol') or ''} {row.get('name') or ''}".strip()
            vals = [
                str(row.get("date") or ""),
                stock,
                str(int(row.get("trades") or 0)),
                str(int(row.get("wins") or 0)),
                str(int(row.get("losses") or 0)),
                rate_txt,
                hold_txt,
                f"{pnl:+,.2f}",
            ]
            for c, val in enumerate(vals):
                item = QtWidgets.QTableWidgetItem(val)
                item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                if c == 7:
                    color = UP if pnl > 0 else (DOWN if pnl < 0 else DIM)
                    item.setForeground(QtGui.QColor(color))
                self.table.setItem(r, c, item)

    def keyPressEvent(self, ev: QtGui.QKeyEvent) -> None:
        if ev.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)
