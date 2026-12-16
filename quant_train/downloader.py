"""股票日线下载（baostock）→ 训练台标准 CSV

供界面「下载行情」使用：
  · 一次 1~5 只，只下载日线（前复权 qfq）
  · 输出与 `importer.py` 对齐的 CSV：data/csv/{代码}.{市场}_1d.csv
  · 已存在的 CSV 按日期合并（保留旧历史行），不会丢数据
  · 下载完由界面调用 `import_csv` 自动导入股票池

健壮性（与 python/fetch_daily.py 一致）：
  · baostock 出错时只返回空数据、不抛异常 → 空结果也当失败并重试 3 次
  · pandas 2.x 移除了 DataFrame.append，baostock 内部仍会调用 → 导入前先打补丁
  · 同一批只 login 一次；logout 只调用一次（baostock 二次 logout 会报 WinError）
"""
from __future__ import annotations

import csv
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import config

MAX_BATCH = 5                 # 一次最多下载几只股票
ADJUST_FLAG = "2"             # baostock：2=前复权(qfq) / 1=后复权 / 3=不复权
ADJUST_NAME = "qfq"
SOURCE = "baostock"

HISTORY_FIELDS = ("date,code,open,high,low,close,preclose,volume,amount,"
                  "adjustflag,turn,tradestatus,pctChg,isST").split(",")

CSV_HEADER = ["symbol", "date", "open", "high", "low", "close", "volume", "amount",
              "preclose", "pct_chg", "turnover", "tradestatus", "is_st",
              "adjust", "source", "name", "pe_ttm", "pb_mrq"]

MAX_RETRY = 3
RETRY_DELAY = 1.5


# ---------------------------------------------------------------- 代码解析
def norm_symbol(raw: str) -> tuple[str, str]:
    """标准化股票代码

    支持 600036 / 600036.SH / sh.600036 / SH600036 / 000001.SZ 等写法；
    返回 ('600036.SH', 'sh.600036')：前者用于训练台，后者用于 baostock。
    """
    s = (raw or "").strip().upper().replace("_", ".")
    if not s:
        raise ValueError("股票代码为空")
    m = re.fullmatch(r"(SH|SZ|BJ)\.?(\d{6})", s)
    if m:
        mkt, code = m.group(1), m.group(2)
    elif re.fullmatch(r"\d{6}\.?(SH|SZ|BJ)", s):
        code = s[:6]
        mkt = s[6:].lstrip(".")
    elif re.fullmatch(r"\d{6}", s):
        code = s
        if code.startswith(("6", "9")):
            mkt = "SH"
        elif code.startswith(("4", "8")):
            mkt = "BJ"
        else:
            mkt = "SZ"
    else:
        raise ValueError(
            f"无法识别的股票代码：{raw}（示例：600036.SH / 000001 / 600519）")
    return f"{code}.{mkt}", f"{mkt.lower()}.{code}"


def parse_symbols(text: str) -> list[str]:
    """把输入文本解析成 1~5 只去重后的标准代码（保持输入顺序）

    分隔符支持空格 / 换行 / 中英文逗号 / 分号 / 顿号。
    """
    tokens = [t for t in re.split(r"[\s,，;；、]+", (text or "").strip()) if t]
    if not tokens:
        raise ValueError("请输入至少一个股票代码")
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        sym, _ = norm_symbol(tok)
        if sym not in seen:
            seen.add(sym)
            out.append(sym)
    if len(out) > MAX_BATCH:
        raise ValueError(
            f"一次最多下载 {MAX_BATCH} 只股票，当前输入了 {len(out)} 只，请分次下载")
    return out


# ---------------------------------------------------------------- baostock 会话
def _patch_pandas_append() -> None:
    """pandas 2.x 已移除 DataFrame.append，baostock 内部会调用 → 打补丁"""
    try:
        import pandas as pd
        if not hasattr(pd.DataFrame, "append"):
            def _df_append(self, other, ignore_index=False,
                           verify_integrity=False, sort=False):
                return pd.concat([self, other], ignore_index=ignore_index, sort=sort)

            pd.DataFrame.append = _df_append
    except Exception:  # pragma: no cover - 没装 pandas 时 baostock 自己也会报错
        pass


class BaostockSession:
    """baostock 登录 / 登出上下文管理器（同一批只登录一次）"""

    def __init__(self):
        self._bs = None

    def __enter__(self):
        _patch_pandas_append()
        try:
            import baostock as bs
        except ImportError as exc:
            raise RuntimeError("未安装 baostock，请先执行：pip install baostock") from exc
        lg = bs.login()
        if getattr(lg, "error_code", "1") != "0":
            raise RuntimeError(f"baostock 登录失败：{getattr(lg, 'error_msg', '未知错误')}")
        self._bs = bs
        return bs

    def __exit__(self, exc_type, exc, tb):
        bs = self._bs
        self._bs = None
        if bs is not None:
            try:
                bs.logout()
            except Exception:  # noqa: BLE001 - 登出失败不影响结果
                pass
        return False


