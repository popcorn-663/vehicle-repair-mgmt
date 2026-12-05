"""台账同步更新（以《车辆台账.xlsx》为车辆主数据准绳）.

规则：
- 默认干跑，输出三类差异：新增 / 字段变化 / 库内有台账无（不自动删除）
- 只写台账有值的字段，台账空白不覆盖库内既有值
- 永不触碰 usage_note 与 id
- `--apply` 前自动备份数据库
- 新增车辆后使用三轨制精确规则捞回 repair_records 未挂车记录，并同步关闭 match_review
"""

from __future__ import annotations

import argparse
from pathlib import Path

from vehicle_mgmt.common.db import backup_database, connect, now_str
from vehicle_mgmt.common.plate import (
    build_plate_index,
    match_vehicle,
    norm_plate_ev,
    norm_plate_motor,
)
from vehicle_mgmt.common.xlsx import cell_date, cell_str, list_sheets, read_sheet
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.repair.schema import ensure_repair_schema

SHEET_MAP: list[tuple[str, str | None, str]] = [
    ("机动车（汽车）", "汽车", "在用"),
    ("机动车（摩托车)", "摩托车", "在用"),
    ("机动车（摩托车）", "摩托车", "在用"),
    ("非机动车（电动车）", "电动车", "在用"),
    ("已报废清单", None, "已报废"),
]

SYNC_FIELDS = [
    "vehicle_type",
    "brand_model",
    "purchase_date",
    "dept",
    "team",
    "owner",
    "phone",
    "parking",
    "status",
]


def load_ledger(path: str | Path) -> dict[str, dict[str, str | None]]:
    """解析车辆台账工作簿，返回 plate -> record dict."""
    sheet_names = set(list_sheets(path))
    ledger: dict[str, dict[str, str | None]] = {}

    for name, vtype, status in SHEET_MAP:
        if name not in sheet_names:
            continue
        header, rows = read_sheet(path, name)
        pcol = next((i for i, h in enumerate(header) if h in ("车牌", "车牌号")), None)
        if pcol is None:
            continue

        def col(*names: str) -> int | None:
            for target in names:
                for i, h in enumerate(header):
                    if h == target:
                        return i
            return None

        col_map = {
            "brand_model": col("品牌型号"),
            "purchase_date": col("购置时间"),
            "dept": col("部门", "所属部门"),
            "team": col("班组", "所属班组"),
            "owner": col("车辆负责人", "使用人"),
            "phone": col("联系电话"),
            "parking": col("停放地点"),
        }
        for r in rows:
            raw = cell_str(r[pcol]) if pcol < len(r) else ""
            if not raw:
                continue
            plate = norm_plate_ev(raw) if vtype == "电动车" else norm_plate_motor(raw)
            if not plate or plate in ledger:
                continue
            rec: dict[str, str | None] = {
                "plate": plate,
                "plate_raw": raw,
                "vehicle_type": vtype,
                "status": status,
                "source_sheet": name,
            }
            for field, ci in col_map.items():
                val = ""
                if ci is not None and ci < len(r):
                    val = cell_date(r[ci]) if field == "purchase_date" else cell_str(r[ci])
                rec[field] = val
            ledger[plate] = rec
    return ledger


