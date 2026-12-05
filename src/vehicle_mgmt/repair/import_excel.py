"""增量导入 IT 返回的维保审批 Excel（两阶段：--analyze 分析 / --commit 落库）."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from vehicle_mgmt.common.db import backup_database, connect, now_str
from vehicle_mgmt.common.plate import build_plate_index, match_vehicle
from vehicle_mgmt.common.url import normalize_oa_doc_url, strip_oa_domain_suffix
from vehicle_mgmt.common.xlsx import cell_date, cell_str, list_sheets, read_sheet
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.repair.schema import ensure_repair_schema

FIELD_CANDIDATES: dict[str, list[str]] = {
    "approval_no": ["编号", "审批编号", "审批单号", "工单号", "单据编号"],
    "sender": ["送修人", "送修", "报修人"],
    "plate_raw": ["车牌", "车牌号", "车牌号码"],
    "repair_type": ["维保类型", "维修类型", "维保类别"],
    "is_major": ["是否大型维修", "大型维修"],
    "items": ["维保项目", "维修项目", "维保内容"],
    "cost": ["费用合计", "维修总金额", "费用", "金额", "总金额"],
    "cost_by_company": ["费用是否由公司承担", "公司承担"],
    "remark": ["备注"],
    "draft_time": ["起草时间", "申请时间", "发起时间", "创建时间"],
    "drafter": ["起草人", "申请人"],
    "create_dept": ["创建部门", "申请部门", "部门"],
    "doc_url": ["单据链接", "链接", "审批链接"],
}


def guess_mapping(header: list[str]) -> tuple[dict[str, str], list[str], list[str]]:
    """返回 `(mapping: db_field->表头, unknown_columns, missing_key_fields)`."""
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field, candidates in FIELD_CANDIDATES.items():
        for h in header:
            if h in used:
                continue
            if h in candidates:
                mapping[field] = h
                used.add(h)
                break
    unknown = [h for h in header if h and h not in used and h != "序号"]
    missing = [f for f in ("approval_no", "plate_raw", "draft_time") if f not in mapping]
    return mapping, unknown, missing


def analyze_excel(path: str | Path, db_path: str | Path) -> dict[str, object]:
    """阶段 A：分析 Excel 结构、水位线、重复率及待裁决车牌."""
    sheets = list_sheets(path)
    if not sheets:
        raise ValueError(f"工作簿为空: {path}")
    first = sheets[0]
    header, rows = read_sheet(path, first)
    mapping, unknown, missing = guess_mapping(header)

    conn = connect(db_path)
    ensure_repair_schema(conn)
    wm = conn.execute("SELECT MAX(draft_time) FROM repair_records").fetchone()[0] or ""

    times: list[str] = []
    if "draft_time" in mapping:
        ci = header.index(mapping["draft_time"])
        for r in rows:
            t = cell_date(r[ci]) if ci < len(r) else ""
            if t:
                times.append(t)
    times.sort()
    data_range = [times[0], times[-1]] if times else []
    data_mode = "unknown"
    if times and wm:
        data_mode = "full" if times[0][:10] <= wm[:10] and len(rows) > 100 else "incremental"

    dup = total = 0
    if "approval_no" in mapping:
        ai = header.index(mapping["approval_no"])
        existing = {r[0] for r in conn.execute("SELECT approval_no FROM repair_records")}
        for r in rows:
            ano = cell_str(r[ai]) if ai < len(r) else ""
            if ano:
                total += 1
                if ano in existing:
                    dup += 1

    vehicles_idx, alias_idx = build_plate_index(conn)
    pending: dict[str, str] = {}
    if "plate_raw" in mapping:
        pi = header.index(mapping["plate_raw"])
        for r in rows:
            raw = cell_str(r[pi]) if pi < len(r) else ""
            if raw:
                matched = match_vehicle(raw, vehicles_idx, alias_idx)
                if matched.vehicle_id is None:
                    pending[raw] = matched.suggestion
    conn.close()

    return {
        "sheet": first,
        "rows": len(rows),
        "header": header,
        "mapping": mapping,
        "unknown_columns": unknown,
        "missing_key_fields": missing,
        "watermark": wm,
        "data_range": data_range,
        "data_mode_guess": data_mode,
        "dup_ratio": f"{dup}/{total}",
        "pending_plates": sorted(pending.keys()),
        "pending_suggestions": pending,
    }


def commit_excel(
    path: str | Path,
    mapping: dict[str, str],
    db_path: str | Path,
    *,
    batch_note: str = "",
    backup_dir: str | Path | None = None,
) -> dict[str, object]:
    """阶段 B：备份后按确认映射幂等落库，并写全 extraction_log."""
    sheets = list_sheets(path)
    if not sheets:
        raise ValueError(f"工作簿为空: {path}")
    first = sheets[0]
    header, rows = read_sheet(path, first)
    idx = {f: header.index(h) for f, h in mapping.items() if h in header}
    mapped_headers = set(mapping.values())

    backup_path = backup_database(db_path, "import_excel", backup_dir=backup_dir)

    conn = connect(db_path)
    ensure_repair_schema(conn)

    wm_before = conn.execute("SELECT MAX(draft_time) FROM repair_records").fetchone()[0] or ""
    cur = conn.execute(
        "INSERT INTO extraction_log(initiated_at,apply_range,status) VALUES(?,?,?)",
        (now_str(), batch_note or Path(path).name, "imported"),
    )
    batch = cur.lastrowid

    vehicles_idx, alias_idx = build_plate_index(conn)
    n_ok = n_dup = n_pending = 0
    times: list[str] = []

    for r in rows:
        def get_field(f: str) -> str:
            ci = idx.get(f)
            return cell_str(r[ci]) if ci is not None and ci < len(r) else ""

        ano = get_field("approval_no")
        if not ano:
            continue

        cost_s = get_field("cost")
        try:
            cost = float(re.sub(r"[^\d.]", "", cost_s)) if cost_s else None
        except ValueError:
            cost = None

        plate_raw = get_field("plate_raw")
        matched = match_vehicle(plate_raw, vehicles_idx, alias_idx)

        extra: dict[str, str] = {}
        for col_i, h in enumerate(header):
            if h and h not in mapped_headers and h != "序号" and col_i < len(r):
                v = cell_str(r[col_i])
                if v:
                    extra[h] = v

        draft_idx = idx.get("draft_time")
        draft = cell_date(r[draft_idx]) if draft_idx is not None and draft_idx < len(r) else ""
        if draft:
            times.append(draft)

        cur = conn.execute(
            """INSERT OR IGNORE INTO repair_records(approval_no,vehicle_id,plate_raw,
               match_method,sender,repair_type,is_major,items,cost,cost_by_company,
               remark,draft_time,drafter,create_dept,doc_url,extra_fields,
               import_batch,imported_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ano,
                matched.vehicle_id,
                plate_raw,
                matched.method,
                strip_oa_domain_suffix(get_field("sender")),
                get_field("repair_type"),
                get_field("is_major"),
                get_field("items"),
                cost,
                get_field("cost_by_company"),
                get_field("remark"),
                draft,
                get_field("drafter"),
                get_field("create_dept"),
                normalize_oa_doc_url(get_field("doc_url")),
                json.dumps(extra, ensure_ascii=False) if extra else None,
                batch,
                now_str(),
            ),
        )
        if cur.rowcount == 0:
            n_dup += 1
            continue
        if matched.vehicle_id is None:
            n_pending += 1
            conn.execute(
                "INSERT INTO match_review(record_id,plate_raw,suggestion) VALUES(?,?,?)",
                (cur.lastrowid, plate_raw, matched.suggestion),
            )
        else:
            n_ok += 1

    times.sort()
    data_range = f"{times[0][:10]}~{times[-1][:10]}" if times else ""
    data_mode = "full" if (times and wm_before and times[0][:10] <= wm_before[:10] and len(rows) > 100) else "incremental"

    conn.execute(
        """UPDATE extraction_log
              SET completed_at=?, data_range=?, data_mode=?,
                  rows_received=?, rows_imported=?, rows_pending=?
            WHERE id=?""",
        (now_str(), data_range, data_mode, len(rows), n_ok, n_pending, batch),
    )
    conn.commit()
    conn.close()
    return {
        "imported": n_ok,
        "dup": n_dup,
        "pending": n_pending,
        "received": len(rows),
        "data_range": data_range,
        "data_mode": data_mode,
        "batch": batch,
        "backup": str(backup_path) if backup_path else None,
    }


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="增量导入 IT 返回的维保审批 Excel")
    ap.add_argument("excel", help="Excel 文件路径")
    ap.add_argument("--db", default=str(settings.repair_db), help="目标数据库路径")
    ap.add_argument("--analyze", action="store_true", help="阶段 A：输出字段映射与预检 JSON")
    ap.add_argument("--commit", action="store_true", help="阶段 B：按 mapping.json 幂等落库")
    ap.add_argument("--mapping", help="mapping.json 路径（--commit 时必填）")
    ap.add_argument("--note", default="", help="批次说明")
    args = ap.parse_args(argv)

    if args.analyze:
        print(json.dumps(analyze_excel(args.excel, args.db), ensure_ascii=False, indent=2))
        return 0
    if args.commit:
        if not args.mapping:
            print("--commit 需要提供 --mapping", file=sys.stderr)
            return 2
        with open(args.mapping, encoding="utf-8") as fh:
            mapping = json.load(fh)
        res = commit_excel(
            args.excel,
            mapping,
            args.db,
            batch_note=args.note,
            backup_dir=settings.backup_dir,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
