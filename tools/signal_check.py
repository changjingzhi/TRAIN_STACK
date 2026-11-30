#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""打印主库当前会话的账户状态与 MACD 信号，便于核对界面数字

    python tools/signal_check.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant_train.db import Database
from quant_train.service import TradingService


def main() -> int:
    db = Database()
    svc = TradingService(db)
    st = svc.state()
    if st is None:
        print("没有进行中的会话")
        return 1
    print(f"会话#{st.session_id} {st.symbol} 日期={st.cursor_date} "
          f"第{st.progress[0]}/{st.progress[1]}天")
    print(f"  初始资金={st.initial_cash:,.2f}  可用={st.cash:,.2f}  "
          f"市值={st.market_value:,.2f}  权益={st.equity:,.2f}")

    sig = svc.signal()
    if sig is None:
        print("  信号：数据不足")
        return 0
    print(f"  DIF={sig.dif:+.4f}({'↑' if sig.dif_rising else '↓'}) "
          f"DEA={sig.dea:+.4f}({'↑' if sig.dea_rising else '↓'})  {sig.hist_text}")
    print(f"  位置={sig.zone_text}  交叉={sig.cross_text}  双线={sig.lbl if False else ''}"
          f"{'向上' if sig.dif_rising and sig.dea_rising else '未同向'}")
    print(f"  买入={sig.buy_text}  理由={sig.buy_reasons}")
    print(f"  卖出={sig.sell_text}  理由={sig.sell_reasons}")
    print(f"  突破前高={sig.break_high} 量能放大={sig.volume_up} "
          f"回调修复={sig.pullback_repair} MA20={sig.ma20:.2f}({sig.ma20_dev_pct:+.2f}%) "
          f"支撑={sig.support:.2f}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
