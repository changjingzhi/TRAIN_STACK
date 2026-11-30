# -*- coding: utf-8 -*-
"""渲染「设置」与「新建训练」两个对话框，检查初始资金控件布局"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6 import QtWidgets

from quant_train.db import Database
from quant_train.importer import import_csv
from quant_train.service import TradingService
from quant_train.ui.main_window import NewSessionDialog
from quant_train.ui.settings_dialog import SettingsDialog
from quant_train.ui.theme import apply_theme, dark_titlebar
from test_ui_advance import synth_rows

os.environ["QT_QPA_PLATFORM"] = "windows"

tmp = Path(tempfile.mkdtemp(prefix="dlg_"))
csv = tmp / "600110.SH_1d.csv"
csv.write_text("\ufeffsymbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
               "turnover,tradestatus,is_st,adjust,source\n"
               + "\n".join(synth_rows(120)) + "\n", encoding="utf-8")
db = Database(tmp / "t.db")
import_csv(db, csv)
svc = TradingService(db)

app = QtWidgets.QApplication(sys.argv[:1])
apply_theme(app)

for name, dlg in (
    ("settings", SettingsDialog(db)),
    ("newsession", NewSessionDialog(svc)),
):
    dlg.show()
    dark_titlebar(dlg)
    for _ in range(40):
        app.processEvents()
    dlg.adjustSize()
    for _ in range(20):
        app.processEvents()
    out = ROOT / "_analysis" / f"dlg_{name}.png"
    dlg.grab().save(str(out))
    print(f"{name}: {dlg.width()}x{dlg.height()} -> {out}")
    dlg.close()
db.close()
