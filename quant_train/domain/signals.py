"""MACD 交易体系信号引擎（按用户交易方法实现）

方法原文要点
------------
买入（趋势重新启动）
  1. 零轴上方金叉：DIF 上穿 DEA，两线同时向上
  2. 零轴附近金叉：一轮回调后 MACD 修复，重新金叉
  3. 股价突破前期高点（配合金叉确认）
  → 偏好：上涨 → 回调 → MACD 修复 → 双线重新向上 → 恢复上涨/创新高

卖出（动能衰减）
  - 红柱持续增长 → 持有
  - 红柱开始连续缩短 → 提高警惕，考虑止盈
  - DIF 与 DEA 死叉 → 进一步确认转弱
  - 关键支撑失守 → 卖出

本模块只输出「指标信号」，不替代交易执行（下单/止损是两件事）。
所有阈值集中在下方常量，便于后续用历史数据调参。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .indicators import macd, ma

# ---------------------------------------------------------------- 可调阈值
NEAR_ZERO_PCT = 0.30      # |DIF| / 收盘价 ≤ 0.30% 视为"零轴附近"
CROSS_LOOKBACK = 5        # 近 5 根内出现的金叉/死叉才算"新"
BREAK_HIGH_LOOKBACK = 20  # 突破前 20 日高点
VOLUME_RATIO = 1.5        # 量能放大：当日量 > 1.5 × 近 5 日均量
SHRINK_WARN_DAYS = 2      # 红柱连续缩短 ≥2 天 → 警惕
SHRINK_SELL_DAYS = 3      # 连续缩短 ≥3 天 → 减仓
PULLBACK_LOOKBACK = 20    # 回调修复观察窗口

LEVEL_STRONG, LEVEL_MEDIUM, LEVEL_WEAK, LEVEL_NONE = "strong", "medium", "weak", "none"
SELL_CLEAR, SELL_WARN, SELL_WATCH, SELL_NONE = "clear", "warn", "watch", "none"

LEVEL_TEXT = {LEVEL_STRONG: "强", LEVEL_MEDIUM: "中", LEVEL_WEAK: "弱", LEVEL_NONE: "无"}
SELL_TEXT = {SELL_CLEAR: "卖出信号", SELL_WARN: "减仓预警", SELL_WATCH: "警惕", SELL_NONE: "无"}


@dataclass
class SignalResult:
    date: str
    close: float
    dif: float
    dea: float
    hist: float
    zone: str                 # above = 零轴上方 / near = 零轴附近 / below = 零轴下方
    cross: str                # golden / dead / none
    cross_days: int | None    # 距最近一次交叉的根数（0=当日）
    dif_rising: bool
    dea_rising: bool
    hist_phase: str           # expanding / shrinking / negative / flat
    hist_shrink_days: int     # 红柱连续缩短天数
    break_high: bool
    volume_up: bool
    pullback_repair: bool     # 回调后重新金叉
    ma20: float
    ma20_dev_pct: float
    support: float            # 近 20 日最低（关键支撑）
    support_broken: bool
    buy_level: str = LEVEL_NONE
    buy_reasons: list[str] = field(default_factory=list)
    sell_level: str = SELL_NONE
    sell_reasons: list[str] = field(default_factory=list)

    # ---------------------------------------------------------- 展示辅助
    @property
    def zone_text(self) -> str:
        return {"above": "零轴上方", "near": "零轴附近", "below": "零轴下方"}[self.zone]

    @property
    def hist_text(self) -> str:
        if self.hist_phase == "negative":
            return f"绿柱 {self.hist:+.4f}"
        if self.hist_phase == "expanding":
            return f"红柱放大 {self.hist:+.4f}"
        if self.hist_phase == "shrinking":
            return f"红柱缩短 {self.hist:+.4f}（连续 {self.hist_shrink_days} 天）"
        return f"柱 {self.hist:+.4f}"

    @property
    def cross_text(self) -> str:
        if self.cross == "none" or self.cross_days is None:
            return "近期无交叉"
        name = "金叉" if self.cross == "golden" else "死叉"
        return f"{name}（{self.cross_days} 根前）" if self.cross_days else f"{name}（当日）"

    @property
    def buy_text(self) -> str:
        return LEVEL_TEXT[self.buy_level]

    @property
    def sell_text(self) -> str:
        return SELL_TEXT[self.sell_level]

    def to_dict(self) -> dict:
        return {
            "date": self.date, "close": round(self.close, 3),
            "dif": round(self.dif, 4), "dea": round(self.dea, 4), "hist": round(self.hist, 4),
            "zone": self.zone, "cross": self.cross, "cross_days": self.cross_days,
            "dif_rising": self.dif_rising, "dea_rising": self.dea_rising,
            "hist_phase": self.hist_phase, "hist_shrink_days": self.hist_shrink_days,
            "break_high": self.break_high, "volume_up": self.volume_up,
            "pullback_repair": self.pullback_repair,
            "ma20": round(self.ma20, 3), "ma20_dev_pct": round(self.ma20_dev_pct, 2),
            "support": round(self.support, 3), "support_broken": self.support_broken,
            "buy_level": self.buy_level, "buy_reasons": self.buy_reasons,
            "sell_level": self.sell_level, "sell_reasons": self.sell_reasons,
        }


def _zone_of(dif: float, close: float) -> str:
    if close <= 0:
        return "near"
    pct = abs(dif) / close * 100
    if pct <= NEAR_ZERO_PCT:
        return "near"
    return "above" if dif > 0 else "below"


def _recent_cross(dif: np.ndarray, dea: np.ndarray, lookback: int) -> tuple[str, int | None]:
    """返回 (golden/dead/none, 距今天数)"""
    n = len(dif)
    best: tuple[str, int] | None = None
    for back in range(0, min(lookback, n - 1) + 1):
        i = n - 1 - back
        if i < 1:
            break
        prev, cur = dif[i - 1] - dea[i - 1], dif[i] - dea[i]
        if prev <= 0 < cur:
            best = ("golden", back)
            break
        if prev >= 0 > cur:
            best = ("dead", back)
            break
    return best if best else ("none", None)


def _shrink_days(hist: np.ndarray, max_scan: int = 10) -> int:
    """红柱（hist>0）连续缩短的天数"""
    n = len(hist)
    days = 0
    for back in range(1, min(max_scan, n - 1) + 1):
        i = n - 1 - back          # 当前 i 与 i+1 比较
        if i + 1 >= n:
            continue
        if hist[i + 1] > 0 and hist[i] > 0 and hist[i + 1] < hist[i]:
            days += 1
        else:
            break
    return days


def evaluate(bars: list) -> SignalResult | None:
    """对"已揭示"的 K 线序列做一次信号评估（取最后一根）"""
    if not bars or len(bars) < 35:
        return None
    close = np.array([b.close for b in bars], dtype="float64")
    high = np.array([b.high for b in bars], dtype="float64")
    low = np.array([b.low for b in bars], dtype="float64")
    vol = np.array([b.volume for b in bars], dtype="float64")

    dif, dea, hist = macd(close)
    i = len(close) - 1
    ma20_arr = ma(close, 20)
    ma20 = float(ma20_arr[i]) if not np.isnan(ma20_arr[i]) else float(close[i])

    zone = _zone_of(float(dif[i]), float(close[i]))
    cross, cross_days = _recent_cross(dif, dea, CROSS_LOOKBACK)

    dif_rising = i >= 1 and dif[i] > dif[i - 1]
    dea_rising = i >= 1 and dea[i] > dea[i - 1]

    if hist[i] <= 0:
        phase = "negative"
    elif hist[i] > hist[i - 1]:
        phase = "expanding"
    elif hist[i] < hist[i - 1]:
        phase = "shrinking"
    else:
        phase = "flat"
    shrink = _shrink_days(hist) if phase == "shrinking" else 0

    prev_high = float(np.max(high[max(0, i - BREAK_HIGH_LOOKBACK):i])) if i > 0 else close[i]
    break_high = float(close[i]) > prev_high

    vol_ma5 = float(np.mean(vol[max(0, i - 5):i])) if i > 0 else float(vol[i])
    volume_up = vol_ma5 > 0 and float(vol[i]) > VOLUME_RATIO * vol_ma5

    # 回调后重新金叉：窗口内出现过死叉或红柱连续缩短，最近又金叉
    pullback_repair = False
    if cross == "golden" and cross_days is not None and cross_days <= 3:
        start = max(1, i - PULLBACK_LOOKBACK)
        for k in range(start, i):
            if dif[k - 1] >= dea[k - 1] > dif[k]:
                pullback_repair = True
                break
            if hist[k] > 0 and hist[k] < hist[k - 1] and hist[k - 1] > 0:
                pullback_repair = True
                break

    support = float(np.min(low[max(0, i - BREAK_HIGH_LOOKBACK):i + 1]))
    support_broken = float(close[i]) < support * 1.001

    sig = SignalResult(
        date=bars[i].date, close=float(close[i]),
        dif=float(dif[i]), dea=float(dea[i]), hist=float(hist[i]),
        zone=zone, cross=cross, cross_days=cross_days,
        dif_rising=dif_rising, dea_rising=dea_rising,
        hist_phase=phase, hist_shrink_days=shrink,
        break_high=break_high, volume_up=volume_up, pullback_repair=pullback_repair,
        ma20=ma20, ma20_dev_pct=(float(close[i]) / ma20 - 1) * 100 if ma20 else 0.0,
        support=support, support_broken=support_broken,
    )

    # ---------------- 买入评级 ----------------
    reasons: list[str] = []
    level = LEVEL_NONE
    if cross == "golden":
        if zone in ("above", "near"):
            if dif_rising and dea_rising:
                level = LEVEL_STRONG
                reasons.append(f"{sig.zone_text}金叉 + DIF/DEA 同时向上")
            else:
                level = LEVEL_MEDIUM
                reasons.append(f"{sig.zone_text}金叉（双线尚未同时向上）")
        else:
            level = LEVEL_WEAK
            reasons.append("零轴下方金叉，可能是下跌中反弹，谨慎")
        if pullback_repair:
            reasons.append("回调后重新金叉（趋势重启形态）")
        if break_high:
            reasons.append(f"股价突破前 {BREAK_HIGH_LOOKBACK} 日高点")
        if volume_up:
            reasons.append(f"量能放大（>近 5 日均量 {VOLUME_RATIO:g} 倍）")
    else:
        reasons.append("当前无新金叉：按体系应等待")
        if break_high:
            reasons.append(f"已突破前 {BREAK_HIGH_LOOKBACK} 日高点，可等待回踩金叉")

    sig.buy_level = level
    sig.buy_reasons = reasons

    # ---------------- 卖出评级 ----------------
    sreasons: list[str] = []
    sl = SELL_NONE
    if cross == "dead" and cross_days is not None and cross_days <= CROSS_LOOKBACK:
        sl = SELL_CLEAR
        sreasons.append(f"死叉（{cross_days} 根前）：上涨动能确认转弱")
    elif shrink >= SHRINK_SELL_DAYS:
        sl = SELL_CLEAR
        sreasons.append(f"红柱连续缩短 {shrink} 天：动能衰减明显，考虑减仓/止盈")
    elif shrink >= SHRINK_WARN_DAYS:
        sl = SELL_WARN
        sreasons.append(f"红柱连续缩短 {shrink} 天：提高警惕")
    elif phase == "shrinking":
        sl = SELL_WATCH
        sreasons.append("红柱开始缩短：观察是否连续")
    if support_broken:
        if sl in (SELL_NONE, SELL_WATCH):
            sl = SELL_WARN
        sreasons.append(f"跌破近 {BREAK_HIGH_LOOKBACK} 日支撑 {support:.2f}")
    if ma20 and float(close[i]) < ma20:
        sreasons.append(f"收盘位于 MA20（{ma20:.2f}）下方")

    sig.sell_level = sl
    sig.sell_reasons = sreasons
    return sig
