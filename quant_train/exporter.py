"""导出：决策记录 / 交易记录 / 每日复盘 / 整局训练报告

统一使用 UTF-8 with BOM（utf-8-sig），Excel 双击直接不乱码。
决策导出会带出当天的复盘内容（走势/机会/性质/关注/打分）。
"""
from __future__ import annotations

import csv
import json
import re
from datetime import datetime
from pathlib import Path

from . import config
from .db import Database

DECISION_HEADER = [
    "日期", "方向", "市场趋势", "技术面", "基本面", "适合入场", "风险", "预期周期",
    "买入理由", "卖出理由", "止损价", "止盈价", "按计划执行", "备注", "当日复盘",
    "快照", "创建时间",
]
TRADE_HEADER = [
    "日期", "方向", "成交价", "数量", "成交额", "佣金", "印花税", "过户费",
    "费用合计", "委托类型", "关联决策ID",
]
REVIEW_HEADER = ["日期", "今日走势", "交易机会", "操作性质", "明日关注", "打分", "是否跳过"]


def _tags(raw) -> str:
    if not raw:
        return ""
    try:
        v = json.loads(raw)
    except (TypeError, ValueError):
        return str(raw)
    if isinstance(v, list):
        return "、".join(str(x) for x in v)
    if isinstance(v, dict):
        return "；".join(f"{k}:{val}" for k, val in v.items() if val)
    return str(v)


