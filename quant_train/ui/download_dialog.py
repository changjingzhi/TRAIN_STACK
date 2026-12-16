"""下载行情弹窗：输入 1~5 只股票代码，后台下载日线并自动导入股票池

设计要点
- **后台线程**：下载（baostock 网络请求）在 QThread 中执行，主界面照常训练；
  导入数据库在主线程完成（1~5 只 CSV，耗时可忽略），不跨线程共用 SQLite 连接
- **非模态、可关闭**：关掉本窗口不会中断下载，重新打开可看进度；完成后主窗口状态栏提示
- **自动入库**：每只下载完成后立即 `import_csv`，成功后出现在「新建训练」的标的列表与「管理数据」中
- 外观与记录弹窗一致：无边框深色卡片（不依赖系统标题栏）
"""
from __future__ import annotations

import time
from datetime import date
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .. import config
from ..db import Database
from ..downloader import (INDEX_DEFS, BaostockSession, DownloadResult,
                          download_index_symbol, download_symbol,
                          mark_index_board, parse_symbols)
from ..importer import import_csv
from ..service import TradingService
from .records_dialog import DIALOG_QSS, DialogHeader

DIALOG_EXTRA_QSS = """
QPushButton#dlStart { background: #1f6feb; border-color: #3b82f6; font-weight: 600; }
QPushButton#dlStart:hover { background: #2b7ff0; }
QPushButton#dlStart:disabled { background: #1a2331; border-color: #232a33; color: #5b6675; }
QPlainTextEdit#dlLog { font-family: Consolas, "Microsoft YaHei UI", monospace; }
"""


# ------------------------------------------------------------------ 后台线程
class DownloadWorker(QtCore.QThread):
    """后台下载：只做网络下载 + 写 CSV（不碰数据库，避免跨线程共用连接）"""

    stock_started = QtCore.Signal(int, int, str)   # 序号(从 1 起), 总数, 代码
    stock_done = QtCore.Signal(object)             # DownloadResult
    batch_done = QtCore.Signal(object)             # 汇总 dict

    def __init__(self, symbols: list[str], start: str, end: str,
                 outdir: str | Path, parent=None):
        super().__init__(parent)
        self.symbols = list(symbols)
        # 注意：不能用 self.start / self.end，会覆盖 QThread.start() 方法
        self.start_date = start
        self.end_date = end
        self.outdir = Path(outdir)
        self._cancel = False

    def cancel(self) -> None:
        """请求取消：当前这只下载完后停止（不打断已发出的网络请求）"""
        self._cancel = True

    def is_cancelled(self) -> bool:
        return self._cancel

    def run(self) -> None:  # noqa: D401
        results: list[DownloadResult] = []
        fatal = ""
        processed = 0
        total = len(self.symbols)
        try:
            with BaostockSession() as bs:
                for i, sym in enumerate(self.symbols, start=1):
                    if self._cancel:
                        break
                    self.stock_started.emit(i, total, sym)
                    res = download_symbol(bs, sym, self.start_date, self.end_date,
                                          self.outdir)
                    results.append(res)
                    processed = i
                    self.stock_done.emit(res)
        except Exception as exc:  # noqa: BLE001 - 登录失败 / 未安装 baostock 等
            fatal = str(exc)
        self.batch_done.emit({
            "results": results,
            "fatal": fatal,
            "cancelled": self._cancel and processed < total,
            "total": total,
            "processed": processed,
        })


class IndexWorker(QtCore.QThread):
    """后台增量更新 4 个大盘指数（只写 CSV，不碰数据库）"""

    index_started = QtCore.Signal(int, int, str, str)   # 序号, 总数, 代码, 名称
    index_done = QtCore.Signal(object)                  # DownloadResult(kind=index)
    batch_done = QtCore.Signal(object)

    def __init__(self, start: str, end: str, outdir: str | Path, parent=None):
        super().__init__(parent)
        self.start_date = start
        self.end_date = end
        self.outdir = Path(outdir)
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:  # noqa: D401
        results: list[DownloadResult] = []
        fatal = ""
        processed = 0
        total = len(INDEX_DEFS)
        try:
            with BaostockSession() as bs:
                for i, idx in enumerate(INDEX_DEFS, start=1):
                    if self._cancel:
                        break
                    self.index_started.emit(i, total, idx.symbol, idx.name)
                    res = download_index_symbol(bs, idx, self.start_date,
                                               self.end_date, self.outdir)
                    results.append(res)
                    processed = i
                    self.index_done.emit(res)
        except Exception as exc:  # noqa: BLE001
            fatal = str(exc)
        self.batch_done.emit({
            "results": results, "fatal": fatal,
            "cancelled": self._cancel and processed < total,
            "total": total, "processed": processed,
        })


