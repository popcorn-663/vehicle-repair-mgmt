"""车辆维修库（vehicles.db）权威 DDL 与兼容性迁移.

包含两大数据域：
1. 车辆与维修事实域：vehicles / repair_records / plate_alias / extraction_log / match_review
2. 采购合同与核价基准域：vendor_contracts / labor_hour_quotas / contract_part_prices / parts_price_benchmark
"""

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

-- =====================================================================
-- 采购合同与核价基准域（以招标采购预选承包商合同为管理起点）
-- =====================================================================

CREATE TABLE IF NOT EXISTS vendor_contracts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contract_no TEXT NOT NULL UNIQUE,
    vendor_name TEXT NOT NULL,
    service_zone TEXT DEFAULT '全区',
    vehicle_types TEXT NOT NULL,          -- 适用车型，逗号分隔：汽车 / 摩托车,电动车
    pricing_mode TEXT NOT NULL,           -- market_benchmark(汽车:网购基准×折扣+管理费) | fixed_catalog(摩托/电动:合同固定配件价)
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    labor_unit_price REAL NOT NULL,       -- 合同中标工时单价（元/工时，如上限26元）
    labor_discount_rate REAL DEFAULT 1.0, -- 工时折扣率（如 0.85 表示 85 折）
    material_mgmt_rate REAL DEFAULT 0.0,  -- 材料管理费率（如 0.06 表示 6%，≤10%，含外协加工费）
    material_discount_rate REAL DEFAULT 1.0, -- 材料采购折扣率（如 0.94 表示 94%，≤100%）
    benchmark_anchor TEXT DEFAULT '京东官方旗舰店/自营店（缺货参照天猫官方旗舰/原厂价）',
    warranty_normal_months INTEGER DEFAULT 6,  -- 普通维修免费质保期（月）
    warranty_major_months INTEGER DEFAULT 12,  -- 大型维修(≥1万元)免费质保期（月）
    inquiry_threshold REAL DEFAULT 5000.0,     -- 超额强制第三方询价阈值（元）
    eval_score INTEGER DEFAULT 850,            -- 900分制履约评价得分（≥800优/600-799良/300-599中/<300差）
    eval_grade TEXT DEFAULT '优',
    status TEXT DEFAULT '生效中',               -- 生效中 / 即将到期 / 已到期 / 已清退
    notes TEXT DEFAULT '',
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS labor_hour_quotas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_code TEXT NOT NULL UNIQUE,
    vehicle_type TEXT NOT NULL,           -- 汽车 / 摩托车 / 电动车
    subsystem TEXT NOT NULL,              -- 发动机附离合器 / 变速器附传动轴 / 前桥转向 / 后桥 / 制动系 / 电气空调 / 常规保养 / 两轮专项
    item_name TEXT NOT NULL,
    keywords TEXT NOT NULL,               -- 逗号分隔关键词，供确定性匹配
    unit TEXT DEFAULT '项',
    std_hours REAL NOT NULL,              -- 标准工时定额（小时）
    base_hours_rule TEXT DEFAULT '',      -- 基本工时合并规则说明
    source_standard TEXT DEFAULT '市级汽车维修工时定额标准'
);

CREATE TABLE IF NOT EXISTS contract_part_prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contract_id INTEGER NOT NULL REFERENCES vendor_contracts(id),
    vehicle_type TEXT NOT NULL,           -- 摩托车 / 电动车（固定价目表模式）
    part_name TEXT NOT NULL,
    keywords TEXT NOT NULL,
    spec TEXT DEFAULT '',
    unit TEXT DEFAULT '个',
    fixed_price REAL NOT NULL,            -- 合同锁定含税价（元）
    warranty_months INTEGER DEFAULT 6
);
CREATE INDEX IF NOT EXISTS idx_cpp_contract ON contract_part_prices(contract_id);

CREATE TABLE IF NOT EXISTS parts_price_benchmark (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_type TEXT NOT NULL,           -- 汽车 / 摩托车 / 电动车
    part_name TEXT NOT NULL,
    keywords TEXT NOT NULL,
    spec TEXT DEFAULT '',
    unit TEXT DEFAULT '套',
    benchmark_price REAL NOT NULL,        -- 网购/行业基准参考价（元）
    price_low REAL NOT NULL,
    price_high REAL NOT NULL,
    source_platform TEXT NOT NULL,        -- 京东自营 / 途虎养车 / 天猫官方旗舰 / 开思B2B / 精友定损参考
    ref_channel TEXT DEFAULT '',          -- 查价渠道说明（定期快照核价）
    updated_at TEXT NOT NULL
);
"""


def ensure_repair_schema(conn: sqlite3.Connection) -> None:
    """初始化全部表结构并为历史库补齐缺失列（如 usage_note）."""
    conn.executescript(REPAIR_SCHEMA)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(vehicles)")}
    if "usage_note" not in cols:
        conn.execute("ALTER TABLE vehicles ADD COLUMN usage_note TEXT")
