"""技术指标（纯 numpy 实现，无 UI 依赖）"""
from __future__ import annotations

import numpy as np


def _arr(values) -> np.ndarray:
    return np.asarray(values, dtype="float64")


def ma(values, n: int) -> np.ndarray:
    a = _arr(values)
    out = np.full_like(a, np.nan)
    if n <= 0 or len(a) < n:
        return out
    c = np.cumsum(np.insert(a, 0, 0.0))
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def ema(values, n: int) -> np.ndarray:
    a = _arr(values)
    out = np.full_like(a, np.nan)
    if len(a) == 0:
        return out
    k = 2.0 / (n + 1.0)
    prev = a[0]
    out[0] = prev
    for i in range(1, len(a)):
        prev = a[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def boll(close, n: int = 20, k: float = 2.0):
    a = _arr(close)
    mid = ma(a, n)
    std = np.full_like(a, np.nan)
    for i in range(n - 1, len(a)):
        std[i] = a[i - n + 1:i + 1].std(ddof=0)
    return mid - k * std, mid, mid + k * std


def macd(close, fast: int = 12, slow: int = 26, signal: int = 9):
    a = _arr(close)
    dif = ema(a, fast) - ema(a, slow)
    dea = ema(dif, signal)
    hist = (dif - dea) * 2.0   # 国内习惯：MACD 柱 = 2*(DIF-DEA)
    return dif, dea, hist


def kdj(high, low, close, n: int = 9, m1: int = 3, m2: int = 3):
    h, l, c = _arr(high), _arr(low), _arr(close)
    size = len(c)
    rsv = np.full(size, np.nan)
    for i in range(n - 1, size):
        hh = h[i - n + 1:i + 1].max()
        ll = l[i - n + 1:i + 1].min()
        rsv[i] = 50.0 if hh == ll else (c[i] - ll) / (hh - ll) * 100.0
    k_arr = np.full(size, np.nan)
    d_arr = np.full(size, np.nan)
    k_prev, d_prev = 50.0, 50.0
    for i in range(size):
        if np.isnan(rsv[i]):
            continue
        k_prev = (m1 - 1) / m1 * k_prev + 1.0 / m1 * rsv[i]
        d_prev = (m2 - 1) / m2 * d_prev + 1.0 / m2 * k_prev
        k_arr[i], d_arr[i] = k_prev, d_prev
    return k_arr, d_arr, 3 * k_arr - 2 * d_arr


def rsi(close, n: int = 14) -> np.ndarray:
    a = _arr(close)
    out = np.full_like(a, np.nan)
    if len(a) <= n:
        return out
    diff = np.diff(a)
    gain = np.where(diff > 0, diff, 0.0)
    loss = np.where(diff < 0, -diff, 0.0)
    ag, al = gain[:n].mean(), loss[:n].mean()
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n, len(diff)):
        ag = (ag * (n - 1) + gain[i]) / n
        al = (al * (n - 1) + loss[i]) / n
        out[i + 1] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def wr(high, low, close, n: int = 14) -> np.ndarray:
    h, l, c = _arr(high), _arr(low), _arr(close)
    out = np.full_like(c, np.nan)
    for i in range(n - 1, len(c)):
        hh = h[i - n + 1:i + 1].max()
        ll = l[i - n + 1:i + 1].min()
        out[i] = 0.0 if hh == ll else (hh - c[i]) / (hh - ll) * 100.0
    return out


def bias(close, n: int = 6) -> np.ndarray:
    a = _arr(close)
    m = ma(a, n)
    with np.errstate(invalid="ignore", divide="ignore"):
        return (a - m) / m * 100.0
