"""管理导入数据：查看每只标的的 K 线数 / 区间 / 训练局数，可删除

外观与记录弹窗一致：无边框深色卡片（不依赖系统标题栏，避免浅色主题白底白字）。
"""
from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from .. import config
from ..service import TradingService
from .panels import TablePanel
from .records_dialog import DIALOG_QSS, DialogHeader


class DataManagerDialog(QtWidgets.QDialog):
    """已导入行情数据的管理窗口（非模态）"""

    data_changed = QtCore.Signal()

    HEADERS = ["代码", "名称", "K线数", "起始", "截止", "复权", "训练局数", "导入批次"]
    WIDTHS = [110, 110, 80, 96, 96, 80, 80, 80]

    def __init__(self, svc: TradingService, parent=None):
        super().__init__(parent)
        self.svc = svc
        self._rows: list[dict] = []
        self.setWindowTitle("管理导入数据")
        self.setObjectName("dataManager")
        self.resize(860, 480)
        self.setModal(False)
        self.setWindowFlags(QtCore.Qt.WindowType.Window
                            | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setStyleSheet(DIALOG_QSS)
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

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)

        # -------- 标题行 --------
        self.header = DialogHeader(self)
        bar = QtWidgets.QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 8, 6)
        bar.setSpacing(8)
        lbl_title = QtWidgets.QLabel("管理导入数据")
        lbl_title.setObjectName("dlgTitle")
        bar.addWidget(lbl_title)
        self.lbl_info = QtWidgets.QLabel("")
        self.lbl_info.setObjectName("dim")
        bar.addWidget(self.lbl_info)
        bar.addStretch(1)
        btn_close = QtWidgets.QPushButton("关闭")
        btn_close.setFixedSize(58, 22)
        btn_close.clicked.connect(self.close)
        bar.addWidget(btn_close)
        lay.addWidget(self.header)

        # -------- 操作行 --------
        tools = QtWidgets.QHBoxLayout()
        tools.setContentsMargins(10, 8, 10, 4)
        tools.setSpacing(6)
        self.btn_refresh = QtWidgets.QPushButton("刷新")
        self.btn_refresh.setFixedHeight(24)
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_delete = QtWidgets.QPushButton("删除选中标的…")
        self.btn_delete.setFixedHeight(24)
        self.btn_delete.setToolTip("删除选中标的的全部行情；如有关联训练记录也会一并删除\n"
                                   "可按住 Ctrl / Shift 多选，或 Ctrl+A 全选")
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_csv = QtWidgets.QPushButton("打开 CSV 目录")
        self.btn_csv.setFixedHeight(24)
        self.btn_csv.clicked.connect(lambda: QtGui.QDesktopServices.openUrl(
            QtCore.QUrl.fromLocalFile(str(config.CSV_DIR))))
        tools.addWidget(self.btn_refresh)
        tools.addWidget(self.btn_delete)
        tools.addWidget(self.btn_csv)
        tools.addStretch(1)
        lay.addLayout(tools)

        # -------- 数据表 --------
        self.panel = TablePanel(self.HEADERS, self.WIDTHS)
        self.panel.table.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.panel.table.horizontalHeader().setStretchLastSection(False)
        self.panel.table.doubleClicked.connect(lambda *_: self._delete_selected())
        lay.addWidget(self.panel, 1)

        tip = QtWidgets.QLabel(
            "删除会同时移除该标的的行情与关联训练记录，无法恢复；"
            "只想补数据请用「导入 CSV」（同日会覆盖）。\n"
            "表格支持 Ctrl / Shift 多选、Ctrl+A 全选后一次性删除。")
        tip.setObjectName("dim")
        tip.setWordWrap(True)
        tip.setStyleSheet("padding:5px 10px;")
        lay.addWidget(tip)

    # ------------------------------------------------------------ 数据
    def refresh(self) -> None:
        self._rows = self.svc.symbol_overview()
        data = []
        for r in self._rows:
            adjusts = (r.get("adjusts") or "").replace(",", "/")
            data.append([
                r["symbol"], r["name"] or "", f"{r['n']:,}", r["d0"], r["d1"],
                adjusts, str(r["sessions"]), str(r["batches"]),
            ])
        self.panel.set_rows(data)
        total = sum(int(r["n"]) for r in self._rows)
        self.lbl_info.setText(f"{len(self._rows)} 只标的 · {total:,} 根 K 线")

    def _selected_rows(self) -> list[int]:
        """表格里选中的所有行号（Ctrl / Shift 多选，按行去重排序）"""
        model = self.panel.table.selectionModel()
        rows = {i.row() for i in model.selectedRows()} if model else set()
        if not rows and self.panel.table.currentRow() >= 0:
            rows = {self.panel.table.currentRow()}
        return sorted(r for r in rows if 0 <= r < len(self._rows))

    def _delete_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            QtWidgets.QMessageBox.information(
                self, "未选择",
                "请先在表格里选中一只或多只标的（按住 Ctrl / Shift 可多选）。")
            return
        targets = [self._rows[r] for r in rows]
        if len(targets) == 1:
            d = targets[0]
            sym = d["symbol"]
            name = f" {d['name']}" if d.get("name") else ""
            msg = f"确定删除 {sym}{name} 的全部行情数据（{int(d['n']):,} 根）？"
            if int(d["sessions"]):
                msg += (f"\n\n⚠ 该标的有关联的 {int(d['sessions'])} 局训练记录，"
                        f"删除后这些记录也会一并丢失，且无法恢复。")
        else:
            shown = "\n".join(
                f"· {d['symbol']} {d.get('name') or ''}".rstrip() for d in targets[:8])
            more = f"\n… 等共 {len(targets)} 只" if len(targets) > 8 else ""
            sess = sum(int(d["sessions"]) for d in targets)
            bars = sum(int(d["n"]) for d in targets)
            msg = (f"确定删除以下 {len(targets)} 只标的的全部行情"
                   f"（合计 {bars:,} 根）？\n\n{shown}{more}")
            if sess:
                msg += (f"\n\n⚠ 这些标的有关联的 {sess} 局训练记录，"
                        f"删除后这些记录也会一并丢失，且无法恢复。")
        ans = QtWidgets.QMessageBox.question(
            self, "确认删除", msg,
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        if ans != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        if len(targets) == 1:
            res = self.svc.delete_symbol(targets[0]["symbol"])
            info = (f"{res['symbol']}：行情 {res['bars']:,} 根"
                    + (f"，训练 {res['sessions']} 局" if res["sessions"] else "") + "。")
        else:
            res = self.svc.delete_symbols([d["symbol"] for d in targets])
            info = (f"已删除 {len(res['symbols'])} 只标的：行情 {res['bars']:,} 根"
                    + (f"，训练 {res['sessions']} 局" if res["sessions"] else "") + "。")
        self.refresh()
        self.data_changed.emit()
        QtWidgets.QMessageBox.information(self, "已删除", info)

    def keyPressEvent(self, ev: QtGui.QKeyEvent) -> None:
        if ev.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)
