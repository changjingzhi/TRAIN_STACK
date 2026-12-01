#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A 股日线下载器 —— 为 TRAIN_STACK 训练台生成可直接导入的 CSV

数据源：baostock（免费、无需 token）

输出与训练台 `quant_train/importer.py` 完全对齐：
    文件名  {code}.{MKT}_1d.csv     例：600110.SH_1d.csv
    表头    symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,
            turnover,tradestatus,is_st,adjust,source,name,pe_ttm,pb_mrq
    编码    UTF-8 BOM（Excel 可直接打开）

功能
  · 三种选股模式：--symbols / --file / --universe（全市场）
  · --list-only 只导出全市场列表，编辑后再用 --file 下载（推荐）
  · --incremental 增量：从已有 CSV 最后日期继续，绝不重复下载
  · Ctrl+C 断点续传（进度存 <outdir>/.progress.json）
  · 网络重试（baostock 出错时只返回空、不抛异常，故空结果也判为失败）
  · 每 30 只自动重新登录，规避风控

常用示例
    # 1) 导出全市场列表（编辑后供 -f 使用）
    python download.py --list-only --end 2025-09-30

    # 2) 全市场前 500 只、排除 ST、8 年日线、带回估值字段
    python download.py --universe --exclude-st --max-count 500 \\
        --start 2018-01-01 --end 2025-09-30 --with-valuation

    # 3) 按本文列表下载（可中断，重跑自动续传）
    python download.py -f universe.csv --start 2018-01-01 --end 2025-09-30

    # 4) 以后补数据（每天/每周跑一次）
    python download.py -f universe.csv --incremental

    # 5) 校验已下载的 CSV
    python download.py --verify -f universe.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------- pandas 2.x 兼容
# baostock 内部会调用 DataFrame.append（pandas 2 已移除），不补丁会报
# "'DataFrame' object has no attribute 'append'"。必须在 import baostock 前生效。
try:
    import pandas as pd

    if not hasattr(pd.DataFrame, "append"):
        def _df_append(self, other, ignore_index=False, verify_integrity=False, sort=False):
            return pd.concat([self, other], ignore_index=ignore_index, sort=sort)

        pd.DataFrame.append = _df_append
except Exception:  # pragma: no cover
    pass

# ------------------------------------------------------------------ 常量

MAX_RETRY = 3            # 单次请求最大重试次数
RETRY_DELAY = 2.0        # 重试间隔（秒）
BATCH_RELOGIN = 30       # 每 N 只重新登录一次（规避风控）
BATCH_SLEEP = 5.0        # 重新登录前等待（秒）

# 沪深京 A 股个股（排除指数、基金、债券）
BOARD_PATTERNS = {
    "main": r"^(sh\.60|sz\.00)",     # 沪深主板 / 中小板
    "gem": r"^sz\.30",               # 创业板
    "star": r"^sh\.68",              # 科创板
    "bse": r"^(bj\.8|bj\.4)",        # 北交所
}

BASE_FIELDS = ("date,code,open,high,low,close,preclose,volume,amount,"
               "adjustflag,turn,tradestatus,pctChg,isST")
VALUATION_FIELDS = "peTTM,pbMRQ"

ADJUST_MAP = {"qfq": "2", "hfq": "1", "none": "3"}   # 前复权/后复权/不复权

OUT_HEADER = ["symbol", "date", "open", "high", "low", "close", "volume", "amount",
              "preclose", "pct_chg", "turnover", "tradestatus", "is_st",
              "adjust", "source", "name", "pe_ttm", "pb_mrq"]

log = logging.getLogger("dl")


# ------------------------------------------------------------------ 工具

def setup_logging(outdir: Path, quiet: bool = False) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    fh = logging.FileHandler(outdir / "download.log", encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    _ensure_console_can_print_cn()
    if not quiet:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)


