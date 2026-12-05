"""OA 车辆维修维保待办审核核心客户端（支持本地高仿真模拟 OA 与标准 REST OA 网关）.

子命令：
  scan                           扫描待办，列出车辆维修维保审批
  fetch <approval_no>            拉取单条待办详情与附件，写入 pending-audit 目录
  check-plate <plate>            按三轨制核对台账并输出历史维修与异常信号
  approve <approval_no>          审核通过（呈领导审批）
  reject <approval_no>           审核驳回（退回起草人）
  import-record <approval_no>    审核通过后幂等入库（统一查看态 URL、时间格式、别名表）
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import urllib.request
from pathlib import Path

from vehicle_mgmt.common.db import connect, now_str
from vehicle_mgmt.common.plate import build_plate_index, clean_plate_chars, match_vehicle
from vehicle_mgmt.common.url import normalize_oa_doc_url, strip_oa_domain_suffix
from vehicle_mgmt.config import Settings, get_settings
from vehicle_mgmt.repair.risk_engine import evaluate_pending_candidate, scan_database_risks
from vehicle_mgmt.repair.schema import ensure_repair_schema


class TokenExpiredError(RuntimeError):
    """OA 接口鉴权失效或返回登录页."""


def _parse_oa_json(raw_text: str, status_code: int = 200):
    text = raw_text.lstrip()
    if status_code in (401, 403) or text.startswith("<!DOCTYPE") or text.startswith("<html"):
        raise TokenExpiredError("OA 返回登录页或鉴权失败而非 JSON，请重新刷新访问凭据后再试")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise RuntimeError(f"OA 响应非合法 JSON (HTTP {status_code}): {text[:200]}") from exc


def _resolve_api_base(settings: Settings, oa_mode: str | None = None) -> tuple[str, dict[str, str]]:
    mode = (oa_mode or settings.oa_mode or "mock").lower()
    headers = {"Accept": "application/json"}
    if mode == "mock":
        return settings.mock_oa_url, headers
    if settings.oa_api_token:
        headers["Authorization"] = f"Bearer {settings.oa_api_token}"
    return settings.oa_api_url, headers


def _http_get_json(url: str, headers: dict[str, str]):
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return _parse_oa_json(resp.read().decode("utf-8"), resp.status)


def _http_post_json(url: str, payload: dict, headers: dict[str, str]):
    hdrs = {**headers, "Content-Type": "application/json"}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return _parse_oa_json(resp.read().decode("utf-8"), resp.status)


def scan_todos(settings: Settings, *, oa_mode: str | None = None) -> list[dict[str, object]]:
    """扫描 OA 待办，返回车辆维修类待办列表."""
    base_url, headers = _resolve_api_base(settings, oa_mode)
    docs = _http_get_json(f"{base_url}/api/todos?status=pending", headers)
    return [
        {
            "approval_no": d["approval_no"],
            "todo_unid": d["approval_no"],
            "plate": d["plate"],
            "cost": d["cost"],
            "sender": d["sender"],
            "repair_type": d["repair_type"],
            "attachments_count": len(d.get("attachments") or []),
            "subject": f"车辆维修维保审批 - {d['plate']} (¥{d['cost']})",
            "recv": d["draft_time"],
        }
        for d in docs
    ]


def fetch_todo(
    todo_unid: str,
    settings: Settings,
    *,
    scratch_dir: Path | None = None,
    oa_mode: str | None = None,
) -> tuple[dict[str, object], Path]:
    """拉取单条待办文档字段及报价单附件并写入 pending-audit JSON."""
    scratch = scratch_dir or settings.pending_dir
    scratch.mkdir(parents=True, exist_ok=True)
    base_url, headers = _resolve_api_base(settings, oa_mode)

    d = _http_get_json(f"{base_url}/api/doc/{todo_unid}", headers)
    atts = []
    for att in d.get("attachments") or []:
        att_url = att.get("url", "")
        full_url = f"{base_url}{att_url}" if att_url.startswith("/") else att_url
        local_path = scratch / Path(att.get("name", "att.png")).name
        req = urllib.request.Request(full_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=15) as r:
            local_path.write_bytes(r.read())
        atts.append({"name": att.get("name", ""), "url": full_url, "local_path": str(local_path)})

    fields: dict[str, object] = {
        "approval_no": d["approval_no"],
        "车牌": d["plate"],
        "送修人": d["sender"],
        "维保类型": d["repair_type"],
        "费用合计": str(d["cost"]),
        "费用是否由公司承担": d.get("cost_by_company", "是"),
        "create_dept": d["create_dept"],
        "remark": d.get("remark") or (f"维修单位：{d['vendor']}" if d.get("vendor") else ""),
        "draft_time": d["draft_time"],
        "items": d.get("items") or [],
        "doc_url": f"{base_url}/doc/{d['approval_no']}",
        "todo_unid": d["approval_no"],
        "attachments": atts,
    }
    out_file = scratch / f"{d['approval_no']}.json"
    out_file.write_text(json.dumps(fields, ensure_ascii=False, indent=2), encoding="utf-8")
    return fields, out_file


def check_plate(plate_raw: str, db_path: str | Path) -> dict[str, object]:
    """按三轨制核对车牌台账（绝不给电动车强加机动车前缀），并返回历史维修与异常信号."""
    conn = connect(db_path, row_factory=True)
    ensure_repair_schema(conn)
    vehicles_idx, alias_idx = build_plate_index(conn)
    matched = match_vehicle(plate_raw, vehicles_idx, alias_idx)

    v = (
        conn.execute("SELECT * FROM vehicles WHERE id=?", (matched.vehicle_id,)).fetchone()
        if matched.vehicle_id is not None
        else None
    )

    result: dict[str, object] = {
        "plate_query": plate_raw,
        "plate_clean": clean_plate_chars(plate_raw),
        "match_method": matched.method,
        "suggestion": matched.suggestion,
        "in_ledger": v is not None,
    }
    if v is not None:
        result["vehicle"] = {
            k: v[k]
            for k in (
                "plate",
                "vehicle_type",
                "brand_model",
                "purchase_date",
                "dept",
                "team",
                "status",
                "usage_note",
            )
        }
        rows = conn.execute(
            """SELECT approval_no, draft_time, repair_type, cost, items, sender
                 FROM repair_records
                WHERE vehicle_id=?
                ORDER BY draft_time DESC""",
            (v["id"],),
        ).fetchall()
        result["history"] = [dict(r) for r in rows]

        today = datetime.date.today()
        signals: list[str] = []
        recent_90 = []
        for r in rows:
            dt_s = (r["draft_time"] or "")[:10]
            try:
                if (today - datetime.date.fromisoformat(dt_s)).days <= 90:
                    recent_90.append(r)
            except ValueError:
                continue
        if len(recent_90) >= 3:
            signals.append(f"近90天维修 {len(recent_90)} 次，频率偏高")

        total_all = sum(float(r["cost"] or 0.0) for r in rows)
        if v["purchase_date"]:
            try:
                age = (today - datetime.date.fromisoformat(v["purchase_date"][:10])).days / 365.25
                result["vehicle"]["age_years"] = round(age, 1)
                if age >= 12:
                    signals.append(f"车龄 {age:.1f} 年（≥12年），属高费用驱动段，置换评估优先")
            except ValueError:
                pass
        if v["usage_note"] and "抢修" in v["usage_note"]:
            signals.append("抢维修组车辆：高损耗属正常工况，不判异常")

        result["total_cost"] = round(total_all, 2)
        result["signals"] = signals

    conn.close()
    if v is not None:
        risk_scan = scan_database_risks(db_path, plate=v["plate"], min_level="medium")
        result["risk_summary"] = risk_scan["summary"]
        result["risk_records"] = risk_scan["records"]
    return result


def import_pending_record(
    approval_no: str,
    db_path: str | Path,
    scratch_dir: str | Path,
) -> dict[str, object]:
    """将审核通过的 pending-audit/<approval_no>.json 幂等录入维修库."""
    jf = Path(scratch_dir) / f"{approval_no}.json"
    if not jf.is_file():
        return {"ok": False, "err": f"未找到 {jf}，请先 fetch"}

    data = json.loads(jf.read_text(encoding="utf-8"))
    conn = connect(db_path, row_factory=True)
    ensure_repair_schema(conn)

    exists = conn.execute(
        "SELECT id FROM repair_records WHERE approval_no=?", (approval_no,)
    ).fetchone()
    if exists:
        conn.close()
        return {"ok": True, "skipped": True, "reason": "approval_no 已存在，幂等跳过"}

    plate_raw = str(data.get("车牌", "")).strip()
    vehicles_idx, alias_idx = build_plate_index(conn)
    matched = match_vehicle(plate_raw, vehicles_idx, alias_idx)

    items_txt = data.get("items_text")
    if not items_txt:
        items_list = data.get("items") or []
        parts = []
        for it in items_list:
            if not isinstance(it, dict):
                continue
            p = str(it.get("proj") or it.get("name") or "").strip()
            a = str(it.get("amt") or it.get("amount") or "").strip()
            n = str(it.get("note") or "").strip()
            if p or a:
                parts.append(f"维修项目：{p} 预估金额（元）：{a} 备注：{n}")
        items_txt = "; ".join(parts)

    draft_time = str(data.get("draft_time") or data.get("起草时间") or now_str())
    try:
        cost = float(re.sub(r"[^\d.]", "", str(data.get("费用合计", "0"))) or 0.0)
    except ValueError:
        cost = 0.0

    create_dept = str(data.get("create_dept") or data.get("dept") or "")
    cur = conn.execute(
        """INSERT INTO repair_records(
             approval_no, vehicle_id, plate_raw, match_method, sender, repair_type,
             items, cost, cost_by_company, draft_time, create_dept, doc_url, imported_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            approval_no,
            matched.vehicle_id,
            plate_raw,
            matched.method,
            strip_oa_domain_suffix(str(data.get("送修人", ""))),
            str(data.get("维保类型", "")),
            items_txt,
            cost,
            str(data.get("费用是否由公司承担", "")),
            draft_time,
            create_dept,
            normalize_oa_doc_url(str(data.get("doc_url", ""))),
            now_str(),
        ),
    )
    if matched.vehicle_id is None:
        conn.execute(
            "INSERT INTO match_review(record_id, plate_raw, suggestion) VALUES(?,?,?)",
            (cur.lastrowid, plate_raw, matched.suggestion),
        )
    conn.commit()
    conn.close()
    return {
        "ok": True,
        "skipped": False,
        "vehicle_id": matched.vehicle_id,
        "match_method": matched.method,
        "suggestion": matched.suggestion,
        "cost": cost,
    }


