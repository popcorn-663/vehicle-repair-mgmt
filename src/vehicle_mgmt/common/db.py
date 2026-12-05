"""SQLite 连接管理与安全备份工具."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


def now_str() -> str:
    """统一时间戳格式：YYYY-MM-DD HH:MM:SS."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect(db_path: str | Path, *, row_factory: bool = False) -> sqlite3.Connection:
    """打开 SQLite 连接并开启外键约束."""
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.execute("PRAGMA foreign_keys = ON")
    if row_factory:
        conn.row_factory = sqlite3.Row
    return conn


def backup_database(
    db_path: str | Path,
    reason: str,
    backup_dir: str | Path | None = None,
) -> Path | None:
    """核心数据修改前强制备份.

    若目标库尚不存在则返回 None。默认备份到 `backup_dir`（如 runtime/backups/），
    避免污染版本库数据目录。
    """
    src = Path(db_path)
    if not src.exists():
        return None
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_reason = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in reason)
    dest_dir = Path(backup_dir) if backup_dir else src.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst = dest_dir / f"{src.name}.bak_{ts}_{safe_reason}"
    shutil.copy2(src, dst)
    return dst
