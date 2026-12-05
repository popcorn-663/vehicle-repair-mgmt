"""车辆维修库健康审计与可选规范化修复工具.

遵循维护铁律：
- 默认只读审计（不改数），输出 JSON/文本体检报告
- `--fix-hygiene --apply` 仅做无损格式规范化（先自动备份，原值写入 extra_fields._hygiene_YYYYMMDD 留痕）：
  1) doc_url 编辑态 `?mode=edit` -> 只读查看态 `?mode=view`
  2) sender 末尾组织域后缀（如 `/org`）清理
  3) imported_at ISO `T` 格式 -> `YYYY-MM-DD HH:MM:SS`
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from vehicle_mgmt.common.db import backup_database, connect
from vehicle_mgmt.common.url import normalize_oa_doc_url, strip_oa_domain_suffix
from vehicle_mgmt.config import get_settings


def audit_repair_db(db_path: str | Path) -> dict[str, object]:
    """只读审计维修库结构、外键与数据质量指标."""
    conn = connect(db_path, row_factory=True)
    c = conn.cursor()

    integrity = [r[0] for r in c.execute("PRAGMA integrity_check").fetchall()]
    fk_errors = [dict(r) for r in c.execute("PRAGMA foreign_key_check").fetchall()]

    vehicles_cnt = c.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0]
    records_cnt = c.execute("SELECT COUNT(*) FROM repair_records").fetchone()[0]
    alias_cnt = c.execute("SELECT COUNT(*) FROM plate_alias").fetchone()[0]
    unresolved_review = c.execute("SELECT COUNT(*) FROM match_review WHERE resolved=0").fetchone()[0]

    edit_urls = c.execute(
        "SELECT COUNT(*) FROM repair_records WHERE lower(COALESCE(doc_url,'')) LIKE '%mode=edit%' OR lower(COALESCE(doc_url,'')) LIKE '%action=edit%'"
    ).fetchone()[0]
    sender_with_domain = c.execute(
        "SELECT COUNT(*) FROM repair_records WHERE sender LIKE '%/%'"
    ).fetchone()[0]
    iso_imported = c.execute(
        "SELECT COUNT(*) FROM repair_records WHERE imported_at LIKE '%T%'"
    ).fetchone()[0]
    zero_cost = c.execute(
        "SELECT COUNT(*) FROM repair_records WHERE cost IS NULL OR cost <= 0"
    ).fetchone()[0]
    empty_items = c.execute(
        "SELECT COUNT(*) FROM repair_records WHERE items IS NULL OR trim(items) = ''"
    ).fetchone()[0]
    orphan_records = c.execute(
        "SELECT COUNT(*) FROM repair_records WHERE vehicle_id IS NULL AND COALESCE(match_method,'') != 'non_vehicle'"
    ).fetchone()[0]
    dup_pairs = c.execute(
        """SELECT COUNT(*) FROM repair_records a JOIN repair_records b
               ON a.vehicle_id = b.vehicle_id AND a.id < b.id
              AND abs(coalesce(a.cost,0) - coalesce(b.cost,0)) < 0.01
              AND coalesce(a.cost,0) > 0
              AND abs(julianday(substr(a.draft_time,1,10)) - julianday(substr(b.draft_time,1,10))) <= 7"""
    ).fetchone()[0]

    conn.close()
    return {
        "db_path": str(db_path),
        "integrity_check": integrity,
        "foreign_key_errors": len(fk_errors),
        "counts": {
            "vehicles": vehicles_cnt,
            "repair_records": records_cnt,
            "plate_alias": alias_cnt,
            "unresolved_match_review": unresolved_review,
        },
        "quality_findings": {
            "edit_mode_doc_urls": edit_urls,
            "sender_with_domain_suffix": sender_with_domain,
            "iso_t_imported_at": iso_imported,
            "zero_or_null_cost": zero_cost,
            "empty_items": empty_items,
            "orphan_vehicle_records": orphan_records,
            "potential_duplicate_pairs_7d": dup_pairs,
        },
    }


def fix_hygiene(
    db_path: str | Path,
    *,
    apply: bool = False,
    backup_dir: str | Path | None = None,
) -> dict[str, object]:
    """无损规范化 doc_url / sender / imported_at（原值写入 extra_fields 留痕）."""
    conn = connect(db_path, row_factory=True)
    rows = conn.execute(
        "SELECT id, approval_no, doc_url, sender, imported_at, extra_fields FROM repair_records"
    ).fetchall()

    changes: list[tuple[int, str, dict[str, str], dict[str, str], str | None]] = []
    for r in rows:
        old_vals: dict[str, str] = {}
        new_vals: dict[str, str] = {}

        u_old = r["doc_url"] or ""
        u_new = normalize_oa_doc_url(u_old)
        if u_old and u_new != u_old:
            old_vals["doc_url"] = u_old
            new_vals["doc_url"] = u_new

        s_old = r["sender"] or ""
        s_new = strip_oa_domain_suffix(s_old)
        if s_old and s_new != s_old:
            old_vals["sender"] = s_old
            new_vals["sender"] = s_new

        t_old = r["imported_at"] or ""
        if "T" in t_old:
            t_new = t_old.replace("T", " ")[:19]
            old_vals["imported_at"] = t_old
            new_vals["imported_at"] = t_new

        if new_vals:
            changes.append((r["id"], r["approval_no"], old_vals, new_vals, r["extra_fields"]))

    summary: dict[str, object] = {
        "affected_rows": len(changes),
        "applied": False,
        "backup": None,
    }
    if not apply or not changes:
        conn.close()
        return summary

    bak = backup_database(db_path, "hygiene_fix", backup_dir=backup_dir)
    summary["backup"] = str(bak) if bak else None
    tag = "_hygiene_" + datetime.now().strftime("%Y%m%d")

    for rid, _ano, old_vals, new_vals, raw_extra in changes:
        try:
            extra = json.loads(raw_extra) if raw_extra else {}
        except Exception:
            extra = {"_raw_extra": raw_extra}
        if not isinstance(extra, dict):
            extra = {"_raw_extra": extra}
        extra[tag] = old_vals

        sets = [f"{k}=?" for k in new_vals] + ["extra_fields=?"]
        vals = list(new_vals.values()) + [json.dumps(extra, ensure_ascii=False), rid]
        conn.execute(f"UPDATE repair_records SET {', '.join(sets)} WHERE id=?", vals)

    conn.commit()
    conn.close()
    summary["applied"] = True
    return summary


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="车辆维修库健康审计与可选无损规范化")
    ap.add_argument("--db", default=str(settings.repair_db), help="目标数据库路径")
    ap.add_argument("--fix-hygiene", action="store_true", help="检查/执行格式规范化（默认干跑）")
    ap.add_argument("--apply", action="store_true", help="配合 --fix-hygiene 实际写库（自动先备份）")
    args = ap.parse_args(argv)

    report = audit_repair_db(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.fix_hygiene:
        res = fix_hygiene(args.db, apply=args.apply, backup_dir=settings.backup_dir)
        print("\n[hygiene]", json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