def _ensure_console_can_print_cn() -> None:
    """控制台编码无法表示中文时（ascii / cp1252），改用 utf-8 输出以免崩溃；
    GBK / UTF-8 控制台保持原样（避免 PowerShell 下中文变乱码）"""
    for stream in (sys.stdout, sys.stderr):
        try:
            "中".encode(stream.encoding or "ascii")
        except (UnicodeEncodeError, LookupError):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def norm_symbol(raw: str) -> tuple[str, str]:
    """'600110.SH' / 'sh.600110' / '600110' -> ('600110.SH', 'sh.600110')"""
    s = raw.strip().upper().replace("_", ".")
    if "." in s:
        a, b = s.split(".", 1)
        if a in ("SH", "SZ", "BJ"):
            code, mkt = b, a
        else:
            code, mkt = a, b
    else:
        code = s
        mkt = "SH" if code.startswith(("6", "9")) else ("BJ" if code.startswith(("4", "8")) else "SZ")
    mkt = mkt if mkt in ("SH", "SZ", "BJ") else ("SH" if code.startswith("6") else "SZ")
    return f"{code}.{mkt}", f"{mkt.lower()}.{code}"


def out_path_for(symbol: str, adjust: str, outdir: Path) -> Path:
    """qfq -> 600110.SH_1d.csv；hfq -> 600110.SH_1d_hfq.csv"""
    code, mkt = symbol.split(".")
    suffix = "" if adjust == "qfq" else f"_{adjust}"
    return outdir / f"{code}.{mkt}_1d{suffix}.csv"


def read_existing(path: Path) -> dict[str, dict]:
    """读已有 CSV，返回 {date: row_dict}；兼容列数不足的旧文件"""
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except Exception as exc:  # noqa: BLE001
        log.warning("  读取已有文件失败（%s），将全量重下载", exc)
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        d = (r.get("date") or "").strip()
        if not d:
            continue
        full = {k: (r.get(k) or "") for k in OUT_HEADER}
        out[d] = full
    return out


def atomic_write_csv(path: Path, rows: list[dict]) -> None:
    """先写临时文件再原子替换，避免中断导致文件损坏"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=OUT_HEADER, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    os.replace(tmp, path)


class RetryError(RuntimeError):
    pass


def with_retry(fn, *args, allow_empty: bool = False,
               max_retry: int = MAX_RETRY, delay: float = RETRY_DELAY, **kwargs):
    """网络重试：空结果也视为失败（baostock 出错时只返回空而不抛异常）"""
    last = None
    for attempt in range(1, max_retry + 1):
        try:
            result = fn(*args, **kwargs)
            if not allow_empty and hasattr(result, "empty") and result.empty:
                raise RetryError("返回数据为空")
            return result
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < max_retry:
                log.warning("   %s，第 %d/%d 次失败，%.0fs 后重试", exc, attempt, max_retry, delay)
                time.sleep(delay)
    raise RetryError(str(last))


# ------------------------------------------------------------------ baostock 查询包装

def _q_all_stock(bs, ref_date: str):
    rs = bs.query_all_stock(ref_date)
    if getattr(rs, "error_code", "0") != "0":
        raise RuntimeError(f"query_all_stock: {getattr(rs, 'error_msg', 'unknown')}")
    return rs.get_data()


def _q_history(bs, code: str, fields: str, start_date: str, end_date: str,
               frequency: str, adjustflag: str):
    rs = bs.query_history_k_data_plus(code, fields, start_date=start_date,
                                      end_date=end_date, frequency=frequency,
                                      adjustflag=adjustflag)
    if getattr(rs, "error_code", "0") != "0":
        raise RuntimeError(f"query_history: {getattr(rs, 'error_msg', 'unknown')}")
    return rs.get_data()


def login(bs) -> None:
    for attempt in range(1, MAX_RETRY + 1):
        try:
            lg = bs.login()
            if getattr(lg, "error_code", "0") != "0":
                raise RuntimeError(getattr(lg, "error_msg", "login failed"))
            log.info("  baostock 登录成功")
            return
        except Exception as exc:  # noqa: BLE001
            if attempt < MAX_RETRY:
                log.warning("  登录失败：%s，%d/%d 次，重试…", exc, attempt, MAX_RETRY)
                time.sleep(RETRY_DELAY)
            else:
                raise


# ------------------------------------------------------------------ 全市场列表

def fetch_universe(bs, ref_date: str, boards: list[str], exclude_st: bool,
                   max_count: int | None) -> list[tuple[str, str]]:
    """返回 [(symbol, name)]；非交易日自动向前回溯最多 15 天"""
    day = datetime.strptime(ref_date, "%Y-%m-%d")
    df = None
    for back in range(15):
        probe = (day - timedelta(days=back)).strftime("%Y-%m-%d")
        try:
            df = with_retry(_q_all_stock, bs, probe, allow_empty=False)
        except RetryError:
            log.info("   %s 无数据，向前回溯…", probe)
            continue
        if df is not None and not df.empty:
            log.info("   取到 %s 的全市场快照，共 %d 条", probe, len(df))
            break
    if df is None or df.empty:
        raise RuntimeError(
            f"从 {ref_date} 往前 15 天都取不到全市场列表。"
            f"通常是 --end 晚于 baostock 已有的数据范围，请改用最近的真实交易日")

    pattern = "|".join(BOARD_PATTERNS[b] for b in boards if b in BOARD_PATTERNS)
    if not pattern:
        raise ValueError(f"未知板块：{boards}")

    out: list[tuple[str, str]] = []
    for _, row in df.iterrows():
        code = str(row["code"])
        name = str(row.get("code_name", "") or "")
        if not re.search(pattern, code):
            continue
        if exclude_st and "ST" in name.upper():
            continue
        symbol, _ = norm_symbol(code)
        out.append((symbol, name))
    out.sort()
    if max_count:
        out = out[:max_count]
    return out


def read_symbol_file(path: Path) -> list[tuple[str, str]]:
    """每行 `代码` 或 `代码,名称`；# 开头为注释；兼容 CSV 表头 code,name"""
    items: list[tuple[str, str]] = []
    text = path.read_text(encoding="utf-8-sig")
    for ln in text.splitlines():
        line = ln.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[,;\t]", line)
        head = parts[0].strip().lower()
        if head in ("code", "symbol", "代码", "股票代码"):
            continue
        code = parts[0].strip()
        name = parts[1].strip() if len(parts) > 1 else ""
        if not code:
            continue
        items.append((norm_symbol(code)[0], name))
    return items


