"""交易日推进等待机制（30 秒强制思考）

防绕过要点
1. day_gates 对 (session_id, to_date) 唯一 —— 重复点击不会重置也不会跳过
2. accumulated_ms 持久化 —— 关闭软件期间不计时，重开继续
3. 单调时钟计时 —— 改系统时间不影响剩余时长
4. 暂停只停止累加，不可缩短总时长
5. 取消即删除 gate，再点需从头计时
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

from .config import DEFAULT_WAIT_SECONDS
from .db import Database


@dataclass
class Gate:
    id: int
    session_id: int
    from_date: str
    to_date: str
    wait_ms: int
    accumulated_ms: int = 0
    paused: bool = False
    status: str = "counting"
    _mono_anchor: float = field(default=0.0, repr=False)
    _dirty_ms: int = 0

    def start(self) -> None:
        self._mono_anchor = time.monotonic()
        self._dirty_ms = 0

    def elapsed_running_ms(self) -> int:
        if self.paused or self.status != "counting":
            return 0
        return int((time.monotonic() - self._mono_anchor) * 1000)

    def total_elapsed_ms(self) -> int:
        return min(self.wait_ms, self.accumulated_ms + self.elapsed_running_ms())

    def remaining_ms(self) -> int:
        return max(0, self.wait_ms - self.total_elapsed_ms())

    def remaining_seconds(self) -> int:
        import math
        return math.ceil(self.remaining_ms() / 1000)

    @property
    def ready(self) -> bool:
        return self.remaining_ms() <= 0

    def fold(self) -> None:
        """把已跑时间折进 accumulated_ms，重置锚点"""
        self.accumulated_ms = self.total_elapsed_ms()
        self._mono_anchor = time.monotonic()


def _row_to_gate(row) -> Gate:
    g = Gate(
        id=row["id"], session_id=row["session_id"], from_date=row["from_date"],
        to_date=row["to_date"], wait_ms=row["wait_ms"],
        accumulated_ms=row["accumulated_ms"], paused=bool(row["paused"]),
        status=row["status"],
    )
    g.start()
    return g


def open_gate(db: Database, session_id: int, from_date: str, to_date: str,
              wait_seconds: int = DEFAULT_WAIT_SECONDS) -> Gate:
    """创建或取回 gate。重复点击不会重置计时。"""
    now = datetime.now().isoformat(timespec="seconds")
    db.conn.execute(
        """INSERT INTO day_gates(session_id, from_date, to_date, wait_ms,
                                 accumulated_ms, paused, status, created_at, updated_at)
           VALUES(?,?,?,?,0,0,'counting',?,?)
           ON CONFLICT(session_id, to_date) DO NOTHING""",
        (session_id, from_date, to_date, int(wait_seconds * 1000), now, now))
    db.conn.commit()
    row = db.query_one("SELECT * FROM day_gates WHERE session_id=? AND to_date=?",
                       (session_id, to_date))
    return _row_to_gate(row)


def current_gate(db: Database, session_id: int) -> Gate | None:
    """取回该会话正在计时的 gate（重开软件后继续计时）"""
    row = db.query_one(
        "SELECT * FROM day_gates WHERE session_id=? AND status='counting' "
        "ORDER BY id DESC LIMIT 1", (session_id,))
    return _row_to_gate(row) if row else None


def persist(db: Database, gate: Gate) -> None:
    """把进度写盘（暂停/关闭/完成时调用）"""
    if gate.status == "counting":
        gate.fold()
    db.conn.execute(
        "UPDATE day_gates SET accumulated_ms=?, paused=?, status=?, updated_at=? WHERE id=?",
        (gate.accumulated_ms, int(gate.paused), gate.status,
         datetime.now().isoformat(timespec="seconds"), gate.id))
    db.conn.commit()


def pause(db: Database, gate: Gate) -> None:
    gate.fold()
    gate.paused = True
    persist(db, gate)


def resume(db: Database, gate: Gate) -> None:
    gate.paused = False
    gate.start()
    persist(db, gate)


def cancel(db: Database, gate: Gate) -> None:
    db.conn.execute("DELETE FROM day_gates WHERE id=?", (gate.id,))
    db.conn.commit()
    gate.status = "cancelled"


def mark_ready(db: Database, gate: Gate) -> None:
    gate.status = "ready"
    gate.accumulated_ms = gate.wait_ms
    persist(db, gate)


def close(db: Database, gate: Gate) -> None:
    db.conn.execute("DELETE FROM day_gates WHERE id=?", (gate.id,))
    db.conn.commit()
    gate.status = "done"
