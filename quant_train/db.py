"""SQLite 数据层：建表、连接、通用读写

设计要点
- 所有账务变动只经 cash_ledger，期末可对账
- 决策记录 immutable，事后只能追加备注
- day_gates 对 (session_id, to_date) 唯一，杜绝重复点击绕过等待
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import config

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS instruments(
    symbol      TEXT PRIMARY KEY,
    name        TEXT,
    market      TEXT,
    board       TEXT,
    limit_pct   REAL,
    lot         INTEGER DEFAULT 100,
    is_st       INTEGER DEFAULT 0,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS bars(
    symbol      TEXT NOT NULL,
    date        TEXT NOT NULL,
    open        REAL NOT NULL,
    high        REAL NOT NULL,
    low         REAL NOT NULL,
    close       REAL NOT NULL,
    volume      REAL NOT NULL DEFAULT 0,
    amount      REAL,
    preclose    REAL,
    pct_chg     REAL,
    turnover    REAL,
    tradestatus INTEGER DEFAULT 1,
    is_st       INTEGER DEFAULT 0,
    pe_ttm      REAL,
    pb_mrq      REAL,
    adjust      TEXT DEFAULT 'qfq',
    source      TEXT,
    PRIMARY KEY(symbol, date, adjust)
);
CREATE INDEX IF NOT EXISTS idx_bars_sd ON bars(symbol, date);

CREATE TABLE IF NOT EXISTS import_batches(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT,
    sha256      TEXT,
    symbol      TEXT,
    rows_total  INTEGER,
    rows_ok     INTEGER,
    rows_warn   INTEGER,
    rows_err    INTEGER,
    report_json TEXT,
    started_at  TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT,
    symbol      TEXT NOT NULL,
    adjust      TEXT DEFAULT 'qfq',
    start_date  TEXT,
    end_date    TEXT,
    cursor_date TEXT,
    start_index INTEGER DEFAULT 0,
    cursor_index INTEGER DEFAULT 0,
    warmup      INTEGER DEFAULT 60,
    initial_cash REAL,
    fee_json    TEXT,
    slippage_bps REAL DEFAULT 0,
    fill_model  TEXT DEFAULT 'close',
    status      TEXT DEFAULT 'active',
    created_at  TEXT
);

CREATE TABLE IF NOT EXISTS orders(
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   INTEGER NOT NULL,
    intent_date  TEXT NOT NULL,
    side         TEXT NOT NULL,
    order_type   TEXT NOT NULL,
    qty          INTEGER NOT NULL,
    limit_price  REAL,
    fill_price   REAL,
    gross        REAL,
    status       TEXT NOT NULL,
    reject_reason TEXT,
    decision_id  INTEGER,
    created_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_sess ON orders(session_id, intent_date);

CREATE TABLE IF NOT EXISTS fills(
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER,
    session_id    INTEGER,
    trade_date    TEXT,
    side          TEXT,
    price         REAL,
    qty           INTEGER,
    gross         REAL,
    commission    REAL,
    stamp_tax     REAL,
    transfer_fee  REAL,
    slippage_cost REAL,
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_fills_sess ON fills(session_id, trade_date);

CREATE TABLE IF NOT EXISTS positions(
    session_id    INTEGER,
    symbol        TEXT,
    qty           INTEGER DEFAULT 0,
    available_qty INTEGER DEFAULT 0,
    frozen_qty    INTEGER DEFAULT 0,
    frozen_date   TEXT,
    avg_cost      REAL DEFAULT 0,
    realized_pnl  REAL DEFAULT 0,
    updated_at    TEXT,
    PRIMARY KEY(session_id, symbol)
);

CREATE TABLE IF NOT EXISTS cash_ledger(
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    INTEGER NOT NULL,
    trade_date    TEXT NOT NULL,
    type          TEXT NOT NULL,
    delta         REAL NOT NULL,
    balance_after REAL NOT NULL,
    ref_id        INTEGER,
    memo          TEXT,
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_ledger_sess ON cash_ledger(session_id, trade_date);

CREATE TABLE IF NOT EXISTS decisions(
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    INTEGER NOT NULL,
    trade_date    TEXT NOT NULL,
    direction     TEXT,
    trend         TEXT,
    tech          TEXT,
    fundamental   TEXT,
    entry_ok      TEXT,
    buy_tags      TEXT,
    sell_tags     TEXT,
    risk          TEXT,
    horizon       TEXT,
    stop_price    REAL,
    take_price    REAL,
    note          TEXT,
    is_planned    INTEGER,
    snapshot_json TEXT,
    vp_label      TEXT,
    trend_stage   TEXT,
    high_distance REAL,
    ma_align      TEXT,
    price_structure TEXT,
    sell_reason   TEXT,
    market_state  TEXT,
    immutable     INTEGER DEFAULT 1,
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_dec_sess ON decisions(session_id, trade_date);

CREATE TABLE IF NOT EXISTS reviews(
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   INTEGER NOT NULL,
    trade_date   TEXT NOT NULL,
    q1_trend     TEXT,
    q2_opportunity TEXT,
    q3_json      TEXT,
    q4_json      TEXT,
    q5_score     INTEGER,
    vp_user      TEXT,
    vp_program   TEXT,
    ctx_json     TEXT,
    plan_stop    REAL,
    sell_reason  TEXT,
    rule_ok      TEXT,
    market_json  TEXT,
    skipped      INTEGER DEFAULT 0,
    created_at   TEXT
);

CREATE TABLE IF NOT EXISTS equity_snapshots(
    session_id   INTEGER NOT NULL,
    date         TEXT NOT NULL,
    cash         REAL NOT NULL,
    market_value REAL NOT NULL,
    equity       REAL NOT NULL,
    PRIMARY KEY(session_id, date)
);

CREATE TABLE IF NOT EXISTS day_gates(
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     INTEGER NOT NULL,
    from_date      TEXT NOT NULL,
    to_date        TEXT NOT NULL,
    wait_ms        INTEGER NOT NULL,
    accumulated_ms INTEGER DEFAULT 0,
    paused         INTEGER DEFAULT 0,
    status         TEXT DEFAULT 'counting',
    created_at     TEXT,
    updated_at     TEXT,
    UNIQUE(session_id, to_date)
);

CREATE TABLE IF NOT EXISTS layouts(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT UNIQUE,
    state_blob BLOB,
    geometry_blob BLOB,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS kv(
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


class Database:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else config.DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """兼容旧库：缺列则补齐"""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")}
        if "warmup" not in cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN warmup INTEGER DEFAULT 60")
        bar_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(bars)")}
        if "pe_ttm" not in bar_cols:
            self._conn.execute("ALTER TABLE bars ADD COLUMN pe_ttm REAL")
        if "pb_mrq" not in bar_cols:
            self._conn.execute("ALTER TABLE bars ADD COLUMN pb_mrq REAL")
        # v0.2：决策增加盘面结构字段
        self._ensure_columns("decisions", {
            "vp_label": "TEXT", "trend_stage": "TEXT", "high_distance": "REAL",
            "ma_align": "TEXT", "price_structure": "TEXT", "sell_reason": "TEXT",
            "market_state": "TEXT",
        })
        # v0.2：当前评估增加量价对照与计划字段
        self._ensure_columns("reviews", {
            "vp_user": "TEXT", "vp_program": "TEXT", "ctx_json": "TEXT",
            "plan_stop": "REAL", "sell_reason": "TEXT", "rule_ok": "TEXT",
            "market_json": "TEXT",
        })

    # ------------------------------------------------------------- 基础
    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """事务：异常则整体回滚，保证导入/下单不会半成功"""
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        """给旧库补列（SQLite 的 ALTER TABLE ADD COLUMN）"""
        try:
            have = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.DatabaseError:
            return
        for name, decl in columns.items():
            if name not in have:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        cur = self._conn.execute(sql, tuple(params))
        return cur.fetchall()

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        cur = self._conn.execute(sql, tuple(params))
        return cur.fetchone()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        cur = self._conn.execute(sql, tuple(params))
        return cur.lastrowid

    # ------------------------------------------------------------- kv
    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self.query_one("SELECT value FROM kv WHERE key = ?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, ValueError):
            return row["value"]

    def kv_set(self, key: str, value: Any) -> None:
        self._conn.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self._conn.commit()

    def settings(self) -> dict:
        merged = config.default_settings()
        merged.update(self.kv_get("settings", {}) or {})
        return merged

    def save_settings(self, patch: dict) -> dict:
        cur = self.settings()
        cur.update(patch)
        self.kv_set("settings", cur)
        return cur

    def close(self) -> None:
        self._conn.close()
