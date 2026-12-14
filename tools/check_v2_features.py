#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v0.1.4 新功能冒烟：导出目录 / 评估门禁 / 盘面研判 / 数据删除

    python tools/check_v2_features.py
"""
from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant_train import config
from quant_train.db import Database
from quant_train.domain.market_context import compare_vp
from quant_train.exporter import session_export_dir
from quant_train.service import TradingService

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  [{'OK' if cond else 'FAIL'}]  {name}  {'' if cond else detail}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="qt_v2_"))
    shutil.copy2(config.DB_PATH, tmp / "t.db")
    db = Database(tmp / "t.db")
    svc = TradingService(db)
    syms = svc.symbols()
    check("库内有多只标的", len(syms) >= 2, f"{len(syms)}")
    if len(syms) < 2:
        return 1

    sym = syms[0]["symbol"]
    sid = svc.create_session(sym, start_index=min(300, 120), warmup=45)
    svc.set_current_session(sid)

    # 1. 导出目录：{根}/{日期 YYYY-MM-DD}/{时间 HH-MM-SS}/{代码_名称}/
    d1 = session_export_dir(db, sid, tmp / "export")
    check("导出目录第一层是日期",
          re.fullmatch(r"\d{4}-\d{2}-\d{2}", d1.parent.parent.name) is not None, str(d1))
    check("导出目录第二层是时间",
          re.fullmatch(r"\d{2}-\d{2}-\d{2}(_\d+)?", d1.parent.name) is not None, str(d1))
    check("导出目录第三层是股票", d1.name.startswith(sym), d1.name)
    d2 = session_export_dir(db, sid, tmp / "export")
    check("连续导出不覆盖", d1 != d2, f"{d1} vs {d2}")

    # 2. 评估门禁
    check("新会话当天未评估", not svc.has_review(), "has_review 应为 False")
    ctx = svc.market_context()
    svc.save_review({"q1_trend": "震荡", "q2_opportunity": "没有机会",
                     "q3_json": "{}", "q4_json": "{}",
                     "vp_user": ctx.vp_label if ctx else "看不清",
                     "vp_program": ctx.vp_label if ctx else None,
                     "plan_stop": 9.9, "rule_ok": "是"},
                    session_id=sid, trade_date=svc.state().cursor_date)
    check("保存后可买入", svc.has_review(), "has_review 应为 True")
    rv = svc.review_for(svc.state().cursor_date)
    check("评估字段已落库",
          rv is not None and rv["plan_stop"] == 9.9 and rv["rule_ok"] == "是",
          str(rv and dict(rv)))
    check("量价对照可比较",
          compare_vp(rv["vp_user"], rv["vp_program"]) in
          ("一致", "不一致", "程序无典型形态", "未选择"),
          compare_vp(rv["vp_user"], rv["vp_program"]))

    # 3. 盘面研判
    check("盘面研判非空", ctx is not None and all([
        ctx.trend_stage, ctx.ma_align, ctx.price_structure, ctx.vp_label]))

    # 3b. 大盘状态（仅在已导入指数时校验）
    idx_syms = {r["symbol"] for r in svc.index_symbols()}
    check("训练标的不含指数", not (idx_syms & {s["symbol"] for s in svc.symbols()}),
          str(idx_syms))
    if idx_syms:
        mkt = svc.market_index()
        check("能取到当天大盘", mkt is not None and bool(mkt["text"]), str(mkt))

    # 4. 删除数据（选一只没有训练记录的）
    target = next((s["symbol"] for s in syms[1:] if s["symbol"] != sym), None)
    before = db.query_one("SELECT COUNT(*) n FROM bars WHERE symbol=?", (target,))["n"]
    svc.delete_symbol(target)
    after = db.query_one("SELECT COUNT(*) n FROM bars WHERE symbol=?", (target,))["n"]
    check("删除标的行情", before > 0 and after == 0, f"{before} -> {after}")
    check("删除后不再出现在列表", target not in [s["symbol"] for s in svc.symbols()])

    # 5. 批量删除（管理数据窗口的多选删除）
    remain = [s["symbol"] for s in svc.symbols() if s["symbol"] != sym][:2]
    if len(remain) == 2:
        res = svc.delete_symbols(remain)
        check("批量删除返回合计", len(res["symbols"]) == 2 and res["bars"] > 0,
              str(res["bars"]))
        left = {s["symbol"] for s in svc.symbols()}
        check("批量删除后都不在列表", not (set(remain) & left), str(remain))

    db.close()
    print("=" * 50)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
