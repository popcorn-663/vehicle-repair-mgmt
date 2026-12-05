"""定点维修企业、招标采购合同、工时定额与网购配件基准核价引擎.

以“完成招标采购并录入定点维修合同”为全生命周期管理起点，支持两种真实合同计价模式：
1. `fixed_catalog`（摩托车/电动车）：工时费按合同单价 + 常见配件执行合同锁定固定含税价（1:1 刚性核对）；
2. `market_benchmark`（汽车）：工时费按《标准工时定额》× 合同工时单价；配件按「网购/行业基准价 × 材料采购折扣率 × (1 + 材料管理费率)」测算合同上限（外协加工费已含在管理费内，严禁重复收取）。

CLI 用法：
  python -m vehicle_mgmt contract list
  python -m vehicle_mgmt contract benchmarks
  python -m vehicle_mgmt contract check-quote --vendor "..." --vtype 汽车 --labor-unit-price 32 --labor-hours 3 --labor-item "更换前刹车片" --part-name "前轮刹车片" --part-price 820 --mgmt-rate 0.12 --outsource-fee 150
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime
from pathlib import Path

from vehicle_mgmt.common.db import backup_database, connect, now_str
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.repair.schema import ensure_repair_schema


def _parse_d(s: str | None) -> date | None:
    if not s:
        return None
    m = re.match(r"^\s*(\d{4}-\d{2}-\d{2})", str(s))
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


def _eval_grade(score: int) -> str:
    if score >= 800:
        return "优"
    if score >= 600:
        return "良"
    if score >= 300:
        return "中"
    return "差"


def list_contracts(db_path: str | Path, *, ref_date: date | None = None) -> list[dict[str, object]]:
    """查询全部定点维修企业与合同台账，自动计算距到期天数与状态."""
    today = ref_date or date.today()
    conn = connect(db_path, row_factory=True)
    ensure_repair_schema(conn)
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM vendor_contracts ORDER BY id")]
    finally:
        conn.close()

    out: list[dict[str, object]] = []
    for r in rows:
        end_d = _parse_d(r.get("end_date"))
        days_left = (end_d - today).days if end_d else None
        status = r.get("status") or "生效中"
        if days_left is not None and status != "已清退":
            if days_left < 0:
                status = "已到期"
            elif days_left <= 60:
                status = "即将到期"
            else:
                status = "生效中"
        r["days_left"] = days_left
        r["computed_status"] = status
        r["pricing_mode_label"] = (
            "固定配件价目表（摩托/电动）"
            if r.get("pricing_mode") == "fixed_catalog"
            else "网购基准价×折扣+管理费（汽车）"
        )
        out.append(r)
    return out


def add_contract(
    db_path: str | Path,
    *,
    contract_no: str,
    vendor_name: str,
    vehicle_types: str,
    pricing_mode: str,
    start_date: str,
    end_date: str,
    labor_unit_price: float,
    labor_discount_rate: float = 1.0,
    material_mgmt_rate: float = 0.06,
    material_discount_rate: float = 0.95,
    service_zone: str = "全区",
    benchmark_anchor: str = "京东官方旗舰店/自营店（缺货参照天猫官方旗舰/原厂价）",
    warranty_normal_months: int = 6,
    warranty_major_months: int = 12,
    inquiry_threshold: float = 5000.0,
    eval_score: int = 850,
    notes: str = "",
    backup_dir: str | Path | None = None,
) -> dict[str, object]:
    """采购完成后录入新的定点维修企业与合同（写前自动备份）."""
    if pricing_mode not in ("market_benchmark", "fixed_catalog"):
        raise ValueError("pricing_mode 仅支持 market_benchmark 或 fixed_catalog")
    if material_mgmt_rate > 0.10 + 1e-9:
        raise ValueError("材料管理费率不得超过招标上限 10% (0.10)")
    if material_discount_rate > 1.0 + 1e-9 or material_discount_rate <= 0:
        raise ValueError("材料采购折扣率须在 (0, 1.0] 之间")

    bak = backup_database(db_path, "add_contract", backup_dir=backup_dir)
    conn = connect(db_path)
    ensure_repair_schema(conn)
    grade = _eval_grade(int(eval_score))
    try:
        conn.execute(
            """INSERT INTO vendor_contracts(
                 contract_no, vendor_name, service_zone, vehicle_types, pricing_mode,
                 start_date, end_date, labor_unit_price, labor_discount_rate,
                 material_mgmt_rate, material_discount_rate, benchmark_anchor,
                 warranty_normal_months, warranty_major_months, inquiry_threshold,
                 eval_score, eval_grade, status, notes, created_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                contract_no.strip(),
                vendor_name.strip(),
                service_zone.strip(),
                vehicle_types.strip(),
                pricing_mode,
                start_date.strip(),
                end_date.strip(),
                float(labor_unit_price),
                float(labor_discount_rate),
                float(material_mgmt_rate),
                float(material_discount_rate),
                benchmark_anchor.strip(),
                int(warranty_normal_months),
                int(warranty_major_months),
                float(inquiry_threshold),
                int(eval_score),
                grade,
                "生效中",
                notes.strip(),
                now_str(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "contract_no": contract_no, "vendor_name": vendor_name, "eval_grade": grade, "backup": str(bak) if bak else None}


def get_contract_bundle(db_path: str | Path) -> dict[str, object]:
    """返回合同管理与核价基准全量数据（供 CLI 与 HTML 工作台直接消费）."""
    contracts = list_contracts(db_path)
    conn = connect(db_path, row_factory=True)
    ensure_repair_schema(conn)
    try:
        quotas = [dict(r) for r in conn.execute("SELECT * FROM labor_hour_quotas ORDER BY vehicle_type, subsystem, item_code")]
        fixed_parts = [
            dict(r)
            for r in conn.execute(
                """SELECT p.*, c.vendor_name, c.contract_no
                     FROM contract_part_prices p
                     JOIN vendor_contracts c ON c.id = p.contract_id
                    ORDER BY p.vehicle_type, c.vendor_name, p.id"""
            )
        ]
        benchmarks = [dict(r) for r in conn.execute("SELECT * FROM parts_price_benchmark ORDER BY vehicle_type, id")]
    finally:
        conn.close()

    # 为汽车市场基准价计算一个“当前中标合同平均折算上限”便于直观浏览
    car_contracts = [c for c in contracts if c.get("pricing_mode") == "market_benchmark" and c.get("computed_status") != "已到期"]
    avg_disc = sum(float(c["material_discount_rate"]) for c in car_contracts) / len(car_contracts) if car_contracts else 0.94
    avg_mgmt = sum(float(c["material_mgmt_rate"]) for c in car_contracts) / len(car_contracts) if car_contracts else 0.06
    for b in benchmarks:
        b["est_contract_ceiling"] = round(float(b["benchmark_price"]) * avg_disc * (1.0 + avg_mgmt), 2)

    return {
        "contracts": contracts,
        "labor_quotas": quotas,
        "fixed_part_prices": fixed_parts,
        "market_benchmarks": benchmarks,
        "benchmark_channels": [
            {"tier": "一级基准（合同首选锚定）", "platforms": "京东自营 / 京东官方旗舰店 / 京东养车、途虎养车", "scope": "机油、三滤、轮胎、电瓶、刹车片、雨刮、火花塞等常规易损保养件（明码标价、正品可溯、可留存截图作结算附件）"},
            {"tier": "二级基准（全车件/B2B比价）", "platforms": "开思（Casstime 超级EPC）、巴图鲁、康众汽配、天猫官方旗舰店", "scope": "缺货件、发动机/底盘总成件、事故件与冷门件（按 VIN/OE 码精准比价）"},
            {"tier": "三级基准（定损与争议仲裁）", "platforms": "精友定损系统 + 本企业历史维修事实库（同车型 P50/P90）", "scope": "大型维修（≥¥10,000）、重大事故定损与价格争议复核"},
        ],
    }


def _match_text_keywords(query: str, keywords_csv: str, item_name: str) -> int:
    """确定性关键词匹配打分（命中越多分越高）."""
    q = (query or "").strip().lower()
    if not q:
        return 0
    if item_name.lower() in q or q in item_name.lower():
        return 100
    score = 0
    for kw in re.split(r"[,，、;；\s]+", keywords_csv or ""):
        k = kw.strip().lower()
        if len(k) >= 2 and k in q:
            score += len(k) * 5
    return score


def verify_quote_against_contract(
    db_path: str | Path,
    *,
    vendor_name: str,
    vehicle_type: str = "汽车",
    labor_item: str = "",
    labor_hours: float | None = None,
    labor_unit_price: float | None = None,
    part_name: str = "",
    part_price: float | None = None,
    part_qty: int = 1,
    mgmt_rate: float | None = None,
    outsource_fee: float = 0.0,
    total_quote: float | None = None,
    ref_date: date | None = None,
) -> dict[str, object]:
    """对照中标合同条款、标准工时定额与配件固定价/网购市场基准价执行全项合规核验."""
    bundle = get_contract_bundle(db_path)
    contracts: list[dict] = bundle["contracts"]  # type: ignore[assignment]
    quotas: list[dict] = bundle["labor_quotas"]  # type: ignore[assignment]
    fixed_parts: list[dict] = bundle["fixed_part_prices"]  # type: ignore[assignment]
    benchmarks: list[dict] = bundle["market_benchmarks"]  # type: ignore[assignment]

    # 1. 查找承修厂合同
    v_clean = (vendor_name or "").strip()
    contract = next(
        (c for c in contracts if c["vendor_name"] == v_clean or (v_clean and v_clean in c["vendor_name"])),
        None,
    )

    findings: list[dict[str, object]] = []
    questions: list[str] = []
    suggested_deduction = 0.0
    score = 0

    def add_finding(rule_id: str, title: str, status: str, detail: str, delta: int = 0, deduction: float = 0.0, question: str = "") -> None:
        nonlocal score, suggested_deduction
        score += delta
        suggested_deduction = round(suggested_deduction + deduction, 2)
        findings.append({
            "rule_id": rule_id,
            "title": title,
            "status": status,  # pass / warn / fail
            "detail": detail,
            "deduction": round(deduction, 2),
        })
        if question and question not in questions:
            questions.append(question)

    if not contract:
        add_finding(
            "R09",
            "定点承修资格核验",
            "fail",
            f"「{vendor_name or '未填'}」不在中标定点维修企业合同库内（属非定点/未签约修理厂）",
            delta=40,
            question=f"承修厂「{vendor_name}」未录入定点维修合同台账，是否属紧急就近抢修？如非紧急情况，须按采购制度送往中标定点厂。",
        )
        # 仍继续做标准工时与市场基准参考核价
        c_labor_price = 26.0
        c_labor_disc = 1.0
        c_mgmt_rate = 0.10
        c_mat_disc = 1.0
        c_mode = "fixed_catalog" if vehicle_type in ("摩托车", "电动车") else "market_benchmark"
        c_inquiry = 5000.0
        c_id = None
    else:
        c_labor_price = float(contract["labor_unit_price"])
        c_labor_disc = float(contract["labor_discount_rate"])
        c_mgmt_rate = float(contract["material_mgmt_rate"])
        c_mat_disc = float(contract["material_discount_rate"])
        c_mode = str(contract["pricing_mode"])
        c_inquiry = float(contract["inquiry_threshold"])
        c_id = contract["id"]

        if contract["computed_status"] in ("已到期", "已清退"):
            add_finding(
                "R09",
                "合同有效期核验",
                "fail",
                f"合同 {contract['contract_no']} 状态为「{contract['computed_status']}」（截止 {contract['end_date']}），不可继续按该合同结算",
                delta=40,
                question=f"该厂合同（{contract['contract_no']}）已于 {contract['end_date']} 到期，请核实是否已完成续签或重新采购。",
            )
        elif vehicle_type not in str(contract["vehicle_types"]):
            add_finding(
                "R09",
                "承修车型范围核验",
                "fail",
                f"合同 {contract['contract_no']} 仅约定承修【{contract['vehicle_types']}】，不含本次车型【{vehicle_type}】",
                delta=30,
                question=f"该厂中标范围为「{contract['vehicle_types']}」，为何承修「{vehicle_type}」？请核实是否超合同范围派单。",
            )
        else:
            add_finding(
                "CONTRACT",
                "定点资格与合同有效期",
                "pass",
                f"有效中标厂：{contract['vendor_name']}（{contract['contract_no']}，有效期至 {contract['end_date']}，履约评级「{contract['eval_grade']}」{contract['eval_score']}分，计价模式：{contract['pricing_mode_label']}）",
            )

    # 2. 核对工时单价
    eff_labor_unit = round(c_labor_price * c_labor_disc, 2)
    if labor_unit_price is not None and labor_unit_price > 0:
        if labor_unit_price > eff_labor_unit + 0.01:
            hrs = labor_hours if (labor_hours and labor_hours > 0) else 1.0
            over = round((labor_unit_price - eff_labor_unit) * hrs, 2)
            add_finding(
                "R09",
                "工时单价超合同限价",
                "fail",
                f"报价工时单价 ¥{labor_unit_price:g}/工时 > 合同约定折后单价 ¥{eff_labor_unit:g}/工时（合同价 ¥{c_labor_price:g} × {c_labor_disc*100:.0f}%），按 {hrs:g} 工时计多收 ¥{over:,.2f}",
                delta=35,
                deduction=over,
                question=f"合同约定工时单价为 ¥{eff_labor_unit:g}/工时，本单按 ¥{labor_unit_price:g}/工时计费涉嫌违约，请核减工时差价 ¥{over:,.2f}。",
            )
        else:
            add_finding(
                "LABOR_PRICE",
                "工时单价合规",
                "pass",
                f"报价工时单价 ¥{labor_unit_price:g}/工时 ≤ 合同折后上限 ¥{eff_labor_unit:g}/工时",
            )

    # 3. 核对标准工时定额
    matched_quota = None
    if labor_item:
        best_s = 0
        for q in quotas:
            if q["vehicle_type"] != vehicle_type:
                continue
            sc = _match_text_keywords(labor_item, q["keywords"], q["item_name"])
            if sc > best_s:
                best_s = sc
                matched_quota = q
        if matched_quota and labor_hours is not None and labor_hours > 0:
            std_h = float(matched_quota["std_hours"])
            if labor_hours > std_h * 1.20 + 0.05:
                over_h = round(labor_hours - std_h, 2)
                over_fee = round(over_h * (labor_unit_price or eff_labor_unit), 2)
                add_finding(
                    "R09",
                    "申报工时超行业定额标准",
                    "fail",
                    f"「{matched_quota['item_name']}」标准定额 {std_h:g} 工时（{matched_quota['source_standard']}），报价虚报 {labor_hours:g} 工时（超标 {(labor_hours/std_h - 1)*100:.0f}%），建议核减约 ¥{over_fee:,.2f}。{matched_quota['base_hours_rule']}",
                    delta=30,
                    deduction=over_fee,
                    question=f"对照工时定额标准，「{matched_quota['item_name']}」标准为 {std_h:g} 工时，本单申报 {labor_hours:g} 工时显著偏高，请提供拆装难度说明或按定额核减。",
                )
            else:
                add_finding(
                    "LABOR_QUOTA",
                    "工时定额合规",
                    "pass",
                    f"匹配定额「{matched_quota['item_name']}」（标准 {std_h:g} 工时），报价 {labor_hours:g} 工时在合理范围内",
                )

    # 4. 核对材料管理费率 & 严禁重复收取外协加工费
    if mgmt_rate is not None:
        if mgmt_rate > c_mgmt_rate + 1e-4:
            add_finding(
                "R09",
                "材料管理费率超合同上限",
                "fail",
                f"报价收取材料管理费率 {mgmt_rate*100:.1f}% > 合同约定 {c_mgmt_rate*100:.1f}%（且招标最高上限为 10%）",
                delta=30,
                question=f"合同约定材料管理费率为 {c_mgmt_rate*100:.1f}%，本单按 {mgmt_rate*100:.1f}% 计取，请按合同费率重算。",
            )
        else:
            add_finding(
                "MGMT_RATE",
                "材料管理费率合规",
                "pass",
                f"材料管理费率 {mgmt_rate*100:.1f}% ≤ 合同约定 {c_mgmt_rate*100:.1f}%",
            )
    if outsource_fee and outsource_fee > 0:
        add_finding(
            "R09",
            "违规重复收取外协加工费",
            "fail",
            f"报价单另列外协加工费 ¥{outsource_fee:,.2f}；按招标文件硬性规定，外协加工费已包含在材料管理费率中，结算严禁重复收取！",
            delta=35,
            deduction=outsource_fee,
            question=f"招标与合同明确规定“外协加工费包含在材料管理费率中，不得重复收取”，请全额核减外协加工费 ¥{outsource_fee:,.2f}。",
        )

    # 5. 核对配件价格（双模式：固定价目表 vs 网购市场基准×折扣+管理费）
    matched_part_ref = None
    if part_name and part_price is not None and part_price > 0:
        qty = max(int(part_qty or 1), 1)
        if c_mode == "fixed_catalog":
            # 摩托车/电动车：合同固定配件价目表 1:1 刚性核对
            best_s = 0
            for fp in fixed_parts:
                if fp["vehicle_type"] != vehicle_type:
                    continue
                if c_id is not None and fp["contract_id"] != c_id:
                    continue
                sc = _match_text_keywords(part_name, fp["keywords"], fp["part_name"])
                if sc > best_s:
                    best_s = sc
                    matched_part_ref = fp
            if not matched_part_ref:
                # 退回同车型其他定点厂固定价做横向参考
                best_s = 0
                for fp in fixed_parts:
                    if fp["vehicle_type"] != vehicle_type:
                        continue
                    sc = _match_text_keywords(part_name, fp["keywords"], fp["part_name"])
                    if sc > best_s:
                        best_s = sc
                        matched_part_ref = fp
            if matched_part_ref:
                fixed_p = float(matched_part_ref["fixed_price"])
                if part_price > fixed_p + 0.01:
                    over = round((part_price - fixed_p) * qty, 2)
                    add_finding(
                        "R10",
                        "配件报价超出合同固定价目表",
                        "fail",
                        f"合同锁定「{matched_part_ref['part_name']}({matched_part_ref['spec']})」含税固定价 ¥{fixed_p:,.2f}/{matched_part_ref['unit']}，本单报 ¥{part_price:,.2f}（超标 {(part_price/fixed_p - 1)*100:.1f}%），×{qty} 建议核减 ¥{over:,.2f}",
                        delta=38,
                        deduction=over,
                        question=f"两轮车合同已锁定「{matched_part_ref['part_name']}」含税单价为 ¥{fixed_p:,.2f}，本单报价 ¥{part_price:,.2f} 违反固定价目表，请按合同价核减 ¥{over:,.2f}。",
                    )
                else:
                    add_finding(
                        "PART_FIXED",
                        "配件价格符合合同固定价目表",
                        "pass",
                        f"匹配合同固定价「{matched_part_ref['part_name']}」（¥{fixed_p:,.2f}/{matched_part_ref['unit']}），报价 ¥{part_price:,.2f} 合规",
                    )
        else:
            # 汽车：市场基准价 × 材料采购折扣率 × (1 + 材料管理费率)
            best_s = 0
            for bm in benchmarks:
                if bm["vehicle_type"] != vehicle_type:
                    continue
                sc = _match_text_keywords(part_name, bm["keywords"], bm["part_name"])
                if sc > best_s:
                    best_s = sc
                    matched_part_ref = bm
            if matched_part_ref:
                bm_p = float(matched_part_ref["benchmark_price"])
                bm_hi = float(matched_part_ref["price_high"])
                allowed_base = round(bm_p * c_mat_disc * (1.0 + c_mgmt_rate), 2)
                allowed_max = round(bm_hi * c_mat_disc * (1.0 + c_mgmt_rate) * 1.15, 2)
                if part_price > allowed_max:
                    over = round((part_price - allowed_base) * qty, 2)
                    add_finding(
                        "R10",
                        "配件报价显著高于网购市场基准上限",
                        "fail",
                        f"参考【{matched_part_ref['source_platform']}】基准价「{matched_part_ref['part_name']}({matched_part_ref['spec']})」¥{bm_p:,.2f}（区间 ¥{matched_part_ref['price_low']:g}~{bm_hi:g}，更新 {matched_part_ref['updated_at']}），按合同公式（×{c_mat_disc*100:.0f}%折扣×(1+{c_mgmt_rate*100:.0f}%管理费)）测算合理结算价 ¥{allowed_base:,.2f}（容忍上限 ¥{allowed_max:,.2f}），本单报 ¥{part_price:,.2f} 溢价 {(part_price/allowed_base - 1)*100:.1f}%，建议核减约 ¥{over:,.2f}",
                        delta=38,
                        deduction=over,
                        question=f"合同约定配件以京东自营/官方旗舰店售价×{c_mat_disc*100:.0f}%结算，查得「{matched_part_ref['part_name']}」基准价约 ¥{bm_p:,.2f}（含管理费折算上限约 ¥{allowed_base:,.2f}），本单报 ¥{part_price:,.2f} 显著虚高，请提供原厂进货发票及官方旗舰店截图核价。",
                    )
                elif part_price > allowed_base * 1.10:
                    add_finding(
                        "R10",
                        "配件报价略高于市场基准中位",
                        "warn",
                        f"参考【{matched_part_ref['source_platform']}】「{matched_part_ref['part_name']}」合同折算基准 ¥{allowed_base:,.2f}，报价 ¥{part_price:,.2f}（略高 {(part_price/allowed_base - 1)*100:.1f}%，仍在高端原厂波动区间内，建议附进货凭证）",
                        delta=12,
                        question=f"配件「{matched_part_ref['part_name']}」报价 ¥{part_price:,.2f} 略高于{matched_part_ref['source_platform']}基准折算价 ¥{allowed_base:,.2f}，请确认是否为原厂品牌件并留存进货单据。",
                    )
                else:
                    add_finding(
                        "PART_MARKET",
                        "配件价格符合网购市场基准",
                        "pass",
                        f"参考【{matched_part_ref['source_platform']}】「{matched_part_ref['part_name']}」基准 ¥{bm_p:,.2f}，按合同公式折算合理价 ¥{allowed_base:,.2f}，本单报价 ¥{part_price:,.2f} 合理",
                    )

    # 6. 超 ¥5,000 第三方询价红线 & 质保提醒
    est_total = total_quote
    if est_total is None:
        l_fee = (labor_hours or 0.0) * (labor_unit_price or eff_labor_unit)
        p_fee = (part_price or 0.0) * max(int(part_qty or 1), 1)
        est_total = round(l_fee + p_fee + (outsource_fee or 0.0), 2)
    if est_total >= c_inquiry:
        add_finding(
            "INQUIRY",
            "触发合同大额第三方询价红线",
            "warn",
            f"本次维修估算总额 ¥{est_total:,.2f} ≥ 合同询价阈值 ¥{c_inquiry:,.0f}，按合同条款须向其他维修企业进行第三方比价询价；完工后须享受 {'12 个月（大型维修）' if est_total >= 10000 else '6 个月（普通维修）'}免费质保。",
            delta=10,
            question=f"本单金额超过 ¥{c_inquiry:,.0f}，按合同第一条须先完成至少一家第三方维修企业比价询价后再审批。",
        )

    final_score = max(0, min(100, score))
    has_fail = any(f["status"] == "fail" for f in findings)
    verdict = "fail" if (has_fail or final_score >= 40) else ("warn" if final_score >= 15 else "pass")
    verdict_label = {
        "fail": "🔴 合同核价不通过（存在违约或虚高报价）",
        "warn": "🟡 建议复核询价（需补齐进货凭证或比价单）",
        "pass": "🟢 符合中标合同与价格基准（可放行）",
    }[verdict]

    return {
        "verdict": verdict,
        "verdict_label": verdict_label,
        "risk_score": final_score,
        "suggested_deduction": suggested_deduction,
        "contract": contract,
        "matched_quota": matched_quota,
        "matched_part_ref": matched_part_ref,
        "findings": findings,
        "audit_questions": questions,
    }


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="定点维修企业、合同台账与网购配件基准核价工具")
    ap.add_argument("--db", default=str(settings.repair_db), help="维修库路径")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出全部定点维修企业与合同条款")
    sub.add_parser("benchmarks", help="查看工时定额库、固定配件价目表与网购市场基准价库")

    p_add = sub.add_parser("add", help="采购完成后录入新的定点维修合同")
    p_add.add_argument("--contract-no", required=True)
    p_add.add_argument("--vendor", required=True)
    p_add.add_argument("--vtypes", required=True, help="如 汽车 或 摩托车,电动车")
    p_add.add_argument("--mode", choices=("market_benchmark", "fixed_catalog"), required=True)
    p_add.add_argument("--start-date", required=True)
    p_add.add_argument("--end-date", required=True)
    p_add.add_argument("--labor-unit-price", type=float, required=True)
    p_add.add_argument("--labor-discount", type=float, default=1.0)
    p_add.add_argument("--mgmt-rate", type=float, default=0.06)
    p_add.add_argument("--material-discount", type=float, default=0.95)
    p_add.add_argument("--zone", default="全区")
    p_add.add_argument("--notes", default="")

    p_chk = sub.add_parser("check-quote", help="按合同条款、工时定额与配件基准价核验报价单")
    p_chk.add_argument("--vendor", required=True)
    p_chk.add_argument("--vtype", default="汽车")
    p_chk.add_argument("--labor-item", default="")
    p_chk.add_argument("--labor-hours", type=float, default=None)
    p_chk.add_argument("--labor-unit-price", type=float, default=None)
    p_chk.add_argument("--part-name", default="")
    p_chk.add_argument("--part-price", type=float, default=None)
    p_chk.add_argument("--part-qty", type=int, default=1)
    p_chk.add_argument("--mgmt-rate", type=float, default=None)
    p_chk.add_argument("--outsource-fee", type=float, default=0.0)
    p_chk.add_argument("--total-quote", type=float, default=None)

    args = ap.parse_args(argv)
    if args.cmd == "list":
        print(json.dumps(list_contracts(args.db), ensure_ascii=False, indent=2))
    elif args.cmd == "benchmarks":
        print(json.dumps(get_contract_bundle(args.db), ensure_ascii=False, indent=2))
    elif args.cmd == "add":
        res = add_contract(
            args.db,
            contract_no=args.contract_no,
            vendor_name=args.vendor,
            vehicle_types=args.vtypes,
            pricing_mode=args.mode,
            start_date=args.start_date,
            end_date=args.end_date,
            labor_unit_price=args.labor_unit_price,
            labor_discount_rate=args.labor_discount,
            material_mgmt_rate=args.mgmt_rate,
            material_discount_rate=args.material_discount,
            service_zone=args.zone,
            notes=args.notes,
            backup_dir=settings.backup_dir,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "check-quote":
        res = verify_quote_against_contract(
            args.db,
            vendor_name=args.vendor,
            vehicle_type=args.vtype,
            labor_item=args.labor_item,
            labor_hours=args.labor_hours,
            labor_unit_price=args.labor_unit_price,
            part_name=args.part_name,
            part_price=args.part_price,
            part_qty=args.part_qty,
            mgmt_rate=args.mgmt_rate,
            outsource_fee=args.outsource_fee,
            total_quote=args.total_quote,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
