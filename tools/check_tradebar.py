# -*- coding: utf-8 -*-
"""验证：默认下单数量=仓位最大值、盈亏带框、最新K线居中

    python tools/check_tradebar.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append((name, detail))
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb_"))
    csv = tmp / "600110.SH_1d.csv"
    csv.write_text("\ufeffsymbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
                   "turnover,tradestatus,is_st,adjust,source\n"
                   + "\n".join(synth_rows(140)) + "\n", encoding="utf-8")
    db = Database(tmp / "t.db")
    import_csv(db, csv)
    svc = TradingService(db)
    svc.set_current_session(svc.create_session("600110.SH", start_index=60, warmup=45))

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    win = MainWindow(db)
    win.resize(1240, 700)
    win.show()
    app.processEvents()

    tb = win.trade_bar
    st = svc.state()
    price = st.bar.close
    expect = int(st.cash / price / 100) * 100
    check("无持仓时默认=满仓上限", tb.spin_qty.value() == expect,
          f"{tb.spin_qty.value()} vs {expect}")
    check("默认值等于控件上限", tb.spin_qty.value() == tb.spin_qty.maximum())

    # 手动改过之后不应被刷新覆盖
    tb.spin_qty.setValue(300)
    win.refresh_all(rebuild_chart=True)
    app.processEvents()
    check("手动改的数量不被覆盖", tb.spin_qty.value() == 300, str(tb.spin_qty.value()))

    # 换一局后恢复默认满仓
    sid2 = svc.create_session("600110.SH", start_index=70, warmup=45)
    svc.set_current_session(sid2)
    win.refresh_all(rebuild_chart=True)
    app.processEvents()
    st2 = svc.state()
    expect2 = int(st2.cash / st2.bar.close / 100) * 100
    check("新开一局恢复满仓默认", tb.spin_qty.value() == expect2,
          f"{tb.spin_qty.value()} vs {expect2}")

    # 有持仓时默认=可用数量
    svc.advance()
    win.refresh_all(rebuild_chart=True)
    app.processEvents()
    tb.spin_qty.setValue(tb.spin_qty.maximum())     # 由用户"手动"设为满仓
    win.on_order("buy", tb.spin_qty.value())
    app.processEvents()
    st3 = svc.state()
    check("买入后有持仓", st3.qty > 0, f"qty={st3.qty}")
    check("有持仓时默认=可用数量", tb.spin_qty.value() == st3.available_qty,
          f"{tb.spin_qty.value()} vs {st3.available_qty}")

    # 盈亏格带框
    check("盈亏格带外框", getattr(tb.cell_pnl, "_boxed", False) is True)

    # 最新 K 线居中
    ch = win.chart_panel.chart
    n = len(svc.visible_bars())
    x0, x1 = ch.p_main.getViewBox().viewRange()[0]
    center = (x0 + x1) / 2
    check("最新K线位于视窗中间", abs(center - (n - 1)) <= 1.0,
          f"center={center:.2f} newest={n - 1} 视窗=[{x0:.1f},{x1:.1f}]")

    win.close()
    db.close()
    print("=" * 56)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
