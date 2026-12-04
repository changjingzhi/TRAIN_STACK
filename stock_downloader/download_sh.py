#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上证 A 股日线下载器（baostock）—— 输出可直接导入 TRAIN_STACK 训练台

只下载上海证券交易所的 A 股：
    主板    600 / 601 / 603 / 605
    科创板  688 / 689
自动排除 B 股（900xxx）、指数（000xxx.SH）、基金、债券。

输出与 `quant_train/importer.py` 严格对齐（可直接用训练台「导入 CSV」导入）：
    文件名   out_sh/600000.SH_1d.csv
    表头     symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,
             turnover,tradestatus,is_st,adjust,source,name,pe_ttm,pb_mrq
    编码     UTF-8 BOM（Excel 双击不乱码）

功能
    · --limit N        先试下载 N 只，确认无误再全量
    · --list-only      只导出上证股票列表（code,name），不下载行情
    · --incremental    增量：从已有 CSV 的最后一根 K 线之后继续
    · 下完自动打包      out_sh_开始日期_结束日期.zip（放 out_sh 同级，直接 scp 回本地）
    · Ctrl+C 断点续传：进度存 out_sh/.progress_sh.json，重跑相同命令继续
    · 每 30 只自动重新登录一次（规避 baostock 风控），失败自动重试 3 次
    · 单只失败不影响整体，结束打印失败清单，重跑 --incremental 即可补齐

常用命令
    # 1) 先试 5 只（验证网络 / 权限 / 输出格式）
    python3 download_sh.py --limit 5 --start 2020-01-01 --end 2025-09-30

    # 2) 全量上证（约 2200 只，1 小时上下）
    python3 download_sh.py --start 2020-01-01 --end 2025-09-30

    # 3) 后台跑
    nohup python3 download_sh.py --start 2020-01-01 --end 2025-09-30 \
          > out_sh/nohup.log 2>&1 &

    # 4) 以后每天/每周补数据
    python3 download_sh.py --incremental --end 2025-10-31

    # 5) 只要列表，不要行情
    python3 download_sh.py --list-only

依赖
    pip install baostock pandas -i https://mirrors.aliyun.com/pypi/simple/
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
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

# ------------------------------------------------------------------ pandas 2.x 兼容
# baostock 内部调用 DataFrame.append（pandas 2 已删除），必须在 import baostock 前打补丁
try:
    import pandas as pd

    if not hasattr(pd.DataFrame, "append"):
        def _df_append(self, other, ignore_index=False, verify_integrity=False, sort=False):
            return pd.concat([self, other], ignore_index=ignore_index, sort=sort)

        pd.DataFrame.append = _df_append
except Exception:  # pragma: no cover - pandas 缺失时交由下方 import 报错
    pass

# ------------------------------------------------------------------ 常量
SH_PATTERN = r"^sh\.(60|68)"      # 上证 A 股：600/601/603/605 + 688/689
STAR_PATTERN = r"^sh\.68"         # 科创板

ADJUST_MAP = {"qfq": "2", "hfq": "1", "none": "3"}
BASE_FIELDS = ("date,code,open,high,low,close,preclose,volume,amount,"
               "adjustflag,turn,tradestatus,pctChg,isST")
VALUATION_FIELDS = "peTTM,pbMRQ"

OUT_HEADER = ["symbol", "date", "open", "high", "low", "close", "volume", "amount",
              "preclose", "pct_chg", "turnover", "tradestatus", "is_st",
              "adjust", "source", "name", "pe_ttm", "pb_mrq"]

MAX_RETRY = 3          # 单次请求最多重试次数
RETRY_DELAY = 2.0      # 重试间隔（秒）
BATCH_RELOGIN = 30     # 每 N 只重新登录一次
BATCH_SLEEP = 5.0      # 重新登录前等待（秒）

log = logging.getLogger("dl_sh")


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
    # 服务器控制台可能是 ascii / cp1252，中文会崩，兜底改 utf-8
    for stream in (sys.stdout, sys.stderr):
        try:
            "中".encode(stream.encoding or "ascii")
        except (UnicodeEncodeError, LookupError):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass
    if not quiet:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)