def sync_ledger(
    ledger_path: str | Path,
    db_path: str | Path,
    *,
    apply: bool = False,
    backup_dir: str | Path | None = None,
) -> dict[str, object]:
    """比对并可选同步台账到数据库."""
    ledger = load_ledger(ledger_path)
    conn = connect(db_path, row_factory=True)
    ensure_repair_schema(conn)

    db_vehicles = {
        row["plate"]: dict(row)
        for row in conn.execute(
            "SELECT id,plate,vehicle_type,brand_model,purchase_date,dept,team,owner,phone,parking,status FROM vehicles"
        )
    }

    new_plates = [p for p in ledger if p not in db_vehicles]
    gone_plates = [p for p in db_vehicles if p not in ledger]
    changed: list[tuple[str, dict[str, tuple[str, str]]]] = []

    for p in sorted(set(ledger) & set(db_vehicles)):
        diffs: dict[str, tuple[str, str]] = {}
        for f in SYNC_FIELDS:
            old_v = (db_vehicles[p].get(f) or "").strip()
            new_v = (ledger[p].get(f) or "").strip()
            if new_v and old_v != new_v:
                diffs[f] = (old_v, new_v)
        if diffs:
            changed.append((p, diffs))

    result: dict[str, object] = {
        "ledger_count": len(ledger),
        "db_count": len(db_vehicles),
        "new": new_plates,
        "gone": gone_plates,
        "changed": changed,
        "recovered_records": [],
        "applied": False,
        "backup": None,
    }

    if not apply:
        conn.close()
        return result

    bak = backup_database(db_path, "ledger_update", backup_dir=backup_dir)
    result["backup"] = str(bak) if bak else None
    ts = now_str()

    for p in new_plates:
        item = ledger[p]
        conn.execute(
            """INSERT INTO vehicles(plate,plate_raw,vehicle_type,brand_model,purchase_date,
               dept,team,owner,phone,parking,status,source_sheet,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                p,
                item["plate_raw"],
                item["vehicle_type"] or "汽车",
                item["brand_model"],
                item["purchase_date"],
                item["dept"],
                item["team"],
                item["owner"],
                item["phone"],
                item["parking"],
                item["status"],
                item["source_sheet"],
                ts,
            ),
        )

    for p, diffs in changed:
        item = ledger[p]
        sets = [f"{f}=?" for f in diffs] + ["plate_raw=?", "source_sheet=?", "updated_at=?"]
        vals = [diffs[f][1] for f in diffs] + [item["plate_raw"], item["source_sheet"], ts, p]
        conn.execute(f"UPDATE vehicles SET {', '.join(sets)} WHERE plate=?", vals)

    # 严格按三轨制重新匹配未挂车的维修记录（排除 non_vehicle），避免模糊 LIKE 错挂
    if new_plates:
        vehicles_idx, alias_idx = build_plate_index(conn)
        new_vids = {
            row["id"]: row["plate"]
            for row in conn.execute(
                f"SELECT id, plate FROM vehicles WHERE plate IN ({','.join('?' for _ in new_plates)})",
                new_plates,
            )
        }
        orphans = conn.execute(
            """SELECT id, approval_no, plate_raw FROM repair_records
                WHERE vehicle_id IS NULL AND COALESCE(match_method, '') != 'non_vehicle'"""
        ).fetchall()
        recovered: list[tuple[str, str]] = []
        for row in orphans:
            m = match_vehicle(row["plate_raw"], vehicles_idx, alias_idx)
            if m.vehicle_id in new_vids:
                conn.execute(
                    "UPDATE repair_records SET vehicle_id=?, match_method=? WHERE id=?",
                    (m.vehicle_id, m.method, row["id"]),
                )
                conn.execute(
                    "UPDATE match_review SET resolved=1 WHERE record_id=?",
                    (row["id"],),
                )
                recovered.append((row["approval_no"], new_vids[m.vehicle_id]))
        result["recovered_records"] = recovered

    conn.commit()
    result["applied"] = True
    result["status_summary"] = [
        (r[0], r[1]) for r in conn.execute("SELECT status, COUNT(*) FROM vehicles GROUP BY status")
    ]
    conn.close()
    return result


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="车辆台账同步更新（默认干跑）")
    ap.add_argument("--ledger", required=True, help="车辆台账 Excel 路径")
    ap.add_argument("--db", default=str(settings.repair_db), help="目标数据库路径")
    ap.add_argument("--apply", action="store_true", help="实际写库（自动先备份）")
    args = ap.parse_args(argv)

    res = sync_ledger(args.ledger, args.db, apply=args.apply, backup_dir=settings.backup_dir)
    print(f"台账 {res['ledger_count']} 辆 / 库内 {res['db_count']} 辆")
    print(f"新增 {len(res['new'])}: {res['new']}")
    print(f"库内有台账无（需人工裁决，不自动删） {len(res['gone'])}: {res['gone']}")
    for plate, diffs in res["changed"]:
        desc = "; ".join(f"{k}:{old!r}->{new!r}" for k, (old, new) in diffs.items())
        print(f"~ {plate}: {desc}")

    if not args.apply:
        print("\n[干跑] 未写库。确认后加 --apply 执行。")
        return 0

    if res["backup"]:
        print(f"已备份: {res['backup']}")
    for ano, plate in res["recovered_records"]:
        print(f"  捞回维修记录 {ano} -> {plate}")
    print("落库完成:", res.get("status_summary"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
