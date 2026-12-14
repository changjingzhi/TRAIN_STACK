"""K 线图表（pyqtgraph 自绘）

- 主图：蜡烛 + MA/BOLL + 买卖标注 + 成本线
- 副图：成交量 / MACD
- 十字光标联动读数、滚轮缩放、拖动平移
- 只渲染调用方传入的"已揭示"K 线（不泄露未来数据）
"""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..domain import indicators as ind
from ..domain.matcher import Bar

UP = "#f6465d"      # 红涨
DOWN = "#0ecb81"    # 绿跌
GRID = (60, 70, 85, 110)
MA_COLORS = {"MA5": "#f0b90b", "MA10": "#38bdf8", "MA20": "#c084fc", "MA60": "#94a3b8"}
DIF_COLOR = "#eaecef"     # 同花顺：DIF 白
DEA_COLOR = "#f0b90b"     # 同花顺：DEA 黄
BG = "#0b0e11"


def fmt_compact(v: float) -> str:
    """成交量紧凑写法：3.67M / 15M / 820K（替代 1.5e+07 这种看不懂的科学计数）"""
    a = abs(v)
    if a >= 1e9:
        num, unit = v / 1e9, "B"
    elif a >= 1e6:
        num, unit = v / 1e6, "M"
    elif a >= 1e3:
        num, unit = v / 1e3, "K"
    else:
        return f"{v:.0f}"
    s = f"{num:.2f}".rstrip("0").rstrip(".")
    return f"{s}{unit}"


class DateAxis(pg.AxisItem):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dates: list[str] = []

    def tickStrings(self, values, scale, spacing):
        out = []
        for v in values:
            i = int(round(v))
            out.append(self.dates[i] if 0 <= i < len(self.dates) else "")
        return out


class VolumeAxis(pg.AxisItem):
    """成交量轴：刻度按 K/M/B 显示（5M、10M、15M）"""

    def tickStrings(self, values, scale, spacing):
        return [fmt_compact(v) for v in values]


class SmartAxis(pg.AxisItem):
    """副图共用轴：数值 ≥ 1 万（成交量）用 K/M，否则保持默认小数刻度"""

    def tickStrings(self, values, scale, spacing):
        if all(abs(v) < 1e4 for v in values):
            return super().tickStrings(values, scale, spacing)
        return [fmt_compact(v) for v in values]


class CandleItem(pg.GraphicsObject):
    def __init__(self):
        super().__init__()
        self.picture = QtGui.QPicture()
        self._bounds = QtCore.QRectF()

    def set_data(self, opens, highs, lows, closes):
        n = len(closes)
        self.picture = QtGui.QPicture()
        if n == 0:
            self._bounds = QtCore.QRectF()
            self.informViewBoundsChanged()
            self.update()
            return
        p = QtGui.QPainter(self.picture)
        w = 0.32
        up_pen = pg.mkPen(UP)
        dn_pen = pg.mkPen(DOWN)
        up_brush = pg.mkBrush(UP)
        dn_brush = pg.mkBrush(DOWN)
        for i in range(n):
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
            rising = c >= o
            p.setPen(up_pen if rising else dn_pen)
            p.drawLine(QtCore.QPointF(i, l), QtCore.QPointF(i, h))
            p.setBrush(up_brush if rising else dn_brush)
            top, bot = max(o, c), min(o, c)
            if abs(top - bot) < 1e-9:
                p.drawLine(QtCore.QPointF(i - w, c), QtCore.QPointF(i + w, c))
            else:
                p.drawRect(QtCore.QRectF(i - w, bot, w * 2, top - bot))
        p.end()
        lo, hi = float(np.min(lows)), float(np.max(highs))
        self._bounds = QtCore.QRectF(-1, lo, n + 1, max(hi - lo, 1e-6))
        self.informViewBoundsChanged()
        self.update()

    def paint(self, painter, *args):
        self.picture.play(painter)

    def boundingRect(self) -> QtCore.QRectF:
        return self._bounds


class VolumeItem(pg.GraphicsObject):
    def __init__(self):
        super().__init__()
        self.picture = QtGui.QPicture()
        self._bounds = QtCore.QRectF()

    def set_data(self, opens, closes, volumes):
        n = len(closes)
        self.picture = QtGui.QPicture()
        if n == 0:
            self._bounds = QtCore.QRectF()
            self.informViewBoundsChanged()
            self.update()
            return
        p = QtGui.QPainter(self.picture)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        for i in range(n):
            p.setBrush(pg.mkBrush(UP if closes[i] >= opens[i] else DOWN))
            p.drawRect(QtCore.QRectF(i - 0.32, 0, 0.64, volumes[i]))
        p.end()
        self._bounds = QtCore.QRectF(-1, 0, n + 1, max(float(np.max(volumes)), 1.0))
        self.informViewBoundsChanged()
        self.update()

    def paint(self, painter, *args):
        self.picture.play(painter)

    def boundingRect(self) -> QtCore.QRectF:
        return self._bounds


