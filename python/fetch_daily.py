#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""A 股日线行情下载器（baostock）

参考 `ashare-data-harvester` 的做法，吸收了：
  · 全市场列表（query_all_stock）+ 代码正则排除指数
  · 网络重试，且"返回空数据"也判为失败（baostock 网络异常时不抛异常）
  · 每 N 只 logout→sleep→login，规避风控
  · .progress_daily.json 断点续传（含参数指纹校验）
  · 文件名清洗（*ST → ST）
  · 可选估值字段 peTTM / pbMRQ / psTTM / pcfNcfTTM

输出为训练台标准 CSV（UTF-8 BOM）：
    symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,turnover,
    tradestatus,is_st,adjust,source[,name,pe_ttm,pb_mrq]

用法
    # 单只 / 多只
    python fetch_daily.py -s 600110.SH --start 2020-01-01

    # 按代码文件批量（每行一个）
    python fetch_daily.py -f symbols.txt --incremental

    # 全市场（排除 ST、最多 300 只、带估值字段、可断点续传）
    python fetch_daily.py --universe --exclude-st --max-count 300 \
        --start 2018-01-01 --with-valuation

    # 校验已有 CSV
    python fetch_daily.py -s 600110.SH --verify
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------- pandas 2.x 兼容
try:  # baostock 内部会用 DataFrame.append（pandas 2 已移除）
    import pandas as pd

    if not hasattr(pd.DataFrame, "append"):
        def _df_append(self, other, ignore_index=False, verify_integrity=False, sort=False):
            return pd.concat([self, other], ignore_index=ignore_index, sort=sort)

        pd.DataFrame.append = _df_append
except Exception:  # pragma: no cover
    pass

BASE_FIELDS = ("date,code,open,high,low,close,preclose,volume,amount,"
               "adjustflag,turn,tradestatus,pctChg,isST")
VALUATION_FIELDS = "peTTM,pbMRQ,psTTM,pcfNcfTTM"

ADJUST_MAP = {"qfq": "2", "hfq": "1", "none": "3"}
ADJUST_NAME = {"2": "qfq", "1": "hfq", "3": "none"}

OUT_HEADER = ["symbol", "date", "open", "high", "low", "close", "volume", "amount",
              "preclose", "pct_chg", "turnover", "tradestatus", "is_st", "adjust", "source"]
EXTRA_HEADER = ["name", "pe_ttm", "pb_mrq"]

MAX_RETRY = 3
RETRY_DELAY = 2.0
BATCH_RELOGIN = 30
BATCH_SLEEP = 3.0

# 沪深京 A 股个股（排除指数、基金、债券）
BOARD_PATTERNS = {
    "main": r"^(sh\.60|sz\.00)",
    "gem": r"^sz\.30",
    "star": r"^sh\.68",
    "bse": r"^(bj\.8|bj\.4)",
}


# ---------------------------------------------------------------- 工具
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


def safe_name(name: str) -> str:
    """文件名安全化：*ST -> ST，去 Windows 非法字符"""
    s = (name or "").replace("*", "ST")
    s = re.sub(r'[\\/:*?"<>|]', "_", s).strip()
    return s or "unnamed"


def out_path_for(symbol: str, adjust: str, freq: str, outdir: Path) -> Path:
    code, mkt = symbol.split(".")
    suffix = "" if adjust == "qfq" else f"_{adjust}"
    fn_freq = f"1{freq}" if freq in ("d", "w", "m") else freq
    return outdir / f"{code}.{mkt}_{fn_freq}{suffix}.csv"


def read_existing(path: Path) -> tuple[list[list[str]], str | None]:
    if not path.exists():
        return [], None
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    if len(rows) <= 1:
        return [], None
    body = rows[1:]
    dates = [r[1] for r in body if len(r) > 1]
    return body, (max(dates) if dates else None)


