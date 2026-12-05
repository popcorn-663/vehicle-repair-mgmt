"""user 角色（一线送修人）专用模块：报价单识别结果确定性自检 + Hook 发起 OA 审批.

流程：
  1. user 拍照上传报价单 → Agent 多模态模型识别提取字段与明细
  2. `submit preview` 做确定性金额加总自洽校验与车牌台账只读预检，生成草稿交 user 复核
  3. user 确认无误后，`submit create` 自动 Hook 到模拟 OA（POST /api/submit）发起审批并上传报价单附件
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import urllib.request
from pathlib import Path

from vehicle_mgmt.common.db import connect
from vehicle_mgmt.common.plate import build_plate_index, match_vehicle
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.repair.risk_engine import evaluate_pending_candidate
from vehicle_mgmt.repair.schema import ensure_repair_schema


def preview_submission(
    *,
    plate: str,
    cost: float,
    items: list[dict[str, object]],
    db_path: Path,
    vendor: str = "",
    repair_type: str = "故障维修",
    sender: str = "",
    dept: str = "",
) -> dict[str, object]:
    """对识别结果执行确定性自检（明细加总 vs 费用合计 + 车牌三轨在册检查），生成复核草稿."""
    items_sum = 0.0
    normalized_items = []
    for i, it in enumerate(items, 1):
        amt = float(it.get("amt", 0) or 0)
        items_sum += amt
        normalized_items.append({
            "seq": str(it.get("seq") or i),
            "proj": str(it.get("proj") or "").strip(),
            "amt": f"{amt:g}",
            "note": str(it.get("note") or "").strip(),
        })
    items_sum = round(items_sum, 2)
    cost_match = (not normalized_items) or abs(items_sum - float(cost)) < 0.01

    in_ledger = False
    matched_plate = plate
    vehicle_info = None
    if db_path.is_file():
        conn = connect(db_path, row_factory=True)
        ensure_repair_schema(conn)
        v_idx, a_idx = build_plate_index(conn)
        m = match_vehicle(plate, v_idx, a_idx)
        if m.vehicle_id is not None:
            in_ledger = True
            row = conn.execute(
                "SELECT plate, vehicle_type, brand_model, dept, team, owner, status FROM vehicles WHERE id=?",
                (m.vehicle_id,),
            ).fetchone()
            if row:
                vehicle_info = dict(row)
                matched_plate = row["plate"]
                if not sender and row["owner"]:
                    sender = row["owner"]
                if not dept and row["dept"]:
                    dept = f"{row['team']}/{row['dept']}" if row["team"] else row["dept"]
        conn.close()

    warnings: list[str] = []
    if not in_ledger:
        warnings.append(f"车牌 {plate} 未在车辆台账中匹配到，请复核是否识别错字")
    if not cost_match:
        warnings.append(f"明细加总 ¥{items_sum:,.2f} 与总金额 ¥{cost:,.2f} 不一致，请重新核对报价单")
    if not vendor:
        warnings.append("未识别到修理厂名称（若为手写清单卡可继续提交，但建议补充说明）")

    risk_eval = None
    if db_path.is_file() and in_ledger:
        items_text = "; ".join(
            f"维修项目：{it['proj']} 预估金额（元）：{it['amt']} 备注：{it['note']}"
            for it in normalized_items
        )
        risk_eval = evaluate_pending_candidate(
            db_path,
            plate=matched_plate,
            repair_type=repair_type,
            cost=float(cost),
            items_text=items_text,
            vendor=vendor,
            approval_no="USER-DRAFT",
        )
        for hit in risk_eval.get("hits", []):  # type: ignore[union-attr]
            if hit.get("severity") in ("high", "medium"):
                warnings.append(f"[{hit['rule_id']} {hit['name']}] {hit['evidence']}")

    return {
        "ready_for_user_confirm": in_ledger and cost_match,
        "draft": {
            "plate": matched_plate,
            "plate_raw": plate,
            "sender": sender or "一线送修人",
            "create_dept": dept or "业务班组/运营部",
            "repair_type": repair_type,
            "cost": round(float(cost), 2),
            "vendor": vendor,
            "items": normalized_items,
        },
        "checks": {
            "in_ledger": in_ledger,
            "items_sum": items_sum,
            "cost_match": cost_match,
            "vehicle": vehicle_info,
            "risk_assessment": risk_eval,
        },
        "warnings": warnings,
    }


def submit_to_mock_oa(
    *,
    oa_base: str,
    plate: str,
    cost: float,
    items: list[dict[str, object]],
    sender: str,
    dept: str,
    repair_type: str = "故障维修",
    vendor: str = "",
    remark: str = "",
    attachment: Path | None = None,
) -> dict[str, object]:
    """user 人工复核确认后，自动 Hook 到模拟 OA 发起车辆维修审批单."""
    payload: dict[str, object] = {
        "plate": plate,
        "cost": round(float(cost), 2),
        "items": items,
        "sender": sender,
        "drafter": sender,
        "create_dept": dept,
        "repair_type": repair_type,
        "vendor": vendor,
        "remark": remark,
    }
    if attachment and attachment.is_file():
        payload["attachment_name"] = attachment.name
        payload["attachment_base64"] = base64.b64encode(attachment.read_bytes()).decode("ascii")

    req = urllib.request.Request(
        f"{oa_base.rstrip('/')}/api/submit",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_items_arg(items_json: str, items_simple: str, items_file: str) -> list[dict[str, object]]:
    """容错解析明细参数：支持 --items-file / --items '项目1:300;项目2:150' / --items-json."""
    if items_file:
        return json.loads(Path(items_file).read_text(encoding="utf-8"))
    if items_simple:
        out: list[dict[str, object]] = []
        for seg in items_simple.replace("；", ";").split(";"):
            seg = seg.strip()
            if not seg:
                continue
            if ":" in seg or "：" in seg:
                parts = seg.replace("：", ":").rsplit(":", 1)
                proj = parts[0].strip()
                try:
                    amt = float(parts[1].strip().replace("¥", "").replace(",", ""))
                except ValueError:
                    amt = 0.0
                out.append({"proj": proj, "amt": amt})
            else:
                out.append({"proj": seg, "amt": 0.0})
        return out
    raw = (items_json or "[]").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # 兼容 Windows PowerShell 5.1 吞掉双引号的情况
        import re
        pairs = re.findall(r"proj\s*:\s*([^,}]+?)\s*,\s*amt\s*:\s*([\d.]+)", raw)
        if pairs:
            return [{"proj": p.strip(" '\"\t"), "amt": float(a)} for p, a in pairs]
        raise


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="user 角色：报价单复核预检与 Hook 发起 OA 审批")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("preview", "create"):
        p = sub.add_parser(name)
        p.add_argument("--plate", required=True)
        p.add_argument("--cost", type=float, required=True)
        p.add_argument("--items", default="", help="推荐简写格式（免 JSON 转义）：'全合成机油:300;三滤套装:150'")
        p.add_argument("--items-json", default="[]", help="明细 JSON 数组，如 '[{\"proj\":\"换轮胎\",\"amt\":460}]'")
        p.add_argument("--items-file", default="", help="从 JSON 文件读取明细数组")
        p.add_argument("--vendor", default="")
        p.add_argument("--repair-type", default="故障维修")
        p.add_argument("--sender", default="")
        p.add_argument("--dept", default="")
        p.add_argument("--remark", default="")
        p.add_argument("--db", default=str(settings.repair_db))
        if name == "create":
            p.add_argument("--oa-base", default=settings.mock_oa_url)
            p.add_argument("--attachment", default="", help="报价单图片路径（自动上传至 OA）")

    args = ap.parse_args(argv)
    items = _parse_items_arg(args.items_json, args.items, args.items_file)

    if args.cmd == "preview":
        res = preview_submission(
            plate=args.plate,
            cost=args.cost,
            items=items,
            db_path=Path(args.db),
            vendor=args.vendor,
            repair_type=args.repair_type,
            sender=args.sender,
            dept=args.dept,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    att = Path(args.attachment) if args.attachment else None
    try:
        res = submit_to_mock_oa(
            oa_base=args.oa_base,
            plate=args.plate,
            cost=args.cost,
            items=items,
            sender=args.sender or "一线送修人",
            dept=args.dept or "业务班组/运营部",
            repair_type=args.repair_type,
            vendor=args.vendor,
            remark=args.remark,
            attachment=att,
        )
    except Exception as exc:
        print(f"[错误] 发起模拟 OA 审批失败（请先启动模拟 OA：python -m vehicle_mgmt web mock-oa）: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1