class KLineChart(QtWidgets.QWidget):
    """主图 + 成交量 + MACD 三联动图"""

    def __init__(self, parent=None):
        super().__init__(parent)
        # antialias=True：MA / MACD 折线平滑，不再有硬边锯齿（原软件观感）
        pg.setConfigOptions(antialias=True, background=BG, foreground="#848e9c")
        self.bars: list[Bar] = []
        self.markers: list[dict] = []
        self.cost_line: float | None = None
        self.limit_up: float | None = None
        self.limit_down: float | None = None
        self.ma_periods = (5, 10, 20)
        self.show_boll = False
        self.sub_mode = "MACD"
        self._sub_cache: dict[str, tuple] = {}
        self._vol_ma: dict[str, np.ndarray] = {}
        self._in_view_sync = False

        self._build_ui()

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        self.info = QtWidgets.QLabel("—")
        self.info.setObjectName("dim")
        self.info.setStyleSheet("padding: 2px 6px; color:#848e9c;")
        self.info.setMinimumHeight(18)
        lay.addWidget(self.info)

        self.gw = pg.GraphicsLayoutWidget()
        lay.addWidget(self.gw, 1)

        self.ax_date = DateAxis(orientation="bottom")
        self.ax_date.setPen(GRID)
        self.ax_date.setTextPen("#848e9c")

        self.p_main = self.gw.addPlot(row=0, col=0)
        self.p_vol = self.gw.addPlot(row=1, col=0,
                                     axisItems={"left": VolumeAxis(orientation="left")})
        self.p_sub = self.gw.addPlot(row=2, col=0,
                                     axisItems={"bottom": self.ax_date,
                                                "left": SmartAxis(orientation="left")})
        # 副图比例对齐同花顺：主图压缩一点，MACD 给足高度才看得清
        self.gw.ci.layout.setRowStretchFactor(0, 5)
        self.gw.ci.layout.setRowStretchFactor(1, 1)
        self.gw.ci.layout.setRowStretchFactor(2, 2.4)

        for p in (self.p_main, self.p_vol, self.p_sub):
            p.showGrid(x=True, y=True, alpha=0.5)
            p.hideAxis("bottom")
            p.setMouseEnabled(x=True, y=False)
            p.setMenuEnabled(False)
            p.setDownsampling(auto=True, mode="peak")
            p.setClipToView(True)
            p.getViewBox().setBorder(pg.mkPen((40, 46, 56)))
            for side in ("left", "bottom"):
                axis = p.getAxis(side)
                axis.setPen(pg.mkPen((72, 82, 98)))
                axis.setTextPen("#848e9c")
        self.p_sub.showAxis("bottom")
        self.p_sub.getAxis("bottom").setHeight(22)
        self.p_main.setXLink(self.p_sub)
        self.p_vol.setXLink(self.p_sub)

        # 竖向网格：轴被隐藏后 pyqtgraph 不再画竖线，这里按日期刻度手动补
        self._vgrid: dict[int, list[pg.InfiniteLine]] = {}
        self._grid_pen = pg.mkPen((72, 82, 98, 130))
        for plot in (self.p_main, self.p_vol):
            self._vgrid[id(plot)] = []
            plot.getViewBox().sigXRangeChanged.connect(
                lambda *_a, p=plot: self._update_vgrid(p))

        self.candles = CandleItem()
        self.p_main.addItem(self.candles)

        # 持仓区间色块：从开仓那根到最新一根（买入→卖出）
        self.hold_region = pg.LinearRegionItem(
            values=(0, 0), movable=False,
            brush=pg.mkBrush(31, 42, 58, 90), pen=pg.mkPen(None))
        self.hold_region.setZValue(-20)
        self.p_main.addItem(self.hold_region, ignoreBounds=True)
        self.hold_region.setVisible(False)

        self.vol_bars = VolumeItem()
        self.p_vol.addItem(self.vol_bars)
        # 成交量均线（量 MA5 / MA10，参考软件在成交量窗内展示，单位为 K/M）
        self.vol_ma5 = self.p_vol.plot([], [], name="量MA5",
                                       pen=pg.mkPen(MA_COLORS["MA5"], width=1.0),
                                       antialias=True)
        self.vol_ma10 = self.p_vol.plot([], [], name="量MA10",
                                        pen=pg.mkPen(MA_COLORS["MA10"], width=1.0),
                                        antialias=True)
        self.vol_legend = pg.TextItem("", color="#c7d0dc", anchor=(0, 0),
                                      fill=pg.mkBrush(11, 14, 17, 175),
                                      border=pg.mkPen((60, 70, 85, 120)))
        self.vol_legend.setFont(QtGui.QFont("Consolas", 8))
        self.vol_legend.setZValue(60)
        self.p_vol.addItem(self.vol_legend, ignoreBounds=True)

        self.ma_items: dict[str, pg.PlotDataItem] = {}
        self.boll_items: list[pg.PlotDataItem] = []
        self.marker_item = pg.ScatterPlotItem(size=11, pxMode=True)
        self.p_main.addItem(self.marker_item)
        self._marker_labels: list[pg.TextItem] = []
        self.cost_item = pg.InfiniteLine(angle=0, pen=pg.mkPen("#f0b90b", width=1,
                                                               style=QtCore.Qt.PenStyle.DashLine))
        self.p_main.addItem(self.cost_item)
        self.cost_item.setVisible(False)
        self.limit_items = [
            pg.InfiniteLine(angle=0, pen=pg.mkPen("#f6465d", width=1,
                                                  style=QtCore.Qt.PenStyle.DotLine)),
            pg.InfiniteLine(angle=0, pen=pg.mkPen("#0ecb81", width=1,
                                                  style=QtCore.Qt.PenStyle.DotLine)),
        ]
        for it in self.limit_items:
            self.p_main.addItem(it)
            it.setVisible(False)

        # MACD 柱：纯色平涂（pen=None），不要描边/立体感；柱子加宽贴近同花顺
        self.macd_hist = pg.BarGraphItem(x=[], height=[], width=0.72,
                                         brush="#f6465d", pen=pg.mkPen(None))
        self.p_sub.addItem(self.macd_hist)
        # MACD 零轴：细虚线，区分红绿柱
        self.macd_zero = pg.InfiniteLine(
            angle=0, pen=pg.mkPen((104, 116, 132, 170), width=1,
                                   style=QtCore.Qt.PenStyle.DashLine))
        self.macd_zero.setZValue(-5)
        self.p_sub.addItem(self.macd_zero, ignoreBounds=True)
        # 同花顺配色：DIF 白、DEA 黄
        self.macd_dif = self.p_sub.plot([], [], pen=pg.mkPen(DIF_COLOR, width=1.4),
                                        name="DIF", antialias=True)
        self.macd_dea = self.p_sub.plot([], [], pen=pg.mkPen(DEA_COLOR, width=1.4),
                                        name="DEA", antialias=True)
        # 副图图例：MACD(12,26,9) DIF/DEA/MACD 数值（跟随十字光标）
        self.sub_legend = pg.TextItem("", color="#c7d0dc", anchor=(0, 0),
                                      fill=pg.mkBrush(11, 14, 17, 175),
                                      border=pg.mkPen((60, 70, 85, 120)))
        self.sub_legend.setFont(QtGui.QFont("Consolas", 8))
        self.sub_legend.setZValue(60)
        self.p_sub.addItem(self.sub_legend, ignoreBounds=True)

        self.vline = pg.InfiniteLine(angle=90, pen=pg.mkPen((120, 130, 145, 120),
                                                            style=QtCore.Qt.PenStyle.DashLine))
        self.hline = pg.InfiniteLine(angle=0, pen=pg.mkPen((120, 130, 145, 120),
                                                           style=QtCore.Qt.PenStyle.DashLine))
        self.p_main.addItem(self.vline, ignoreBounds=True)
        self.p_main.addItem(self.hline, ignoreBounds=True)
        self.vline.setVisible(False)
        self.hline.setVisible(False)
        self.gw.scene().sigMouseMoved.connect(self._on_mouse)
        # 副图缩放/平移时：图例贴左上角、主图 Y 轴跟随、副图自动缩放
        self.p_sub.getViewBox().sigRangeChanged.connect(self._on_view_changed)

    # ------------------------------------------------------------ 竖网格
    def _update_vgrid(self, plot) -> None:
        """按底部日期轴的刻度位置画竖线，保证与标签对齐"""
        if not self.ax_date.dates:
            return
        vb = plot.getViewBox()
        try:
            (x0, x1), _ = vb.viewRange()
            res = self.ax_date.tickValues(x0, x1, max(1, int(vb.width())))
        except Exception:
            return
        # pyqtgraph 不同版本返回结构不同：可能是 (levels, spacing) / (levels, spacing, spec)，
        # levels 里也可能是 (值, 文本) 或嵌套列表，这里统一拍平
        levels = res[0] if isinstance(res, (tuple, list)) and res else []

        def _flatten(node, out: list[float]) -> None:
            if isinstance(node, (int, float)):
                out.append(float(node))
            elif isinstance(node, (list, tuple)):
                for child in node:
                    _flatten(child, out)

        flat: list[float] = []
        _flatten(levels, flat)
        values = sorted({v for v in flat if x0 <= v <= x1})
        lines = self._vgrid.setdefault(id(plot), [])
        while len(lines) < len(values):
            line = pg.InfiniteLine(angle=90, pen=self._grid_pen)
            line.setZValue(-10)
            plot.addItem(line, ignoreBounds=True)
            lines.append(line)
        for i, line in enumerate(lines):
            if i < len(values):
                line.setPos(values[i])
                line.setVisible(True)
            else:
                line.setVisible(False)

    # ------------------------------------------------------------ 数据
    def set_series(self, bars: list[Bar], markers: list[dict] | None = None,
                   cost: float | None = None, show_last: int = 120,
                   visible_from: int = 0, hold_from: int | None = None) -> None:
        self.bars = bars
        self.markers = markers or []
        self.cost_line = cost
        n = len(bars)
        if n == 0:
            self._sub_cache = {}
            self._vol_ma = {}
            self.sub_legend.setText("")
            self.vol_legend.setText("")
            self.info.setText("—")
            return
        o = np.array([b.open for b in bars])
        h = np.array([b.high for b in bars])
        l = np.array([b.low for b in bars])
        c = np.array([b.close for b in bars])
        v = np.array([b.volume for b in bars])

        self.ax_date.dates = [b.date for b in bars]
        self.candles.set_data(o, h, l, c)
        self.vol_bars.set_data(o, c, v)
        # 成交量均线：量 MA5 / MA10
        self._vol_ma = {"MA5": ind.ma(v, 5), "MA10": ind.ma(v, 10)}
        self.vol_ma5.setData(np.arange(n), self._vol_ma["MA5"])
        self.vol_ma10.setData(np.arange(n), self._vol_ma["MA10"])

        # MA
        for key in list(self.ma_items):
            self.p_main.removeItem(self.ma_items.pop(key))
        for period in self.ma_periods:
            line = ind.ma(c, period)
            item = self.p_main.plot(np.arange(n), line, name=f"MA{period}",
                                    pen=pg.mkPen(MA_COLORS.get(f"MA{period}", "#94a3b8"),
                                                 width=1.3), antialias=True)
            self.ma_items[f"MA{period}"] = item

        for item in self.boll_items:
            self.p_main.removeItem(item)
        self.boll_items = []
        if self.show_boll:
            lo, mid, hi = ind.boll(c, 20, 2)
            for arr, col in ((hi, "#c084fc"), (mid, "#f0b90b"), (lo, "#c084fc")):
                self.boll_items.append(self.p_main.plot(np.arange(n), arr,
                                                        pen=pg.mkPen(col, width=1.2),
                                                        antialias=True))

        # 副图（缓存指标序列，供图例跟随光标取数，避免每帧重算）
        self._sub_cache = {}
        if self.sub_mode == "MACD":
            dif, dea, hist = ind.macd(c)
            self._sub_cache["MACD"] = (dif, dea, hist)
            colors = [UP if x >= 0 else DOWN for x in np.nan_to_num(hist)]
            self.p_sub.removeItem(self.macd_hist)
            self.macd_hist = pg.BarGraphItem(x=np.arange(n), height=np.nan_to_num(hist),
                                             width=0.72, brushes=colors,
                                             pen=pg.mkPen(None))
            self.p_sub.addItem(self.macd_hist)
            self.macd_dif.setData(np.arange(n), dif)
            self.macd_dea.setData(np.arange(n), dea)
            self.macd_dif.setVisible(True)
            self.macd_dea.setVisible(True)
            self.macd_zero.setVisible(True)
        elif self.sub_mode == "KDJ":
            k, d, j = ind.kdj(h, l, c)
            self._sub_cache["KDJ"] = (k, d, j)
            self.p_sub.removeItem(self.macd_hist)
            self.macd_dif.setData(np.arange(n), k)
            self.macd_dea.setData(np.arange(n), d)
            self.macd_dif.setVisible(True)
            self.macd_dea.setVisible(True)
            self.macd_zero.setVisible(False)
        elif self.sub_mode == "RSI":
            r = ind.rsi(c)
            self._sub_cache["RSI"] = (r,)
            self.p_sub.removeItem(self.macd_hist)
            self.macd_dif.setData(np.arange(n), r)
            self.macd_dea.setData(np.arange(n), np.full(n, 50.0))
            self.macd_dif.setVisible(True)
            self.macd_dea.setVisible(True)
            self.macd_zero.setVisible(False)
        else:  # VOL
            # 成交量副图：柱 + 量 MA5/MA10（与上方成交量窗一致）
            v5, v10 = self._vol_ma["MA5"], self._vol_ma["MA10"]
            self._sub_cache["VOL"] = (v, v5, v10)
            colors = [UP if c[i] >= o[i] else DOWN for i in range(n)]
            self.p_sub.removeItem(self.macd_hist)
            self.macd_hist = pg.BarGraphItem(x=np.arange(n), height=v,
                                             width=0.72, brushes=colors,
                                             pen=pg.mkPen(None))
            self.p_sub.addItem(self.macd_hist)
            self.macd_dif.setData(np.arange(n), v5)
            self.macd_dea.setData(np.arange(n), v10)
            self.macd_dif.setVisible(True)
            self.macd_dea.setVisible(True)
            self.macd_zero.setVisible(False)

        # 买卖标注
        spots = []
        for m in self._marker_labels:
            try:
                self.p_main.removeItem(m)
            except Exception:
                pass
        self._marker_labels = []
        for m in self.markers[-40:]:
            idx = m.get("index")
            if idx is None or not (0 <= idx < n):
                continue
            is_buy = m.get("side") == "buy"
            price = m["price"]
            y = bars[idx].low * 0.996 if is_buy else bars[idx].high * 1.004
            spots.append({"pos": (idx, y), "symbol": "t1" if is_buy else "t",
                          "brush": pg.mkBrush(UP if is_buy else DOWN),
                          "pen": pg.mkPen(None), "size": 11})
            txt = self._marker_text(m, is_buy, price)
            txt.setPos(idx, y)
            self.p_main.addItem(txt)
            self._marker_labels.append(txt)
        self.marker_item.setData(spots)

        # 持仓区间色块（买入→当前的持有区间）
        if hold_from is not None and 0 <= hold_from <= n - 1:
            self.hold_region.setRegion((hold_from - 0.5, n - 0.5))
            self.hold_region.setVisible(True)
        else:
            self.hold_region.setVisible(False)

        # 成本线 / 涨跌停
        if cost and cost > 0:
            self.cost_item.setValue(cost)
            self.cost_item.setVisible(True)
        else:
            self.cost_item.setVisible(False)
        last = bars[-1]
        pre = last.preclose or last.close
        self.limit_up = last.high if False else None
        self.limit_items[0].setVisible(False)
        self.limit_items[1].setVisible(False)

        # 视角：最新一根 K 线固定落在窗口中间；随机训练时左侧不暴露更早历史。
        # 已揭示数据不足一个窗口时允许左侧出现空白（left 可为负），否则可视窗口
        # 会缩得只剩一两根宽度，把单根 K 线拉成「巨大一根」。
        window = max(20, show_last)
        half = window // 2
        left = n - half
        if visible_from and visible_from > 0:
            left = max(visible_from, left)      # 左边界不得越过 warmup 限制
        right = max(2 * n - left, left + window)   # 窗口至少 window 根宽
        self.p_sub.setXRange(left - 1, right, padding=0)
        self._auto_y()
        self._auto_sub_y()
        self._fit_labels()
        self._update_vgrid(self.p_main)
        self._update_vgrid(self.p_vol)
        # 刷新后十字光标回到隐藏态，数据条/图例回到「当天」，避免与旧位置错位
        self.vline.setVisible(False)
        self.hline.setVisible(False)
        self._set_sub_legend(None)
        self._set_vol_legend(None)
        # 顶部数据条默认显示「当天」的开高低收/量/MA；进入下一交易日即刷新
        self._set_info(None)

    # ------------------------------------------------------------ 视图联动
    def _on_view_changed(self, *_a) -> None:
        """X 轴缩放/平移后：图例贴左上、主图 Y 轴按新范围重算、副图自动缩放

        修复「缩放时 K 线超出视野 / 看不全」——以前 Y 只在 set_series 时算一次。
        """
        if self._in_view_sync:
            return
        self._in_view_sync = True
        try:
            self._place_sub_legend()
            if not self.bars:
                return
            self._auto_y()
            self._auto_sub_y()
        finally:
            self._in_view_sync = False

    # ------------------------------------------------------------ 副图图例
    def _place_sub_legend(self) -> None:
        """把副图/成交量图例贴在各自视窗左上角（不受缩放影响）"""
        try:
            (x0, _x1), (_y0, y1) = self.p_sub.getViewBox().viewRange()
        except Exception:
            return
        self.sub_legend.setPos(x0, y1)
        try:
            (vx0, _vx1), (_vy0, vy1) = self.p_vol.getViewBox().viewRange()
        except Exception:
            return
        self.vol_legend.setPos(vx0, vy1)

    def _set_sub_legend(self, idx: int | None = None) -> None:
        """副图图例文本：MACD(12,26,9) DIF/DEA/MACD 数值；idx=None 取最新一根"""
        if not self.bars:
            self.sub_legend.setText("")
            return
        i = len(self.bars) - 1 if idx is None else min(max(idx, 0), len(self.bars) - 1)
        gray = "#848e9c"
        try:
            if self.sub_mode == "MACD" and "MACD" in self._sub_cache:
                dif, dea, hist = self._sub_cache["MACD"]
                v = float(np.nan_to_num(hist[i], nan=0.0))
                col = UP if v >= 0 else DOWN
                # 顺序与同花顺一致：MACD(12,26,9) MACD / DIF / DEA
                html = (f'<span style="color:{gray}">MACD(12,26,9)</span>　'
                        f'<span style="color:{gray}">MACD</span> '
                        f'<span style="color:{col}">{v:+.3f}</span>　'
                        f'<span style="color:{gray}">DIF</span> '
                        f'<span style="color:{DIF_COLOR}">{dif[i]:+.3f}</span>　'
                        f'<span style="color:{gray}">DEA</span> '
                        f'<span style="color:{DEA_COLOR}">{dea[i]:+.3f}</span>')
            elif self.sub_mode == "KDJ" and "KDJ" in self._sub_cache:
                k, d, j = self._sub_cache["KDJ"]
                html = (f'<span style="color:{gray}">KDJ(9,3,3)</span>　'
                        f'<span style="color:#f0b90b">K {k[i]:.2f}</span>　'
                        f'<span style="color:#38bdf8">D {d[i]:.2f}</span>　'
                        f'<span style="color:#c084fc">J {j[i]:.2f}</span>')
            elif self.sub_mode == "RSI" and "RSI" in self._sub_cache:
                (r,) = self._sub_cache["RSI"]
                html = (f'<span style="color:{gray}">RSI(14)</span>　'
                        f'<span style="color:#f0b90b">{r[i]:.2f}</span>')
            elif self.sub_mode == "VOL" and "VOL" in self._sub_cache:
                _v, v5, v10 = self._sub_cache["VOL"]

                def _vfmt(arr) -> str:
                    x = float(arr[i]) if i < len(arr) else float("nan")
                    return fmt_compact(x) if np.isfinite(x) else "—"

                html = (f'<span style="color:{gray}">成交量</span>　'
                        f'<span style="color:{MA_COLORS["MA5"]}">量MA5 '
                        f'{_vfmt(v5)}</span>　'
                        f'<span style="color:{MA_COLORS["MA10"]}">量MA10 '
                        f'{_vfmt(v10)}</span>')
            else:
                self.sub_legend.setText("")
                return
            self.sub_legend.setHtml(html)
        except (IndexError, KeyError, TypeError, ValueError):
            self.sub_legend.setText("")
            return
        self._place_sub_legend()

    def _set_vol_legend(self, idx: int | None = None) -> None:
        """成交量图例：量 MA5 / MA10（K/M 单位）；idx=None 取最新一根"""
        if not self.bars or not self._vol_ma:
            self.vol_legend.setText("")
            return
        i = len(self.bars) - 1 if idx is None else min(max(idx, 0), len(self.bars) - 1)
        parts = ['<span style="color:#848e9c">量</span>']
        for key, color in (("MA5", MA_COLORS["MA5"]), ("MA10", MA_COLORS["MA10"])):
            arr = self._vol_ma.get(key)
            if arr is None or i >= len(arr) or not np.isfinite(arr[i]):
                continue
            parts.append(f'<span style="color:{color}">{key} '
                         f'{fmt_compact(float(arr[i]))}</span>')
        if len(parts) == 1:
            self.vol_legend.setText("")
            return
        self.vol_legend.setHtml("　".join(parts))
        self._place_sub_legend()

    def _marker_text(self, m: dict, is_buy: bool, price: float) -> pg.TextItem:
        """小字号标注框：开仓一行；平仓+盈亏两行（整块一个框）"""
        if is_buy:
            color = UP
            text = f"开仓: {price:.3f}"
            anchor = (0.5, 0.0)
        else:
            pnl = m.get("pnl")
            pnl = 0.0 if pnl is None else pnl
            pct = m.get("pnl_pct", 0.0)
            color = UP if pnl >= 0 else DOWN
            text = f"平仓: {price:.3f}\n盈亏: {pnl:,.2f} ({pct:+.2f}%)"
            anchor = (0.5, 1.0)
        item = pg.TextItem(text, color=color, anchor=anchor,
                           fill=pg.mkBrush(13, 18, 24, 215),
                           border=pg.mkPen(color))
        item.textItem.setFont(QtGui.QFont("Microsoft YaHei UI", 7))
        return item

    def _auto_y(self) -> None:
        if not self.bars:
            return
        view = self.p_sub.getViewBox().viewRange()[0]
        i0, i1 = max(0, int(view[0])), min(len(self.bars), int(view[1]) + 1)
        seg = self.bars[i0:i1] or self.bars
        lo = min(b.low for b in seg)
        hi = max(b.high for b in seg)
        span = (hi - lo) or 1.0
        # 给买卖标注文字留出空间：平仓/盈亏是两行，开仓一行
        recent = self.markers[-40:]
        pad_bottom = span * (0.20 if any(m.get("side") == "buy" for m in recent) else 0.08)
        pad_top = span * (0.32 if any(m.get("side") == "sell" for m in recent) else 0.08)
        self.p_main.setYRange(lo - pad_bottom, hi + pad_top, padding=0)

    def _visible_slice(self) -> tuple[int, int]:
        """当前 X 可视范围对应的 bar 下标区间 [i0, i1)"""
        n = len(self.bars)
        if n == 0:
            return 0, 0
        x0, x1 = self.p_sub.getViewBox().viewRange()[0]
        i0 = max(0, int(np.floor(x0)))
        i1 = min(n, int(np.ceil(x1)) + 1)
        if i1 <= i0:
            return 0, n
        return i0, i1

    def _auto_sub_y(self) -> None:
        """成交量 / 副图 Y 轴按**当前可视区间**定标（动态跟随缩放/平移）

        以前用 enableAutoRange，pyqtgraph 会按全部已揭示数据算范围：
        数据一多，可视区间的 MACD 只占整个范围的一小条，
        线条就被压成一条几乎水平的弧线（看起来“过于平滑”）。
        """
        if not self.bars:
            return
        i0, i1 = self._visible_slice()
        # 成交量（含量 MA5/MA10，均线取可视区间内的值避免超界）
        vols = [b.volume for b in self.bars[i0:i1]]
        vmax = max(vols) if vols else 0.0
        for arr in self._vol_ma.values():
            seg = np.asarray(arr[i0:i1], dtype="float64")
            seg = seg[np.isfinite(seg)]
            if seg.size:
                vmax = max(vmax, float(seg.max()))
        self.p_vol.setYRange(0.0, max(float(vmax) * 1.06, 1.0), padding=0)
        # 副图指标
        key = self.sub_mode
        if key not in self._sub_cache:
            return
        segs = [np.asarray(a[i0:i1], dtype="float64") for a in self._sub_cache[key]]
        vals = np.concatenate(segs) if segs else np.array([])
        vals = vals[np.isfinite(vals)]
        if vals.size == 0:
            return
        lo, hi = float(vals.min()), float(vals.max())
        if self.sub_mode == "MACD":
            lo, hi = min(lo, 0.0), max(hi, 0.0)
        elif self.sub_mode == "VOL":
            lo = min(lo, 0.0)
        elif self.sub_mode in ("KDJ", "RSI"):
            lo, hi = min(lo, 0.0), max(hi, 100.0)
        span = (hi - lo) or 1.0
        self.p_sub.setYRange(lo - span * 0.10, hi + span * 0.10, padding=0)

    def _fit_labels(self) -> None:
        """把超出绘图区的买卖标注文字自动挪回可见范围（否则会被上边框截掉）"""
        if not self._marker_labels:
            return
        vb = self.p_main.getViewBox()
        rect = vb.sceneBoundingRect()
        if rect.height() <= 40 or rect.width() <= 40:
            return
        y0, y1 = vb.viewRange()[1]
        per_px = (y1 - y0) / rect.height()
        x0, x1 = vb.viewRange()[0]
        per_px_x = (x1 - x0) / rect.width()
        for it in self._marker_labels:
            r = it.sceneBoundingRect()
            px = it.pos()
            if r.top() < rect.top() + 2:                 # 顶部超界 → 下移
                it.setPos(px.x(), px.y() - (rect.top() + 2 - r.top()) * per_px)
            elif r.bottom() > rect.bottom() - 2:         # 底部超界 → 上移
                it.setPos(px.x(), px.y() + (r.bottom() - rect.bottom() + 2) * per_px)
            r = it.sceneBoundingRect()
            px = it.pos()
            if r.left() < rect.left() + 2:               # 左侧超界 → 右移
                it.setPos(px.x() + (rect.left() + 2 - r.left()) * per_px_x, px.y())
            elif r.right() > rect.right() - 2:           # 右侧超界 → 左移
                it.setPos(px.x() - (r.right() - rect.right() + 2) * per_px_x, px.y())

    def set_ma_periods(self, periods: tuple[int, ...]) -> None:
        self.ma_periods = periods
        if self.bars:
            self.set_series(self.bars, self.markers, self.cost_line)

    def set_sub_mode(self, mode: str) -> None:
        self.sub_mode = mode
        if self.bars:
            self.set_series(self.bars, self.markers, self.cost_line)

    def set_boll(self, on: bool) -> None:
        self.show_boll = on
        if self.bars:
            self.set_series(self.bars, self.markers, self.cost_line)

    def reset_view(self, show_last: int = 120) -> None:
        if self.bars:
            self.set_series(self.bars, self.markers, self.cost_line, show_last)

    # ------------------------------------------------------------ 顶部数据条
    def _set_info(self, idx: int | None = None) -> None:
        """数据条：开高低收/量/MA。idx=None 取最新一根（进入下一交易日即刷新）"""
        if not self.bars:
            self.info.setText("—")
            return
        i = len(self.bars) - 1 if idx is None else min(max(idx, 0), len(self.bars) - 1)
        bar = self.bars[i]
        chg = ((bar.close / bar.preclose - 1) * 100) if bar.preclose else 0.0
        parts = [
            f"{bar.date}",
            f"开 {bar.open:.2f}", f"高 {bar.high:.2f}", f"低 {bar.low:.2f}",
            f"收 {bar.close:.2f}",
            f"{chg:+.2f}%",
            f"量 {fmt_compact(bar.volume)}",
        ]
        for period in self.ma_periods:
            if i >= period - 1:
                ma_val = float(np.mean([b.close for b in self.bars[i - period + 1:i + 1]]))
                parts.append(f"MA{period} {ma_val:.2f}")
        if bar.tradestatus == 0:
            parts.append("停牌")
        self.info.setText("　".join(parts))

    # ------------------------------------------------------------ 交互
    def _on_mouse(self, pos) -> None:
        if not self.bars:
            return
        # 主图/成交量/副图任一窗格内移动都按 X 坐标联动读数
        over_main = self.p_main.sceneBoundingRect().contains(pos)
        i = None
        for plot in (self.p_main, self.p_vol, self.p_sub):
            if plot.sceneBoundingRect().contains(pos):
                j = int(round(plot.getViewBox().mapSceneToView(pos).x()))
                if 0 <= j < len(self.bars):
                    i = j
                break
        if i is None:
            self.vline.setVisible(False)
            self.hline.setVisible(False)
            self._set_sub_legend(None)
            self._set_vol_legend(None)
            self._set_info(None)
            return
        self.vline.setPos(i)
        self.vline.setVisible(True)
        if over_main:
            pt = self.p_main.getViewBox().mapSceneToView(pos)
            self.hline.setPos(pt.y())
            self.hline.setVisible(True)
        else:
            self.hline.setVisible(False)
        self._set_info(i)
        self._set_sub_legend(i)
        self._set_vol_legend(i)