def decide_mock_todo(
    approval_no: str,
    action: str,
    comment: str,
    settings: Settings,
    *,
    oa_mode: str | None = None,
) -> dict[str, object]:
    """在 OA 系统中执行审核办结（approve）或驳回（reject）."""
    if action not in ("approve", "reject"):
        raise ValueError(f"不支持的操作: {action}")
    base_url, headers = _resolve_api_base(settings, oa_mode)
    return _http_post_json(
        f"{base_url}/api/doc/{approval_no}/{action}",
        {"comment": comment},
        headers,
    )


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="OA 车辆维修维保待办审核工具（admin 角色）")
    ap.add_argument("--db", default=str(settings.repair_db), help="维修数据库路径")
    ap.add_argument("--scratch", default=str(settings.pending_dir), help="审核暂存目录")
    ap.add_argument("--oa-mode", choices=("mock", "rest"), default=None, help="OA 模式：mock（默认仿真）或 rest（标准 REST 网关）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("scan", help="扫描车辆维修类待办")
    p_fetch = sub.add_parser("fetch", help="拉取单条待办详情与附件")
    p_fetch.add_argument("todo_unid")
    p_chk = sub.add_parser("check-plate", help="核对台账与历史维修记录")
    p_chk.add_argument("plate")
    p_risk = sub.add_parser("check-risk", help="对待审单据实时运行 8 维异常与套现风控评估")
    p_risk.add_argument("--plate", required=True)
    p_risk.add_argument("--repair-type", default="故障维修")
    p_risk.add_argument("--cost", type=float, required=True)
    p_risk.add_argument("--items", default="")
    p_risk.add_argument("--vendor", default="")
    p_risk.add_argument("--draft-time", default="")
    p_risk.add_argument("--approval-no", default="PENDING")
    p_app = sub.add_parser("approve", help="审核通过（呈领导审批）")
    p_app.add_argument("approval_no")
    p_app.add_argument("--comment", default="已审核。台账与报价单核验一致，呈领导审批。")
    p_rej = sub.add_parser("reject", help="审核驳回（退回起草人）")
    p_rej.add_argument("approval_no")
    p_rej.add_argument("--comment", required=True, help="驳回理由")
    p_imp = sub.add_parser("import-record", help="审核通过后幂等入库")
    p_imp.add_argument("approval_no")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "scan":
            print(json.dumps(scan_todos(settings, oa_mode=args.oa_mode), ensure_ascii=False, indent=2))
        elif args.cmd == "fetch":
            fields, out_file = fetch_todo(
                args.todo_unid, settings, scratch_dir=Path(args.scratch), oa_mode=args.oa_mode
            )
            print(json.dumps(fields, ensure_ascii=False, indent=2))
            print(f"\n[written] {out_file}", file=sys.stderr)
        elif args.cmd == "check-plate":
            print(json.dumps(check_plate(args.plate, args.db), ensure_ascii=False, indent=2))
        elif args.cmd == "check-risk":
            res = evaluate_pending_candidate(
                args.db,
                plate=args.plate,
                repair_type=args.repair_type,
                cost=args.cost,
                items_text=args.items,
                vendor=args.vendor,
                draft_time=args.draft_time,
                approval_no=args.approval_no,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd in ("approve", "reject"):
            res = decide_mock_todo(args.approval_no, args.cmd, args.comment, settings, oa_mode=args.oa_mode)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "import-record":
            res = import_pending_record(args.approval_no, args.db, args.scratch)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
    except (TokenExpiredError, ValueError, RuntimeError, OSError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