@dataclass
class FetchReport:
    symbol: str
    adjust: str
    added: int = 0
    total: int = 0
    start: str = ""
    end: str = ""
    name: str = ""
    missing: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def text(self) -> str:
        head = f"{self.symbol} {self.name} [{self.adjust}] +{self.added} 行，共 {self.total} 行"
        rng = f"（{self.start} ~ {self.end}）" if self.start else ""
        lines = [head + rng]
        if self.missing:
            lines.append(f"  缺失交易日 {len(self.missing)} 个：{', '.join(self.missing[:8])}"
                         f"{' …' if len(self.missing) > 8 else ''}")
        for p in self.problems[:10]:
            lines.append(f"  ! {p}")
        return "\n".join(lines)


# ---------------------------------------------------------------- baostock 查询包装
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


# ---------------------------------------------------------------- 重试
class RetryError(RuntimeError):
    pass


def with_retry(fn, *args, max_retry: int = MAX_RETRY, delay: float = RETRY_DELAY,
               allow_empty: bool = False, **kwargs):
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
                print(f"       {exc}，第 {attempt}/{max_retry} 次失败，{delay:g}s 后重试")
                time.sleep(delay)
    raise RetryError(str(last))


# ---------------------------------------------------------------- 全市场列表
def fetch_universe(bs, ref_date: str, boards: list[str], exclude_st: bool,
                   max_count: int | None) -> list[tuple[str, str]]:
    """返回 [(symbol, name)]；非交易日自动向前回溯"""
    day = datetime.strptime(ref_date, "%Y-%m-%d")
    df = None
    for back in range(15):
        probe = (day - timedelta(days=back)).strftime("%Y-%m-%d")
        try:
            df = with_retry(_q_all_stock, bs, probe, allow_empty=False)
        except RetryError:
            print(f"   {probe} 无数据，向前回溯…")
            continue
        if df is not None and not df.empty:
            print(f"   取到 {probe} 的全市场快照，共 {len(df)} 条")
            break
    if df is None or df.empty:
        raise RuntimeError("最近 15 天都取不到全市场列表，请检查网络或日期")

    pattern = "|".join(BOARD_PATTERNS[b] for b in boards if b in BOARD_PATTERNS)
    if not pattern:
        raise ValueError(f"未知板块：{boards}")

    out: list[tuple[str, str]] = []
    for _, row in df.iterrows():
        code = str(row["code"])
        name = str(row.get("code_name", "") or "")
        if not re.search(pattern, code):
            continue
        if exclude_st and ("ST" in name.upper()):
            continue
        symbol, _ = norm_symbol(code)
        out.append((symbol, name))
    out.sort()
    if max_count:
        out = out[:max_count]
    return out


def read_symbol_file(path: Path) -> list[tuple[str, str]]:
    items = []
    for ln in path.read_text(encoding="utf-8-sig").splitlines():
        line = ln.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[,;\t]", line)
        code = parts[0].strip()
        name = parts[1].strip() if len(parts) > 1 else ""
        items.append((norm_symbol(code)[0], name))
    return items


