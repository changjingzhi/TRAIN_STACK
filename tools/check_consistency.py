#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v0.1.7 一致性自检：成交与评估同步 / 历史校正 / 新建训练长度

    python tools/check_consistency.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtWidgets

from quant_train.db import Database
from quant_train.importer import import_csv
from quant_train.service import TradingService
from quant_train.ui.main_window import NewSessionDialog
from quant_train.ui.theme import apply_theme

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def synth_rows(n: int, symbol: str = "600110.SH") -> list[str]:
    """生成 n 个交易日的合成日线（跳过周末）"""
    rows = []
    d = datetime(2023, 1, 2)
    price = 10.0
    i = 0
    while len(rows) < n:
        if d.weekday() < 5:
            i += 1
            drift = 0.004 if (i % 9) < 5 else -0.006
            o = price
            c = round(price * (1 + drift), 2)
            h = round(max(o, c) * 1.012, 2)
            l = round(min(o, c) * 0.988, 2)
            rows.append(f"{symbol},{d:%Y-%m-%d},{o:.2f},{h:.2f},{l:.2f},{c:.2f},"
                        f"{1_000_000 + i * 1000},{10000000:.2f},{price:.2f},"
                        f"{drift * 100:.2f},1.0,1,0,qfq,test")
            price = c
        d += timedelta(days=1)
    return rows


def nature_of(raw) -> str:
    try:
        v = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return ""
    return str(v.get("type") or "") if isinstance(v, dict) else ""


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="qt_cons_"))
    db = Database(tmp / "t.db")
    csv = tmp / "600110.SH_1d.csv"
    header = ("symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
              "turnover,tradestatus,is_st,adjust,source\n")
    csv.write_text("\ufeff" + header + "\n".join(synth_rows(160)) + "\n", encoding="utf-8")
    import_csv(db, csv)
    svc = TradingService(db)
    sid = svc.create_session("600110.SH", start_index=60, warmup=45)
    svc.set_current_session(sid)
    st = svc.state()
    date = st.cursor_date

    print("== 一、成交后评估自动同步 ==")
    # 模拟用户为了解锁买入，先保存了一份全默认的评估
    svc.save_review({"q1_trend": "看不清", "q2_opportunity": "没有机会",
                     "q3_json": "{}", "q4_json": "{}", "rule_ok": "是"},
                    session_id=sid, trade_date=date)
    res, _ = svc.place_order("buy", 1000)
    check("买入成交", res.ok, res.reason)
    rv = svc.review_for(date)
    check("买入后机会同步为「有 - 已做」", rv["q2_opportunity"] == "有 - 已做",
          rv["q2_opportunity"])
    check("买入后性质同步为「计划内执行」", nature_of(rv["q3_json"]) == "计划内执行",
          nature_of(rv["q3_json"]))
    check("符合规则标记保持用户填写", rv["rule_ok"] == "是", str(rv["rule_ok"]))

    print("== 二、保存评估时不允许与成交矛盾 ==")
    rid = svc.save_review({"q1_trend": "上涨", "q2_opportunity": "没有机会",
                           "q3_json": json.dumps({"type": "无操作"}, ensure_ascii=False),
                           "q4_json": "{}", "rule_ok": "是"},
                          session_id=sid, trade_date=date)
    rv = svc.review_for(date)
    check("同日重复保存仍是同一条评估", rid == rv["id"], f"{rid} vs {rv['id']}")
    check("保存时机会被纠正为「有 - 已做」", rv["q2_opportunity"] == "有 - 已做",
          rv["q2_opportunity"])
    check("保存时性质被纠正为「计划内执行」", nature_of(rv["q3_json"]) == "计划内执行",
          nature_of(rv["q3_json"]))

    print("== 三、卖出日：机会保持、性质同步 ==")
    svc.advance()
    d2 = svc.state().cursor_date
    svc.save_review({"q1_trend": "震荡", "q2_opportunity": "没有机会",
                     "q3_json": "{}", "q4_json": "{}"},
                    session_id=sid, trade_date=d2)
    res2, _ = svc.place_order("sell", 1000)
    check("卖出成交", res2.ok, res2.reason)
    rv2 = svc.review_for(d2)
    check("卖出日机会仍为「没有机会」", rv2["q2_opportunity"] == "没有机会",
          rv2["q2_opportunity"])
    check("卖出日性质同步为「计划内执行」", nature_of(rv2["q3_json"]) == "计划内执行",
          nature_of(rv2["q3_json"]))

    print("== 四、历史矛盾数据可批量校正 ==")
    db.conn.execute("UPDATE reviews SET q2_opportunity='没有机会', q3_json='{}' "
                    "WHERE session_id=? AND trade_date=?", (sid, date))
    db.conn.commit()
    n = svc.reconcile_reviews()
    rv = svc.review_for(date)
    check("校正返回修正条数", n >= 1, str(n))
    check("校正后机会=有 - 已做", rv["q2_opportunity"] == "有 - 已做",
          rv["q2_opportunity"])
    check("校正后性质=计划内执行", nature_of(rv["q3_json"]) == "计划内执行",
          nature_of(rv["q3_json"]))
    check("再次校正无改动", svc.reconcile_reviews() == 0)

    print("== 五、交易日推算 ==")
    bars = svc.load_bars("600110.SH")
    start = bars[0].date
    check("从起点起第 63 个交易日", svc.date_by_trading_days("600110.SH", start, 63)
          == bars[62].date, f"{svc.date_by_trading_days('600110.SH', start, 63)}"
          f" vs {bars[62].date}")
    check("超出已有行情收敛到最后一根",
          svc.date_by_trading_days("600110.SH", start, 10000) == bars[-1].date)

    print("== 六、新建训练可选训练长度 ==")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)
    dlg = NewSessionDialog(svc)
    check("指定标的模式默认「自定义」", dlg.cb_len.currentData() == 0,
          str(dlg.cb_len.currentData()))
    check("自定义时结束日期可编辑", dlg.ed_end.isEnabled())
    dlg.cb_len.setCurrentIndex(2)          # 3 个月
    app.processEvents()
    check("选月份后结束日期自动锁定", not dlg.ed_end.isEnabled())
    start_text = dlg.ed_start.date().toString("yyyy-MM-dd")
    expected = svc.date_by_trading_days("600110.SH", start_text, 63)
    end_text = dlg.ed_end.date().toString("yyyy-MM-dd")
    check("结束日期 = 起点后 63 个交易日", end_text == expected,
          f"{end_text} vs {expected}")
    v = dlg.values()
    check("values 长度折算 63 个交易日", v["min_days"] == 63, str(v))
    dlg.cb_mode.setCurrentIndex(1)         # 随机训练
    app.processEvents()
    v = dlg.values()
    check("随机模式沿用训练长度", v["mode"] == "random" and v["min_days"] == 63, str(v))
    dlg.cb_len.setCurrentIndex(dlg.cb_len.count() - 1)   # 随机模式选「自定义」
    app.processEvents()
    check("随机模式不允许自定义，回落到 3 个月", dlg.cb_len.currentData() == 3,
          str(dlg.cb_len.currentData()))
    dlg.deleteLater()
    app.processEvents()

    db.close()
    print("=" * 56)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