def _write_csv(path: Path, header: list[str], rows: list[list]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return len(rows)


def _dict_value(raw, key: str) -> str:
    """从 json 字段里取一个键（复盘 q3/q4 存的是 {type: ...} / {watch: ...}）"""
    if not raw:
        return ""
    try:
        v = json.loads(raw)
    except (TypeError, ValueError):
        return str(raw)
    if isinstance(v, dict):
        return str(v.get(key) or "")
    return _tags(raw)


def format_review(r) -> str:
    """把一条复盘压成一行可读文本"""
    if r is None:
        return ""
    if r["skipped"]:
        return "（跳过未复盘）"
    parts: list[str] = []
    if r["q1_trend"]:
        parts.append(f"走势:{r['q1_trend']}")
    if r["q2_opportunity"]:
        parts.append(f"机会:{r['q2_opportunity']}")
    q3 = _dict_value(r["q3_json"], "type")
    if q3:
        parts.append(f"性质:{q3}")
    q4 = _dict_value(r["q4_json"], "watch")
    if q4:
        parts.append(f"关注:{q4}")
    if r["q5_score"]:
        parts.append(f"打分:{r['q5_score']}")
    return "；".join(parts)


def review_map(db: Database, session_id: int) -> dict[str, str]:
    """{日期: 复盘文本}，同一天多次保存取最新一条"""
    rows = db.query(
        "SELECT * FROM reviews WHERE session_id=? ORDER BY trade_date, id", (session_id,))
    out: dict[str, str] = {}
    for r in rows:
        txt = format_review(r)
        if txt:
            out[r["trade_date"]] = txt
    return out


def session_export_dir(db: Database, session_id: int,
                       root: str | Path | None = None) -> Path:
    """导出目录：{根目录}/{代码_名称}/{当日日期}/，按标的与当前交易日分文件夹"""
    root = Path(root) if root else config.EXPORT_DIR
    row = db.query_one("SELECT symbol, cursor_date FROM sessions WHERE id=?", (session_id,))
    if row is None:
        d = root / f"session{session_id}"
    else:
        name_row = db.query_one("SELECT name FROM instruments WHERE symbol=?",
                                (row["symbol"],))
        name = (name_row["name"] or "").strip() if name_row else ""
        if name == row["symbol"]:
            name = ""
        folder = f"{row['symbol']}_{name}" if name else row["symbol"]
        folder = re.sub(r'[\\/:*?"<>|]', "_", folder)
        d = root / folder / (row["cursor_date"] or "未定日期")
    d.mkdir(parents=True, exist_ok=True)
    return d


def export_decisions(db: Database, session_id: int, path: str | Path) -> int:
    rows = db.query(
        "SELECT * FROM decisions WHERE session_id=? ORDER BY trade_date, id", (session_id,))
    reviews = review_map(db, session_id)
    data = []
    for r in rows:
        data.append([
            r["trade_date"], r["direction"] or "", r["trend"] or "", r["tech"] or "",
            r["fundamental"] or "", r["entry_ok"] or "", r["risk"] or "",
            r["horizon"] or "", _tags(r["buy_tags"]), _tags(r["sell_tags"]),
            f"{r['stop_price']:.2f}" if r["stop_price"] else "",
            f"{r['take_price']:.2f}" if r["take_price"] else "",
            "是" if r["is_planned"] else ("否" if r["is_planned"] is not None else ""),
            r["note"] or "", reviews.get(r["trade_date"], ""),
            r["snapshot_json"] or "", r["created_at"] or "",
        ])
    return _write_csv(Path(path), DECISION_HEADER, data)


def _decision_lines(r, rev_map: dict[str, str], sep: str) -> list[str]:
    """单条决策的可读文本块（决策 TXT 与操作记录 TXT 共用）"""
    side = {"buy": "买入", "sell": "卖出", "observe": "观察"}.get(r["direction"] or "", "—")
    meta = [r["trend"] or "—"]
    if r["tech"]:
        meta.append(f"技术面 {r['tech']}")
    if r["risk"]:
        meta.append(f"风险 {r['risk']}")
    if r["horizon"]:
        meta.append(f"周期 {r['horizon']}")
    meta.append("按计划" if r["is_planned"] else "计划外")
    out = ["", f"{r['trade_date']}　{side}　" + " · ".join(meta)]

    buy_tags = _tags(r["buy_tags"])
    sell_tags = _tags(r["sell_tags"])
    if buy_tags:
        out.append(f"  买入依据：{buy_tags}")
    if sell_tags:
        out.append(f"  卖出依据：{sell_tags}")
    stop = f"{r['stop_price']:.2f}" if r["stop_price"] else "—"
    take = f"{r['take_price']:.2f}" if r["take_price"] else "—"
    out.append(f"  止损 {stop}　止盈 {take}")
    if r["note"]:
        out.append(f"  备注：{r['note']}")

    snap = r["snapshot_json"]
    if snap:
        try:
            s = json.loads(snap)
        except (TypeError, ValueError):
            s = None
        if isinstance(s, dict) and "dif" in s:
            cross = {"golden": "金叉", "dead": "死叉"}.get(s.get("cross", ""), "")
            cross_txt = ""
            if cross:
                days = s.get("cross_days")
                cross_txt = f"　{cross}（{days} 根前）" if days else f"　{cross}（当日）"
            zone = {"above": "零轴上方", "near": "零轴附近",
                    "below": "零轴下方"}.get(s.get("zone", ""), "")
            out.append(f"  MACD：DIF {s.get('dif', 0):+.4f}　DEA {s.get('dea', 0):+.4f}　"
                       f"柱 {s.get('hist', 0):+.4f}　{zone}{cross_txt}")
        if isinstance(s, dict) and s.get("order_price"):
            out.append(f"  下单快照：{s.get('order_date', '')} "
                       f"价格 {s['order_price']:.2f}")
    rv = rev_map.get(r["trade_date"])
    if rv:
        out.append(f"  当日复盘：{rv}")
    out.append(sep)
    return out


def export_decisions_txt(db: Database, session_id: int, path: str | Path) -> int:
    """把决策导出为可读的纯文本（UTF-8 BOM，记事本/vscode 直接看）

    每条决策下方带出当天的复盘；文末另列完整复盘清单（含没有下单的日期）。
    """
    row = db.query_one(
        "SELECT symbol, adjust, start_date, end_date, cursor_date FROM sessions WHERE id=?",
        (session_id,))
    symbol = row["symbol"] if row else f"session#{session_id}"
    name_row = (db.query_one("SELECT name FROM instruments WHERE symbol=?", (row["symbol"],))
                if row else None)
    name = (name_row["name"] or "").strip() if name_row else ""
    if name and name != symbol:
        symbol = f"{symbol} {name}"
    decisions = db.query(
        "SELECT * FROM decisions WHERE session_id=? ORDER BY trade_date, id", (session_id,))
    reviews = review_map(db, session_id)

    sep = "-" * 50
    out: list[str] = [
        f"决策记录 · {symbol}",
        f"导出时间：{datetime.now():%Y-%m-%d %H:%M:%S}　　共 {len(decisions)} 条",
    ]
    if row:
        out.append(f"训练区间：{row['start_date']} ~ {row['end_date']}　　"
                   f"当前日期：{row['cursor_date']}　　复权：{row['adjust']}")
    out.append("=" * 50)

    if not decisions:
        out.append("（暂无决策记录）")

    for r in decisions:
        out.extend(_decision_lines(r, reviews, sep))

    # ---- 完整复盘清单（包含没有下单的日期）----
    if reviews:
        out.append("")
        out.append("每日复盘汇总")
        out.append("=" * 50)
        for d in sorted(reviews):
            out.append(f"{d}　{reviews[d]}")
        out.append("=" * 50)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="" 关闭换行符转换，避免 Windows 上 \r\n 被二次转义成 \r\r\n
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write("\r\n".join(out) + "\r\n")
    return len(decisions)


def export_trades(db: Database, session_id: int, path: str | Path) -> int:
    rows = db.query(
        """SELECT f.*, o.order_type, o.decision_id
           FROM fills f LEFT JOIN orders o ON o.id = f.order_id
           WHERE f.session_id=? ORDER BY f.trade_date, f.id""", (session_id,))
    data = []
    for r in rows:
        fee = (r["commission"] or 0) + (r["stamp_tax"] or 0) + (r["transfer_fee"] or 0)
        data.append([
            r["trade_date"], "买入" if r["side"] == "buy" else "卖出",
            f"{r['price']:.2f}", r["qty"], f"{r['gross']:.2f}",
            f"{r['commission']:.2f}", f"{r['stamp_tax']:.2f}", f"{r['transfer_fee']:.2f}",
            f"{fee:.2f}", r["order_type"] or "", r["decision_id"] or "",
        ])
    return _write_csv(Path(path), TRADE_HEADER, data)


def export_reviews(db: Database, session_id: int, path: str | Path) -> int:
    rows = db.query(
        "SELECT * FROM reviews WHERE session_id=? ORDER BY trade_date, id", (session_id,))
    data = []
    for r in rows:
        data.append([
            r["trade_date"], r["q1_trend"] or "", r["q2_opportunity"] or "",
            _tags(r["q3_json"]), _tags(r["q4_json"]), r["q5_score"],
            "是" if r["skipped"] else "否",
        ])
    return _write_csv(Path(path), REVIEW_HEADER, data)


def _md_table(header: list[str], rows: list[list]) -> str:
    if not rows:
        return "_（无记录）_"
    out = ["| " + " | ".join(header) + " |",
           "|" + "|".join(["---"] * len(header)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def export_session_report(db: Database, session_id: int, stats: dict,
                          path: str | Path) -> Path:
    """整局训练报告（Markdown）"""
    row = db.query_one("SELECT * FROM sessions WHERE id=?", (session_id,))
    if row is None:
        raise ValueError(f"会话 {session_id} 不存在")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    decisions = db.query(
        "SELECT * FROM decisions WHERE session_id=? ORDER BY trade_date, id", (session_id,))
    rev_map = review_map(db, session_id)
    dec_rows = [[r["trade_date"], r["direction"] or "", r["trend"] or "", r["tech"] or "",
                 r["fundamental"] or "", r["entry_ok"] or "", r["risk"] or "",
                 r["horizon"] or "", _tags(r["buy_tags"]), r["note"] or "",
                 rev_map.get(r["trade_date"], "")]
                for r in decisions]

    fills = db.query(
        """SELECT f.*, o.order_type FROM fills f LEFT JOIN orders o ON o.id=f.order_id
           WHERE f.session_id=? ORDER BY f.trade_date, f.id""", (session_id,))
    trade_rows = [[f["trade_date"], "买入" if f["side"] == "buy" else "卖出",
                   f"{f['price']:.2f}", f["qty"], f"{f['gross']:.2f}",
                   f"{(f['commission']+f['stamp_tax']+f['transfer_fee']):.2f}",
                   f["order_type"] or ""] for f in fills]

    reviews = db.query("SELECT * FROM reviews WHERE session_id=? ORDER BY trade_date",
                       (session_id,))
    rev_rows = [[r["trade_date"], r["q1_trend"] or "", r["q2_opportunity"] or "",
                 _tags(r["q3_json"]), _tags(r["q4_json"]), r["q5_score"]] for r in reviews]

    pf = stats.get("profit_factor", 0)
    name_row = db.query_one("SELECT name FROM instruments WHERE symbol=?", (row["symbol"],))
    stock_name = (name_row["name"] or "").strip() if name_row else ""
    if stock_name == row["symbol"]:
        stock_name = ""
    display = f"{row['symbol']} {stock_name}".strip()
    lines = [
        f"# 训练报告 · {display}",
        "",
        f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 会话编号：#{session_id}　名称：{row['name'] or ''}",
        f"- 复权方式：{row['adjust']}　成交模型：{row['fill_model']}",
        f"- 训练区间：{row['start_date']} ~ {row['end_date']}",
        f"- 当前日期：{row['cursor_date']}",
        f"- 起始K线数（warmup）：{row['warmup']} 根",
        f"- 初始资金：{row['initial_cash']:,.2f}",
        "",
        "## 1. 业绩统计",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 总资产 | {stats.get('equity', 0):,.2f} |",
        f"| 收益率 | {stats.get('return_pct', 0):+.2f}% |",
        f"| 胜率 | {stats.get('win_rate', 0):.2f}%（{stats.get('wins', 0)} 胜 / {stats.get('losses', 0)} 负） |",
        f"| 完成交易 | {stats.get('trades', 0)} 笔 |",
        f"| 盈亏比 | {'∞' if pf == float('inf') else f'{pf:.2f}'} |",
        f"| 已实现盈亏 | {stats.get('realized', 0):+,.2f} |",
        f"| 最大回撤 | {stats.get('max_drawdown', 0):.2f}% |",
        f"| 已推进天数 | {stats.get('days', 0)} |",
        "",
        "## 2. 交易决策记录",
        "",
        _md_table(["日期", "方向", "趋势", "技术面", "基本面", "适合入场", "风险",
                   "预期周期", "买入理由", "备注", "当日复盘"], dec_rows),
        "",
        "## 3. 成交明细",
        "",
        _md_table(["日期", "方向", "成交价", "数量", "成交额", "费用", "类型"], trade_rows),
        "",
        "## 4. 每日复盘",
        "",
        _md_table(["日期", "走势", "机会", "操作性质", "明日关注", "打分"], rev_rows),
        "",
        "---",
        "",
        "> 成交模型说明：`close` = 当日收盘价成交；`next_open` = 次日开盘价成交；"
        "`limit` = 限价挂单成交。",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def export_operations_txt(db: Database, session_id: int, stats: dict,
                          path: str | Path) -> Path:
    """一局训练的全部操作记录（概览 + 决策含复盘 + 成交 + 复盘汇总）

    日常只需要这一个导出：决策日志和复盘内容都在里面。
    """
    row = db.query_one("SELECT * FROM sessions WHERE id=?", (session_id,))
    if row is None:
        raise ValueError(f"会话 {session_id} 不存在")
    name_row = db.query_one("SELECT name FROM instruments WHERE symbol=?", (row["symbol"],))
    stock_name = (name_row["name"] or "").strip() if name_row else ""
    if stock_name == row["symbol"]:
        stock_name = ""
    display = f"{row['symbol']} {stock_name}".strip()

    decisions = db.query(
        "SELECT * FROM decisions WHERE session_id=? ORDER BY trade_date, id", (session_id,))
    fills = db.query(
        """SELECT f.*, o.order_type FROM fills f LEFT JOIN orders o ON o.id=f.order_id
           WHERE f.session_id=? ORDER BY f.trade_date, f.id""", (session_id,))
    rev_map = review_map(db, session_id)

    big = "=" * 60
    sub = "-" * 60
    pf = stats.get("profit_factor", 0)
    out: list[str] = [
        f"交易训练操作记录 · {display}",
        f"导出时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"会话编号：#{session_id}　名称：{row['name'] or ''}",
        f"训练区间：{row['start_date']} ~ {row['end_date']}　当前日期：{row['cursor_date']}",
        f"复权：{row['adjust']}　成交模型：{row['fill_model']}　"
        f"初始资金：{row['initial_cash']:,.2f}",
        "",
        "【业绩概览】",
        f"总资产 {stats.get('equity', 0):,.2f}　收益率 {stats.get('return_pct', 0):+.2f}%　"
        f"胜率 {stats.get('win_rate', 0):.1f}%"
        f"（{stats.get('wins', 0)}胜 / {stats.get('losses', 0)}负）",
        f"完成交易 {stats.get('trades', 0)} 笔　"
        f"盈亏比 {'∞' if pf == float('inf') else f'{pf:.2f}'}　"
        f"已实现盈亏 {stats.get('realized', 0):+,.2f}　"
        f"最大回撤 {stats.get('max_drawdown', 0):.2f}%",
        big,
        "",
        "一、交易决策（含当日复盘）",
        sub,
    ]
    if not decisions:
        out.append("（暂无决策记录）")
    for r in decisions:
        out.extend(_decision_lines(r, rev_map, sub))

    out += ["", big, "", "二、成交明细", sub,
            "日期 | 方向 | 成交价 | 数量 | 成交额 | 费用 | 类型"]
    for f in fills:
        fee = (f["commission"] or 0) + (f["stamp_tax"] or 0) + (f["transfer_fee"] or 0)
        out.append(f"{f['trade_date']} | {'买入' if f['side'] == 'buy' else '卖出'} | "
                   f"{f['price']:.2f} | {f['qty']:,} | {f['gross']:,.2f} | {fee:,.2f} | "
                   f"{'限价' if f['order_type'] == 'limit' else '市价'}")
    if not fills:
        out.append("（暂无成交）")

    out += ["", big, "", "三、每日复盘", sub]
    if rev_map:
        for d in sorted(rev_map):
            out.append(f"{d}　{rev_map[d]}")
    else:
        out.append("（暂无复盘）")

    out += ["", big, "",
            "说明：决策在每次下单时自动记录；复盘在底部「每日复盘」保存，"
            "进入新交易日后表单会自动归位为「没有机会 / 无操作」。"]

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write("\r\n".join(out) + "\r\n")
    return path


def export_all(db: Database, session_id: int, outdir: str | Path, stats: dict) -> list[Path]:
    """全部导出到「{outdir}/{代码_名称}/{当日日期}/」子文件夹"""
    outdir = session_export_dir(db, session_id, outdir)
    row = db.query_one("SELECT symbol, start_date FROM sessions WHERE id=?", (session_id,))
    tag = f"{row['symbol']}_{row['start_date']}_s{session_id}" if row else f"s{session_id}"
    name_row = (db.query_one("SELECT name FROM instruments WHERE symbol=?", (row["symbol"],))
                if row else None)
    nm = (name_row["name"] or "").strip() if name_row else ""
    if row and nm and nm != row["symbol"]:
        tag = f"{row['symbol']}_{nm}_{row['start_date']}_s{session_id}"

    p_dec = outdir / f"{tag}_决策.csv"
    p_txt = outdir / f"{tag}_决策.txt"
    p_trd = outdir / f"{tag}_成交.csv"
    p_rev = outdir / f"{tag}_复盘.csv"
    p_rep = outdir / f"{tag}_报告.md"
    export_decisions(db, session_id, p_dec)
    export_decisions_txt(db, session_id, p_txt)
    export_trades(db, session_id, p_trd)
    export_reviews(db, session_id, p_rev)
    export_session_report(db, session_id, stats, p_rep)
    return [p_dec, p_txt, p_trd, p_rev, p_rep]
