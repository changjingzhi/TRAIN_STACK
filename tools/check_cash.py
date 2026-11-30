# -*- coding: utf-8 -*-
"""验证自定义初始资金：设置默认值 → 新建训练生效 → 统计口径一致

    python tools/check_cash.py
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
from quant_train.ui.settings_dialog import SettingsDialog
from quant_train.ui.theme import apply_theme
from test_ui_advance import synth_rows

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append((name, detail))
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="cash_"))
    csv = tmp / "600110.SH_1d.csv"
    csv.write_text("\ufeffsymbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
                   "turnover,tradestatus,is_st,adjust,source\n"
                   + "\n".join(synth_rows(120)) + "\n", encoding="utf-8")
    db = Database(tmp / "t.db")
    import_csv(db, csv)
    svc = TradingService(db)

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)

    # 1) 默认值来自 config
    dlg = SettingsDialog(db)
    check("设置窗口有初始资金控件", hasattr(dlg, "sp_cash"))
    check("默认取 config.INITIAL_CASH", abs(dlg.sp_cash.value() - 100_000) < 1,
          str(dlg.sp_cash.value()))

    # 2) 改成 50 万并保存
    dlg.sp_cash.setValue(500_000)
    saved = dlg.apply()
    check("apply 返回初始资金", abs(saved["initial_cash"] - 500_000) < 1, str(saved))
    check("已写库", abs(db.settings()["initial_cash"] - 500_000) < 1)

    # 3) 新建训练用该金额
    sid = svc.create_session("600110.SH", start_index=60, warmup=45)
    svc.set_current_session(sid)
    st = svc.state()
    check("会话初始资金 = 50 万", abs(st.initial_cash - 500_000) < 1,
          f"{st.initial_cash:,.2f}")
    check("现金余额 = 50 万", abs(st.cash - 500_000) < 1, f"{st.cash:,.2f}")

    # 4) 统计口径
    stats = svc.stats()
    check("stats 有 initial", abs(stats.get("initial", 0) - 500_000) < 1,
          str(stats.get("initial")))
    check("收益率从 0 起算", abs(stats["return_pct"]) < 1e-6, f"{stats['return_pct']:.6f}")

    # 5) 显式传入可覆盖默认值
    sid2 = svc.create_session("600110.SH", start_index=60, warmup=45,
                              initial_cash=1_000_000)
    svc.set_current_session(sid2)
    check("显式传参优先", abs(svc.state().initial_cash - 1_000_000) < 1,
          f"{svc.state().initial_cash:,.2f}")

    dlg.close()
    db.close()
    print("=" * 56)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