def to_symbol(bs_code: str) -> str:
    """sh.600000 -> 600000.SH"""
    mkt, code = bs_code.split(".", 1)
    return f"{code}.{mkt.upper()}"


def to_bs_code(symbol: str) -> str:
    """600000.SH / 600000 / sh.600000 -> sh.600000"""
    s = symbol.strip().lower().replace("_", ".")
    if s.startswith(("sh.", "sz.", "bj.")):
        return s
    code = s.split(".")[0]
    if not code.isdigit():
        raise ValueError(f"无法识别的代码：{symbol}")
    return f"sh.{code}" if code.startswith(("6", "9")) else f"sz.{code}"


def out_path_for(symbol: str, adjust: str, outdir: Path) -> Path:
    code, mkt = symbol.split(".")
    suffix = "" if adjust == "qfq" else f"_{adjust}"
    return outdir / f"{code}.{mkt}_1d{suffix}.csv"


def read_existing(path: Path) -> dict[str, dict]:
    """读已有 CSV -> {date: row}，用于增量合并"""
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except Exception as exc:  # noqa: BLE001
        log.warning("  读取已有文件失败（%s），将全量重下", exc)
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        d = (r.get("date") or "").strip()
        if d:
            out[d] = {k: (r.get(k) or "") for k in OUT_HEADER}
    return out


def atomic_write_csv(path: Path, rows: list[dict]) -> None:
    """先写 .tmp 再原子替换，避免中断把文件写坏"""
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


def with_retry(fn, *args, max_retry: int = MAX_RETRY, delay: float = RETRY_DELAY, **kwargs):
    """baostock 出错时只返回空结果、不抛异常，所以空 DataFrame 也算失败"""
    last = None
    for attempt in range(1, max_retry + 1):
        try:
            result = fn(*args, **kwargs)
            if hasattr(result, "empty") and result.empty:
                raise RetryError("返回数据为空")
            return result
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < max_retry:
                log.warning("   %s，第 %d/%d 次失败，%.0fs 后重试", exc, attempt,
                            max_retry, delay)
                time.sleep(delay)
    raise RetryError(str(last))


# ------------------------------------------------------------------ baostock 包装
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


def _q_stock_basic(bs):
    """上证股票列表（代码 + 名称）；baostock 提供的是「最新」快照"""
    rs = bs.query_stock_basic()
    if getattr(rs, "error_code", "0") != "0":
        raise RuntimeError(f"query_stock_basic: {getattr(rs, 'error_msg', 'unknown')}")
    return rs.get_data()


def _q_all_stock(bs, ref_date: str):
    rs = bs.query_all_stock(ref_date)
    if getattr(rs, "error_code", "0") != "0":
        raise RuntimeError(f"query_all_stock: {getattr(rs, 'error_msg', 'unknown')}")
    return rs.get_data()


def _q_history(bs, code: str, fields: str, start: str, end: str, adjustflag: str):
    rs = bs.query_history_k_data_plus(code, fields, start_date=start, end_date=end,
                                      frequency="d", adjustflag=adjustflag)
    if getattr(rs, "error_code", "0") != "0":
        raise RuntimeError(f"query_history: {getattr(rs, 'error_msg', 'unknown')}")
    return rs.get_data()


def fetch_sh_list(bs, ref_date: str, exclude_st: bool, include_star: bool
                  ) -> list[tuple[str, str]]:
    """取上证 A 股列表 [(symbol, name)]，返回按代码排序的结果"""
    names: dict[str, str] = {}
    codes: set[str] = set()

    # 首选 query_stock_basic（含 type/status，能过滤退市）
    try:
        df = with_retry(_q_stock_basic, bs)
        for _, row in df.iterrows():
            code = str(row.get("code") or "")
            if not re.search(SH_PATTERN, code):
                continue
            if not include_star and re.search(STAR_PATTERN, code):
                continue
            if str(row.get("type") or "1") != "1":        # 1 = 股票
                continue
            if str(row.get("status") or "1") != "1":      # 1 = 上市
                continue
            names[code] = str(row.get("code_name") or "").strip()
            codes.add(code)
    except RetryError as exc:
        log.warning("  query_stock_basic 失败（%s），改用 query_all_stock", exc)

    if not codes:
        # 兜底：当日全市场快照（非交易日向前回溯最多 15 天）
        day = datetime.strptime(ref_date, "%Y-%m-%d")
        for back in range(15):
            probe = (day - timedelta(days=back)).strftime("%Y-%m-%d")
            try:
                df = with_retry(_q_all_stock, bs, probe)
            except RetryError:
                continue
            log.info("  取到 %s 的全市场快照，共 %d 条", probe, len(df))
            for _, row in df.iterrows():
                code = str(row.get("code") or "")
                if not re.search(SH_PATTERN, code):
                    continue
                if not include_star and re.search(STAR_PATTERN, code):
                    continue
                names[code] = str(row.get("code_name") or "").strip()
                codes.add(code)
            break

    out: list[tuple[str, str]] = []
    for code in sorted(codes):
        name = names.get(code, "")
        if exclude_st and "ST" in name.upper():
            continue
        out.append((to_symbol(code), name))
    return out


