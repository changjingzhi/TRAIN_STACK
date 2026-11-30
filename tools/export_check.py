#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""导出全量数据并打印决策 TXT 内容，验证格式

    python tools/export_check.py                # 主库
    python tools/export_check.py --db data/demo.db --sample
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quant_train import config
from quant_train.db import Database
from quant_train.exporter import export_all
from quant_train.service import TradingService


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="数据库路径（默认主库）")
    ap.add_argument("--sample", action="store_true", help="没有决策时用当前信号生成一条示例")
    ap.add_argument("--out", default=str(config.DATA_DIR / "export"))
    args = ap.parse_args()

    db = Database(args.db) if args.db else Database()
    svc = TradingService(db)
    sid = svc.current_session_id()
    if sid is None:
        print("没有进行中的训练会话")
        return 1

    if args.sample:
        st = svc.state()
        sig = svc.signal()
        payload = {
            "direction": "buy",
            "trend": sig.zone_text if sig else "",
            "tech": "好" if sig and sig.buy_level == "strong" else "中",
            "fundamental": "不适用",
            "entry_ok": "是" if sig and sig.cross == "golden" else "观望",
            "buy_tags": ["零轴附近金叉", "双线向上"] if sig else [],
            "sell_tags": [],
            "risk": "中", "horizon": "1-3日",
            "stop_price": round(st.bar.close * 0.94, 2),
            "take_price": round(st.bar.close * 1.12, 2),
            "note": "示例：按体系在零轴附近金叉入场",
            "is_planned": 1,
            "snapshot_json": sig.to_dict() if sig else {},
        }
        if sig:
            payload["snapshot_json"].update({"order_date": st.cursor_date,
                                             "order_price": st.bar.close})
        svc.save_decision(payload, session_id=sid, trade_date=st.cursor_date)
        print("已生成一条示例决策")

    out = Path(args.out)
    files = export_all(db, sid, out, svc.stats())
    print(f"会话 #{sid} 导出 {len(files)} 个文件：")
    for f in files:
        print(f"  {f.name}  ({f.stat().st_size} 字节)")

    txt = next((f for f in files if f.suffix == ".txt"), None)
    if txt:
        print("\n" + "=" * 30 + " 决策 TXT 预览 " + "=" * 30)
        print(txt.read_text(encoding="utf-8-sig"))
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
