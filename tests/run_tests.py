# -*- coding: utf-8 -*-
"""端到端自测（不依赖 pytest）：规则 / 撮合 / 账务 / 导入 / 等待机制

运行：
    python tests/run_tests.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant_train import config
from quant_train.db import Database
from quant_train.domain import account
from quant_train.domain import signals as sig_mod
from quant_train.domain.matcher import Bar
from quant_train.exporter import (export_all, export_decisions, export_decisions_txt,
                                  export_reviews, export_session_report, export_trades)
from quant_train.domain.matcher import Bar, OrderRequest, match
from quant_train.domain.rules import (Fees, calc_fees, check_lot, limit_pct_of,
                                      price_limits, round_price)
from quant_train.gate import (cancel, open_gate, pause, persist, resume)
from quant_train.importer import import_csv
from quant_train.service import TradingService

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    if cond:
        PASS.append(name)
        print(f"  [OK]   {name}")
    else:
        FAIL.append((name, detail))
        print(f"  [FAIL] {name}  {detail}")


def section(t: str):
    print(f"\n== {t} ==")


# ------------------------------------------------------------------ 夹具
def make_db() -> Database:
    tmp = Path(tempfile.mkdtemp(prefix="qt_test_"))
    return Database(tmp / "t.db")


def write_csv(path: Path, rows: list[str], header: str | None = None) -> Path:
    header = header or ("symbol,date,open,high,low,close,volume,amount,preclose,"
                        "pct_chg,turnover,tradestatus,is_st,adjust,source")
    path.write_text("\ufeff" + header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return path


BARS = [
    # 2024-01-02 ~ 01-08，含一根涨停一字板
    "600110.SH,2024-01-02,10.00,10.50,9.90,10.20,1000000,10200000,10.00,2.00,1.0,1,0,qfq,test",
    "600110.SH,2024-01-03,10.20,10.60,10.10,10.40,900000,9300000,10.20,1.96,0.9,1,0,qfq,test",
    "600110.SH,2024-01-04,10.40,11.44,10.40,11.44,500000,5600000,10.40,10.00,0.5,1,0,qfq,test",
    "600110.SH,2024-01-05,11.44,11.44,11.44,11.44,100000,1144000,11.44,0.00,0.1,1,0,qfq,test",
    "600110.SH,2024-01-08,11.44,11.80,10.90,11.20,1200000,13500000,11.44,-2.10,1.2,1,0,qfq,test",
]


def test_rules():
    section("规则：费用 / 涨跌停 / 手数")
    f = calc_fees("buy", 10000)
    check("买入佣金取最低 5 元", f.commission == 5.0, f"{f.commission}")
    check("买入无印花税", f.stamp_tax == 0.0, f"{f.stamp_tax}")
    check("买入过户费 0.01%", abs(f.transfer_fee - 0.10) < 1e-9, f"{f.transfer_fee}")

    f2 = calc_fees("sell", 100000)
    check("卖出佣金 万2.5", abs(f2.commission - 25.0) < 1e-9, f"{f2.commission}")
    check("卖印花税 0.05%", abs(f2.stamp_tax - 50.0) < 1e-9, f"{f2.stamp_tax}")

    lim = price_limits(10.00, "600110.SH", False)
    check("主板涨停 10% -> 11.00", lim.up == 11.00, f"{lim.up}")
    check("主板跌停 10% -> 9.00", lim.down == 9.00, f"{lim.down}")
    lim_g = price_limits(10.00, "300750.SZ", False)
    check("创业板 20% -> 12.00", lim_g.up == 12.00, f"{lim_g.up}")
    lim_st = price_limits(10.00, "600110.SH", True)
    check("ST 5% -> 10.50", lim_st.up == 10.50, f"{lim_st.up}")
    check("四舍五入到分（非银行家舍入）", round_price(2.675) == 2.68, str(round_price(2.675)))

    check("买入非整手拒单", check_lot(150, "buy") is not None)
    check("买入整手通过", check_lot(200, "buy") is None)
    check("卖出超持仓拒单", check_lot(500, "sell", 300) is not None)
    check("零股清仓允许", check_lot(30, "sell", 30) is None)
    check("零股非清仓拒绝", check_lot(30, "sell", 300) is not None)


def test_matcher():
    section("撮合：收盘价成交 / 一字板 / T+1")
    pos = account.Position("600110.SH", qty=0, available_qty=0)
    bar = Bar(date="2024-01-02", open=10.0, high=10.5, low=9.9, close=10.2,
              volume=1e6, preclose=10.0)
    r = match("600110.SH", OrderRequest("buy", 1000), bar, pos, 1_000_000)
    check("市价买入成交", r.ok, r.reason)
    check("成交价 = close（用户选定模型）", r.price == 10.2, f"{r.price}")
    check("成交额正确", r.gross == 10200.0, f"{r.gross}")

    bar_1word = Bar(date="2024-01-05", open=11.44, high=11.44, low=11.44, close=11.44,
                    volume=1e5, preclose=10.40)
    r2 = match("600110.SH", OrderRequest("buy", 1000), bar_1word, pos, 1_000_000)
    check("一字涨停买不到", not r2.ok and "涨停" in r2.reason, r2.reason)

    bar_susp = Bar(date="2024-01-09", open=11.2, high=11.2, low=11.2, close=11.2,
                   volume=0, preclose=11.2, tradestatus=0)
    r3 = match("600110.SH", OrderRequest("buy", 1000), bar_susp, pos, 1_000_000)
    check("停牌不可成交", not r3.ok and "停牌" in r3.reason, r3.reason)

    rich = account.Position("600110.SH", qty=1000, available_qty=0, frozen_qty=1000)
    r4 = match("600110.SH", OrderRequest("sell", 1000), bar, rich, 0)
    check("T+1 冻结不可卖", not r4.ok and "可卖" in r4.reason, r4.reason)

    rich2 = account.Position("600110.SH", qty=1000, available_qty=1000)
    r5 = match("600110.SH", OrderRequest("sell", 1000), bar, rich2, 0)
    check("解冻后可卖", r5.ok, r5.reason)

    r6 = match("600110.SH", OrderRequest("buy", 1000), bar, pos, 5000)
    check("资金不足拒单", not r6.ok and "资金" in r6.reason, r6.reason)


def test_import():
    section("导入：表头识别 / 校验 / 去重 / 复权冲突")
    db = make_db()
    tmp = Path(db.path).parent
    p = write_csv(tmp / "600110.SH_1d.csv", BARS)
    res = import_csv(db, p)
    check("导入成功", res.ok, str(res.errors))
    check("识别出 5 行", res.rows_ok == 5, f"{res.rows_ok}")
    check("日期区间正确", (res.date_min, res.date_max) == ("2024-01-02", "2024-01-08"),
          f"{res.date_min}~{res.date_max}")

    # 中文字段名 + 日期格式 YYYYMMDD
    p2 = tmp / "000001.SZ_1d.csv"
    p2.write_text("\ufeff代码,日期,开盘,最高,最低,收盘,成交量,成交额\n"
                  "000001.SZ,20240102,10,10.5,9.9,10.2,1000,10200\n"
                  "000001.SZ,20240103,10.2,10.6,10.1,10.4,900,9300\n", encoding="utf-8")
    res2 = import_csv(db, p2)
    check("中文表头可识别", res2.ok, str(res2.errors))
    check("YYYYMMDD 日期归一化", res2.date_min == "2024-01-02", res2.date_min)
    check("缺 preclose 自动回填", db.query_one(
        "SELECT preclose FROM bars WHERE symbol='000001.SZ' AND date='2024-01-03'"
    )["preclose"] == 10.2)

    # 非法 OHLC
    bad = tmp / "bad.csv"
    write_csv(bad, ["600110.SH,2024-02-01,10,9,10.5,10.2,100,1000,10,1,1,1,0,qfq,test"])
    res3 = import_csv(db, bad)
    check("OHLC 非法被拒", res3.rows_ok == 0 and res3.errors, str(res3.errors[:2]))

    # 复权冲突
    p3 = write_csv(tmp / "600110.SH_hfq.csv", [r.replace(",qfq,", ",hfq,") for r in BARS])
    res4 = import_csv(db, p3, default_adjust="hfq")
    check("复权方式冲突阻断", not res4.ok and any("复权" in e for e in res4.errors),
          str(res4.errors[:1]))

    # 幂等：重复导入不产生重复行
    import_csv(db, p)
    n = db.query_one("SELECT COUNT(*) c FROM bars WHERE symbol='600110.SH'")["c"]
    check("重复导入幂等", n == 5, f"{n}")
    db.close()


def test_session_flow():
    section("会话：下单 / T+1 解冻 / 对账 / 统计")
    db = make_db()
    tmp = Path(db.path).parent
    p = write_csv(tmp / "600110.SH_1d.csv", BARS)
    import_csv(db, p)
    svc = TradingService(db)
    sid = svc.create_session("600110.SH", initial_cash=100000)
    st = svc.state()
    check("会话创建", st is not None and st.cursor_date == "2024-01-02", st.cursor_date if st else "")
    check("初始资金入账", abs(st.cash - 100000) < 1e-6, f"{st.cash}")

    res, oid = svc.place_order("buy", 1000)
    check("买入成功", res.ok, res.reason)
    st = svc.state()
    check("持仓 1000 股", st.qty == 1000, f"{st.qty}")
    check("T+1：当日可卖为 0", st.available_qty == 0, f"{st.available_qty}")
    check("冻结 1000 股", st.frozen_qty == 1000, f"{st.frozen_qty}")
    expect_cash = 100000 - round(res.gross + res.fees.total, 2)
    check("现金扣减正确", abs(st.cash - expect_cash) < 0.01, f"{st.cash} vs {expect_cash}")
    check("尚无平仓时平均持仓天数为空", svc.avg_holding_days() is None,
          str(svc.avg_holding_days()))
    risk1 = svc.holding_risk() or {}
    check("买入当天持仓天数为 1", risk1.get("holding_days") == 1,
          str(risk1.get("holding_days")))

    res_sell, _ = svc.place_order("sell", 1000)
    check("当日卖出被拒（T+1）", not res_sell.ok, res_sell.reason)

    ok, msg = svc.advance()
    check("推进到下一交易日", ok, msg)
    st = svc.state()
    check("次日解冻可卖", st.available_qty == 1000, f"{st.available_qty}")
    risk2 = svc.holding_risk() or {}
    check("次日持仓天数为 2", risk2.get("holding_days") == 2,
          str(risk2.get("holding_days")))

    res_sell2, _ = svc.place_order("sell", 1000)
    check("次日卖出成功", res_sell2.ok, res_sell2.reason)
    closed = svc.closed_trade_info()
    first_closed = next(iter(closed.values()), {})
    check("平仓记录含持仓天数 2", first_closed.get("holding_days") == 2,
          str(first_closed.get("holding_days")))
    check("已平仓平均持仓天数为 2.0", svc.avg_holding_days() == 2.0,
          str(svc.avg_holding_days()))

    computed, actual, same = account.reconcile(db, sid)
    check("账本对账一致", same, f"{computed} vs {actual}")

    stats = svc.stats()
    check("统计有 1 笔完成交易", stats["trades"] == 1, str(stats["trades"]))
    check("胜率计算", stats["win_rate"] in (0.0, 100.0), f"{stats['win_rate']}")
    db.close()


def test_gate():
    section("等待机制：不可重置 / 暂停 / 取消")
    db = make_db()
    g1 = open_gate(db, 1, "2024-01-02", "2024-01-03", wait_seconds=1)
    time.sleep(0.15)
    g2 = open_gate(db, 1, "2024-01-02", "2024-01-03", wait_seconds=1)
    check("重复点击不重置（同一 gate id）", g1.id == g2.id, f"{g1.id} vs {g2.id}")
    check("等待时长未被缩短", g2.wait_ms == 1000, f"{g2.wait_ms}")

    time.sleep(0.3)
    rem1 = g2.remaining_ms()   # UI 侧只读剩余，不重置锚点
    check("剩余时间在减少", rem1 < 900, f"{rem1}")

    pause(db, g2)
    r_paused = g2.remaining_ms()
    time.sleep(0.2)
    check("暂停后剩余不变", g2.remaining_ms() == r_paused, f"{g2.remaining_ms()} vs {r_paused}")

    resume(db, g2)
    time.sleep(0.2)
    check("恢复后继续减少", g2.remaining_ms() < r_paused, f"{g2.remaining_ms()}")

    cancel(db, g2)
    row = db.query_one("SELECT * FROM day_gates WHERE session_id=1 AND to_date='2024-01-03'")
    check("取消即删除 gate", row is None)

    g3 = open_gate(db, 1, "2024-01-02", "2024-01-03", wait_seconds=1)
    check("取消后重新创建从头计时", g3.remaining_ms() > 900, f"{g3.remaining_ms()}")

    # 关闭软件 -> 重开：accumulated 持久化
    time.sleep(0.3)
    persist(db, g3)
    saved = db.query_one("SELECT accumulated_ms FROM day_gates WHERE id=?", (g3.id,))["accumulated_ms"]
    check("进度已持久化", saved >= 250, f"{saved}ms")
    g4 = open_gate(db, 1, "2024-01-02", "2024-01-03", wait_seconds=1)
    check("重开后继承已用时间", g4.accumulated_ms == saved, f"{g4.accumulated_ms} vs {saved}")
    db.close()


def _synth_rows(n: int, symbol: str = "600110.SH") -> list[str]:
    """生成 n 个交易日的合成日线（跳过周末）"""
    from datetime import datetime, timedelta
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
                        f"{drift*100:.2f},1.0,1,0,qfq,test")
            price = c
        d += timedelta(days=1)
    return rows


def test_random_session():
    section("随机训练：起始K线 / 起点约束 / 数据不足")
    db = make_db()
    tmp = Path(db.path).parent
    write_csv(tmp / "600110.SH_1d.csv", _synth_rows(200))
    import_csv(db, tmp / "600110.SH_1d.csv")
    svc = TradingService(db)

    sid = svc.create_random_session(warmup=40, min_days=80, seed=1)
    st = svc.state()
    check("随机会话已创建", st is not None and st.session_id == sid)
    check("warmup 已保存", st.warmup == 40, f"{st.warmup}")
    check("起点前保留 warmup 根历史", st.start_index >= 40, f"{st.start_index}")
    check("起点后至少 min_days 天", st.progress[1] >= 80, f"{st.progress[1]}")
    check("视角起点不为负", max(0, st.start_index - st.warmup) >= 0)

    # 数据不足时拒绝
    try:
        svc.create_random_session(warmup=190, min_days=80, seed=1)
        check("数据不足应报错", False, "没有抛异常")
    except ValueError:
        check("数据不足正确报错", True)

    # 复盘保存（同日覆盖）
    r1 = svc.save_review({"q1_trend": "上涨", "q2_opportunity": "有 - 已做",
                          "q3_json": "{}", "q4_json": "{}", "q5_score": 4},
                         session_id=sid, trade_date=st.cursor_date)
    r2 = svc.save_review({"q1_trend": "下跌", "q2_opportunity": "没有机会",
                          "q3_json": "{}", "q4_json": "{}", "q5_score": 2},
                         session_id=sid, trade_date=st.cursor_date)
    row = db.query_one("SELECT * FROM reviews WHERE id=?", (r1,))
    check("同日复盘覆盖不新增", r1 == r2 and row["q1_trend"] == "下跌",
          f"{r1} vs {r2} / {row['q1_trend'] if row else None}")
    db.close()


def test_export():
    section("导出：决策 / 成交 / 复盘 / 报告")
    db = make_db()
    tmp = Path(db.path).parent
    write_csv(tmp / "600110.SH_1d.csv", _synth_rows(60))
    import_csv(db, tmp / "600110.SH_1d.csv")
    svc = TradingService(db)
    sid = svc.create_session("600110.SH", warmup=20)
    st = svc.state()

    svc.place_order("buy", 1000, decision={
        "direction": "buy", "trend": "强多", "tech": "好", "fundamental": "中",
        "entry_ok": "是", "buy_tags": ["突破", "量能放大"], "risk": "中",
        "horizon": "1-3日", "note": "测试备注"})
    svc.save_review({"q1_trend": "上涨", "q2_opportunity": "有 - 已做",
                     "q3_json": "{}", "q4_json": "{}", "q5_score": 4},
                    session_id=sid, trade_date=st.cursor_date)

    p1 = tmp / "d.csv"
    n1 = export_decisions(db, sid, p1)
    text = p1.read_text(encoding="utf-8-sig")
    check("决策 CSV 行数", n1 == 1, str(n1))
    check("决策 CSV 含中文表头", text.startswith("日期,方向,市场趋势"), text[:30])
    check("决策标签已拼接", "突破、量能放大" in text, "标签未找到")

    p1t = tmp / "d.txt"
    n1t = export_decisions_txt(db, sid, p1t)
    txt = p1t.read_text(encoding="utf-8-sig")
    check("决策 TXT 条数", n1t == 1, str(n1t))
    check("TXT 含标题与标的", "决策记录" in txt and "600110.SH" in txt, txt[:40])
    check("TXT 含买入依据", "买入依据：突破、量能放大" in txt, txt[:200])
    check("TXT 含备注", "测试备注" in txt)

    p2 = tmp / "t.csv"
    n2 = export_trades(db, sid, p2)
    check("成交 CSV 行数", n2 == 1, str(n2))
    check("成交 CSV 含费用列", "佣金" in p2.read_text(encoding="utf-8-sig"))

    p3 = tmp / "r.csv"
    n3 = export_reviews(db, sid, p3)
    check("复盘 CSV 行数", n3 == 1, str(n3))

    p4 = tmp / "rep.md"
    export_session_report(db, sid, svc.stats(), p4)
    md = p4.read_text(encoding="utf-8")
    check("报告含标题与标的", "训练报告" in md and "600110.SH" in md, md[:40])
    check("报告含四个章节", md.count("## ") >= 4, str(md.count("## ")))

    files = export_all(db, sid, tmp / "all", svc.stats())
    check("全部导出 5 个文件", len(files) == 5 and all(f.exists() for f in files),
          str([f.name for f in files]))
    db.close()


def _bars_from_closes(closes: list[float]) -> list[Bar]:
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        out.append(Bar(
            date=f"2024-{(i // 21) + 1:02d}-{(i % 21) + 1:02d}",
            open=o, high=max(o, c) * 1.004, low=min(o, c) * 0.996, close=c,
            volume=1_000_000 + i * 1000, preclose=prev))
        prev = c
    return out


def test_signals():
    section("MACD 信号：分区 / 交叉 / 柱缩天数 / 买入评级")
    check("零轴附近判定", sig_mod._zone_of(0.01, 10.0) == "near",
          sig_mod._zone_of(0.01, 10.0))
    check("零轴上方判定", sig_mod._zone_of(0.50, 10.0) == "above")
    check("零轴下方判定", sig_mod._zone_of(-0.50, 10.0) == "below")

    import numpy as np
    hist = np.array([0.10, 0.20, 0.30, 0.25, 0.20, 0.15])
    check("红柱连续缩短 3 天", sig_mod._shrink_days(hist) == 3, str(sig_mod._shrink_days(hist)))
    hist2 = np.array([0.10, 0.20, 0.30, 0.35])
    check("红柱放大不算缩短", sig_mod._shrink_days(hist2) == 0)

    dif = np.array([-0.2, -0.1, 0.05, 0.12])
    dea = np.array([-0.15, -0.05, -0.01, 0.05])
    cross, days = sig_mod._recent_cross(dif, dea, 5)
    check("识别金叉", cross == "golden", f"{cross}/{days}")
    dif2 = np.array([0.2, 0.1, -0.05, -0.12])
    dea2 = np.array([0.15, 0.05, 0.01, -0.05])
    cross2, _ = sig_mod._recent_cross(dif2, dea2, 5)
    check("识别死叉", cross2 == "dead", cross2)

    # 上涨 → 回调 → 重新上涨：应出现金叉且零轴上方/附近
    closes = [10.0]
    for _ in range(90):
        closes.append(round(closes[-1] * 1.008, 3))
    for _ in range(12):
        closes.append(round(closes[-1] * 0.994, 3))
    for _ in range(8):
        closes.append(round(closes[-1] * 1.012, 3))
    sig = sig_mod.evaluate(_bars_from_closes(closes))
    check("信号可算出", sig is not None)
    if sig:
        check("回调后出现金叉", sig.cross == "golden", sig.cross_text)
        check("金叉位于零轴上方或附近", sig.zone in ("above", "near"), sig.zone_text)
        check("买入评级为强/中", sig.buy_level in ("strong", "medium"), sig.buy_text)
        check("识别回调修复", sig.pullback_repair, "未识别")
        check("快照可序列化", isinstance(sig.to_dict(), dict) and "dif" in sig.to_dict())

    # 数据不足时返回 None
    short = sig_mod.evaluate(_bars_from_closes(closes[:20]))
    check("数据不足返回 None", short is None)



def test_holding_days():
    section("持仓天数：当前持仓 / 已平仓平均")
    db = make_db()
    tmp = Path(db.path).parent
    write_csv(tmp / "600110.SH_1d.csv", _synth_rows(60))
    import_csv(db, tmp / "600110.SH_1d.csv")
    svc = TradingService(db)
    svc.create_session("600110.SH", warmup=20)
    check("开局无持仓时平均持仓天数为空", svc.avg_holding_days() is None,
          str(svc.avg_holding_days()))
    check("空仓时没有当前持仓信息", svc.holding_risk() is None)

    svc.place_order("buy", 100)
    risk = svc.holding_risk() or {}
    check("当前持仓天数 1 天", risk.get("holding_days") == 1,
          str(risk.get("holding_days")))
    svc.advance()
    svc.place_order("sell", 100)
    info = svc.closed_trade_info()
    first = next(iter(info.values()), {})
    check("第一笔平仓记录持仓 2 天", first.get("holding_days") == 2,
          str(first.get("holding_days")))
    check("平仓后无当前持仓", svc.holding_risk() is None)

    # 第二笔：买入后持有 3 个交易日再卖
    svc.place_order("buy", 100)
    svc.advance()
    svc.advance()
    svc.place_order("sell", 100)
    check("两笔平均持仓天数为 2.5 天", svc.avg_holding_days() == 2.5,
          str(svc.avg_holding_days()))
    db.close()


def test_downloader():
    section("下载器：代码解析 / CSV 合并 / 直接导入")
    from quant_train import downloader

    syms = downloader.parse_symbols("600036, 000001.SZ\nsh.600519，600036; 430047")
    check("代码解析：去重并保持顺序",
          syms == ["600036.SH", "000001.SZ", "600519.SH", "430047.BJ"], str(syms))
    check("代码标准化：后缀 / 前缀 / 无后缀",
          downloader.norm_symbol("600036") == ("600036.SH", "sh.600036")
          and downloader.norm_symbol("sh.600519") == ("600519.SH", "sh.600519")
          and downloader.norm_symbol("000001.SZ") == ("000001.SZ", "sz.000001")
          and downloader.norm_symbol("830799") == ("830799.BJ", "bj.830799"),
          str(downloader.norm_symbol("830799")))

    def raises(fn, *args) -> bool:
        try:
            fn(*args)
            return False
        except ValueError:
            return True

    check("一次超过 5 只被拒绝",
          raises(downloader.parse_symbols, "600036 000001 600519 600110 000002 000004"))
    check("非法代码被拒绝", raises(downloader.parse_symbols, "600036 abc"))
    check("空输入被拒绝", raises(downloader.parse_symbols, "   "))

    raw = [
        ["2024-01-02", "sh.600036", "10.00", "10.50", "9.90", "10.20",
         "1000000", "10200000", "10.00", "2.00", "1.0", "1", "0", "0"],
        ["2024-01-03", "sh.600036", "10.20", "10.60", "10.10", "10.40",
         "900000", "9300000", "10.20", "1.96", "0.9", "1", "0", "0"],
        ["2024-01-04", "sh.600036", "", "", "", "", "", "",
         "", "", "", "0", "", "0"],
    ]
    rows = downloader.history_rows("600036.SH", "招商银行", raw)
    check("下载行转为 18 列标准格式",
          len(rows) == 2 and len(rows[0]) == 18 and rows[0][0] == "600036.SH"
          and rows[0][1] == "2024-01-02" and rows[0][13] == "qfq"
          and rows[0][14] == "baostock" and rows[0][15] == "招商银行",
          str(rows[:1]))
    check("缺 OHLC 的行（停牌/异常）被跳过", len(rows) == 2)

    tmp = Path(tempfile.mkdtemp(prefix="qt_dl_"))
    csv_path = tmp / "600036.SH_1d.csv"
    downloader.write_daily_csv(csv_path, [rows[0]])
    later = [["600036.SH", "2024-01-05", "10.4", "10.8", "10.3", "10.6",
              "800000", "8000000", "10.4", "1.9", "0.8", "1", "0", "qfq",
              "baostock", "招商银行", "", ""]]
    body = downloader.write_daily_csv(csv_path, later + [rows[1]])
    check("CSV 按日期合并（保留旧行、排序、无重复）",
          [r[1] for r in body] == ["2024-01-02", "2024-01-03", "2024-01-05"],
          str([r[1] for r in body]))
    text = csv_path.read_text(encoding="utf-8-sig")
    header = text.splitlines()[0]
    check("CSV 带 BOM 与标准表头",
          "symbol,date,open,high,low,close" in header and "name" in header
          and "pb_mrq" in header, header)

    db = make_db()
    res = import_csv(db, csv_path)
    check("下载产物可直接导入数据库",
          res.ok and res.rows_ok == 3 and res.symbol == "600036.SH",
          f"{res.errors[:1]} rows={res.rows_ok}")
    row = db.query_one("SELECT name FROM instruments WHERE symbol='600036.SH'")
    check("导入后股票名称入库", row is not None and row["name"] == "招商银行",
          str(row and row["name"]))
    svc = TradingService(db)
    check("导入后出现在股票池",
          "600036.SH" in [s["symbol"] for s in svc.symbols()])
    db.close()


def test_index_and_summary():
    section("大盘指数：增量合并 / INDEX 标记 / 过期提示 / 结算汇总")
    from datetime import datetime, timedelta
    from quant_train import downloader

    tmp = Path(tempfile.mkdtemp(prefix="qt_idx_"))

    def raw_rows(n: int) -> list[list[str]]:
        rows, d, price, i = [], datetime(2023, 1, 2), 1000.0, 0
        while len(rows) < n:
            if d.weekday() < 5:
                i += 1
                c = round(price * (1.003 if i % 4 < 2 else 0.997), 2)
                o = price
                rows.append([f"{d:%Y-%m-%d}", f"{o:.2f}", f"{max(o, c) * 1.004:.2f}",
                             f"{min(o, c) * 0.996:.2f}", f"{c:.2f}", f"{price:.2f}",
                             "100000", "100000000", "0.3"])
                price = c
            d += timedelta(days=1)
        return rows

    class FakeRS:
        def __init__(self, rows):
            self.error_code = "0"
            self.error_msg = ""
            self.fields = downloader.INDEX_FIELDS
            self._rows = list(rows)
            self._i = -1

        def next(self):
            self._i += 1
            return self._i < len(self._rows)

        def get_row_data(self):
            return self._rows[self._i]

    class FakeBS:
        def __init__(self, rows):
            self.rows = rows
            self.calls: list[tuple] = []

        def query_history_k_data_plus(self, code, fields, start_date, end_date,
                                      frequency, adjustflag):
            self.calls.append((code, start_date, end_date, adjustflag))
            return FakeRS([r for r in self.rows if start_date <= r[0] <= end_date])

    idx = downloader.INDEX_DEFS[0]
    all_rows = raw_rows(40)
    fake = FakeBS(all_rows)
    outdir = tmp / "csv"
    r1 = downloader.download_index_symbol(fake, idx, "2023-01-01", "2023-03-31", outdir)
    check("指数首次下载成功（15 列 CSV）",
          r1.ok and r1.rows == 40 and r1.added == 40 and r1.kind == "index",
          f"{r1.rows} {r1.added} {r1.error}")
    check("指数查询使用不复权（adjustflag=3）",
          fake.calls and fake.calls[-1][3] == "3", str(fake.calls[-1:]))
    r2 = downloader.download_index_symbol(fake, idx, "2023-01-01", "2023-03-31", outdir)
    check("指数重复下载已是最新（新增 0）",
          r2.ok and r2.added == 0 and r2.rows == 40, f"{r2.added} {r2.error}")

    csv_path = Path(r1.path)
    header = csv_path.read_text(encoding="utf-8-sig").splitlines()[0]
    check("指数 CSV 表头正确",
          header == ",".join(downloader.INDEX_CSV_HEADER), header)

    db = make_db()
    db_tmp = Path(db.path).parent
    res = import_csv(db, csv_path, default_adjust="none")
    downloader.mark_index_board(db, idx.symbol, idx.name)
    check("指数导入后标记 board=INDEX",
          res.ok and res.rows_ok == 40
          and db.query_one("SELECT board FROM instruments WHERE symbol=?",
                           (idx.symbol,))["board"] == "INDEX",
          str(res.errors[:1]))

    # 个股 80 根（2023-01-02 起），指数只到第 40 根 → 交易日晚于指数时为过期
    write_csv(db_tmp / "600110.SH_1d.csv", _synth_rows(80))
    import_csv(db, db_tmp / "600110.SH_1d.csv")
    svc = TradingService(db)
    check("指数不进入训练股票池",
          idx.symbol not in [s["symbol"] for s in svc.symbols()])
    check("index_range 返回指数范围",
          svc.index_range()[1] == all_rows[-1][0], str(svc.index_range()))

    sid = svc.create_session("600110.SH", start_index=60, warmup=20)
    svc.set_current_session(sid)
    st = svc.state()
    mkt = svc.market_index(st.cursor_date)
    check("指数落后于交易日时标记过期",
          mkt is not None and mkt["stale"] is True
          and "未更新" in mkt["text"] and mkt["date"] == all_rows[-1][0],
          str(mkt and {k: mkt[k] for k in ("date", "stale", "text")}))

    # 收盘后指数更新到与个股同期 → 不再过期
    fake2 = FakeBS(raw_rows(80))
    r3 = downloader.download_index_symbol(fake2, idx, "2023-01-01", "2023-12-31", outdir)
    import_csv(db, r3.path, default_adjust="none")
    downloader.mark_index_board(db, idx.symbol, idx.name)
    svc.invalidate_cache()
    mkt2 = svc.market_index(st.cursor_date)
    check("指数更新到当天后不再过期",
          r3.ok and r3.rows == 80 and mkt2 is not None
          and mkt2["stale"] is False and "未更新" not in mkt2["text"],
          str(mkt2 and {k: mkt2[k] for k in ("date", "stale")}))

    # 结算汇总：买入持有对比 / 收益率 / 进度
    summ = svc.session_summary()
    check("结算汇总：初始状态",
          summ is not None and summ["progress"][0] == 1
          and abs(summ["buy_hold_pct"]) < 1e-9
          and abs(summ["return_pct"]) < 1e-9
          and summ["avg_holding_days"] is None,
          str(summ and {k: summ[k] for k in ("progress", "buy_hold_pct")}))
    svc.place_order("buy", 100)
    svc.advance()
    st2 = svc.state()
    bars = svc.load_bars("600110.SH")
    expect_bh = (bars[61].close / bars[60].close - 1) * 100
    summ2 = svc.session_summary()
    check("结算汇总：买入持有与进度同步",
          summ2 is not None and summ2["progress"][0] == 2
          and abs(summ2["buy_hold_pct"] - expect_bh) < 1e-6
          and summ2["equity"] == svc.stats()["equity"],
          f"{summ2 and summ2['buy_hold_pct']} vs {expect_bh}")
    check("结算汇总：无此局返回 None", svc.session_summary(999999) is None)
    db.close()


def test_win_rate_stats():
    section("胜率统计：总胜率 / 近5·10·20日（按实际操作日期，跨训练局）")
    from datetime import date, timedelta

    def alt_rows(n: int, symbol: str = "600110.SH") -> list[str]:
        """收盘价 10.00 / 10.50 交替的合成日线（偶数根 10.00、奇数根 10.50）"""
        from datetime import datetime as _dt
        rows, d, i = [], _dt(2024, 1, 2), 0
        while len(rows) < n:
            if d.weekday() < 5:
                close = 10.00 if i % 2 == 0 else 10.50
                pre = 10.50 if i % 2 == 0 and i > 0 else 10.00
                rows.append(
                    f"{symbol},{d:%Y-%m-%d},{close:.2f},{close * 1.01:.2f},"
                    f"{close * 0.99:.2f},{close:.2f},1000000,10000000,{pre:.2f},"
                    f"{(close / pre - 1) * 100:.2f},1.0,1,0,qfq,test")
                i += 1
            d += timedelta(days=1)
        return rows

    db = make_db()
    tmp = Path(db.path).parent
    write_csv(tmp / "600110.SH_1d.csv", alt_rows(30))
    import_csv(db, tmp / "600110.SH_1d.csv")
    svc = TradingService(db)
    sid = svc.create_session("600110.SH", initial_cash=100000, warmup=0)

    def goto(idx: int) -> None:
        while svc.state().cursor_index < idx:
            svc.advance()

    # 7 笔平仓：W1 W2 L1 L2 W3 L3 W4（偶数根买→次日卖为盈，奇数根买→次日卖为亏）
    plan = [(0, 1), (2, 3), (5, 6), (7, 8), (10, 11), (13, 14), (16, 17)]
    for bi, si in plan:
        goto(bi)
        r, _ = svc.place_order("buy", 1000)
        if not r.ok:
            check(f"买入成交 idx={bi}", False, r.reason)
        goto(si)
        r, _ = svc.place_order("sell", 1000)
        if not r.ok:
            check(f"卖出成交 idx={si}", False, r.reason)

    sells = [dict(r) for r in db.query(
        "SELECT id FROM fills WHERE session_id=? AND side='sell' "
        "ORDER BY trade_date, id", (sid,))]
    check("生成 7 笔已平仓卖出", len(sells) == 7, f"{len(sells)}")

    today = date(2026, 12, 17)
    # 依次为 W1 W2 L1 L2 W3 L3 W4 分配实际日期（含边界：today-4 在 5 日内、today-5 不在、today-19 在 20 日内、today-20 不在）
    offsets = [0, 4, 5, 9, 10, 19, 20]
    db.conn.executemany(
        "UPDATE fills SET created_at=? WHERE id=?",
        [(f"{(today - timedelta(days=off)).isoformat()}T10:00:00", s["id"])
         for s, off in zip(sells, offsets)])
    db.conn.commit()

    res = svc.win_rate_stats(today=today)
    total = res["total"]
    check("统计截至日 = 传入日期", res["as_of"] == "2026-12-17", res["as_of"])
    check("总胜率：7 笔 / 4 胜 / 3 负",
          total["trades"] == 7 and total["wins"] == 4 and total["losses"] == 3,
          str(total))
    check("总胜率数值", abs(total["win_rate"] - 4 / 7 * 100) < 1e-6,
          str(total["win_rate"]))
    check("总已实现盈亏与本局 stats 一致",
          abs(total["realized"] - svc.stats(sid)["realized"]) < 0.01,
          f"{total['realized']} vs {svc.stats(sid)['realized']}")
    check("参与统计的训练局数 / 天数", res["sessions"] == 1 and res["days"] == 7,
          f"{res['sessions']} / {res['days']}")

    w5, w10, w20 = res["windows"][5], res["windows"][10], res["windows"][20]
    check("近 5 日：边界含 today-4，2 笔全胜",
          w5["trades"] == 2 and w5["wins"] == 2 and abs(w5["win_rate"] - 100) < 1e-6
          and w5["start"] == "2026-12-13" and w5["end"] == "2026-12-17",
          str(w5))
    check("近 10 日：4 笔 2 胜（today-5 纳入、today-9 纳入）",
          w10["trades"] == 4 and w10["wins"] == 2 and w10["losses"] == 2,
          str(w10))
    check("近 20 日：6 笔 3 胜（today-19 纳入、today-20 排除）",
          w20["trades"] == 6 and w20["wins"] == 3 and w20["losses"] == 3,
          str(w20))
    check("每日明细按日期倒序且共 7 天",
          len(res["daily"]) == 7 and res["daily"][0]["date"] == "2026-12-17"
          and res["daily"][-1]["date"] == "2026-11-27",
          str([d["date"] for d in res["daily"]]))
    check("每日明细当日为 1 胜",
          res["daily"][0]["wins"] == 1 and res["daily"][0]["trades"] == 1,
          str(res["daily"][0]))
    check("平均持仓天数 = 2.0（买入次日卖出，含首尾）",
          abs((total["avg_holding_days"] or 0) - 2.0) < 1e-9,
          str(total.get("avg_holding_days")))
    check("窗口 / 明细也带平均持仓天数",
          all(abs(res["windows"][n]["avg_holding_days"] - 2.0) < 1e-9
              for n in (5, 10, 20))
          and all(abs(d["avg_holding_days"] - 2.0) < 1e-9 for d in res["daily"]),
          str(res["daily"][0]))
    check("明细带股票代码与名称字段",
          res["daily"][0]["symbol"] == "600110.SH"
          and "name" in res["daily"][0], str(res["daily"][0]))

    # 成交缺少 created_at 时回退到训练局 created_at
    db.execute("UPDATE sessions SET created_at=? WHERE id=?",
               (f"{today.isoformat()}T09:00:00", sid))
    db.conn.execute("UPDATE fills SET created_at=NULL WHERE id=?", (sells[0]["id"],))
    db.conn.commit()
    res2 = svc.win_rate_stats(today=today)
    check("created_at 缺失回退训练局日期",
          res2["total"]["trades"] == 7
          and any(d["date"] == today.isoformat() and d["wins"] == 1
                  for d in res2["daily"]),
          str(res2["daily"][:2]))
    check("回退后近 5 日仍为 2 笔", res2["windows"][5]["trades"] == 2,
          str(res2["windows"][5]))

    # 跨股票：第二只标的（1 笔 2 天盈利 + 1 笔 3 天亏损）按「日期 + 股票」分开汇总
    write_csv(tmp / "000001.SZ_1d.csv", alt_rows(30, "000001.SZ"))
    import_csv(db, tmp / "000001.SZ_1d.csv")
    sid_b = svc.create_session("000001.SZ", initial_cash=100000, warmup=0)
    svc.place_order("buy", 1000)               # bar0 10.00
    svc.advance()                              # bar1 10.50
    svc.place_order("sell", 1000)              # 盈，持仓 2 天
    svc.advance()                              # bar2 10.00
    svc.place_order("buy", 1000)
    svc.advance()                              # bar3 10.50
    svc.advance()                              # bar4 10.00
    svc.place_order("sell", 1000)              # 亏，持仓 3 天
    sells_b = [dict(r) for r in db.query(
        "SELECT id FROM fills WHERE session_id=? AND side='sell' ORDER BY id", (sid_b,))]
    db.conn.executemany(
        "UPDATE fills SET created_at=? WHERE id=?",
        [(f"{today.isoformat()}T11:00:00", sells_b[0]["id"]),
         (f"{(today - timedelta(days=3)).isoformat()}T11:00:00", sells_b[1]["id"])])
    db.conn.commit()

    res3 = svc.win_rate_stats(today=today)
    t3 = res3["total"]
    check("跨股票合并：9 笔 / 5 胜 / 4 负",
          t3["trades"] == 9 and t3["wins"] == 5 and t3["losses"] == 4, str(t3))
    check("跨股票平均持仓 2.11 天（7×2 + 2 + 3）",
          abs(t3["avg_holding_days"] - 19 / 9) < 1e-9, str(t3.get("avg_holding_days")))
    d_today = [d for d in res3["daily"] if d["date"] == today.isoformat()]
    check("同日多股票按代码分开成两行",
          len(d_today) == 2
          and [d["symbol"] for d in d_today] == ["000001.SZ", "600110.SH"],
          str([(d["date"], d["symbol"]) for d in d_today]))
    row_b = next(d for d in d_today if d["symbol"] == "000001.SZ")
    check("第二只股票明细：当日 1 胜 / 均持 2.0 天",
          row_b["trades"] == 1 and row_b["wins"] == 1
          and abs(row_b["avg_holding_days"] - 2.0) < 1e-9, str(row_b))
    row_b3 = next(d for d in res3["daily"]
                  if d["symbol"] == "000001.SZ" and d["date"] == (today - timedelta(days=3)).isoformat())
    check("第二只股票亏损日：1 负 / 均持 3.0 天",
          row_b3["losses"] == 1 and abs(row_b3["avg_holding_days"] - 3.0) < 1e-9,
          str(row_b3))
    check("近 5 日窗口跨股票：4 笔 3 胜",
          res3["windows"][5]["trades"] == 4 and res3["windows"][5]["wins"] == 3
          and res3["windows"][5]["losses"] == 1,
          str(res3["windows"][5]))

    # 空库
    db2 = make_db()
    svc2 = TradingService(db2)
    empty = svc2.win_rate_stats(today=today)
    check("空库：总胜率 None / 各窗口 0 笔 / 均持 None",
          empty["total"]["trades"] == 0 and empty["total"]["win_rate"] is None
          and empty["total"]["avg_holding_days"] is None
          and all(empty["windows"][n]["trades"] == 0
                  and empty["windows"][n]["win_rate"] is None for n in (5, 10, 20)),
          str(empty))
    db2.close()
    db.close()


def test_import_valuation():
    section("导入：股票名称与估值字段")
    db = make_db()
    tmp = Path(db.path).parent
    p = tmp / "600110.SH_1d.csv"
    p.write_text(
        "\ufeffsymbol,date,open,high,low,close,volume,amount,preclose,pct_chg,"
        "turnover,tradestatus,is_st,adjust,source,name,pe_ttm,pb_mrq\n"
        "600110.SH,2024-01-02,10.00,10.50,9.90,10.20,1000000,10200000,10.00,2.00,"
        "1.0,1,0,qfq,baostock,诸德股份,23.45,1.87\n",
        encoding="utf-8")
    res = import_csv(db, p)
    check("带扩展列的 CSV 可导入", res.ok, str(res.errors[:2]))
    row = db.query_one("SELECT name FROM instruments WHERE symbol='600110.SH'")
    check("股票名称已入库", row is not None and row["name"] == "诸德股份",
          row["name"] if row else "None")
    bar = db.query_one("SELECT pe_ttm, pb_mrq FROM bars WHERE symbol='600110.SH'")
    check("PE 已入库", bar is not None and abs(bar["pe_ttm"] - 23.45) < 1e-6,
          str(bar["pe_ttm"] if bar else None))
    check("PB 已入库", bar is not None and abs(bar["pb_mrq"] - 1.87) < 1e-6,
          str(bar["pb_mrq"] if bar else None))

    # 不含 name 列时不应把已有名称覆盖成代码
    p2 = tmp / "600110.SH_1d_b.csv"
    write_csv(p2, ["600110.SH,2024-01-03,10.20,10.60,10.10,10.40,900000,9300000,"
                   "10.20,1.96,0.9,1,0,qfq,test"])
    import_csv(db, p2)
    row2 = db.query_one("SELECT name FROM instruments WHERE symbol='600110.SH'")
    check("无名称列不覆盖已有名称", row2["name"] == "诸德股份", row2["name"])
    db.close()


def test_import_real_file():
    section("导入真实下载文件（若存在）")
    real = ROOT / "data" / "csv" / "600110.SH_1d.csv"
    if not real.exists():
        print("  [skip] 未找到真实 CSV，跳过")
        return
    db = make_db()
    res = import_csv(db, real)
    check("真实 CSV 导入成功", res.ok, str(res.errors[:2]))
    check("行数 > 500", res.rows_ok > 500, f"{res.rows_ok}")
    svc = TradingService(db)
    sid = svc.create_session("600110.SH", initial_cash=100000)
    st = svc.state()
    # v0.1.9：起点前至少保留 warmup 根历史（默认 60），不再从数据第一根开始
    expect = svc.load_bars("600110.SH")[60].date
    check("真实数据可开会话（起点前保留 60 根历史）",
          st is not None and st.cursor_index == 60 and st.cursor_date == expect,
          st.cursor_date if st else "")
    db.close()


def main():
    tests = [test_rules, test_matcher, test_import, test_session_flow, test_gate,
             test_random_session, test_export, test_signals, test_holding_days,
             test_downloader, test_index_and_summary, test_win_rate_stats,
             test_import_valuation, test_import_real_file]
    for t in tests:
        try:
            t()
        except Exception:
            FAIL.append((t.__name__, "异常"))
            print(f"  [ERROR] {t.__name__}")
            traceback.print_exc()

    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for name, detail in FAIL:
        print(f"  [FAIL] {name}: {detail}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