# ------------------------------------------------------------------ 单只下载
def download_one(bs, symbol: str, name: str, start: str, end: str, adjust: str,
                 outdir: Path, incremental: bool, with_valuation: bool) -> dict:
    rep = {"symbol": symbol, "name": name, "added": 0, "total": 0,
           "start": "", "end": "", "skipped": False, "error": ""}
    path = out_path_for(symbol, adjust, outdir)
    existing = read_existing(path)

    begin = start
    if incremental and existing:
        last = max(existing)
        begin = (datetime.strptime(last, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    if begin > end:
        rep.update(total=len(existing), start=min(existing) if existing else "",
                   end=max(existing) if existing else "", skipped=True)
        return rep

    fields = BASE_FIELDS + ("," + VALUATION_FIELDS if with_valuation else "")
    df = with_retry(_q_history, bs, to_bs_code(symbol), fields, begin, end,
                    ADJUST_MAP[adjust])

    rows: dict[str, dict] = {}
    for _, d in df.iterrows():
        di = str(d.get("date") or "").strip()
        if not di:
            continue
        rows[di] = {
            "symbol": symbol, "date": di,
            "open": d["open"], "high": d["high"], "low": d["low"], "close": d["close"],
            "volume": d["volume"] or "0",
            "amount": d["amount"] or "",
            "preclose": d["preclose"] or "",
            "pct_chg": d["pctChg"] or "",
            "turnover": d["turn"] or "",
            "tradestatus": d["tradestatus"] or "1",
            "is_st": d["isST"] or "0",
            "adjust": adjust, "source": "baostock", "name": name or "",
            "pe_ttm": (d.get("peTTM") or "") if with_valuation else "",
            "pb_mrq": (d.get("pbMRQ") or "") if with_valuation else "",
        }

    merged = dict(existing)
    old_name = next((r["name"] for r in existing.values() if r.get("name")), "")
    for di, row in rows.items():
        if not row["name"] and old_name:
            row["name"] = old_name
        merged[di] = row

    body = [merged[k] for k in sorted(merged)]
    if not body:
        rep.update(skipped=True)
        return rep

    atomic_write_csv(path, body)
    rep.update(added=len(merged) - len(existing), total=len(body),
               start=body[0]["date"], end=body[-1]["date"])
    return rep


# ------------------------------------------------------------------ 断点
def progress_file(outdir: Path) -> Path:
    return outdir / ".progress_sh.json"


def load_progress(outdir: Path) -> dict | None:
    p = progress_file(outdir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def save_progress(outdir: Path, fp: dict, next_index: int, total: int) -> None:
    data = dict(fp, next_index=next_index, total=total,
                updated_at=datetime.now().isoformat(timespec="seconds"))
    try:
        progress_file(outdir).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log.warning("  保存进度失败：%s", exc)


def clear_progress(outdir: Path) -> None:
    try:
        progress_file(outdir).unlink(missing_ok=True)
    except OSError:
        pass


def pack_zip(outdir: Path, start: str, end: str, adjust: str) -> Path | None:
    """把已下载的 CSV 打成 zip，放在 outdir 同级目录（不会把自己装进去）

    解压后直接得到一串 `600000.SH_1d.csv`；训练台「导入 CSV」逐个导入，
    或拷到 `data/csv/` 后跑 `python tools/seed.py` 批量入库
    """
    files = [p for p in sorted(outdir.glob("*.csv")) if p.is_file()]
    if not files:
        log.warning("没有 CSV 可打包")
        return None
    suffix = "" if adjust == "qfq" else f"_{adjust}"
    target = outdir.parent / f"{outdir.name}_{start}_{end}{suffix}.zip"
    tmp = target.with_suffix(".zip.tmp")
    log.info("正在打包 %d 个 CSV…", len(files))
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for p in files:
                z.write(p, p.name)          # 平铺，解压后就是 csv 文件
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001
        log.warning("打包失败：%s（CSV 已保留在 %s）", exc, outdir)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    size_mb = target.stat().st_size / 1024 / 1024
    log.info("已打包 %d 个 CSV -> %s（%.1f MB）", len(files), target.resolve(), size_mb)
    log.info("拷回本地：scp %s 用户名@本机IP:~/", target.name)
    return target


# ------------------------------------------------------------------ CLI
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="上证 A 股日线下载器（baostock）—— 输出可直接导入 TRAIN_STACK 训练台",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("常用命令")[-1] if __doc__ else "")
    ap.add_argument("--start", default="2018-01-01", help="开始日期（默认 2018-01-01）")
    ap.add_argument("--end", default=date.today().strftime("%Y-%m-%d"),
                    help="结束日期（默认今天；建议给最近的真实交易日，如 2025-09-30）")
    ap.add_argument("--adjust", default="qfq", choices=list(ADJUST_MAP),
                    help="复权方式（默认 qfq 前复权，与训练台默认一致）")
    ap.add_argument("-o", "--outdir", default=str(Path(__file__).resolve().parent / "out_sh"),
                    help="输出目录（默认脚本旁的 out_sh/）")
    ap.add_argument("--limit", type=int, default=None, help="只下载前 N 只（试跑用）")
    ap.add_argument("--list-only", action="store_true",
                    help="只导出上证股票列表到 <outdir>/sh_universe.csv，不下载行情")
    ap.add_argument("--incremental", action="store_true",
                    help="增量：从已有 CSV 最后一根 K 线之后继续")
    ap.add_argument("--with-valuation", action="store_true", help="额外下载 peTTM/pbMRQ")
    ap.add_argument("--exclude-st", action="store_true", help="排除 ST/*ST")
    ap.add_argument("--exclude-star", action="store_true", help="排除科创板（688/689）")
    ap.add_argument("--symbols", help="只下指定代码，逗号分隔，如 600000.SH,600519.SH")
    ap.add_argument("--no-name", action="store_true",
                    help="--symbols 模式下不查股票名称（可省去一次全量列表请求，约 1 分钟）")
    ap.add_argument("--sleep", type=float, default=0.3, help="每只间隔秒数（默认 0.3）")
    ap.add_argument("--reset", action="store_true", help="丢弃断点进度，从头下载")
    ap.add_argument("--no-zip", action="store_true",
                    help="下载完不自动打包 zip（默认会在 out_sh 同级目录生成压缩包）")
    ap.add_argument("-q", "--quiet", action="store_true", help="不输出到控制台")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    outdir = Path(args.outdir)
    setup_logging(outdir, quiet=args.quiet)

    try:
        import baostock as bs
    except ImportError:
        log.error("缺少依赖：pip install baostock pandas "
                  "-i https://mirrors.aliyun.com/pypi/simple/")
        return 2

    if args.start > args.end:
        log.error("--start(%s) 不能晚于 --end(%s)", args.start, args.end)
        return 2

    login(bs)
    closed = False          # 避免重复 logout：baostock 二次 logout 会报 socket 错误
    try:
        # ---------- 目标列表 ----------
        if args.symbols:
            raw = [to_symbol(to_bs_code(s)) for s in
                   args.symbols.replace("，", ",").split(",") if s.strip()]
            for sym in raw:
                if not sym.endswith(".SH"):
                    log.warning("%s 不是上证代码，将按原样尝试", sym)
            # 顺手补上股票名称，导入训练台后能直接显示中文名
            name_map: dict[str, str] = {}
            if not args.no_name:
                try:
                    name_map = dict(fetch_sh_list(bs, args.end, exclude_st=False,
                                                  include_star=True))
                except Exception:  # noqa: BLE001
                    name_map = {}
            targets = [(sym, name_map.get(sym, "")) for sym in raw]
        else:
            targets = fetch_sh_list(bs, args.end, args.exclude_st,
                                    include_star=not args.exclude_star)
            log.info("上证 A 股 %d 只%s%s", len(targets),
                     "（已排除 ST）" if args.exclude_st else "",
                     "（已排除科创板）" if args.exclude_star else "")
            if not targets:
                log.error("没有取到任何上证股票，请检查网络或 --end 日期")
                return 1
            if args.limit:
                targets = targets[: args.limit]
                log.info("--limit %d：只处理前 %d 只", args.limit, len(targets))

        # ---------- 只导出列表 ----------
        if args.list_only:
            path = outdir / "sh_universe.csv"
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["code", "name"])
                w.writerows(targets)
            log.info("已导出 %d 只 -> %s", len(targets), path)
            return 0

        log.info("区间 %s ~ %s，复权 %s，增量=%s，估值=%s，输出 %s",
                 args.start, args.end, args.adjust, args.incremental,
                 args.with_valuation, outdir.resolve())

        # ---------- 断点 ----------
        fp = {"start": args.start, "end": args.end, "adjust": args.adjust,
              "incremental": bool(args.incremental), "count": len(targets),
              "outdir": str(outdir.resolve())}
        start_index = 0
        if args.reset:
            clear_progress(outdir)
            log.info("已清除断点进度，从头开始")
        else:
            prog = load_progress(outdir)
            if prog and all(prog.get(k) == v for k, v in fp.items()):
                start_index = int(prog.get("next_index", 0))
                log.info("检测到断点：从第 %d/%d 只继续（%s）",
                         start_index + 1, len(targets), prog.get("updated_at"))
            elif prog:
                log.info("进度文件参数不一致，忽略并重新开始")
                clear_progress(outdir)

        # ---------- 主循环 ----------
        done = 0
        total_rows = 0
        failed: list[tuple[str, str]] = []
        interrupted = False
        try:
            for i, (sym, name) in enumerate(targets, start=1):
                if i <= start_index:
                    continue
                try:
                    rep = download_one(bs, sym, name, args.start, args.end, args.adjust,
                                       outdir, args.incremental, args.with_valuation)
                    total_rows += rep["total"]
                    done += 1
                    if rep["skipped"]:
                        log.info("[%d/%d] %s %s  已是最新（%s ~ %s），跳过",
                                 i, len(targets), sym, name, rep["start"], rep["end"])
                    else:
                        log.info("[%d/%d] %s %s  +%d 行，共 %d 行（%s ~ %s）",
                                 i, len(targets), sym, name, rep["added"],
                                 rep["total"], rep["start"], rep["end"])
                except Exception as exc:  # noqa: BLE001
                    failed.append((sym, str(exc)))
                    log.error("[%d/%d] %s  失败：%s", i, len(targets), sym, exc)
                save_progress(outdir, fp, i, len(targets))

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
            log.warning("已中断：进度已保存，重跑相同命令即可续传（--reset 放弃重来）")
        finally:
            if not interrupted:
                clear_progress(outdir)
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass
            closed = True

        # ---------- 汇总 ----------
        log.info("完成：成功 %d 只，失败 %d 只，累计 %d 行",
                 done - len(failed), len(failed), total_rows)
        if failed:
            log.info("失败清单（重跑 --incremental 可补齐）：")
            for sym, err in failed[:30]:
                log.info("  - %s：%s", sym, err)
        log.info("输出目录：%s", outdir.resolve())
        # 自动打包，方便直接 scp 回本地
        if not args.no_zip:
            pack_zip(outdir, args.start, args.end, args.adjust)
        log.info("把整个目录（或上面的 zip）拷回本地后，用训练台「导入 CSV」逐个导入，"
                 "或拷到 data/csv/ 后跑 python tools/seed.py 批量入库")
        return 130 if interrupted else (0 if not failed else 1)
    finally:
        if not closed:
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    raise SystemExit(main())