# ---------------------------------------------------------------- 下载单只
def fetch_one(bs, symbol: str, name: str, start: str, end: str, adjust: str,
              outdir: Path, incremental: bool, freq: str,
              calendar: list[str] | None, valuation: bool) -> FetchReport:
    adj_flag = ADJUST_MAP[adjust]
    path = out_path_for(symbol, adjust, freq, outdir)
    report = FetchReport(symbol=symbol, adjust=adjust, name=name)

    existing, last_date = read_existing(path)
    begin = start
    if incremental and last_date:
        begin = (datetime.strptime(last_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    if begin > end:
        report.total = len(existing)
        report.start = existing[0][1] if existing else ""
        report.end = last_date or ""
        return report

    fields = BASE_FIELDS + ("," + VALUATION_FIELDS if valuation else "")
    _, bs_code = norm_symbol(symbol)
    df = with_retry(_q_history, bs, bs_code, fields,
                    begin, end, freq, adj_flag, allow_empty=False)

    new_rows: list[list[str]] = []
    for _, d in df.iterrows():
        if not str(d.get("date") or "").strip():
            continue
        new_rows.append([
            symbol, d["date"],
            d["open"], d["high"], d["low"], d["close"],
            d["volume"] or "0", d["amount"] or "",
            d["preclose"] or "", d["pctChg"] or "", d["turn"] or "",
            d["tradestatus"] or "1", d["isST"] or "0",
            ADJUST_NAME.get(str(d["adjustflag"]), adjust), "baostock",
            name or "",
            (d.get("peTTM") or "") if valuation else "",
            (d.get("pbMRQ") or "") if valuation else "",
        ])

    merged: dict[str, list[str]] = {r[1]: r for r in existing}
    before = len(merged)
    # 兜底：旧文件列数不足时补齐
    width = len(OUT_HEADER) + len(EXTRA_HEADER)
    for r in merged.values():
        while len(r) < width:
            r.append("")
    for r in new_rows:
        merged[r[1]] = r

    body = [merged[k] for k in sorted(merged)]
    report.added = len(merged) - before
    report.total = len(body)
    report.start = body[0][1] if body else ""
    report.end = body[-1][1] if body else ""

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(OUT_HEADER + EXTRA_HEADER)
        w.writerows(body)

    report.missing, report.problems = verify_rows(body, symbol, start, end, freq, calendar)
    return report


# ---------------------------------------------------------------- 校验
def trading_days(bs, start: str, end: str) -> list[str]:
    rs = bs.query_trade_dates(start_date=start, end_date=end)
    days = []
    while rs.error_code == "0" and rs.next():
        d = dict(zip(rs.fields, rs.get_row_data()))
        if d.get("is_trading_day") == "1":
            days.append(d["calendar_date"])
    return days


def verify_rows(body: list[list[str]], symbol: str, start: str, end: str,
                freq: str, calendar: list[str] | None = None) -> tuple[list[str], list[str]]:
    """缺失交易日（真实交易日历）、OHLC 合法性、跳变异常"""
    problems: list[str] = []
    if freq != "d":
        return [], ["非日线数据，跳过完整性检查"]

    dates = [r[1] for r in body]
    if len(dates) != len(set(dates)):
        problems.append("存在重复日期")

    suspended = {r[1] for r in body if len(r) > 11 and r[11] == "0"}
    have = set(dates)
    d_lo = max(start, dates[0]) if dates else start
    d_hi = min(end, dates[-1]) if dates else end

    if calendar:
        missing = [d for d in calendar if d_lo <= d <= d_hi and d not in have
                   and d not in suspended]
    else:
        d0 = datetime.strptime(d_lo, "%Y-%m-%d")
        d1 = datetime.strptime(d_hi, "%Y-%m-%d")
        missing = []
        cur = d0
        while cur <= d1:
            if cur.weekday() < 5:
                ds = cur.strftime("%Y-%m-%d")
                if ds not in have and ds not in suspended:
                    missing.append(ds)
            cur += timedelta(days=1)

    prev = None
    for r in body:
        try:
            o, h, l, c = float(r[2]), float(r[3]), float(r[4]), float(r[5])
        except (ValueError, IndexError):
            problems.append(f"{r[1] if len(r) > 1 else '?'} 价格字段无法解析")
            continue
        if min(o, h, l, c) <= 0:
            problems.append(f"{r[1]} 存在非正价格")
        if not (l <= min(o, c) + 1e-9 and max(o, c) <= h + 1e-9):
            problems.append(f"{r[1]} OHLC 关系非法")
        if prev is not None and prev > 0:
            chg = (c / prev - 1) * 100
            if abs(chg) > 31:
                problems.append(f"{r[1]} 单日涨跌 {chg:.1f}%，疑似复权切换")
        prev = c
    return missing, problems


def verify_file(path: Path) -> str:
    if not path.exists():
        return f"文件不存在：{path}"
    body, _ = read_existing(path)
    if not body:
        return f"{path.name}：没有数据行"
    symbol = body[0][0] if body[0] else "?"
    missing, problems = verify_rows(body, symbol, body[0][1], body[-1][1], "d")
    rep = FetchReport(symbol=symbol, adjust=body[0][13] if len(body[0]) > 13 else "?",
                      total=len(body), start=body[0][1], end=body[-1][1],
                      missing=missing, problems=problems)
    return rep.text()


# ---------------------------------------------------------------- 断点续传
def _progress_file(outdir: Path) -> Path:
    return outdir / ".progress_daily.json"


def _fingerprint(args, symbols: list[tuple[str, str]], outdir: Path) -> dict:
    return {
        "start": args.start, "end": args.end, "adjust": args.adjust, "freq": args.freq,
        "incremental": bool(args.incremental), "valuation": bool(args.with_valuation),
        "outdir": str(outdir.resolve()), "count": len(symbols),
        "first": symbols[0][0] if symbols else "", "last": symbols[-1][0] if symbols else "",
    }


def save_progress(outdir: Path, fp: dict, next_index: int, total: int) -> None:
    data = dict(fp)
    data.update({"next_index": next_index, "total": total,
                 "updated_at": datetime.now().isoformat(timespec="seconds")})
    _progress_file(outdir).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                      encoding="utf-8")


def load_progress(outdir: Path) -> dict | None:
    p = _progress_file(outdir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def clear_progress(outdir: Path) -> None:
    p = _progress_file(outdir)
    if p.exists():
        p.unlink()


# ---------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="A股日线行情下载器（baostock）")
    ap.add_argument("-s", "--symbols", help="股票代码，逗号分隔，如 600110.SH,000001.SZ")
    ap.add_argument("-f", "--file", help="代码文件（每行一个，可写成 代码,名称）")
    ap.add_argument("--universe", action="store_true", help="下载全市场 A 股列表中的股票")
    ap.add_argument("--boards", default="main,gem,star,bse",
                    help="板块过滤：main,gem,star,bse（逗号分隔，默认全部）")
    ap.add_argument("--exclude-st", action="store_true", help="排除 ST/*ST")
    ap.add_argument("--max-count", type=int, default=None, help="最多下载多少只")
    ap.add_argument("--start", default="2018-01-01")
    ap.add_argument("--end", default=date.today().strftime("%Y-%m-%d"))
    ap.add_argument("--adjust", default="qfq", choices=list(ADJUST_MAP))
    ap.add_argument("--freq", default="d", choices=["d", "w", "m"])
    ap.add_argument("-o", "--outdir",
                    default=str(Path(__file__).resolve().parent.parent / "data" / "csv"))
    ap.add_argument("--incremental", action="store_true", help="增量：从已有 CSV 最后日期继续")
    ap.add_argument("--with-valuation", action="store_true",
                    help="额外下载 peTTM/pbMRQ 等估值字段")
    ap.add_argument("--verify", action="store_true", help="只校验已有 CSV，不下载")
    ap.add_argument("--sleep", type=float, default=0.3, help="每只间隔秒数")
    ap.add_argument("--resume", action="store_true", help="强制从断点继续（参数不一致则报错）")
    ap.add_argument("--reset", action="store_true", help="丢弃断点进度，从头下载")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    boards = [b.strip() for b in args.boards.split(",") if b.strip()]

    # ---------- 组目标列表 ----------
    need_login = not args.verify
    targets: list[tuple[str, str]] = []
    if args.verify:
        raw = []
        if args.symbols:
            raw += [s for s in args.symbols.replace("，", ",").split(",") if s.strip()]
        if args.file:
            raw += [s for s, _ in read_symbol_file(Path(args.file))]
        if not raw:
            print("--verify 需要配合 -s 或 -f 使用", file=sys.stderr)
            return 2
        for s in raw:
            print(verify_file(out_path_for(norm_symbol(s)[0], args.adjust, args.freq, outdir)))
        return 0

    if args.symbols:
        targets += [(norm_symbol(s)[0], "") for s in
                    args.symbols.replace("，", ",").split(",") if s.strip()]
    if args.file:
        targets += read_symbol_file(Path(args.file))

    bs = None
    if need_login:
        import baostock as _bs
        bs = _bs
        lg = bs.login()
        if lg.error_code != "0":
            print(f"[错误] baostock 登录失败：{lg.error_msg}", file=sys.stderr)
            return 1
        if args.universe or not targets:
            try:
                uni = fetch_universe(bs, args.end, boards, args.exclude_st, args.max_count)
            except Exception as exc:
                print(f"[错误] 取全市场列表失败：{exc}", file=sys.stderr)
                bs.logout()
                return 1
            targets += uni

    # 去重保序
    seen = set()
    uniq: list[tuple[str, str]] = []
    for sym, nm in targets:
        if sym in seen:
            continue
        seen.add(sym)
        uniq.append((sym, nm))
    targets = uniq

    if not targets:
        print("没有可下载的标的。用 -s / -f / --universe 指定。", file=sys.stderr)
        argparse.ArgumentParser().print_help()
        return 2

    print(f" 待下载 {len(targets)} 只，区间 {args.start} ~ {args.end}，"
          f"复权 {args.adjust}，增量={args.incremental}，估值={args.with_valuation}")

    # ---------- 交易日历（用于缺口校验） ----------
    calendar: list[str] | None = None
    try:
        calendar = trading_days(bs, args.start, args.end) or None
    except Exception as exc:
        print(f"[警告] 取交易日历失败，缺口检查将用工作日近似：{exc}", file=sys.stderr)

    # ---------- 断点续传 ----------
    fp = _fingerprint(args, targets, outdir)
    start_index = 0
    if args.reset:
        clear_progress(outdir)
        print(" 已清除断点进度")
    else:
        prog = load_progress(outdir)
        if prog:
            matched = all(prog.get(k) == fp.get(k) for k in fp)
            if matched:
                start_index = int(prog.get("next_index", 0))
                print(f"↩  检测到断点进度：从第 {start_index + 1}/{len(targets)} 只继续"
                      f"（{prog.get('updated_at')}）")
            elif args.resume:
                print(" --resume 指定续传，但进度文件与当前参数不一致，已退出", file=sys.stderr)
                bs.logout()
                return 3
            else:
                print("ℹ  进度文件参数不一致，忽略并重新开始")
                clear_progress(outdir)

    reports: list[FetchReport] = []
    interrupted = False
    try:
        for i, (sym, name) in enumerate(targets, start=1):
            if i <= start_index:
                continue
            try:
                rep = fetch_one(bs, sym, name, args.start, args.end, args.adjust,
                                outdir, args.incremental, args.freq, calendar,
                                args.with_valuation)
                reports.append(rep)
                print(f"[{i}/{len(targets)}] {rep.text()}")
            except Exception as exc:  # 单只失败不影响整体
                print(f"[{i}/{len(targets)}] {sym}  失败：{exc}", file=sys.stderr)
            save_progress(outdir, fp, i, len(targets))

            # 分批重新登录，规避风控
            if i % BATCH_RELOGIN == 0 and i < len(targets):
                print(f" 已处理 {i} 只，重新登录…")
                try:
                    bs.logout()
                    time.sleep(BATCH_SLEEP)
                    bs.login()
                except Exception as exc:  # noqa: BLE001
                    print(f"    重新登录异常：{exc}")
            if i < len(targets):
                time.sleep(args.sleep)
    except KeyboardInterrupt:
        interrupted = True
        print("\n⏸  已中断：进度已保存，重跑相同命令即可续传（--reset 可放弃）")
    finally:
        clear_progress(outdir)
        try:
            bs.logout()
        except Exception:  # noqa: BLE001
            pass

    ok = sum(1 for r in reports if not r.problems)
    total_rows = sum(r.total for r in reports)
    print(f"\n完成：处理 {len(reports)} 只（无异常 {ok} 只），累计 {total_rows} 行。"
          f"输出目录：{outdir}")
    if interrupted:
        return 130
    return 0 if reports else 1


if __name__ == "__main__":
    raise SystemExit(main())
