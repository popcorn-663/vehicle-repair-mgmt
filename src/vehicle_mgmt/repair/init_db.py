"""车辆维修库初始化：建库 + 台账导入 + 存量维保记录导入 + 车牌三轨匹配."""

from __future__ import annotations

import argparse
import re
import sqlite3
from pathlib import Path

from vehicle_mgmt.common.db import connect, now_str
from vehicle_mgmt.common.plate import (
    build_plate_index,
    match_vehicle,
    norm_plate_ev,
    norm_plate_motor,
)
from vehicle_mgmt.common.url import normalize_oa_doc_url, strip_oa_domain_suffix
from vehicle_mgmt.common.xlsx import cell_date, cell_str, list_sheets, read_sheet
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.repair.schema import ensure_repair_schema

LEDGER_SHEET_MAP: list[tuple[str, str, str]] = [
    ("机动车（汽车）", "汽车", "在用"),
    ("机动车（摩托车)", "摩托车", "在用"),
    ("机动车（摩托车）", "摩托车", "在用"),
    ("非机动车（电动车）", "电动车", "在用"),
    ("已报废清单", "汽车", "已报废"),
]


def import_ledger(conn: sqlite3.Connection, path: str | Path, *, dry_run: bool = False) -> dict[str, int]:
    """导入车辆台账到 vehicles 表（幂等，保留已有 usage_note）."""
    sheet_names = set(list_sheets(path))
    stats: dict[str, int] = {}
    seen_plates: set[str] = set()

    for name, vtype, status in LEDGER_SHEET_MAP:
        if name not in sheet_names:
            continue
        header, rows = read_sheet(path, name)
        if not rows:
            continue

        pcol = next((i for i, h in enumerate(header) if h in ("车牌", "车牌号")), None)
        if pcol is None:
            continue

        def col(*names: str) -> int | None:
            for target in names:
                for i, h in enumerate(header):
                    if h == target:
                        return i
            return None

        c_brand = col("品牌型号")
        c_date = col("购置时间")
        c_dept = col("部门", "所属部门")
        c_team = col("班组", "所属班组")
        c_owner = col("车辆负责人", "使用人")
        c_phone = col("联系电话")
        c_park = col("停放地点")

        count = 0
        for r in rows:
            if pcol >= len(r):
                continue
            raw = cell_str(r[pcol])
            if not raw:
                continue
            plate = norm_plate_ev(raw) if vtype == "电动车" else norm_plate_motor(raw)
            if not plate or plate in seen_plates:
                continue
            seen_plates.add(plate)
            rec = (
                plate,
                raw,
                vtype,
                cell_str(r[c_brand]) if c_brand is not None and c_brand < len(r) else "",
                cell_date(r[c_date]) if c_date is not None and c_date < len(r) else "",
                cell_str(r[c_dept]) if c_dept is not None and c_dept < len(r) else "",
                cell_str(r[c_team]) if c_team is not None and c_team < len(r) else "",
                cell_str(r[c_owner]) if c_owner is not None and c_owner < len(r) else "",
                cell_str(r[c_phone]) if c_phone is not None and c_phone < len(r) else "",
                cell_str(r[c_park]) if c_park is not None and c_park < len(r) else "",
                status,
                name,
                now_str(),
            )
            if not dry_run:
                conn.execute(
                    """INSERT INTO vehicles(plate,plate_raw,vehicle_type,brand_model,
                       purchase_date,dept,team,owner,phone,parking,status,source_sheet,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(plate) DO UPDATE SET
                         status=excluded.status,
                         updated_at=excluded.updated_at""",
                    rec,
                )
            count += 1
        stats[f"{name}({vtype}/{status})"] = count
    return stats


