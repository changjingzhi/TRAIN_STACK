# -*- coding: utf-8 -*-
"""真实平台渲染三个记录弹窗（无边框，grab() 即所见内容），并存图"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6 import QtGui, QtWidgets

from quant_train.ui.records_dialog import RecordsDialog
from quant_train.ui.theme import apply_theme

app = QtWidgets.QApplication(sys.argv[:1])
apply_theme(app)

samples = {
    "trades": ("交易记录", ["日期", "方向", "价格", "数量", "成交额", "费用", "类型"],
               [86, 44, 62, 62, 88, 62, 52],
               [["2024-09-27", "买入", "9.22", "1,000", "9,220.00", "5.53", "市价"],
                ["2024-09-26", "卖出", "9.10", "1,000", "9,100.00", "10.01", "市价"]],
               {0: "#f6465d", 1: "#0ecb81"}),
    "reviews": ("复盘记录", ["日期", "走势", "机会", "性质", "打分"], [86, 70, 84, 76, 50],
                [["2024-09-27", "上涨", "有 - 已做", "计划内执行", "3 分"]], None),
    "decisions": ("决策日志", ["日期", "方向", "趋势", "技术", "基本面", "风险", "周期", "理由"],
                  [86, 44, 46, 44, 56, 44, 58, 160],
                  [["2024-09-27", "long", "多头", "金叉", "一般", "低", "短线",
                    "零轴上方金叉、红柱放大"]], None),
}

for kind, (title, headers, widths, rows, colors) in samples.items():
    dlg = RecordsDialog(title, headers, widths, lambda: None)
    dlg.set_rows(rows, colors)
    dlg.show()
    for _ in range(30):
        app.processEvents()
    out = ROOT / "_analysis" / f"dlg_{kind}.png"
    dlg.grab().save(str(out))
    img = QtGui.QImage(str(out))
    w, h = img.width(), img.height()
    print(f"{kind}: {w}x{h} 标题行={QtGui.QColor(img.pixel(w // 2, 8)).name()} "
          f"表头={QtGui.QColor(img.pixel(w // 2, 44)).name()} "
          f"数据行={QtGui.QColor(img.pixel(w // 2, 90)).name()}")
    dlg.close()
