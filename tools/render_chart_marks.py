# -*- coding: utf-8 -*-
"""渲染 K 线图上的「开仓 / 平仓 + 盈亏」标注，检查实际效果"""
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
from quant_train.ui.main_window import MainWindow
from quant_train.ui.theme import apply_theme
from test_ui_advance import synth_rows

# tests 模块会 setdefault 为离屏（离屏无字体，中文会变方块），这里抢回来
os.environ["QT_QPA_PLATFORM"] = "windows"

tmp = Path(tempfile.mkdtemp(prefix="mk_"))
csv = tmp / "600110.SH_1d.csv"
csv.write_text("\ufeffsymbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
               "turnover,tradestatus,is_st,adjust,source\n"
               + "\n".join(synth_rows(160)) + "\n", encoding="utf-8")
db = Database(tmp / "t.db")
import_csv(db, csv)
svc = TradingService(db)
svc.set_current_session(svc.create_session("600110.SH", start_index=60, warmup=45))

app = QtWidgets.QApplication(sys.argv[:1])
apply_theme(app)
win = MainWindow(db)
win.resize(1240, 700)
win.show()
for _ in range(30):
    app.processEvents()

# 做两轮：买 → 推进 → 卖 → 买 → 推进 → 卖
svc.advance()
win.refresh_all(rebuild_chart=True)
win.on_order("buy", 2000)
for step in range(4):
    svc.advance()
    win.refresh_all(rebuild_chart=True)
win.on_order("sell", 2000)
for step in range(3):
    svc.advance()
    win.refresh_all(rebuild_chart=True)
win.on_order("buy", 1500)
for step in range(3):
    svc.advance()
    win.refresh_all(rebuild_chart=True)
win.on_order("sell", 1500)
win.refresh_all(rebuild_chart=True)
for _ in range(40):
    app.processEvents()

# 最后再买一次并留着不卖：验证「浮动盈亏框 + 持仓区间色块」
win.on_order("buy", 3000)
win.refresh_all(rebuild_chart=True)
for _ in range(40):
    app.processEvents()

marks = win._markers(svc.state(), svc.visible_bars())
for m in marks:
    print(f"  {m['side']:<5} idx={m['index']:>3} {m['label']!r}")
# 放大到有标注的区间（传 zoom 参数时），否则保留默认“最新一根居中”视图
cp = win.chart_panel
if len(sys.argv) > 1 and sys.argv[1] == "zoom":
    try:
        z0 = float(sys.argv[2]) if len(sys.argv) > 2 else 56.0
        z1 = float(sys.argv[3]) if len(sys.argv) > 3 else 74.0
        cp.chart.p_main.setXRange(z0, z1, padding=0.02)
        cp.chart.p_sub.setXRange(z0, z1, padding=0.02)
        cp.chart.p_vol.setXRange(z0, z1, padding=0.02)
        cp.chart._auto_y()
    except Exception as exc:
        print("zoom failed:", exc)
vb = cp.chart.p_main.getViewBox()
(x0, x1) = vb.viewRange()[0]
print(f"X 视窗 = [{x0:.1f}, {x1:.1f}]  最新K线索引 = {len(svc.visible_bars()) - 1}")
for _ in range(30):
    app.processEvents()
out = ROOT / "_analysis" / "chart_marks.png"
win.chart_panel.grab().save(str(out))
print("saved", out)
out2 = ROOT / "_analysis" / "trade_bar.png"
win.trade_bar.grab().save(str(out2))
print("saved", out2, "下单数量默认 =", win.trade_bar.spin_qty.value(),
      "上限 =", win.trade_bar.spin_qty.maximum())

labels = getattr(cp.chart, "_marker_labels", [])
print("标注文本数:", len(labels))
for t in labels:
    br = t.sceneBoundingRect()
    print(f"  {t.toPlainText()!r} visible={t.isVisible()} "
          f"scene=({br.x():.1f},{br.y():.1f},{br.width():.0f}x{br.height():.0f})")
win.close()
db.close()