def import_initial_records(
    conn: sqlite3.Connection,
    path: str | Path,
    batch_id: int | None,
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    """导入存量维保记录（approval_no 幂等键，未命中车牌进 match_review）."""
    sheets = list_sheets(path)
    if not sheets:
        return {"received": 0, "imported": 0, "dup_skipped": 0, "pending": 0, "pending_list": []}
    header, rows = read_sheet(path, sheets[0])

    def col(*names: str) -> int | None:
        for target in names:
            for i, h in enumerate(header):
                if h == target:
                    return i
        return None

    c_no = col("编号", "审批编号")
    c_sender = col("送修人")
    c_plate = col("车牌", "车牌号")
    c_type = col("维保类型")
    c_major = col("是否大型维修")
    c_items = col("维保项目")
    c_cost = col("费用合计")
    c_company = col("费用是否由公司承担")
    c_remark = col("备注")
    c_draft = col("起草时间")
    c_drafter = col("起草人")
    c_dept = col("创建部门")
    c_url = col("单据链接")

    vehicles_idx, alias_idx = build_plate_index(conn)
    n_ok = n_dup = n_pending = 0
    pending: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    times: list[str] = []

    for r in rows:
        def get_cell(idx: int | None) -> str:
            return cell_str(r[idx]) if idx is not None and idx < len(r) else ""

        ano = get_cell(c_no)
        plate_raw = get_cell(c_plate)
        if not ano or ano in seen:
            n_dup += 1
            continue
        seen.add(ano)

        cost_s = get_cell(c_cost)
        try:
            cost = float(re.sub(r"[^\d.]", "", cost_s)) if cost_s else None
        except ValueError:
            cost = None

        matched = match_vehicle(plate_raw, vehicles_idx, alias_idx)
        draft = cell_date(r[c_draft]) if c_draft is not None and c_draft < len(r) else ""
        if draft:
            times.append(draft)

        rec = (
            ano,
            matched.vehicle_id,
            plate_raw,
            matched.method,
            strip_oa_domain_suffix(get_cell(c_sender)),
            get_cell(c_type),
            get_cell(c_major),
            get_cell(c_items),
            cost,
            get_cell(c_company),
            get_cell(c_remark),
            draft,
            get_cell(c_drafter),
            get_cell(c_dept),
            normalize_oa_doc_url(get_cell(c_url)),
            None,
            batch_id,
            now_str(),
        )
        rid: int | None = None
        if not dry_run:
            cur = conn.execute(
                """INSERT OR IGNORE INTO repair_records(approval_no,vehicle_id,plate_raw,
                   match_method,sender,repair_type,is_major,items,cost,cost_by_company,
                   remark,draft_time,drafter,create_dept,doc_url,extra_fields,
                   import_batch,imported_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rec,
            )
            if cur.rowcount == 0:
                n_dup += 1
                continue
            rid = cur.lastrowid

        if matched.vehicle_id is None:
            n_pending += 1
            pending.append((ano, plate_raw, draft, matched.suggestion))
            if not dry_run and rid is not None:
                conn.execute(
                    "INSERT INTO match_review(record_id,plate_raw,suggestion) VALUES(?,?,?)",
                    (rid, plate_raw, matched.suggestion),
                )
        else:
            n_ok += 1

    times.sort()
    data_range = f"{times[0][:10]}~{times[-1][:10]}" if times else ""
    return {
        "received": len(rows),
        "imported": n_ok,
        "dup_skipped": n_dup,
        "pending": n_pending,
        "data_range": data_range,
        "pending_list": pending,
    }


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="车辆维修数据库初始化（建库 + 台账 + 存量维保）")
    ap.add_argument("--db", default=str(settings.repair_db), help="目标 SQLite 数据库路径")
    ap.add_argument("--ledger", required=True, help="车辆台账 Excel 路径")
    ap.add_argument("--records", help="存量维保审批记录 Excel 路径（可选）")
    ap.add_argument("--dry-run", action="store_true", help="试运行，不写入数据库")
    args = ap.parse_args(argv)

    conn = connect(args.db)
    ensure_repair_schema(conn)

    print("=== 1. 台账导入 ===")
    stats = import_ledger(conn, args.ledger, dry_run=args.dry_run)
    for k, v in stats.items():
        print(f"  {k}: {v} 辆")

    if args.records:
        print("=== 2. 存量维保记录导入 ===")
        batch: int | None = None
        if not args.dry_run:
            cur = conn.execute(
                "INSERT INTO extraction_log(initiated_at,apply_range,data_mode,status) VALUES(?,?,?,?)",
                (now_str(), f"存量初始化: {Path(args.records).name}", "full", "imported"),
            )
            batch = cur.lastrowid
        res = import_initial_records(conn, args.records, batch, dry_run=args.dry_run)
        print(
            f"  收到: {res['received']}  成功匹配: {res['imported']}  "
            f"重复跳过: {res['dup_skipped']}  待裁决: {res['pending']}"
        )
        if not args.dry_run and batch is not None:
            conn.execute(
                """UPDATE extraction_log
                      SET completed_at=?, data_range=?, rows_received=?, rows_imported=?, rows_pending=?
                    WHERE id=?""",
                (now_str(), res["data_range"], res["received"], res["imported"], res["pending"], batch),
            )
        pending_list = res["pending_list"]
        if pending_list:
            print("=== 待裁决车牌（前 30 条）===")
            for ano, plate_raw, draft, suggestion in pending_list[:30]:
                hint = f" 建议={suggestion}" if suggestion else ""
                print(f"  [{ano}] 车牌={plate_raw!r} 起草={draft}{hint}")

    if not args.dry_run:
        conn.commit()
        v_cnt = conn.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0]
        r_cnt = conn.execute("SELECT COUNT(*) FROM repair_records").fetchone()[0]
        p_cnt = conn.execute("SELECT COUNT(*) FROM match_review WHERE resolved=0").fetchone()[0]
        print(f"=== 完成: vehicles={v_cnt} repair_records={r_cnt} 待裁决={p_cnt} ===")
        print(f"DB: {args.db}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
