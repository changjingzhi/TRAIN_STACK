"""量价状态与市场结构研判（只使用已揭示的 K 线）

为「当前评估」提供程序侧的对照判断，用来训练用户对量价状态的识别：
- 量价状态：位置（高/中/低）× 量能（放量/缩量）× 方向（涨/跌/滞涨/滞跌）
- 当前趋势阶段：判断这笔买入是不是在追高
- 前期高点距离：识别高位买入
- 均线排列：判断大趋势
- 价格结构：判断支撑与压力

约定：本模块不做任何交易决策，只输出「当前盘面属于什么状态」。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from .indicators import ma

# ---------------------------------------------------------------- 词汇表
POSITION_HIGH, POSITION_MID, POSITION_LOW = "高位", "中位", "低位"
VOL_UP, VOL_SHRINK, VOL_FLAT = "放量", "缩量", "平量"
DIR_UP, DIR_DOWN, DIR_STALL_UP, DIR_STALL_DOWN = "上涨", "下跌", "滞涨", "滞跌"

VP_UNKNOWN = "无典型形态"

# 22 种典型量价形态：（优先级, 形态名, 典型含义）
# 公式：量价状态 = 方向 × 量能 + 位置、广度、持续性 + 背离
VP_CATALOG: list[tuple[str, str, str]] = [
    # ---------------- ★★★ 核心：最危险 / 最佳机会 ----------------
    ("★★★", "高位放量下跌", "出货 / 趋势反转，最危险"),
    ("★★★", "顶部放量下跌", "顶部确认，放量杀跌，第一时间离场"),
    ("★★★", "高位放量滞涨", "顶部第一信号，涨不动就是危险"),
    ("★★★", "高位放量上涨", "加速赶顶，情绪高潮，追高最危险"),
    ("★★★", "中途放量上涨", "趋势确认，最佳进场"),
    ("★★★", "中位放量下跌", "下跌中继确认，反弹结束，勿接飞刀"),
    ("★★★", "下跌中途缩量阴跌", "流动性出清，最磨人、最不该抄底"),
    # ---------------- ★★☆ 重点：需验证 ----------------
    ("★★☆", "低位放量下跌", "投降式抛售，常接近底部（“最后一跌”）"),
    ("★★☆", "低位放量上涨", "反转启动，但需次日 / 第三日验证"),
    ("★★☆", "顶部缩量上涨", "量价背离，见顶预警"),
    ("★★☆", "高位缩量滞涨", "缩量滞涨，动能衰竭，见顶预警"),
    ("★★☆", "低位放量滞跌", "承接盘出现，止跌信号"),
    ("★★☆", "低位放量滞涨", "反弹遇阻，承接不足，防二次探底"),
    ("★★☆", "中位放量滞涨", "上攻遇阻，警惕由涨转跌"),
    ("★★☆", "低位缩量下跌", "卖压衰竭，但未见承接，继续观察"),
    # ---------------- ★☆☆ 了解：观察项 ----------------
    ("★☆☆", "高位缩量上涨", "待观察，可能只是缩量创新高"),
    ("★☆☆", "低位缩量上涨", "反抽无力，多半夭折"),
    ("★☆☆", "高位缩量下跌", "正常休整，趋势未破前不必恐慌"),
    ("★☆☆", "中途缩量上涨", "惜售新高，趋势未破"),
    ("★☆☆", "低位缩量滞跌", "抛压衰竭，等待放量确认"),
    ("★☆☆", "中位缩量滞跌", "回调缩量，抛压有限"),
    ("★☆☆", "中位缩量滞涨", "方向待选择，等量能变化"),
]

def _vp_sort_key(name: str) -> tuple[int, int, int, int]:
    """下拉排序键：位置（高位含顶部 → 中位含中途 → 低位）→ 量能（放量 → 缩量）
    → 方向（上涨 → 下跌 → 滞涨 → 滞跌）→ 高位优先于顶部"""
    if name.startswith("高位"):
        pos, sub = 0, 0
    elif name.startswith("顶部"):
        pos, sub = 0, 1
    elif name.startswith(("中位", "中途", "下跌中途")):
        pos, sub = 1, 0
    elif name.startswith("低位"):
        pos, sub = 2, 0
    else:
        pos, sub = 3, 0
    vol = 0 if "放量" in name else 1 if "缩量" in name else 2
    if name.endswith("上涨"):
        dire = 0
    elif name.endswith(("下跌", "阴跌")):
        dire = 1
    elif name.endswith("滞涨"):
        dire = 2
    elif name.endswith("滞跌"):
        dire = 3
    else:
        dire = 4
    return (pos, vol, dire, sub)


# 用户在「当前评估」里可选量价状态（与量价知识弹窗的 22 种形态对齐）
# 按「高 → 中 → 低」分组排列，方便挑选（知识弹窗仍按 VP_CATALOG 优先级展示）
VP_CHOICES: list[str] = (
    sorted((name for _, name, _ in VP_CATALOG), key=_vp_sort_key)
    + [VP_UNKNOWN, "看不清"]
)

# ---------------------------------------------------------------- 可调阈值
POSITION_WINDOW = 60        # 位置判断回看窗口（K 线根数）
HIGH_WINDOW = 60            # 前期高点回看窗口
STRUCT_WINDOW = 20          # 价格结构（支撑/压力）回看窗口
VOLUME_UP_RATIO = 1.5       # 当日量 ≥ 1.5×前 5 日均量 → 放量
VOLUME_SHRINK_RATIO = 0.7   # 当日量 ≤ 0.7×前 5 日均量 → 缩量
MOVE_PCT = 1.0              # 涨跌 ≥ 1% 才算上涨/下跌，否则算滞涨/滞跌
TREND_SLOPE_PCT = 0.3       # MA20 五根斜率 ≥ 0.3% 才算趋势
NEAR_TOP_PCT = 0.97         # 收盘 ≥ 前高 97% 视为「顶部区域」


@dataclass
class MarketContext:
    """某一根 K 线（当前交易日）的盘面结构"""

    date: str = ""
    close: float = 0.0
    vp_label: str = ""            # 程序判断的量价状态
    vp_position: str = ""         # 高/中/低
    vp_volume: str = ""           # 放量/缩量/平量
    vp_direction: str = ""        # 上涨/下跌/滞涨/滞跌
    vp_detail: str = ""           # 位置 · 量比 · 涨跌幅
    volume_ratio: float = 0.0     # 当日量 / 前 5 日均量
    trend_stage: str = ""         # 当前趋势阶段
    high_distance_pct: float | None = None   # 距前期高点（负=低于前高）
    high_note: str = ""           # 「距 60 日高点 -3.2%」/「突破前高 +1.1%」
    ma_align: str = ""            # 均线排列
    price_structure: str = ""     # 价格结构

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        parts = [self.trend_stage, self.ma_align, self.high_note, self.price_structure]
        return " · ".join(p for p in parts if p)


# ---------------------------------------------------------------- 工具
def _nan_to_none(v) -> float | None:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(v) else v


def _vp_label(position: str, volume: str, direction: str,
              near_top: bool = False) -> str:
    """按「位置 × 量能 × 方向」归类到 22 种典型量价形态（不行返回无典型形态）"""
    if position == POSITION_HIGH:
        if volume == VOL_UP and direction == DIR_DOWN:
            return "顶部放量下跌" if near_top else "高位放量下跌"
        if volume == VOL_UP and direction == DIR_STALL_UP:
            return "高位放量滞涨"
        if volume == VOL_UP and direction == DIR_UP:
            return "高位放量上涨"
        if volume == VOL_SHRINK and direction == DIR_UP:
            return "顶部缩量上涨" if near_top else "高位缩量上涨"
        if volume == VOL_SHRINK and direction == DIR_DOWN:
            return "高位缩量下跌"
        if volume == VOL_SHRINK and direction == DIR_STALL_UP:
            return "高位缩量滞涨"
    elif position == POSITION_MID:
        if volume == VOL_UP and direction == DIR_UP:
            return "中途放量上涨"
        if volume == VOL_UP and direction == DIR_DOWN:
            return "中位放量下跌"
        if volume == VOL_UP and direction == DIR_STALL_UP:
            return "中位放量滞涨"
        if volume == VOL_SHRINK and direction == DIR_UP:
            return "中途缩量上涨"
        if volume == VOL_SHRINK and direction == DIR_DOWN:
            return "下跌中途缩量阴跌"
        if volume == VOL_SHRINK and direction == DIR_STALL_DOWN:
            return "中位缩量滞跌"
        if volume == VOL_SHRINK and direction == DIR_STALL_UP:
            return "中位缩量滞涨"
    else:  # 低位
        if volume == VOL_UP and direction == DIR_DOWN:
            return "低位放量下跌"
        if volume == VOL_UP and direction == DIR_UP:
            return "低位放量上涨"
        if volume == VOL_UP and direction == DIR_STALL_DOWN:
            return "低位放量滞跌"
        if volume == VOL_UP and direction == DIR_STALL_UP:
            return "低位放量滞涨"
        if volume == VOL_SHRINK and direction == DIR_UP:
            return "低位缩量上涨"
        if volume == VOL_SHRINK and direction == DIR_DOWN:
            return "低位缩量下跌"
        if volume == VOL_SHRINK and direction == DIR_STALL_DOWN:
            return "低位缩量滞跌"
    return VP_UNKNOWN


def compare_vp(user: str, program: str) -> str:
    """用户判断 vs 程序判断的对照结论"""
    user = (user or "").strip()
    program = (program or "").strip()
    if not user or user == "看不清":
        return "未选择"
    if not program:
        return "无程序判断"
    if program == VP_UNKNOWN:
        return "程序无典型形态"
    return "一致" if user == program else "不一致"


# ---------------------------------------------------------------- 主入口
def analyze(bars) -> MarketContext | None:
    """对已揭示 K 线序列的最后一根做盘面研判；不足 20 根返回 None"""
    n = len(bars)
    if n < 20:
        return None
    close = np.array([b.close for b in bars], dtype="float64")
    high = np.array([b.high for b in bars], dtype="float64")
    low = np.array([b.low for b in bars], dtype="float64")
    vol = np.array([b.volume for b in bars], dtype="float64")
    i = n - 1
    ctx = MarketContext(date=str(bars[i].date), close=float(close[i]))

    # ---------------- 位置：当前收盘价在近 60 根高低区间中的相对位置
    j0 = max(0, i - POSITION_WINDOW + 1)
    lo_win = float(np.min(low[j0:i + 1]))
    hi_win = float(np.max(high[j0:i + 1]))
    if hi_win > lo_win:
        pos_ratio = (float(close[i]) - lo_win) / (hi_win - lo_win)
        if pos_ratio >= 0.7:
            position = POSITION_HIGH
        elif pos_ratio <= 0.3:
            position = POSITION_LOW
        else:
            position = POSITION_MID
    else:
        position = POSITION_MID

    # ---------------- 量能：与前 5 日均量比较
    prev_vol = vol[max(0, i - 5):i]
    vol_ma = float(np.mean(prev_vol)) if len(prev_vol) else float(vol[i])
    vol_ratio = float(vol[i]) / vol_ma if vol_ma > 0 else 1.0
    if vol_ratio >= VOLUME_UP_RATIO:
        volume = VOL_UP
    elif vol_ratio <= VOLUME_SHRINK_RATIO:
        volume = VOL_SHRINK
    else:
        volume = VOL_FLAT

    # ---------------- 方向：涨跌幅
    preclose = getattr(bars[i], "preclose", None) or (close[i - 1] if i >= 1 else close[i])
    pct = (float(close[i]) / float(preclose) - 1) * 100 if preclose else 0.0
    if pct >= MOVE_PCT:
        direction = DIR_UP
    elif pct <= -MOVE_PCT:
        direction = DIR_DOWN
    else:
        direction = DIR_STALL_UP if pct >= 0 else DIR_STALL_DOWN

    ctx.vp_position = position
    ctx.vp_volume = volume
    ctx.vp_direction = direction
    ctx.volume_ratio = round(vol_ratio, 2)
    prior_high = float(np.max(high[max(0, i - HIGH_WINDOW):i])) if i >= 1 else float(high[i])
    near_top = prior_high > 0 and float(close[i]) >= prior_high * NEAR_TOP_PCT
    ctx.vp_label = _vp_label(position, volume, direction, near_top)
    ctx.vp_detail = f"{position} · {volume}（量比 {vol_ratio:.2f}）· {direction}（{pct:+.2f}%）"

    # ---------------- 均线
    ma5 = _nan_to_none(ma(close, 5)[i])
    ma10 = _nan_to_none(ma(close, 10)[i])
    ma20_arr = ma(close, 20)
    ma20 = _nan_to_none(ma20_arr[i])
    ma60 = _nan_to_none(ma(close, 60)[i])

    if ma5 and ma10 and ma20 and ma60:
        if ma5 > ma10 > ma20 > ma60:
            ctx.ma_align = "多头排列"
        elif ma5 < ma10 < ma20 < ma60:
            ctx.ma_align = "空头排列"
        elif ma20 > ma60:
            ctx.ma_align = "均线纠缠偏多"
        elif ma20 < ma60:
            ctx.ma_align = "均线纠缠偏空"
        else:
            ctx.ma_align = "均线纠缠"
    elif ma5 and ma10 and ma20:
        if ma5 > ma10 > ma20:
            ctx.ma_align = "短期多头排列"
        elif ma5 < ma10 < ma20:
            ctx.ma_align = "短期空头排列"
        else:
            ctx.ma_align = "短期均线交织"
    else:
        ctx.ma_align = "数据不足"

    # ---------------- 当前趋势阶段（用 MA20 五根斜率 + 价格位置）
    slope = None
    if ma20 and i >= 5:
        base = _nan_to_none(ma20_arr[i - 5])
        if base and base > 0:
            slope = (ma20 / base - 1) * 100
    if slope is None:
        ctx.trend_stage = "数据不足"
    elif slope > TREND_SLOPE_PCT and float(close[i]) >= ma20:
        ctx.trend_stage = "上升趋势"
    elif slope > TREND_SLOPE_PCT:
        ctx.trend_stage = "上升中回调"
    elif slope < -TREND_SLOPE_PCT and float(close[i]) < ma20:
        ctx.trend_stage = "下降趋势"
    elif slope < -TREND_SLOPE_PCT:
        ctx.trend_stage = "下降中反弹"
    else:
        ctx.trend_stage = "震荡整理"

    # ---------------- 前期高点距离（不含当日）
    if i >= 1:
        dist = (float(close[i]) / prior_high - 1) * 100 if prior_high > 0 else 0.0
        ctx.high_distance_pct = round(dist, 2)
        ctx.high_note = (f"突破 {HIGH_WINDOW} 日高点 +{dist:.2f}%" if dist > 0
                         else f"距 {HIGH_WINDOW} 日高点 {dist:.2f}%")

    # ---------------- 价格结构（支撑 / 压力）
    j0 = max(0, i - STRUCT_WINDOW)
    ph20 = float(np.max(high[j0:i])) if i > j0 else float(close[i])
    pl20 = float(np.min(low[j0:i])) if i > j0 else float(close[i])
    c = float(close[i])
    if c > ph20:
        ctx.price_structure = "突破前高"
    elif c < pl20:
        ctx.price_structure = "破位下跌"
    elif ma20 and float(low[i]) <= ma20 * 1.015 and c >= ma20:
        ctx.price_structure = "回踩支撑"
    elif ma20 and c > ma20:
        ctx.price_structure = "均线上方整理"
    elif ma20:
        ctx.price_structure = "均线下方整理"
    else:
        ctx.price_structure = "区间震荡"

    return ctx