# ------------------------------------------------------------------ 弹窗
class DownloadDialog(QtWidgets.QDialog):
    """下载行情（非模态）：关闭窗口不会中断后台下载"""

    data_imported = QtCore.Signal(str)       # 每成功导入一只
    status_message = QtCore.Signal(str)      # 状态栏文字（进度 / 结果）
    batch_finished = QtCore.Signal(dict)     # 整批结束（汇总）

    def __init__(self, db: Database, svc: TradingService, parent=None,
                 outdir: str | Path | None = None):
        super().__init__(parent)
        self.db = db
        self.svc = svc
        self.outdir = Path(outdir) if outdir else config.CSV_DIR
        self._worker: DownloadWorker | None = None
        self._index_worker: IndexWorker | None = None
        self._ok = 0
        self._fail = 0
        self._imported: list[str] = []
        self._total = 0
        self._t0 = 0.0
        self._cur_text = ""
        self._elapsed_timer = QtCore.QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

        self.setWindowTitle("下载行情")
        self.setObjectName("downloadDialog")
        self.resize(620, 496)
        self.setModal(False)
        self.setWindowFlags(QtCore.Qt.WindowType.Window
                            | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet(DIALOG_QSS + DIALOG_EXTRA_QSS)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        pal = self.palette()
        for role, color in (
            (QtGui.QPalette.ColorRole.Window, "#0b0e11"),
            (QtGui.QPalette.ColorRole.Base, "#0d1218"),
            (QtGui.QPalette.ColorRole.AlternateBase, "#10151b"),
            (QtGui.QPalette.ColorRole.WindowText, "#eaecef"),
            (QtGui.QPalette.ColorRole.Text, "#eaecef"),
            (QtGui.QPalette.ColorRole.ButtonText, "#eaecef"),
        ):
            pal.setColor(role, QtGui.QColor(color))
        self.setPalette(pal)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        # -------- 标题行 --------
        self.header = DialogHeader(self)
        bar = QtWidgets.QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 8, 6)
        bar.setSpacing(8)
        lbl_title = QtWidgets.QLabel("下载行情 · baostock")
        lbl_title.setObjectName("dlgTitle")
        bar.addWidget(lbl_title)
        lbl_sub = QtWidgets.QLabel("一次 1~5 只 · 后台下载 · 完成后自动导入股票池")
        lbl_sub.setObjectName("dim")
        bar.addWidget(lbl_sub)
        bar.addStretch(1)
        btn_close = QtWidgets.QPushButton("关闭")
        btn_close.setFixedSize(58, 22)
        btn_close.clicked.connect(self.close)
        bar.addWidget(btn_close)
        root.addWidget(self.header)

        # -------- 输入区 --------
        body = QtWidgets.QVBoxLayout()
        body.setContentsMargins(12, 10, 12, 10)
        body.setSpacing(8)
        root.addLayout(body)

        form = QtWidgets.QFormLayout()
        form.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
        form.setSpacing(8)
        self.ed_codes = QtWidgets.QPlainTextEdit()
        self.ed_codes.setFixedHeight(56)
        self.ed_codes.setTabChangesFocus(True)
        self.ed_codes.setPlaceholderText(
            "一行一个代码，或用空格 / 逗号分隔，例：600036.SH 000001 600519")
        form.addRow("股票代码（1~5 只）", self.ed_codes)

        d0, d1 = self._pool_range()
        self.ed_start = QtWidgets.QDateEdit()
        self.ed_end = QtWidgets.QDateEdit()
        for ed in (self.ed_start, self.ed_end):
            ed.setCalendarPopup(True)
            ed.setDisplayFormat("yyyy-MM-dd")
            ed.setDateRange(QtCore.QDate(1990, 1, 1), QtCore.QDate(2100, 12, 31))
        qd0 = QtCore.QDate.fromString(d0, "yyyy-MM-dd")
        qd1 = QtCore.QDate.fromString(d1, "yyyy-MM-dd")
        self.ed_start.setDate(qd0 if qd0.isValid() else QtCore.QDate(2020, 1, 1))
        self.ed_end.setDate(qd1 if qd1.isValid() else QtCore.QDate.currentDate())
        date_row = QtWidgets.QHBoxLayout()
        date_row.setSpacing(6)
        date_row.addWidget(self.ed_start)
        lbl_to = QtWidgets.QLabel("至")
        lbl_to.setObjectName("dim")
        date_row.addWidget(lbl_to)
        date_row.addWidget(self.ed_end)
        date_row.addStretch(1)
        form.addRow("日期区间", date_row)
        body.addLayout(form)

        self._last_default = (d0, d1)
        self.lbl_hint = QtWidgets.QLabel(self._hint_text(d0, d1))
        self.lbl_hint.setObjectName("dim")
        self.lbl_hint.setWordWrap(True)
        body.addWidget(self.lbl_hint)

        # -------- 进度 / 状态 --------
        self.lbl_status = QtWidgets.QLabel("等待开始")
        self.lbl_status.setStyleSheet("font-weight:600;")
        body.addWidget(self.lbl_status)
        self.prg = QtWidgets.QProgressBar()
        self.prg.setRange(0, 1)
        self.prg.setValue(0)
        self.prg.setTextVisible(False)
        body.addWidget(self.prg)

        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(8)
        self.btn_start = QtWidgets.QPushButton("开始下载")
        self.btn_start.setObjectName("dlStart")
        self.btn_start.setFixedHeight(28)
        self.btn_start.clicked.connect(self.start_download)
        self.btn_cancel = QtWidgets.QPushButton("取消下载")
        self.btn_cancel.setFixedHeight(28)
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_download)
        self.btn_index = QtWidgets.QPushButton("更新大盘指数")
        self.btn_index.setFixedHeight(28)
        self.btn_index.setToolTip(
            "增量更新 4 个大盘指数到最新交易日（沪深300 / 上证指数 / 深证成指 / 创业板指）；"
            "解决训练日期超过指数日期时大盘状态不更新的问题")
        self.btn_index.clicked.connect(self.update_indexes)
        btns.addWidget(self.btn_start)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_index)
        btns.addStretch(1)
        self.lbl_pool = QtWidgets.QLabel("")
        self.lbl_pool.setObjectName("dim")
        btns.addWidget(self.lbl_pool)
        body.addLayout(btns)
        self.lbl_index = QtWidgets.QLabel("")
        self.lbl_index.setObjectName("dim")
        body.addWidget(self.lbl_index)

        # -------- 日志 --------
        lbl_log = QtWidgets.QLabel("下载日志")
        lbl_log.setObjectName("dim")
        body.addWidget(lbl_log)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setObjectName("dlLog")
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(140)
        body.addWidget(self.log, 1)

        foot = QtWidgets.QLabel(
            "下载在后台进行：可以关闭本窗口继续训练；完成后自动导入股票池，"
            "并在主窗口状态栏提示。")
        foot.setObjectName("dim")
        foot.setWordWrap(True)
        body.addWidget(foot)

        self._refresh_pool_label()
        self._refresh_index_label()

    # ------------------------------------------------------------ 默认值
    @staticmethod
    def _hint_text(d0: str, d1: str) -> str:
        return (f"默认区间与现有股票池一致（{d0} ~ {d1}），可修改；"
                "已下载过的股票按日期合并更新。支持 600036 / 600036.SH / sh.600036，"
                "自动识别沪 / 深 / 北市场，按前复权下载日线。")

    def _pool_range(self) -> tuple[str, str]:
        """现有股票池的日期范围（不含指数），用作下载默认区间"""
        row = self.db.query_one(
            """SELECT MIN(b.date) AS d0, MAX(b.date) AS d1 FROM bars b
               LEFT JOIN instruments i ON i.symbol = b.symbol
               WHERE COALESCE(i.board, '') <> 'INDEX'""")
        d0 = (row["d0"] if row and row["d0"] else "") or "2020-01-01"
        d1 = (row["d1"] if row and row["d1"] else "") or date.today().isoformat()
        return d0, d1

    def _refresh_pool_label(self) -> None:
        try:
            n = len(self.svc.symbols())
        except Exception:  # noqa: BLE001
            n = 0
        self.lbl_pool.setText(f"股票池：{n} 只")

    def _refresh_index_label(self) -> None:
        try:
            _, d1 = self.svc.index_range()
        except Exception:  # noqa: BLE001
            d1 = ""
        if d1:
            self.lbl_index.setText(
                f"大盘指数已入库到 {d1}（点「更新大盘指数」可增量更新到最新交易日）")
        else:
            self.lbl_index.setText("尚未导入大盘指数（点「更新大盘指数」下载 4 个指数）")

    def sync_pool_range(self) -> None:
        """打开弹窗时同步：股票池数量 + 默认区间（日期没被改过且池区间变了才更新）"""
        self._refresh_pool_label()
        self._refresh_index_label()
        if self.is_running():
            return
        cur = (self.ed_start.date().toString("yyyy-MM-dd"),
               self.ed_end.date().toString("yyyy-MM-dd"))
        d0, d1 = self._pool_range()
        if cur == self._last_default and (d0, d1) != self._last_default:
            for ed, val in ((self.ed_start, d0), (self.ed_end, d1)):
                qd = QtCore.QDate.fromString(val, "yyyy-MM-dd")
                if qd.isValid():
                    ed.blockSignals(True)
                    ed.setDate(qd)
                    ed.blockSignals(False)
            self.lbl_hint.setText(self._hint_text(d0, d1))
        self._last_default = (d0, d1)

    # ------------------------------------------------------------ 界面状态
    def _log(self, text: str) -> None:
        ts = QtCore.QTime.currentTime().toString("HH:mm:ss")
        self.log.appendPlainText(f"[{ts}] {text}")

    def _set_running(self, running: bool) -> None:
        self.ed_codes.setEnabled(not running)
        self.ed_start.setEnabled(not running)
        self.ed_end.setEnabled(not running)
        self.btn_start.setEnabled(not running)
        self.btn_index.setEnabled(not running)
        self.btn_cancel.setEnabled(running)

    def _tick_elapsed(self) -> None:
        if self.is_running() and self._cur_text:
            elapsed = int(time.monotonic() - self._t0)
            self.lbl_status.setText(f"{self._cur_text}（已用 {elapsed}s）")

    def _busy_worker(self):
        if self._worker is not None and self._worker.isRunning():
            return self._worker
        if self._index_worker is not None and self._index_worker.isRunning():
            return self._index_worker
        return None

    def is_running(self) -> bool:
        return self._busy_worker() is not None

    # ------------------------------------------------------------ 开始 / 取消
    def start_download(self) -> None:
        if self.is_running():
            return
        try:
            symbols = parse_symbols(self.ed_codes.toPlainText())
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, "代码有误", str(exc))
            return
        start = self.ed_start.date().toString("yyyy-MM-dd")
        end = self.ed_end.date().toString("yyyy-MM-dd")
        if end < start:
            QtWidgets.QMessageBox.warning(
                self, "日期无效", "结束日期不能早于开始日期。")
            return

        self._ok = 0
        self._fail = 0
        self._imported = []
        self._total = len(symbols)
        self._t0 = time.monotonic()
        self._cur_text = ""
        self.log.clear()
        self._log(f"开始下载 {len(symbols)} 只：{' / '.join(symbols)}　区间 {start} ~ {end}")
        self._log("后台下载中：可关闭本窗口继续训练，完成后自动导入股票池。")
        self.prg.setRange(0, len(symbols))
        self.prg.setValue(0)
        self.lbl_status.setStyleSheet("font-weight:600; color:#eaecef;")
        self.lbl_status.setText("正在登录 baostock…")
        self._set_running(True)

        worker = DownloadWorker(symbols, start, end, self.outdir)
        worker.stock_started.connect(self._on_stock_started)
        worker.stock_done.connect(self._on_stock_done)
        worker.batch_done.connect(self._on_batch_done)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        self._elapsed_timer.start()
        worker.start()
        self.status_message.emit(f"下载行情：准备下载 {len(symbols)} 只…")

    def update_indexes(self) -> None:
        """增量更新 4 个大盘指数到最新（后台线程，不阻塞训练）"""
        if self.is_running():
            return
        pool_d0, _ = self._pool_range()
        start = pool_d0 or "2020-01-01"
        end = date.today().isoformat()
        self._ok = 0
        self._fail = 0
        self._imported = []
        self._total = len(INDEX_DEFS)
        self._t0 = time.monotonic()
        self._cur_text = ""
        self.log.clear()
        self._log(f"开始更新大盘指数（增量）：目标日期 {end}（已有指数从最后日期之后继续）")
        self._log("后台运行中：可关闭本窗口继续训练。")
        self.prg.setRange(0, len(INDEX_DEFS))
        self.prg.setValue(0)
        self.lbl_status.setStyleSheet("font-weight:600; color:#eaecef;")
        self.lbl_status.setText("正在登录 baostock…")
        self._set_running(True)
        worker = IndexWorker(start, end, self.outdir)
        worker.index_started.connect(self._on_index_started)
        worker.index_done.connect(self._on_index_done)
        worker.batch_done.connect(self._on_index_batch_done)
        worker.finished.connect(self._on_index_worker_finished)
        self._index_worker = worker
        self._elapsed_timer.start()
        worker.start()
        self.status_message.emit("大盘指数：准备更新 4 个指数…")

    def cancel_download(self) -> None:
        w = self._busy_worker()
        if w is not None:
            w.cancel()
            self.btn_cancel.setEnabled(False)
            self._log("正在取消：当前这一项下载完后停止…")
            self.lbl_status.setText("正在取消…")

    def shutdown(self) -> None:
        """主窗口关闭时调用：停止后台线程，避免 QThread 析构崩溃"""
        for w in (self._worker, self._index_worker):
            if w is not None and w.isRunning():
                w.cancel()
                if not w.wait(3000):
                    w.terminate()
                    w.wait(500)
        self._elapsed_timer.stop()
        self._worker = None
        self._index_worker = None

    # ------------------------------------------------------------ 线程信号
    def _on_stock_started(self, index: int, total: int, symbol: str) -> None:
        self._cur_text = f"正在下载 {index}/{total}：{symbol}"
        self.lbl_status.setText(self._cur_text)
        name = self.svc.symbol_name(symbol)
        label = f"{symbol} {name}".strip() if name else symbol
        self._log(f"→ [{index}/{total}] 正在下载 {label} …")
        self.status_message.emit(
            f"下载行情 {index}/{total}：{label}（后台进行，可继续训练）")

    def _label_for(self, res: DownloadResult) -> str:
        name = (res.name or self.svc.symbol_name(res.symbol) or "").strip()
        return f"{res.symbol} {name}".strip() if name else res.symbol

    def _on_stock_done(self, res: DownloadResult) -> None:
        """每只下载完成：在主线程导入数据库（成功后立即进入股票池）"""
        label = self._label_for(res)
        if not res.ok:
            self._fail += 1
            self._log(f"✗ {res.symbol} 下载失败：{res.error}")
            self.prg.setValue(self._ok + self._fail)
            return

        imp_err = ""
        try:
            imp = import_csv(self.db, res.path)
        except Exception as exc:  # noqa: BLE001
            imp = None
            imp_err = str(exc)
        if imp is not None and imp.ok:
            self._ok += 1
            self._imported.append(res.symbol)
            self._log(f"✓ {label}：{res.start} ~ {res.end} 共 {res.rows:,} 根，"
                      f"已导入股票池")
            if imp.warnings:
                self._log(f"    ! {imp.warnings[0]}")
            self._refresh_pool_label()
            self.data_imported.emit(res.symbol)
        else:
            if imp is not None:
                imp_err = "；".join(imp.errors[:2]) or "未知错误"
            self._fail += 1
            self._log(f"✗ {label}：下载 {res.rows:,} 根，但导入失败：{imp_err}")
        self.prg.setValue(self._ok + self._fail)

    def _on_batch_done(self, info: dict) -> None:
        self._elapsed_timer.stop()
        fatal = str(info.get("fatal") or "")
        cancelled = bool(info.get("cancelled"))
        total = int(info.get("total") or self._total)
        processed = int(info.get("processed") or 0)
        if fatal:
            self._log(f"✗ 下载中止：{fatal}")
        if cancelled:
            self._log(f"⏹ 已取消：已处理 {processed}/{total} 只")

        if cancelled:
            head = f"已取消：成功导入 {self._ok} 只"
            if self._fail:
                head += f"，失败 {self._fail} 只"
        elif fatal and not self._ok and not self._fail:
            head = f"下载失败：{fatal}"
        else:
            parts = []
            if self._ok:
                parts.append(f"成功导入 {self._ok} 只")
            if self._fail:
                parts.append(f"失败 {self._fail} 只")
            head = "下载完成：" + "，".join(parts or ["没有股票下载成功"])
            if fatal:
                head += f"（{fatal}）"

        good = bool(self._ok) and not self._fail and not fatal
        color = "#0ecb81" if good else ("#f0b90b" if self._ok else "#f6465d")
        self.lbl_status.setStyleSheet(f"font-weight:600; color:{color};")
        self.lbl_status.setText(head)
        self._log(head + (f"（股票池现有 {len(self.svc.symbols())} 只）" if self._ok else ""))
        self._refresh_pool_label()
        self.status_message.emit(head)
        self.batch_finished.emit({
            "kind": "stock",
            "total": total,
            "processed": processed,
            "imported": self._ok,
            "failed": self._fail,
            "cancelled": cancelled,
            "fatal": fatal,
            "symbols": list(self._imported),
            "summary": head,
        })

    def _on_worker_finished(self) -> None:
        self._worker = None
        self._set_running(False)

    # ------------------------------------------------------------ 指数更新
    def _on_index_started(self, index: int, total: int, symbol: str, name: str) -> None:
        self._cur_text = f"正在更新指数 {index}/{total}：{name}（{symbol}）"
        self.lbl_status.setText(self._cur_text)
        self._log(f"→ [{index}/{total}] 正在更新 {name}（{symbol}） …")
        self.status_message.emit(
            f"大盘指数更新 {index}/{total}：{name}（后台进行，可继续训练）")

    def _on_index_done(self, res: DownloadResult) -> None:
        """指数下载完成：主线程导入并标记 board=INDEX"""
        if not res.ok:
            self._fail += 1
            self._log(f"✗ {res.name or res.symbol}：{res.error}")
            self.prg.setValue(self._ok + self._fail)
            return
        imp_err = ""
        try:
            imp = import_csv(self.db, res.path, default_adjust="none")
        except Exception as exc:  # noqa: BLE001
            imp = None
            imp_err = str(exc)
        if imp is not None and imp.ok:
            mark_index_board(self.db, res.symbol, res.name)
            self._ok += 1
            self._imported.append(res.symbol)
            added = f"新增 {res.added:,} 根" if res.added else "已是最新"
            self._log(f"✓ {res.name}（{res.symbol}）：{added}，已到 {res.end}")
            self.data_imported.emit(res.symbol)
        else:
            if imp is not None:
                imp_err = "；".join(imp.errors[:2]) or "未知错误"
            self._fail += 1
            self._log(f"✗ {res.name or res.symbol}：导入失败：{imp_err}")
        self.prg.setValue(self._ok + self._fail)
        self._refresh_index_label()

    def _on_index_batch_done(self, info: dict) -> None:
        self._elapsed_timer.stop()
        fatal = str(info.get("fatal") or "")
        cancelled = bool(info.get("cancelled"))
        if fatal:
            self._log(f"✗ 指数更新中止：{fatal}")
        if cancelled:
            self._log("⏹ 已取消指数更新")
        if cancelled:
            head = f"指数更新已取消：成功 {self._ok} 个"
        elif fatal and not self._ok and not self._fail:
            head = f"指数更新失败：{fatal}"
        else:
            parts = []
            if self._ok:
                parts.append(f"成功 {self._ok} 个")
            if self._fail:
                parts.append(f"失败 {self._fail} 个")
            head = "大盘指数更新完成：" + "，".join(parts or ["没有指数更新成功"])
            if fatal:
                head += f"（{fatal}）"
        good = bool(self._ok) and not self._fail and not fatal
        color = "#0ecb81" if good else ("#f0b90b" if self._ok else "#f6465d")
        self.lbl_status.setStyleSheet(f"font-weight:600; color:{color};")
        self.lbl_status.setText(head)
        self._log(head)
        self._refresh_index_label()
        self.status_message.emit(head)
        self.batch_finished.emit({
            "kind": "index",
            "total": int(info.get("total") or len(INDEX_DEFS)),
            "processed": int(info.get("processed") or 0),
            "imported": self._ok,
            "failed": self._fail,
            "cancelled": cancelled,
            "fatal": fatal,
            "symbols": list(self._imported),
            "summary": head,
        })

    def _on_index_worker_finished(self) -> None:
        self._index_worker = None
        self._set_running(False)

    # ------------------------------------------------------------ 事件
    def keyPressEvent(self, ev: QtGui.QKeyEvent) -> None:
        if ev.key() == QtCore.Qt.Key.Key_Escape:
            self.close()          # 只隐藏，不中断后台下载
            return
        super().keyPressEvent(ev)