def _query_stock_meta(bs, bs_code: str) -> tuple[str, str]:
    """查询 (股票名称, 类型)；类型 1=股票 2=指数 3=其它。失败返回 ('', '')"""
    try:
        rs = bs.query_stock_basic(code=bs_code)
        if getattr(rs, "error_code", "1") != "0":
            return "", ""
        if rs.next():
            row = dict(zip(rs.fields, rs.get_row_data()))
            return (row.get("code_name") or "").strip(), (row.get("type") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    return "", ""


def _query_history(bs, bs_code: str, start: str, end: str) -> list[list[str]]:
    rs = bs.query_history_k_data_plus(
        bs_code, ",".join(HISTORY_FIELDS), start_date=start, end_date=end,
        frequency="d", adjustflag=ADJUST_FLAG)
    if getattr(rs, "error_code", "1") != "0":
        raise RuntimeError(f"查询失败：{getattr(rs, 'error_msg', '未知错误')}")
    rows: list[list[str]] = []
    while rs.next():
        rows.append(rs.get_row_data())
    return rows


def _with_retry(fn, *args) -> list[list[str]]:
    """空结果也视为失败并重试（baostock 网络异常只返回空、不抛异常）"""
    last: Exception | None = None
    for attempt in range(1, MAX_RETRY + 1):
        try:
            rows = fn(*args)
            if not rows:
                raise RuntimeError("返回数据为空")
            return rows
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < MAX_RETRY:
                time.sleep(RETRY_DELAY)
    raise RuntimeError(str(last))


# ---------------------------------------------------------------- CSV 生成
def history_rows(symbol: str, name: str, raw_rows: list[list[str]]) -> list[list[str]]:
    """把 baostock 查询结果转成训练台标准 CSV 行（18 列）

    OHLC 缺失/非正的行（停牌或异常）直接跳过，避免导入时产生逐行错误。
    """
    out: list[list[str]] = []
    for raw in raw_rows:
        if len(raw) < len(HISTORY_FIELDS):
            continue
        d = dict(zip(HISTORY_FIELDS, raw))
        day = (d.get("date") or "").strip()
        if not day:
            continue
        prices_raw = [d.get("open") or "", d.get("high") or "",
                      d.get("low") or "", d.get("close") or ""]
        if not all(v.strip() for v in prices_raw):
            continue
        try:
            prices = [float(v) for v in prices_raw]
        except ValueError:
            continue
        if min(prices) <= 0:
            continue
        out.append([
            symbol, day,
            d["open"], d["high"], d["low"], d["close"],
            d.get("volume") or "0", d.get("amount") or "",
            d.get("preclose") or "", d.get("pctChg") or "",
            d.get("turn") or "", d.get("tradestatus") or "1",
            d.get("isST") or "0", ADJUST_NAME, SOURCE, name or "",
            "", "",
        ])
    return out


def _read_existing_rows(path: Path) -> list[list[str]]:
    """读取已有 CSV 的数据行；复权方式不是 qfq 或无表头时返回空（覆盖重写）"""
    if not path.exists():
        return []
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
    except (OSError, UnicodeDecodeError):
        return []
    if len(rows) <= 1:
        return []
    header = [h.strip().lower() for h in rows[0]]
    if "date" not in header or "adjust" not in header:
        return []
    i_date = header.index("date")
    i_adj = header.index("adjust")
    body: list[list[str]] = []
    for r in rows[1:]:
        if len(r) <= i_date:
            continue
        adj = (r[i_adj] if len(r) > i_adj else "").strip().lower()
        if adj and adj != ADJUST_NAME:
            return []          # 复权方式不同不混写，整份覆盖
        body.append(r)
    return body


def write_daily_csv(path: str | Path, rows: list[list[str]]) -> list[list[str]]:
    """按日期合并写入标准 CSV（UTF-8 BOM），返回排序后的全部数据行"""
    path = Path(path)
    merged: dict[str, list[str]] = {}
    for r in _read_existing_rows(path):
        if len(r) > 1 and r[1]:
            merged[r[1]] = r
    for r in rows:
        merged[r[1]] = r
    body = [merged[k] for k in sorted(merged)]
    width = len(CSV_HEADER)
    for r in body:
        while len(r) < width:
            r.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        w.writerows(body)
    return body


# ---------------------------------------------------------------- 下载单只
@dataclass
class DownloadResult:
    symbol: str
    name: str = ""
    path: str = ""
    rows: int = 0
    start: str = ""
    end: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


def download_symbol(bs, symbol: str, start: str, end: str,
                    outdir: str | Path | None = None) -> DownloadResult:
    """下载单只股票日线并写入标准 CSV；失败不抛异常，原因写在 error 字段"""
    res = DownloadResult(symbol=symbol)
    try:
        sym, bs_code = norm_symbol(symbol)
        res.symbol = sym
        name, typ = _query_stock_meta(bs, bs_code)
        res.name = name
        if typ == "2":
            res.error = "这是指数代码，不是个股（指数请用 python/fetch_index.py 下载）"
            return res
        if typ and typ != "1":
            res.error = "不是 A 股个股代码"
            return res
        try:
            raw = _with_retry(_query_history, bs, bs_code, start, end)
        except Exception as exc:  # noqa: BLE001
            res.error = f"未获取到行情：{exc}"
            return res
        rows = history_rows(sym, name, raw)
        if not rows:
            res.error = "未获取到有效行情行"
            return res
        folder = Path(outdir) if outdir else config.CSV_DIR
        path = folder / f"{sym}_1d.csv"
        body = write_daily_csv(path, rows)
        res.path = str(path)
        res.rows = len(body)
        res.start = body[0][1] if body else ""
        res.end = body[-1][1] if body else ""
        return res
    except Exception as exc:  # noqa: BLE001
        res.error = str(exc)
        return res
