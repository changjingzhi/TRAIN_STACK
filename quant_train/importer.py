"""CSV 导入：自动识别表头 -> 13 条校验 -> 事务合并 -> 写导入批次

支持格式
- 标准日线：symbol,date,open,high,low,close,volume[,amount,preclose,pct_chg,...]
- 原软件格式：timestamp,open,high,low,close,volume,close_time（自动识别，symbol 由文件名推断）
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .db import Database
from .domain.rules import board_of, limit_pct_of, round_price

HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "symbol": ("symbol", "code", "ticker", "代码", "股票代码", "证券代码"),
    "date": ("date", "日期", "交易日期", "时间", "timestamp", "trade_date", "datetime"),
    "open": ("open", "开盘", "开盘价"),
    "high": ("high", "最高", "最高价"),
    "low": ("low", "最低", "最低价"),
    "close": ("close", "收盘", "收盘价"),
    "volume": ("volume", "vol", "成交量"),
    "amount": ("amount", "成交额", "成交金额", "成交额(元)"),
    "preclose": ("preclose", "pre_close", "前收盘", "前收", "昨收"),
    "pct_chg": ("pct_chg", "pctchg", "涨跌幅", "涨跌幅(%)", "涨跌幅%"),
    "turnover": ("turnover", "换手率", "换手率(%)"),
    "tradestatus": ("tradestatus", "trade_status", "交易状态", "停牌"),
    "is_st": ("is_st", "isst", "是否st"),
    "adjust": ("adjust", "复权", "复权方式"),
    "source": ("source", "数据源"),
    "name": ("name", "名称", "股票名称", "code_name", "证券名称"),
    "pe_ttm": ("pe_ttm", "pettm", "市盈率", "市盈率ttm", "pe"),
    "pb_mrq": ("pb_mrq", "pbmrq", "市净率", "pb"),
    "close_time": ("close_time",),
}

REQUIRED = ("date", "open", "high", "low", "close", "volume")
NUMERIC = ("open", "high", "low", "close", "volume", "amount", "preclose",
           "pct_chg", "turnover", "pe_ttm", "pb_mrq")

CN_NAME = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class ImportResult:
    ok: bool
    symbol: str = ""
    adjust: str = "qfq"
    rows_total: int = 0
    rows_ok: int = 0
    rows_skipped: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    date_min: str = ""
    date_max: str = ""
    batch_id: int | None = None
    header_map: dict[str, str] = field(default_factory=dict)

    def summary(self) -> str:
        head = f"{self.symbol} [{self.adjust}] 共 {self.rows_total} 行，成功 {self.rows_ok}，跳过 {self.rows_skipped}"
        rng = f"（{self.date_min} ~ {self.date_max}）" if self.date_min else ""
        return head + rng


# ------------------------------------------------------------------ 解析辅助

def _norm(s: str) -> str:
    return s.strip().lstrip("\ufeff").lower().replace(" ", "").replace("_", "")


def map_headers(fieldnames: Iterable[str]) -> dict[str, str]:
    """返回 {标准字段: 原始表头}"""
    result: dict[str, str] = {}
    normed = {_norm(h): h for h in fieldnames if h}
    for canon, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            key = _norm(alias)
            if key in normed:
                result[canon] = normed[key]
                break
    return result


def parse_date(raw: str) -> str:
    """归一化为 YYYY-MM-DD，支持 20240102 / 2024-01-02 / Unix 秒"""
    s = (raw or "").strip().strip('"')
    if not s:
        raise ValueError("日期为空")
    if re.fullmatch(r"\d{10}|\d{13}", s):
        ts = int(s) / (1000 if len(s) == 13 else 1)
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    digits = re.sub(r"\D", "", s)
    if len(digits) >= 8:
        return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    raise ValueError(f"无法解析日期：{raw}")


def _f(raw: str, default: float | None = None) -> float | None:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        v = float(str(raw).replace(",", ""))
    except ValueError:
        return default
    return None if (math.isnan(v) or math.isinf(v)) else v


def _guess_symbol(path: Path, mapped: dict[str, str], rows: list[dict]) -> str:
    if "symbol" in mapped:
        v = (rows[0].get(mapped["symbol"]) or "").strip()
        if v:
            return v
    stem = path.stem
    m = re.search(r"(\d{6})\.?(SH|SZ|BJ)?", stem, re.IGNORECASE)
    if m:
        code, mkt = m.group(1), (m.group(2) or "").upper()
        if not mkt:
            mkt = "SH" if code.startswith(("6", "9")) else ("BJ" if code.startswith(("4", "8")) else "SZ")
        return f"{code}.{mkt}"
    return stem


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ 主流程

def import_csv(db: Database, path: str | Path, *, default_adjust: str | None = None,
               allow_warnings: bool = True) -> ImportResult:
    path = Path(path)
    res = ImportResult(ok=False)

    if not path.exists():
        res.errors.append(f"文件不存在：{path}")
        return res

    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        res.errors.append("无法解码文件（尝试 utf-8 / gbk 均失败）")
        return res

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        res.errors.append("文件为空或缺少表头")
        return res

    mapped = map_headers(reader.fieldnames)
    res.header_map = mapped
    missing = [k for k in REQUIRED if k not in mapped]
    if missing:
        res.errors.append(f"缺少必需列：{', '.join(missing)}；已识别：{list(mapped)}")
        return res

    rows = list(reader)
    res.rows_total = len(rows)
    if not rows:
        res.errors.append("没有数据行")
        return res

    symbol = _guess_symbol(path, mapped, rows)
    res.symbol = symbol

    adjust = default_adjust or "none"
    if "adjust" in mapped:
        adjust = (rows[0].get(mapped["adjust"]) or adjust).strip().lower() or adjust
    if adjust not in ("qfq", "hfq", "none"):
        adjust = "qfq"
    res.adjust = adjust

    # ---------------- 逐行解析 ----------------
    parsed: dict[str, dict] = {}
    for idx, row in enumerate(rows, start=2):
        try:
            date = parse_date(row.get(mapped["date"], ""))
        except ValueError as exc:
            res.errors.append(f"第 {idx} 行：{exc}")
            continue

        o = _f(row.get(mapped["open"]))
        h = _f(row.get(mapped["high"]))
        l = _f(row.get(mapped["low"]))
        c = _f(row.get(mapped["close"]))
        v = _f(row.get(mapped["volume"]), 0.0)

        if None in (o, h, l, c):
            res.errors.append(f"第 {idx} 行：OHLC 存在空值或非法数字")
            continue
        if min(o, h, l, c) <= 0:
            res.errors.append(f"第 {idx} 行：价格必须为正数")
            continue
        if not (l <= min(o, c) + 1e-9 and max(o, c) <= h + 1e-9):
            res.errors.append(f"第 {idx} 行：OHLC 关系非法 O={o} H={h} L={l} C={c}")
            continue
        if v is not None and v < 0:
            res.errors.append(f"第 {idx} 行：成交量为负")
            continue

        rec = {
            "symbol": symbol,
            "date": date,
            "open": float(o), "high": float(h), "low": float(l), "close": float(c),
            "volume": float(v or 0.0),
            "amount": _f(row.get(mapped["amount"])) if "amount" in mapped else None,
            "preclose": _f(row.get(mapped["preclose"])) if "preclose" in mapped else None,
            "pct_chg": _f(row.get(mapped["pct_chg"])) if "pct_chg" in mapped else None,
            "turnover": _f(row.get(mapped["turnover"])) if "turnover" in mapped else None,
            "tradestatus": 1,
            "is_st": 0,
            "pe_ttm": _f(row.get(mapped["pe_ttm"])) if "pe_ttm" in mapped else None,
            "pb_mrq": _f(row.get(mapped["pb_mrq"])) if "pb_mrq" in mapped else None,
            "name": (row.get(mapped["name"]) or "").strip() if "name" in mapped else "",
            "source": (row.get(mapped["source"]) if "source" in mapped else path.suffix.lstrip(".")) or "csv",
        }
        if "tradestatus" in mapped:
            tv = (row.get(mapped["tradestatus"]) or "1").strip()
            rec["tradestatus"] = 0 if tv in ("0", "停牌", "false", "False") else 1
        if "is_st" in mapped:
            sv = (row.get(mapped["is_st"]) or "0").strip().lower()
            rec["is_st"] = 1 if sv in ("1", "true", "是", "st") else 0

        if date in parsed:
            res.rows_skipped += 1
            res.warnings.append(f"日期重复 {date}，保留最后一条")
        parsed[date] = rec

    if not parsed:
        res.errors.append("没有任何有效行")
        return res

    # ---------------- 排序 + 派生字段 ----------------
    ordered = sorted(parsed.values(), key=lambda r: r["date"])
    limit_pct = limit_pct_of(symbol, bool(ordered[0].get("is_st")))

    prev_close = None
    for rec in ordered:
        if rec["preclose"] is None and prev_close is not None:
            rec["preclose"] = prev_close
        if rec["pct_chg"] is None and rec["preclose"]:
            rec["pct_chg"] = round((rec["close"] / rec["preclose"] - 1) * 100, 3)
        # 价格跳变检查
        if rec["pct_chg"] is not None and abs(rec["pct_chg"]) > limit_pct * 100 + 0.5:
            res.warnings.append(
                f"{rec['date']} 涨跌幅 {rec['pct_chg']:.2f}% 超过板块限幅 {limit_pct*100:.0f}%，"
                f"疑似复权切换或数据错误")
        prev_close = rec["close"]

    # 连续一字（疑似停牌/数据填充）
    flat_run = 0
    for rec in ordered:
        if rec["high"] == rec["low"] == rec["close"] and (rec["volume"] or 0) == 0:
            flat_run += 1
            if flat_run == 3:
                res.warnings.append(f"{rec['date']} 起连续 3 日无波动且零量，疑似停牌或缺失补值")
        else:
            flat_run = 0

    # 覆盖率
    if len(ordered) >= 2:
        d0 = datetime.strptime(ordered[0]["date"], "%Y-%m-%d")
        d1 = datetime.strptime(ordered[-1]["date"], "%Y-%m-%d")
        span_days = (d1 - d0).days + 1
        workdays = sum(1 for i in range(span_days)
                       if (d0 + timedelta(days=i)).weekday() < 5)
        if workdays and len(ordered) / workdays < 0.95:
            res.warnings.append(
                f"数据覆盖率 {len(ordered)}/{workdays} = {len(ordered)/workdays*100:.1f}%，可能缺交易日")

    # ---------------- 复权一致性（硬校验） ----------------
    exist_adjust = db.query_one(
        "SELECT DISTINCT adjust FROM bars WHERE symbol = ?", (symbol,))
    if exist_adjust is not None:
        existing = {r["adjust"] for r in db.query(
            "SELECT DISTINCT adjust FROM bars WHERE symbol = ?", (symbol,))}
        if existing and adjust not in existing:
            res.errors.append(
                f"复权方式冲突：库中已有 {sorted(existing)}，本次为 {adjust}。"
                f"同一标的不允许混合复权价，请先清理或改用一致的数据。")
            return res

    if res.errors and not allow_warnings:
        return res

    # ---------------- 事务写入 ----------------
    now = datetime.now().isoformat(timespec="seconds")
    board = board_of(symbol, bool(ordered[0].get("is_st")))
    display_name = next((r["name"] for r in ordered if r.get("name")), "") or symbol
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO instruments(symbol, name, market, board, limit_pct, lot, is_st, updated_at)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(symbol) DO UPDATE SET
                 name=CASE WHEN excluded.name <> excluded.symbol THEN excluded.name
                           ELSE instruments.name END,
                 board=excluded.board,
                 limit_pct=excluded.limit_pct, is_st=excluded.is_st,
                 updated_at=excluded.updated_at""",
            (symbol, display_name, symbol.split(".")[-1].lower(), board, limit_pct, 100,
             int(ordered[0].get("is_st", 0)), now))

        inserted = 0
        for rec in ordered:
            existed = conn.execute(
                "SELECT 1 FROM bars WHERE symbol=? AND date=? AND adjust=?",
                (symbol, rec["date"], adjust)).fetchone()
            conn.execute(
                """INSERT INTO bars(symbol, date, open, high, low, close, volume, amount,
                                    preclose, pct_chg, turnover, tradestatus, is_st,
                                    pe_ttm, pb_mrq, adjust, source)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(symbol, date, adjust) DO UPDATE SET
                     open=excluded.open, high=excluded.high, low=excluded.low,
                     close=excluded.close, volume=excluded.volume, amount=excluded.amount,
                     preclose=excluded.preclose, pct_chg=excluded.pct_chg,
                     turnover=excluded.turnover, tradestatus=excluded.tradestatus,
                     is_st=excluded.is_st, pe_ttm=excluded.pe_ttm, pb_mrq=excluded.pb_mrq,
                     source=excluded.source""",
                (symbol, rec["date"], rec["open"], rec["high"], rec["low"], rec["close"],
                 rec["volume"], rec["amount"], rec["preclose"], rec["pct_chg"],
                 rec["turnover"], rec["tradestatus"], rec["is_st"],
                 rec.get("pe_ttm"), rec.get("pb_mrq"), adjust, rec["source"]))
            if not existed:
                inserted += 1

        report = {
            "warnings": res.warnings[:200],
            "errors": res.errors[:200],
            "header_map": mapped,
            "inserted_new": inserted,
        }
        res.batch_id = conn.execute(
            """INSERT INTO import_batches(path, sha256, symbol, rows_total, rows_ok, rows_warn,
                                          rows_err, report_json, started_at, finished_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (str(path), file_sha256(path), symbol, res.rows_total, len(ordered),
             len(res.warnings), len(res.errors),
             json.dumps(report, ensure_ascii=False), now, now)).lastrowid

    res.ok = len(ordered) > 0
    res.rows_ok = len(ordered)
    res.date_min = ordered[0]["date"]
    res.date_max = ordered[-1]["date"]
    return res


def import_folder(db: Database, folder: str | Path, *, default_adjust: str | None = None
                  ) -> list[ImportResult]:
    folder = Path(folder)
    out: list[ImportResult] = []
    for p in sorted(folder.glob("*.csv")):
        out.append(import_csv(db, p, default_adjust=default_adjust))
    return out


# ------------------------------------------------------------------ 导出兼容

def export_legacy(db: Database, symbol: str, adjust: str, out_path: str | Path) -> int:
    """导出为原软件兼容格式：timestamp,open,high,low,close,volume,close_time"""
    rows = db.query(
        "SELECT * FROM bars WHERE symbol=? AND adjust=? ORDER BY date", (symbol, adjust))
    n = 0
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume", "close_time"])
        for r in rows:
            ts = int(datetime.strptime(r["date"], "%Y-%m-%d")
                     .replace(tzinfo=timezone.utc).timestamp())
            w.writerow([ts, r["open"], r["high"], r["low"], r["close"], r["volume"], ts + 86399])
            n += 1
    return n
