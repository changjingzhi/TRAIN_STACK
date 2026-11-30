# -*- coding: utf-8 -*-
"""放大查看标注细节（验证小字号与盈亏框）"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
from PySide6 import QtCore, QtGui, QtWidgets

app = QtWidgets.QApplication(sys.argv[:1])
src = sys.argv[1] if len(sys.argv) > 1 else "_analysis/chart_marks.png"
p = ROOT / src
img = QtGui.QImage(str(p))
w, h = img.width(), img.height()
print("图片尺寸", w, h)
rect = QtCore.QRect(int(w * 0.08), int(h * 0.03), int(w * 0.45), int(h * 0.35))
crop = img.copy(rect)
print("裁剪", crop.width(), crop.height())
big = crop.scaled(crop.width() * 3, crop.height() * 3,
                  QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                  QtCore.Qt.TransformationMode.SmoothTransformation)
out = ROOT / "_analysis" / "detail_zoom.png"
big.save(str(out))
print("saved", out, big.width(), big.height())