class ChartPanel(QtWidgets.QWidget):
    """图表 + 指标工具栏"""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(4)

        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(4)
        self.ma_buttons: list[QtWidgets.QPushButton] = []
        for period in (5, 10, 20, 60):
            b = QtWidgets.QPushButton(f"MA{period}")
            b.setCheckable(True)
            b.setChecked(period in (5, 10, 20))
            b.setFixedHeight(22)
            b.clicked.connect(self._update_ma)
            bar.addWidget(b)
            self.ma_buttons.append(b)
        self.btn_boll = QtWidgets.QPushButton("BOLL")
        self.btn_boll.setCheckable(True)
        self.btn_boll.setFixedHeight(22)
        self.btn_boll.clicked.connect(
            lambda: self.chart.set_boll(self.btn_boll.isChecked()))
        bar.addWidget(self.btn_boll)

        bar.addSpacing(12)
        self.sub_combo = QtWidgets.QComboBox()
        self.sub_combo.addItems(["MACD", "KDJ", "RSI", "VOL"])
        self.sub_combo.setFixedHeight(22)
        self.sub_combo.currentTextChanged.connect(self.chart_set_sub)
        bar.addWidget(self.sub_combo)
        bar.addStretch(1)

        # 浮动盈亏框：有持仓（买入→卖出之间）才显示
        self.lbl_pnl = QtWidgets.QLabel("浮动盈亏 +0.00")
        self.lbl_pnl.setObjectName("pnlbox")
        self.lbl_pnl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_pnl.setFixedHeight(24)
        self.lbl_pnl.setMinimumWidth(170)
        self._set_pnl_style("#848e9c")
        self.lbl_pnl.hide()
        bar.addWidget(self.lbl_pnl)
        bar.addSpacing(8)

        self.btn_reset = QtWidgets.QPushButton("重置图表")
        self.btn_reset.setFixedHeight(22)
        bar.addWidget(self.btn_reset)
        lay.addLayout(bar)

        self.chart = KLineChart()
        lay.addWidget(self.chart, 1)

    def _set_pnl_style(self, color: str) -> None:
        self.lbl_pnl.setStyleSheet(
            f"#pnlbox {{ background:#141c26; border:2px solid {color};"
            " border-radius:5px; padding:0 10px;"
            f" color:{color}; font-size:13px; font-weight:700; }}")

    def set_pnl(self, pnl: float, pct: float, holding: bool = False,
                qty: int = 0, cost: float = 0.0) -> None:
        """浮动盈亏框：买入后出现、清仓后隐藏（盈红亏绿）"""
        if not holding or qty <= 0:
            self.lbl_pnl.hide()
            return
        color = "#f6465d" if pnl >= 0 else "#0ecb81"
        if abs(pnl) < 0.005:
            color = "#eaecef"
        self.lbl_pnl.setText(
            f"浮动盈亏 {pnl:+,.2f} ({pct:+.2f}%)　{qty:,}股 @ {cost:.2f}")
        self._set_pnl_style(color)
        self.lbl_pnl.show()

    def chart_set_sub(self, mode: str) -> None:
        self.chart.set_sub_mode(mode)

    def _update_ma(self) -> None:
        periods = tuple(int(b.text()[2:]) for b in self.ma_buttons if b.isChecked())
        self.chart.set_ma_periods(periods)

    def set_series(self, bars, markers=None, cost=None, visible_from: int = 0,
                   hold_from: int | None = None) -> None:
        self.chart.set_series(bars, markers, cost, visible_from=visible_from,
                              hold_from=hold_from)