# ------------------------------------------------------------------ 交易日历 / 校验

def trading_days(bs, start: str, end: str) -> list[str]:
    rs = bs.query_trade_dates(start_date=start, end_date=end)
    days: list[str] = []
    while getattr(rs, "error_code", "1") == "0" and rs.next():
        d = dict(zip(rs.fields, rs.get_row_data()))
        if d.get("is_trading_day") == "1":
            days.append(d["calendar_date"])
    return days


def verify_rows(rows: list[dict], symbol: str, calendar: list[str] | None
                ) -> tuple[list[str], list[str]]:
    """缺失交易日 / OHLC 合法性 / 单日跳变"""
    problems: list[str] = []
    dates = [r["date"] for r in rows]
    if len(dates) != len(set(dates)):
        problems.append("存在重复日期")
    if not dates:
        return [], ["无数据"]

    suspended = {r["date"] for r in rows if str(r["tradestatus"]) == "0"}
    have = set(dates)
    d_lo, d_hi = dates[0], dates[-1]
    missing: list[str] = []
    if calendar:
        missing = [d for d in calendar if d_lo <= d <= d_hi
                   and d not in have and d not in suspended]

    prev = None
    for r in rows:
        try:
            o, h, l, c = (float(r["open"]), float(r["high"]),
                          float(r["low"]), float(r["close"]))
        except (TypeError, ValueError):
            problems.append(f"{r['date']} 价格无法解析")
            continue
        if min(o, h, l, c) <= 0:
            problems.append(f"{r['date']} 存在非正价格")
        if not (l <= min(o, c) + 1e-9 and max(o, c) <= h + 1e-9):
            problems.append(f"{r['date']} OHLC 关系非法")
        if prev is not None and prev > 0:
            chg = (c / prev - 1) * 100
            if abs(chg) > 31:
                problems.append(f"{r['date']} 单日涨跌 {chg:.1f}%，疑似复权切换")
        prev = c
    if len(dates) >= 2:
        d0 = datetime.strptime(d_lo, "%Y-%m-%d")
        d1 = datetime.strptime(d_hi, "%Y-%m-%d")
        span = (d1 - d0).days + 1
        wd = sum(1 for i in range(span) if (d0 + timedelta(days=i)).weekday() < 5)
        if wd and len(dates) / wd < 0.90:
            problems.append(f"覆盖率 {len(dates)}/{wd} = {len(dates)/wd*100:.1f}%，疑似缺数据")
    return missing, problems


