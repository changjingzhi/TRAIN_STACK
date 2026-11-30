"""设置对话框：推进等待时长 / 成交模型"""
from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from .. import config
from ..db import Database
from .theme import dark_titlebar

PRESETS = [10, 30, 60, 120]
CASH_PRESETS = [("10 万", 100_000), ("50 万", 500_000),
                ("100 万", 1_000_000), ("1000 万", 10_000_000)]


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("设置")
        self.setMinimumWidth(420)
        dark_titlebar(self)
        s = db.settings()

        lay = QtWidgets.QVBoxLayout(self)
        lay.setSpacing(8)

        # ---------------- 等待 ----------------
        box_wait = QtWidgets.QGroupBox("交易日推进等待")
        v = QtWidgets.QVBoxLayout(box_wait)
        v.setSpacing(6)

        self.chk_enable = QtWidgets.QCheckBox("启用等待（关闭后点「下一交易日」立即进入）")
        self.chk_enable.setChecked(bool(s.get("wait_enabled", True)))
        v.addWidget(self.chk_enable)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("等待时长"))
        self.sp_wait = QtWidgets.QSpinBox()
        self.sp_wait.setRange(1, 600)
        self.sp_wait.setSuffix(" 秒")
        self.sp_wait.setValue(int(s.get("wait_seconds", config.DEFAULT_WAIT_SECONDS)))
        self.sp_wait.setFixedWidth(110)
        row.addWidget(self.sp_wait)

        for preset in PRESETS:
            b = QtWidgets.QPushButton(f"{preset}s")
            b.setFixedSize(52, 24)
            b.clicked.connect(lambda _=False, p=preset: self.sp_wait.setValue(p))
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)

        tip = QtWidgets.QLabel(
            "默认 30 秒。等待期间按钮置灰、重复点击不会跳过；倒计时结束自动进入下一天。\n"
            "也可直接右键「下一交易日」按钮快速修改。")
        tip.setObjectName("dim")
        tip.setWordWrap(True)
        v.addWidget(tip)
        lay.addWidget(box_wait)

        # ---------------- 成交模型 ----------------
        box_fill = QtWidgets.QGroupBox("成交模型（仅影响之后新建的训练）")
        h = QtWidgets.QHBoxLayout(box_fill)
        self.cb_fill = QtWidgets.QComboBox()
        self.cb_fill.addItem("当日收盘价成交", "close")
        self.cb_fill.addItem("次日开盘价成交", "next_open")
        self.cb_fill.addItem("限价挂单成交", "limit")
        cur = s.get("fill_model", config.DEFAULT_FILL_MODEL)
        idx = {self.cb_fill.itemData(i): i for i in range(self.cb_fill.count())}.get(cur, 0)
        self.cb_fill.setCurrentIndex(idx)
        h.addWidget(self.cb_fill, 1)
        lay.addWidget(box_fill)

        # ---------------- 初始资金 ----------------
        box_cash = QtWidgets.QGroupBox("初始资金（仅影响之后新建的训练）")
        vc = QtWidgets.QVBoxLayout(box_cash)
        vc.setSpacing(6)

        row_cash = QtWidgets.QHBoxLayout()
        row_cash.addWidget(QtWidgets.QLabel("金额"))
        self.sp_cash = QtWidgets.QDoubleSpinBox()
        self.sp_cash.setRange(1_000, 1e9)
        self.sp_cash.setDecimals(0)
        self.sp_cash.setSingleStep(10_000)
        self.sp_cash.setGroupSeparatorShown(True)
        self.sp_cash.setSuffix(" 元")
        self.sp_cash.setFixedWidth(170)
        self.sp_cash.setValue(float(s.get("initial_cash", config.INITIAL_CASH)))
        row_cash.addWidget(self.sp_cash)
        for label, amount in CASH_PRESETS:
            b = QtWidgets.QPushButton(label)
            b.setFixedSize(68, 24)
            b.clicked.connect(lambda _=False, a=amount: self.sp_cash.setValue(a))
            row_cash.addWidget(b)
        row_cash.addStretch(1)
        vc.addLayout(row_cash)

        tip_cash = QtWidgets.QLabel(
            "下次「新建训练 / 随机训练」默认用这个金额；新建窗口中也可以单独改。")
        tip_cash.setObjectName("dim")
        tip_cash.setWordWrap(True)
        vc.addWidget(tip_cash)
        lay.addWidget(box_cash)

        # ---------------- 按钮 ----------------
        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        btns.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText("确定")
        btns.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText("取消")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def values(self) -> dict:
        return {
            "wait_enabled": self.chk_enable.isChecked(),
            "wait_seconds": int(self.sp_wait.value()),
            "fill_model": self.cb_fill.currentData(),
            "initial_cash": float(self.sp_cash.value()),
        }

    def apply(self) -> dict:
        v = self.values()
        self.db.save_settings(v)
        return v


def ask_wait_seconds(db: Database, parent=None) -> int | None:
    """轻量弹窗：只改等待秒数（右键菜单用）"""
    s = db.settings()
    cur = int(s.get("wait_seconds", config.DEFAULT_WAIT_SECONDS))
    value, ok = QtWidgets.QInputDialog.getInt(
        parent, "等待时长", "进入下一交易日前必须等待（秒）：",
        cur, 1, 600, 5)
    if not ok:
        return None
    db.save_settings({"wait_seconds": int(value)})
    return int(value)
