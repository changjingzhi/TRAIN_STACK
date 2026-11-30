# -*- coding: utf-8 -*-
"""裁剪并放大参考图片中的标注区域，便于看清原软件的画法"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
from PySide6 import QtCore, QtGui, QtWidgets

app = QtWidgets.QApplication(sys.argv[:1])

src = ROOT / "参考图片" / "63319bf472caaceb3e33692e8a5efc83.png"
img = QtGui.QImage(str(src))
w, h = img.width(), img.height()
print("原图", w, h)

# 取左中偏上区域（标注集中处），放大 2 倍
crop = img.copy(int(w * 0.10), int(h * 0.12), int(w * 0.42), int(h * 0.42))
big = crop.scaled(crop.width() * 2, crop.height() * 2,
                  QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                  QtCore.Qt.TransformationMode.SmoothTransformation)
out = ROOT / "_analysis" / "ref_crop1.png"
big.save(str(out))
print("saved", out, big.width(), big.height())