# ------------------------------------------------------------------ 下载单只

@dataclass
class Report:
    symbol: str = ""
    name: str = ""
    adjust: str = "qfq"
    added: int = 0
    total: int = 0
    start: str = ""
    end: str = ""
    skipped: bool = False
    missing: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def text(self) -> str:
        if self.skipped:
            return f"{self.symbol} {self.name}  已是最新（{self.start} ~ {self.end}），跳过"
        head = f"{self.symbol} {self.name} [{self.adjust}] +{self.added} 行，共 {self.total} 行"
        rng = f"（{self.start} ~ {self.end}）" if self.start else ""
        lines = [head + rng]
        if self.missing:
            lines.append(f"  缺失交易日 {len(self.missing)} 个：{', '.join(self.missing[:8])}"
                         f"{' …' if len(self.missing) > 8 else ''}")
        for p in self.problems[:6]:
            lines.append(f"  ! {p}")
        return "\n".join(lines)


def fetch_one(bs, symbol: str, name: str, start: str, end: str, adjust: str,
              outdir: Path, incremental: bool, calendar: list[str] | None,
              valuation: bool) -> Report:
    rep = Report(symbol=symbol, name=name, adjust=adjust)
    path = out_path_for(symbol, adjust, outdir)

    existing = read_existing(path)
    last_date = max(existing) if existing else None

    begin = start
    if incremental and last_date:
        begin = (datetime.strptime(last_date, "%Y-%m-%d")
                 + timedelta(days=1)).strftime("%Y-%m-%d")
    if begin > end:
        rep.total = len(existing)
        rep.start = min(existing) if existing else ""
        rep.end = last_date or ""
        rep.skipped = True
        return rep

    fields = BASE_FIELDS + ("," + VALUATION_FIELDS if valuation else "")
    _, bs_code = norm_symbol(symbol)
    df = with_retry(_q_history, bs, bs_code, fields, begin, end, "d",
                    ADJUST_MAP[adjust], allow_empty=False)

    new_rows: dict[str, dict] = {}
    for _, d in df.iterrows():
        di = str(d.get("date") or "").strip()
        if not di:
            continue
        new_rows[di] = {
            "symbol": symbol,
            "date": di,
            "open": d["open"], "high": d["high"], "low": d["low"], "close": d["close"],
            "volume": d["volume"] or "0",
            "amount": d["amount"] or "",
            "preclose": d["preclose"] or "",
            "pct_chg": d["pctChg"] or "",
            "turnover": d["turn"] or "",
            "tradestatus": d["tradestatus"] or "1",
            "is_st": d["isST"] or "0",
            "adjust": adjust,
            "source": "baostock",
            "name": name or "",
            "pe_ttm": (d.get("peTTM") or "") if valuation else "",
            "pb_mrq": (d.get("pbMRQ") or "") if valuation else "",
        }

    merged = dict(existing)
    old_name = next((r["name"] for r in existing.values() if r.get("name")), "")
    for di, row in new_rows.items():
        if not row["name"] and old_name:
            row["name"] = old_name
        merged[di] = row

    body = [merged[k] for k in sorted(merged)]
    rep.added = len(merged) - len(existing)
    rep.total = len(body)
    rep.start = body[0]["date"] if body else ""
    rep.end = body[-1]["date"] if body else ""

    atomic_write_csv(path, body)
    rep.missing, rep.problems = verify_rows(body, symbol, calendar)
    return rep


# ------------------------------------------------------------------ 断点续传

def progress_file(outdir: Path) -> Path:
    return outdir / ".progress.json"


def fingerprint(args, targets: list[tuple[str, str]], outdir: Path) -> dict:
    return {
        "start": args.start, "end": args.end, "adjust": args.adjust,
        "incremental": bool(args.incremental), "valuation": bool(args.with_valuation),
        "outdir": str(outdir.resolve()), "count": len(targets),
        "first": targets[0][0] if targets else "",
        "last": targets[-1][0] if targets else "",
    }


def save_progress(outdir: Path, fp: dict, next_index: int, total: int) -> None:
    data = dict(fp)
    data.update({"next_index": next_index, "total": total,
                 "updated_at": datetime.now().isoformat(timespec="seconds")})
    try:
        progress_file(outdir).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log.warning("  保存进度失败：%s", exc)


