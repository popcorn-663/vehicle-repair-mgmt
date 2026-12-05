"""车辆维修库（vehicles.db）权威 DDL 与兼容性迁移."""

from __future__ import annotations

import sqlite3

REPAIR_SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY,
    plate TEXT NOT NULL UNIQUE,
    plate_raw TEXT,
    vehicle_type TEXT NOT NULL,
    brand_model TEXT,
    purchase_date TEXT,
    dept TEXT,
    team TEXT,
    owner TEXT,
    phone TEXT,
    parking TEXT,
    status TEXT DEFAULT '在用',
    source_sheet TEXT,
    updated_at TEXT,
    usage_note TEXT
);

CREATE TABLE IF NOT EXISTS repair_records (
    id INTEGER PRIMARY KEY,
    approval_no TEXT NOT NULL UNIQUE,
    vehicle_id INTEGER REFERENCES vehicles(id),
    plate_raw TEXT NOT NULL,
    match_method TEXT,
    sender TEXT,
    repair_type TEXT,
    is_major TEXT,
    items TEXT,
    cost REAL,
    cost_by_company TEXT,
    remark TEXT,
    draft_time TEXT,
    drafter TEXT,
    create_dept TEXT,
    doc_url TEXT,
    extra_fields TEXT,
    import_batch INTEGER,
    imported_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_repair_vehicle ON repair_records(vehicle_id);
CREATE INDEX IF NOT EXISTS idx_repair_draft_time ON repair_records(draft_time);

CREATE TABLE IF NOT EXISTS plate_alias (
    alias TEXT PRIMARY KEY,
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    decided_by TEXT DEFAULT 'user',
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS extraction_log (
    id INTEGER PRIMARY KEY,
    initiated_at TEXT,
    apply_range TEXT,
    oa_doc_unid TEXT,
    oa_doc_no TEXT,
    completed_at TEXT,
    data_range TEXT,
    data_mode TEXT,
    rows_received INTEGER,
    rows_imported INTEGER,
    rows_pending INTEGER,
    status TEXT
);

CREATE TABLE IF NOT EXISTS match_review (
    id INTEGER PRIMARY KEY,
    record_id INTEGER REFERENCES repair_records(id),
    plate_raw TEXT,
    suggestion TEXT,
    resolved INTEGER DEFAULT 0
);
"""


def ensure_repair_schema(conn: sqlite3.Connection) -> None:
    """初始化表结构并为历史库补齐缺失列（如 usage_note）."""
    conn.executescript(REPAIR_SCHEMA)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(vehicles)")}
    if "usage_note" not in cols:
        conn.execute("ALTER TABLE vehicles ADD COLUMN usage_note TEXT")
