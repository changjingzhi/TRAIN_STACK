"""量价关系速查 / 复习弹窗

工具栏「量价知识」打开：12 种典型量价形态 + 优先级，随时翻看复习。
外观与记录弹窗一致：**无边框深色卡片**（不依赖系统标题栏，避免浅色主题白底白字）。
"""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from .records_dialog import DIALOG_QSS, DialogHeader

# (优先级, 状态, 典型含义) —— 内容固定，仅用于复习查看
VOLUME_PRICE_KNOWLEDGE: list[tuple[str, str, str]] = [
    ("★★★", "高位放量下跌", "出货 / 趋势反转，最危险"),
    ("★★★", "中途放量上涨", "趋势确认，最佳进场"),
    ("★★★", "高位放量滞涨", "顶部第一信号"),
    ("★★★", "下跌中途缩量阴跌", "流动性出清，最磨人、最不该抄底"),
    ("★★☆", "低位放量下跌", "投降式抛售，常接近底部（“最后一跌”）"),
    ("★★☆", "低位放量上涨", "反转启动，但需次日/第三日验证"),
    ("★★☆", "顶部缩量上涨", "量价背离，见顶预警"),
    ("★★☆", "低位放量滞跌", "承接盘出现"),
    ("★☆☆", "高位缩量上涨", "待观察，可能只是缩量创新高"),
    ("★☆☆", "低位缩量上涨", "反抽无力，多半夭折"),
    ("★☆☆", "高位缩量下跌", "正常休整"),
    ("★☆☆", "中途缩量上涨", "惜售新高，趋势未破"),
]

STAR_COLORS = {"★★★": "#f6465d", "★★☆": "#f0b90b", "★☆☆": "#848e9c"}


class KnowledgeDialog(QtWidgets.QDialog):
    """非模态：可一边看 K 线一边翻量价知识"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("量价关系速查")
        self.setObjectName("knowledge")
        self.resize(760, 620)
        self.setModal(False)
        self.setWindowFlags(QtCore.Qt.WindowType.Window
                            | QtCore.Qt.WindowType.FramelessWindowHint)

        # 深色保底（同记录弹窗）
        self.setStyleSheet(DIALOG_QSS)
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

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

        # -------- 标题行（可拖动 + 关闭） --------
        self.header = DialogHeader(self)
        bar = QtWidgets.QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 8, 6)
        bar.setSpacing(8)
        lbl_title = QtWidgets.QLabel("量价关系速查 · 复习")
        lbl_title.setObjectName("dlgTitle")
        bar.addWidget(lbl_title)
        lbl_info = QtWidgets.QLabel("12 种典型形态")
        lbl_info.setObjectName("dim")
        bar.addWidget(lbl_info)
        bar.addStretch(1)
        btn_close = QtWidgets.QPushButton("关闭")
        btn_close.setFixedSize(58, 22)
        btn_close.clicked.connect(self.close)
        bar.addWidget(btn_close)
        lay.addWidget(self.header)

        # -------- 图例 --------
        legend_items = (("★★★", "必记（最危险 / 最佳机会）"),
                        ("★★☆", "重点（需验证）"),
                        ("★☆☆", "了解（观察项）"))
        legend = QtWidgets.QLabel("　".join(
            f'<span style="color:{STAR_COLORS[s]}">{s}</span> {t}'
            for s, t in legend_items))
        legend.setStyleSheet("color:#848e9c; padding:6px 10px;")
        lay.addWidget(legend)

        # -------- 量价状态公式：方向 × 量能 + 位置、广度、持续性 + 背离 --------
        lay.addWidget(self._build_formula_card())

        # -------- 知识表 --------
        self.table = QtWidgets.QTableWidget(len(VOLUME_PRICE_KNOWLEDGE), 3)
        self.table.setHorizontalHeaderLabels(["优先级", "状态", "典型含义"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setColumnWidth(0, 90)
        self.table.setColumnWidth(1, 210)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        font_bold = QtGui.QFont("Microsoft YaHei UI", 9)
        font_bold.setBold(True)
        for r, (stars, pattern, meaning) in enumerate(VOLUME_PRICE_KNOWLEDGE):
            it_star = QtWidgets.QTableWidgetItem(stars)
            it_star.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            it_star.setForeground(QtGui.QColor(STAR_COLORS.get(stars, "#eaecef")))
            it_pattern = QtWidgets.QTableWidgetItem(pattern)
            it_pattern.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            it_pattern.setFont(font_bold)
            it_meaning = QtWidgets.QTableWidgetItem(meaning)
            it_meaning.setTextAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(r, 0, it_star)
            self.table.setItem(r, 1, it_pattern)
            self.table.setItem(r, 2, it_meaning)
        lay.addWidget(self.table, 1)

        tip = QtWidgets.QLabel("量价只是概率参考：结合趋势、位置与止损使用，别单凭一条信号满仓。")
        tip.setObjectName("dim")
        tip.setStyleSheet("padding:5px 10px;")
        lay.addWidget(tip)

    def keyPressEvent(self, ev: QtGui.QKeyEvent) -> None:
        if ev.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)

    # ------------------------------------------------------------ 公式卡片
    def _build_formula_card(self) -> QtWidgets.QWidget:
        """量价状态 = 方向 × 量能 + 位置、广度、持续性 + 背离（三类要素拆解）"""
        card = QtWidgets.QFrame()
        card.setObjectName("formulaCard")
        card.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        card.setStyleSheet("#formulaCard { background:#10151b;"
                           " border:1px solid #2b3543; border-radius:4px; }")
        row = QtWidgets.QHBoxLayout(card)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)

        lbl_eq = QtWidgets.QLabel("量价状态 =")
        lbl_eq.setStyleSheet("font-size:13px; font-weight:600; color:#eaecef;")
        row.addWidget(lbl_eq)

        def part(main: str, sub: str, color: str) -> QtWidgets.QWidget:
            """一个被括号括住的要素：主词 + 下方说明"""
            box = QtWidgets.QWidget()
            v = QtWidgets.QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(1)
            top = QtWidgets.QLabel(main)
            top.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            top.setStyleSheet(f"color:{color}; font-size:13px; font-weight:600;")
            bottom = QtWidgets.QLabel(sub)
            bottom.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            bottom.setStyleSheet("color:#848e9c; font-size:11px;")
            v.addWidget(top)
            v.addWidget(bottom)
            return box

        plus_style = "color:#5b6675; font-size:13px;"
        row.addWidget(part("方向 × 量能", "基础盘，4 种", "#f6465d"))
        lbl_plus1 = QtWidgets.QLabel("+")
        lbl_plus1.setStyleSheet(plus_style)
        row.addWidget(lbl_plus1)
        row.addWidget(part("位置、广度、持续性", "放大器，各 3 档", "#38bdf8"))
        lbl_plus2 = QtWidgets.QLabel("+")
        lbl_plus2.setStyleSheet(plus_style)
        row.addWidget(lbl_plus2)
        row.addWidget(part("背离", "3 种", "#c084fc"))
        row.addStretch(1)
        return card