def load_progress(outdir: Path) -> dict | None:
    p = progress_file(outdir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def clear_progress(outdir: Path) -> None:
    p = progress_file(outdir)
    try:
        if p.exists():
            p.unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ 命令行

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="A股日线下载器（baostock）—— 输出可直接导入 TRAIN_STACK 训练台的 CSV",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("常用示例")[-1] if __doc__ else "")
    ap.add_argument("-s", "--symbols", help="股票代码，逗号分隔，如 600110.SH,000001.SZ")
    ap.add_argument("-f", "--file", help="代码文件（每行一个，可写成 代码,名称）")
    ap.add_argument("--universe", action="store_true", help="下载全市场 A 股")
    ap.add_argument("--boards", default="main,gem,star,bse",
                    help="板块：main,gem,star,bse（逗号分隔，默认全部）")
    ap.add_argument("--exclude-st", action="store_true", help="排除 ST/*ST")
    ap.add_argument("--max-count", type=int, default=None, help="最多下载多少只")
    ap.add_argument("--list-only", action="store_true",
                    help="只导出全市场列表到 <outdir>/universe.csv，不下载行情")
    ap.add_argument("--start", default="2018-01-01", help="开始日期（默认 2018-01-01）")
    ap.add_argument("--end", default=date.today().strftime("%Y-%m-%d"),
                    help="结束日期（默认今天；务必给真实交易日）")
    ap.add_argument("--adjust", default="qfq", choices=list(ADJUST_MAP),
                    help="复权方式（默认 qfq 前复权）")
    ap.add_argument("-o", "--outdir", default=str(Path(__file__).resolve().parent / "out"),
                    help="输出目录（默认 ./out）")
    ap.add_argument("--incremental", action="store_true",
                    help="增量：从已有 CSV 最后日期继续")
    ap.add_argument("--with-valuation", action="store_true",
                    help="额外下载 peTTM/pbMRQ")
    ap.add_argument("--verify", action="store_true", help="只校验已有 CSV，不下载")
    ap.add_argument("--sleep", type=float, default=0.3, help="每只间隔秒数（默认 0.3）")
    ap.add_argument("--resume", action="store_true",
                    help="强制从断点继续（参数不一致则报错退出）")
    ap.add_argument("--reset", action="store_true", help="丢弃断点进度，从头下载")
    ap.add_argument("-q", "--quiet", action="store_true", help="不输出到控制台")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    outdir = Path(args.outdir)
    setup_logging(outdir, quiet=args.quiet)
    boards = [b.strip() for b in args.boards.split(",") if b.strip()]

    # ---------- 仅校验 ----------
    if args.verify:
        raw: list[str] = []
        if args.symbols:
            raw += [s for s in args.symbols.replace("，", ",").split(",") if s.strip()]
        if args.file:
            raw += [s for s, _ in read_symbol_file(Path(args.file))]
        if not raw:
            log.error("--verify 需要配合 -s 或 -f 使用")
            return 2
        bad = 0
        for s in raw:
            path = out_path_for(norm_symbol(s)[0], args.adjust, outdir)
            if not path.exists():
                log.info("%s  文件不存在：%s", s, path)
                bad += 1
                continue
            rows = [r for _, r in sorted(read_existing(path).items())]
            missing, problems = verify_rows(rows, s, None)
            log.info("%s  %d 行 %s ~ %s", s, len(rows),
                     rows[0]["date"] if rows else "-", rows[-1]["date"] if rows else "-")
            if missing:
                log.info("  缺失交易日 %d 个：%s", len(missing), ", ".join(missing[:10]))
            for p in problems[:10]:
                log.info("  ! %s", p)
            bad += 1 if problems else 0
        return 0 if bad == 0 else 1

    # ---------- baostock ----------
    try:
        import baostock as bs
    except ImportError:
        log.error("缺少依赖：pip install baostock pandas")
        return 2

    login(bs)
    try:
        # ---------- 仅导出列表 ----------
        if args.list_only:
            uni = fetch_universe(bs, args.end, boards, args.exclude_st, args.max_count)
            path = outdir / "universe.csv"
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["code", "name"])
                w.writerows(uni)
            log.info("已导出 %d 只股票列表 -> %s", len(uni), path)
            log.info("编辑该文件后可用：python download.py -f %s", path.name)
            return 0

        # ---------- 组目标 ----------
        targets: list[tuple[str, str]] = []
        if args.symbols:
            targets += [(norm_symbol(s)[0], "") for s in
                        args.symbols.replace("，", ",").split(",") if s.strip()]
        if args.file:
            targets += read_symbol_file(Path(args.file))

        if args.universe or not targets:
            uni = fetch_universe(bs, args.end, boards, args.exclude_st, args.max_count)
            targets += uni

        seen: set[str] = set()
        targets = [(s, n) for s, n in targets
                   if not (s in seen or seen.add(s))]
        if not targets:
            log.error("没有可下载的标的。用 -s / -f / --universe 指定。")
            return 2

        log.info("待下载 %d 只，区间 %s ~ %s，复权 %s，增量=%s，估值=%s",
                 len(targets), args.start, args.end, args.adjust,
                 args.incremental, args.with_valuation)

        # ---------- 交易日历（缺口校验用） ----------
        calendar: list[str] | None = None
        try:
            calendar = trading_days(bs, args.start, args.end) or None
            if calendar:
                log.info("交易日历：%d 个交易日", len(calendar))
        except Exception as exc:  # noqa: BLE001
            log.warning("取交易日历失败，缺口检查将跳过：%s", exc)

        # ---------- 断点 ----------
        fp = fingerprint(args, targets, outdir)
        start_index = 0
        if args.reset:
            clear_progress(outdir)
            log.info("已清除断点进度，从头开始")
        else:
            prog = load_progress(outdir)
            if prog:
                if all(prog.get(k) == fp.get(k) for k in fp):
                    start_index = int(prog.get("next_index", 0))
                    log.info("检测到断点：从第 %d/%d 只继续（%s）",
                             start_index + 1, len(targets), prog.get("updated_at"))
                elif args.resume:
                    log.error("--resume 指定的续传与当前参数不一致，已退出"
                              "（参数需与上次完全一致，或加 --reset 重来）")
                    return 3
                else:
                    log.info("进度文件参数不一致，忽略并重新开始")
                    clear_progress(outdir)

        # ---------- 主循环 ----------
        reports: list[Report] = []
        failed: list[tuple[str, str]] = []
        interrupted = False
        saved_progress = False
        try:
            for i, (sym, name) in enumerate(targets, start=1):
                if i <= start_index:
                    continue
                try:
                    rep = fetch_one(bs, sym, name, args.start, args.end, args.adjust,
                                    outdir, args.incremental, calendar, args.with_valuation)
                    reports.append(rep)
                    log.info("[%d/%d] %s", i, len(targets), rep.text())
                except Exception as exc:  # noqa: BLE001
                    failed.append((sym, str(exc)))
                    log.error("[%d/%d] %s  失败：%s", i, len(targets), sym, exc)
                save_progress(outdir, fp, i, len(targets))
                saved_progress = True

                if i % BATCH_RELOGIN == 0 and i < len(targets):
                    log.info("已处理 %d 只，重新登录…", i)
                    try:
                        bs.logout()
                        time.sleep(BATCH_SLEEP)
                        login(bs)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("   重新登录异常：%s", exc)
                if i < len(targets):
                    time.sleep(args.sleep)
        except KeyboardInterrupt:
            interrupted = True
            log.warning("已中断：进度已保存，重跑相同命令即可续传（--reset 可放弃）")
        finally:
            # 只有全部完成才清进度；中断时必须保留
            if not interrupted and saved_progress:
                clear_progress(outdir)
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass

        # ---------- 汇总 ----------
        ok = sum(1 for r in reports if not r.problems)
        skipped = sum(1 for r in reports if r.skipped)
        total_rows = sum(r.total for r in reports)
        log.info("完成：处理 %d 只（无异常 %d、跳过 %d、失败 %d），累计 %d 行",
                 len(reports) + len(failed), ok, skipped, len(failed), total_rows)
        if failed:
            log.info("失败列表（可加 --incremental 重跑补上）：")
            for sym, err in failed[:20]:
                log.info("  - %s：%s", sym, err)
        log.info("输出目录：%s", outdir.resolve())
        return 130 if interrupted else (0 if reports else 1)
    finally:
        try:
            bs.logout()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main())
