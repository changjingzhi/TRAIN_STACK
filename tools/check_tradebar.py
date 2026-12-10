# -*- coding: utf-8 -*-
"""验证：买入=全仓、半仓、卖出全部、复盘联动、缩放后 Y 轴覆盖全部K线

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
    check("没有数量输入框", not hasattr(tb, "spin_qty"))
    check("满仓可买量 = service 精算值", tb._max_buy == st.max_buy_qty,
          f"{tb._max_buy} vs {st.max_buy_qty}")
    check("空仓时可买 > 0", tb._max_buy > 0, str(tb._max_buy))

    # 先断开 MainWindow 的下单槽，只验证 signal 发出去的数量
    tb.order_requested.disconnect()
    got = {}
    tb.order_requested.connect(lambda side, qty: got.update(side=side, qty=qty))

    # 新规则：当天先保存评估才能买入（否则买入/半仓按钮处于禁用态）
    svc.save_review({"q1_trend": "看不清", "q2_opportunity": "没有机会",
                     "q3_json": "{}", "q4_json": "{}"},
                    session_id=svc.current_session_id(),
                    trade_date=svc.state().cursor_date)
    win.refresh_all(rebuild_chart=False)
    app.processEvents()

    tb._buy_half()
    half = tb._max_buy // 2 // 100 * 100
    check("半仓买入 = 全仓一半（整手）",
          got.get("side") == "buy" and got.get("qty") == half,
          f"{got} vs half={half}")

    got.clear()
    tb._buy_full()
    check("买入 = 全仓", got.get("side") == "buy" and got.get("qty") == tb._max_buy,
          f"{got} vs {tb._max_buy}")

    # 真的下这一单（用买入前的全仓股数）
    full_qty = tb._max_buy
    win.on_order("buy", full_qty)
    app.processEvents()
    st2 = svc.state()
    check("买入后持仓 = 全仓股数", st2.qty == full_qty,
          f"qty={st2.qty} 买入={full_qty}")
    check("买入后剩余资金 >= 0", st2.cash >= 0, f"{st2.cash:,.2f}")
    check("复盘联动：机会=有-已做",
          win.review_panel.cb_q2.currentText() == "有 - 已做",
          win.review_panel.cb_q2.currentText())
    check("复盘联动：性质=计划内执行",
          win.review_panel.cb_q3.currentText() == "计划内执行",
          win.review_panel.cb_q3.currentText())

    got.clear()
    tb._sell_all()
    check("T+1 当日无可卖",
          got == {} or got.get("qty") == st2.available_qty,
          f"{got} vs available={st2.available_qty}")

    # 次日解冻后可全平
    svc.advance()
    win.refresh_all(rebuild_chart=True)
    app.processEvents()
    st3 = svc.state()
    got.clear()
    tb._flat()
    check("平仓 = 全部可卖", got.get("side") == "sell" and got.get("qty") == st3.available_qty,
          f"{got} vs {st3.available_qty}")

    # 盈亏格带框
    check("盈亏格带外框", getattr(tb.cell_pnl, "_boxed", False) is True)

    # 最新 K 线居中
    ch = win.chart_panel.chart
    n = len(svc.visible_bars())
    x0, x1 = ch.p_main.getViewBox().viewRange()[0]
    center = (x0 + x1) / 2
    check("最新K线位于视窗中间", abs(center - (n - 1)) <= 1.0,
          f"center={center:.2f} newest={n - 1} 视窗=[{x0:.1f},{x1:.1f}]")

    # 缩放到全部后主图 Y 轴应覆盖全部 K 线（修复「缩放看不到全部」）
    ch.p_sub.setXRange(0, n, padding=0)
    app.processEvents()
    y0, y1 = ch.p_main.getViewBox().viewRange()[1]
    lo = min(b.low for b in ch.bars)
    hi = max(b.high for b in ch.bars)
    check("缩放到全部后 Y 轴覆盖全部K线", y0 <= lo and y1 >= hi,
          f"Y=[{y0:.2f},{y1:.2f}] K线=[{lo:.2f},{hi:.2f}]")

    win.close()
    db.close()
    print("=" * 56)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
