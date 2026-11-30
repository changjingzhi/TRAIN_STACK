#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""演示 + UI 冒烟：随机训练 -> 下单 -> 推进 -> 倒计时按钮 -> 复盘面板

    python tools/demo.py
生成 _analysis/shot_trading.png / shot_countdown.png / shot_review.png
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6 import QtWidgets

from quant_train import config
from quant_train.db import Database
from quant_train.gate import open_gate
from quant_train.importer import import_folder
from quant_train.service import TradingService
from quant_train.ui.main_window import MainWindow
from quant_train.ui.theme import apply_theme

OUT = ROOT / "_analysis"


def pump(app, times: int = 8) -> None:
    for _ in range(times):
        app.processEvents()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    demo_db = config.DATA_DIR / "demo.db"
    if demo_db.exists():
        demo_db.unlink()

    db = Database(demo_db)
    if not db.query("SELECT 1 FROM bars LIMIT 1"):
        for r in import_folder(db, config.CSV_DIR):
            print("导入:", r.summary())

    svc = TradingService(db)
    sid = svc.create_random_session(warmup=40, min_days=60, initial_cash=100000, seed=42)
    svc.set_current_session(sid)
    st = svc.state()
    print(f"随机会话 #{sid}: {st.symbol} 起点 {st.cursor_date} "
          f"起始K线 {st.warmup} 根，可训练 {st.progress[1]} 天")
    print(f"图表视角起点索引 = {max(0, st.start_index - st.warmup)}")

    res, _ = svc.place_order("buy", 2000)
    print("买入:", res.ok, res.price, res.reason or "")
    for _ in range(3):
        svc.advance()
    res2, _ = svc.place_order("sell", 1000)
    print("卖出:", res2.ok, res2.price, res2.reason or "")
    for _ in range(2):
        svc.advance()
    print("统计:", {k: (round(v, 2) if isinstance(v, float) else v)
                   for k, v in svc.stats().items()})

    app = QtWidgets.QApplication(sys.argv[:1])
    apply_theme(app)

    win = MainWindow(db)
    win.resize(1270, 700)
    win.show()
    pump(app, 12)
    win.grab().save(str(OUT / "shot_trading.png"))
    print("已保存:", OUT / "shot_trading.png")

    # 点击「下一交易日」的倒计时状态（无弹窗）
    st = svc.state()
    nxt = st.dates[st.cursor_index + 1]
    gate = open_gate(db, st.session_id, st.cursor_date, nxt, wait_seconds=8)
    win.gate = gate
    win.trade_bar.set_countdown(gate.remaining_seconds())
    win.status_label.setText(f"复盘并思考 8 秒，之后才能进入 {nxt}（重复点击不会跳过）")
    pump(app, 8)
    win.grab().save(str(OUT / "shot_countdown.png"))
    print("已保存:", OUT / "shot_countdown.png", "| 按钮文案:",
          win.trade_bar.btn_next.text())

    # 复盘面板
    win.dock_review.raise_()
    win.review_panel.ed_q4.setText("关注成交量能否放大")
    win.on_save_review()
    pump(app, 8)
    win.grab().save(str(OUT / "shot_review.png"))
    print("已保存:", OUT / "shot_review.png")

    win.close()
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

