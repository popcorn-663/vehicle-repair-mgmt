"""确定性车辆维修异常与套现风控诊断引擎（8 维规则 + 1 项业务工况豁免）.

设计原则：
- 确定性规则与历史基线计算全部在 Python 内完成（可审计、可复现、0 幻觉）；
- 大模型 Agent 仅负责非结构化图片读图与自然语言交互，决策判据全部锚定本引擎输出。

CLI 用法：
  python -m vehicle_mgmt repair risk-scan [--db path] [--plate 粤X8820A] [--min-level medium]
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import statistics
from datetime import date, datetime
from pathlib import Path

from vehicle_mgmt.common.db import connect
from vehicle_mgmt.repair.knowledge import (
    COMPONENT_LIFECYCLE_DAYS,
    CONCRETE_PART_RE,
    IMPOSSIBLE_PARTS_BY_VTYPE,
    MAJOR_REPAIR_IN_AUDIT_RE,
    MAJOR_REPAIR_IN_MAINT_RE,
    SPLIT_ORDER_THRESHOLD,
    VAGUE_CONTAINS_RE,
    VAGUE_COST_THRESHOLD,
    VAGUE_ITEM_RE,
    extract_clean_items,
    extract_vendor,
    get_rule_catalog_dicts,
)
from vehicle_mgmt.repair.profile import calc_vehicle_age, estimate_total
from vehicle_mgmt.repair.schema import ensure_repair_schema


def _parse_date(ts: str | None) -> date | None:
    if not ts:
        return None
    m = re.match(r"^\s*(\d{4}-\d{2}-\d{2})", str(ts))
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = (len(s) - 1) * q
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    frac = idx - lo
    return s[lo] * (1.0 - frac) + s[hi] * frac


def _classify_repair_type(raw: str | None) -> str:
    s = str(raw or "")
    if "年审" in s:
        return "年审"
    if "保养" in s:
        return "日常保养"
    if any(k in s for k in ("维修", "故障", "检修")):
        return "故障维修"
    return "其他"


def _risk_level(score: int, hit_ids: set[str]) -> str:
    if score >= 60 or "R01" in hit_ids or "R07_DUP" in hit_ids:
        return "high"
    if score >= 25:
        return "medium"
    return "low"


def _level_label(level: str) -> str:
    return {"high": "高风险(建议拦截)", "medium": "中风险(重点复核)", "low": "低风险(常规放行)"}.get(level, level)


def _compute_baselines(vehicles: dict[int, dict], records: list[dict]) -> dict[str, object]:
    """统计全库同车型同类型历史费用基线（中位数 / P90）以及修理厂均价基线."""
    by_vt_rt: dict[tuple[str, str], list[float]] = {}
    by_vt_vendor: dict[tuple[str, str], list[float]] = {}
    by_vt_all: dict[str, list[float]] = {}

    for r in records:
        if r.get("match_method") == "non_vehicle":
            continue
        vid = r.get("vehicle_id")
        v = vehicles.get(vid) if vid is not None else None
        vtype = (v or {}).get("vehicle_type") or "汽车"
        rtype = _classify_repair_type(r.get("repair_type"))
        cost = float(r.get("cost") or 0.0)
        if cost <= 0:
            continue
        by_vt_rt.setdefault((vtype, rtype), []).append(cost)
        by_vt_all.setdefault(vtype, []).append(cost)
        vendor = extract_vendor(r.get("remark"))
        if vendor and vendor != "手写维修清单卡":
            by_vt_vendor.setdefault((vtype, vendor), []).append(cost)

    rt_stats: dict[str, dict[str, float]] = {}
    for (vt, rt), vals in by_vt_rt.items():
        rt_stats[f"{vt}|{rt}"] = {
            "count": len(vals),
            "median": round(statistics.median(vals), 2),
            "mean": round(statistics.mean(vals), 2),
            "p90": round(_percentile(vals, 0.90), 2),
        }

    vt_mean = {vt: round(statistics.mean(vals), 2) for vt, vals in by_vt_all.items() if vals}
    vendor_stats: dict[str, dict[str, object]] = {}
    for (vt, vend), vals in by_vt_vendor.items():
        mean_v = round(statistics.mean(vals), 2)
        base_m = vt_mean.get(vt, 0.0)
        ratio = round(mean_v / base_m, 2) if base_m > 0 else 1.0
        vendor_stats[f"{vt}|{vend}"] = {
            "vtype": vt,
            "vendor": vend,
            "count": len(vals),
            "mean": mean_v,
            "fleet_mean": base_m,
            "premium_ratio": ratio,
        }

    return {"rt_stats": rt_stats, "vt_mean": vt_mean, "vendor_stats": vendor_stats}


def _load_contract_ctx(conn: sqlite3.Connection) -> dict[str, object]:
    """加载定点合同、固定配件价与网购市场基准价供 R09/R10 确定性核对."""
    contracts = [dict(r) for r in conn.execute("SELECT * FROM vendor_contracts")]
    fixed_parts = [dict(r) for r in conn.execute("SELECT * FROM contract_part_prices")]
    benchmarks = [dict(r) for r in conn.execute("SELECT * FROM parts_price_benchmark")]
    return {"contracts": contracts, "fixed_parts": fixed_parts, "benchmarks": benchmarks}


def _match_kw_score(text: str, kw_csv: str, name: str) -> int:
    q = (text or "").lower()
    if not q:
        return 0
    if name.lower() in q:
        return 100
    sc = 0
    for kw in re.split(r"[,，、;；\s]+", kw_csv or ""):
        k = kw.strip().lower()
        if len(k) >= 2 and k in q:
            sc += len(k) * 5
    return sc


def evaluate_record(
    rec: dict,
    *,
    vehicle: dict | None,
    vehicle_history: list[dict],
    baselines: dict[str, object],
    contract_ctx: dict[str, object] | None = None,
    ref_date: date | None = None,
) -> dict[str, object]:
    """对单条维修单据执行 8 维确定性风控规则 + 1 项工况豁免，返回可审计证据链与白话核查话术."""
    vtype = (vehicle or {}).get("vehicle_type") or "汽车"
    rtype = _classify_repair_type(rec.get("repair_type"))
    cost = float(rec.get("cost") or 0.0)
    items_raw = str(rec.get("items") or "")
    clean_items = extract_clean_items(items_raw)
    joined_items = "；".join(clean_items) if clean_items else items_raw
    rec_date = _parse_date(rec.get("draft_time")) or (ref_date or date.today())
    rec_no = str(rec.get("approval_no") or "")
    usage_note = str((vehicle or {}).get("usage_note") or "")
    is_emergency_heavy = "抢修" in usage_note

    hits: list[dict[str, object]] = []
    hit_codes: set[str] = set()
    questions: list[str] = []
    score = 0

    def add_hit(
        rule_id: str,
        code: str,
        name: str,
        severity: str,
        delta: int,
        evidence: str,
        question: str,
    ) -> None:
        nonlocal score
        score += delta
        hit_codes.add(code)
        hits.append(
            {
                "rule_id": rule_id,
                "name": name,
                "severity": severity,
                "score_delta": delta,
                "evidence": evidence,
                "question": question,
            }
        )
        if question and question not in questions:
            questions.append(question)

    # ---------- R01: 跨车型物理错配 ----------
    impossible_hits: list[str] = []
    for label, pat in IMPOSSIBLE_PARTS_BY_VTYPE.get(vtype, []):
        if pat.search(joined_items):
            impossible_hits.append(label)
    if impossible_hits:
        parts_str = "、".join(impossible_hits)
        add_hit(
            "R01",
            "R01",
            "跨车型物理错配",
            "high",
            45,
            f"车辆类型为【{vtype}】，但维修明细出现物理不可能部件：{parts_str}",
            f"该车为{vtype}，为何报价单出现「{parts_str}」项目？请核实是否串车套票或虚开发票套现。",
        )

    # ---------- R02: 维修科目错挂/夹带 ----------
    rt_stats: dict = baselines["rt_stats"]  # type: ignore[assignment]
    base_rt = rt_stats.get(f"{vtype}|{rtype}") or {}
    p90_rt = float(base_rt.get("p90") or 0.0)
    if rtype == "日常保养":
        m_major = MAJOR_REPAIR_IN_MAINT_RE.findall(joined_items)
        over_p90 = p90_rt > 0 and cost >= p90_rt * 1.6 and cost >= 500
        if m_major or over_p90:
            ev_parts = []
            if m_major:
                ev_parts.append(f"夹带非保养大修词：{','.join(dict.fromkeys(m_major))}")
            if over_p90:
                ev_parts.append(f"保养额 ¥{cost:,.2f} 超同车型保养 P90(¥{p90_rt:,.2f}) 的 {cost / p90_rt:.2f} 倍")
            add_hit(
                "R02",
                "R02",
                "维修科目错挂/夹带大修",
                "medium",
                25,
                "；".join(ev_parts),
                "本单申报「日常保养」，但夹带大修件或金额远超同车型常规保养基线，请拆分为「故障维修」并说明原因。",
            )
    elif rtype == "年审":
        m_aud = MAJOR_REPAIR_IN_AUDIT_RE.findall(joined_items)
        over_aud = p90_rt > 0 and cost >= p90_rt * 2.0 and cost >= 400
        if m_aud or over_aud:
            add_hit(
                "R02",
                "R02",
                "年审科目夹带大修",
                "medium",
                25,
                f"年审单据夹带维修项({','.join(dict.fromkeys(m_aud)) or '超额'})，实付 ¥{cost:,.2f}",
                "本单申报「年审」，但混入大额维修部件，请单独走故障维修审批并提供拆检报价单。",
            )

    # ---------- R03: 同部件超频重复换件 ----------
    # 对比同一车辆早于或同日（不同单号）的历史单据
    prior_records = [
        h
        for h in vehicle_history
        if str(h.get("approval_no") or "") != rec_no
        and (_parse_date(h.get("draft_time")) or date.min) <= rec_date
    ]
    for part_name, pat, cycle_days in COMPONENT_LIFECYCLE_DAYS:
        if not pat.search(joined_items):
            continue
        best_prev = None
        best_gap = None
        for h in prior_records:
            h_items = "；".join(extract_clean_items(h.get("items"))) or str(h.get("items") or "")
            if not pat.search(h_items):
                continue
            hd = _parse_date(h.get("draft_time"))
            if hd is None:
                continue
            gap = (rec_date - hd).days
            if 0 <= gap < cycle_days and (best_gap is None or gap < best_gap):
                best_gap = gap
                best_prev = h
        if best_prev is not None and best_gap is not None:
            prev_no = best_prev.get("approval_no", "")
            add_hit(
                "R03",
                "R03",
                "同部件超频重复换件",
                "high",
                35,
                f"【{part_name}】距上次更换（{prev_no}，{(best_prev.get('draft_time') or '')[:10]}）仅隔 {best_gap} 天 < 标准周期 {cycle_days} 天",
                f"本车 {best_gap} 天前刚更换过「{part_name}」（单号 {prev_no}），远低于正常寿命周期（{cycle_days} 天），是否在质保期内？请提供旧件照片。",
            )
            break

    # ---------- R04: 临界拆单规避审批（套现高危） ----------
    threshold = SPLIT_ORDER_THRESHOLD.get(vtype, 2000.0)
    if threshold * 0.70 <= cost < threshold:
        near_split = []
        for h in vehicle_history:
            if str(h.get("approval_no") or "") == rec_no:
                continue
            hd = _parse_date(h.get("draft_time"))
            hc = float(h.get("cost") or 0.0)
            if hd is None:
                continue
            if abs((rec_date - hd).days) <= 14 and threshold * 0.70 <= hc < threshold:
                near_split.append((h, abs((rec_date - hd).days), hc))
        if near_split:
            sum_cost = round(cost + sum(x[2] for x in near_split), 2)
            if sum_cost > threshold:
                peers = ", ".join(f"{x[0].get('approval_no')}(¥{x[2]:,.0f})" for x in near_split[:3])
                add_hit(
                    "R04",
                    "R04",
                    "临界拆单规避审批",
                    "high",
                    35,
                    f"14 天内连发 {len(near_split)+1} 笔单据均卡在 {vtype} 阈值 ¥{threshold:,.0f} 下方（70%~100%），关联：{peers}，合并 ¥{sum_cost:,.2f}",
                    f"本车 14 天内连续发生多笔卡在 ¥{threshold:,.0f} 审批线下的维修单（合并 ¥{sum_cost:,.2f}），疑似拆单规避高阶审批，请说明为何不合并送修。",
                )

    # ---------- R05: 笼统黑箱项目 / 无明细大额 ----------
    vague_thr = VAGUE_COST_THRESHOLD.get(vtype, 800.0)
    if cost >= vague_thr:
        has_concrete = bool(CONCRETE_PART_RE.search(joined_items))
        all_vague = (not clean_items) or all(
            bool(VAGUE_ITEM_RE.match(it)) or (bool(VAGUE_CONTAINS_RE.search(it)) and not CONCRETE_PART_RE.search(it))
            for it in clean_items
        )
        if not has_concrete and all_vague:
            snippet = joined_items[:36] or "（明细为空）"
            add_hit(
                "R05",
                "R05",
                "笼统黑箱项目/无明细大额",
                "high",
                30,
                f"实付 ¥{cost:,.2f} ≥ {vtype} 门槛 ¥{vague_thr:,.0f}，但明细仅写「{snippet}」无具体部件与型号",
                f"本单金额 ¥{cost:,.2f} 但明细仅写「{snippet}」，缺少具体部件型号、数量与单价，请承修厂补充逐项明细后再审核。",
            )

    # ---------- R06: 价格离群 / 预实严重背离 ----------
    est = estimate_total(items_raw)
    r06_reasons: list[str] = []
    r06_score = 0
    if est and est > 0 and cost >= est * 1.5 and (cost - est) >= 500:
        r06_reasons.append(f"预估 ¥{est:,.2f} vs 实付 ¥{cost:,.2f}（背离 {cost / est:.2f}×）")
        r06_score = max(r06_score, 32)
    med_rt = float(base_rt.get("median") or 0.0)
    if p90_rt > 0 and cost >= p90_rt * 1.5 and cost >= 500:
        r06_reasons.append(f"实付 ¥{cost:,.2f} 超同车型{rtype} P90(¥{p90_rt:,.2f}) 的 {cost / p90_rt:.2f} 倍")
        r06_score = max(r06_score, 26)
    elif med_rt > 0 and cost >= med_rt * 2.5 and cost >= 800:
        r06_reasons.append(f"实付 ¥{cost:,.2f} 为同车型{rtype}中位数(¥{med_rt:,.2f}) 的 {cost / med_rt:.2f} 倍")
        r06_score = max(r06_score, 22)
    if r06_reasons:
        detail = "；".join(r06_reasons)
        add_hit(
            "R06",
            "R06",
            "价格离群/预实严重背离",
            "high" if r06_score >= 30 else "medium",
            r06_score,
            detail,
            f"本单费用异常偏高（{detail}），请提供拆检增项说明及至少一家第三方修理厂比价参考。",
        )

    # ---------- R07: 7日同车同额重复 / 14日短期连修 ----------
    dup_hit = None
    near_fault = None
    for h in prior_records:
        hd = _parse_date(h.get("draft_time"))
        if hd is None:
            continue
        gap = (rec_date - hd).days
        hc = float(h.get("cost") or 0.0)
        if 0 <= gap <= 7 and cost > 0 and abs(cost - hc) < 1.0:
            dup_hit = (h, gap)
            break
        if 0 <= gap <= 14 and rtype == "故障维修" and _classify_repair_type(h.get("repair_type")) == "故障维修":
            if near_fault is None or gap < near_fault[1]:
                near_fault = (h, gap)
    if dup_hit is not None:
        h, gap = dup_hit
        add_hit(
            "R07",
            "R07_DUP",
            "7日内同车同额疑似重复单",
            "high",
            38,
            f"与单号 {h.get('approval_no')}（{(h.get('draft_time') or '')[:10]}）间隔仅 {gap} 天且金额同为 ¥{cost:,.2f}",
            f"本车 {gap} 天前已有完全同金额的审批单（{h.get('approval_no')}，¥{cost:,.2f}），请核查是否重复发起报销。",
        )
    elif near_fault is not None:
        h, gap = near_fault
        add_hit(
            "R07",
            "R07_NEAR",
            "14日内连续故障返修",
            "medium",
            20,
            f"距上次故障维修（{h.get('approval_no')}，{(h.get('draft_time') or '')[:10]}）仅隔 {gap} 天",
            f"本车 {gap} 天前刚做过故障维修（{h.get('approval_no')}），本次是否属前次维修未根治或质保返修？不应重复付费。",
        )

    # ---------- R08: 单一高价修理厂集中 / 高龄残值倒挂 ----------
    r08_reasons: list[str] = []
    vendor = extract_vendor(rec.get("remark"))
    vendor_stats: dict = baselines["vendor_stats"]  # type: ignore[assignment]
    v_stat = vendor_stats.get(f"{vtype}|{vendor}") if vendor else None
    if vendor and v_stat and float(v_stat["premium_ratio"]) >= 1.25 and len(vehicle_history) >= 4:
        same_v_cnt = sum(1 for h in vehicle_history if extract_vendor(h.get("remark")) == vendor)
        conc = same_v_cnt / len(vehicle_history)
        if conc >= 0.80:
            r08_reasons.append(
                f"本车 {same_v_cnt}/{len(vehicle_history)} 单({conc*100:.0f}%)集中于「{vendor}」，该厂均价高于车队均值 {(float(v_stat['premium_ratio'])-1)*100:.0f}%"
            )
    age = calc_vehicle_age((vehicle or {}).get("purchase_date"), ref_date=rec_date)
    if (age is not None and age >= 12.0 or (vehicle or {}).get("status") == "已报废") and vtype == "汽车" and cost >= 3000:
        r08_reasons.append(f"车龄 {age or '?'} 年/状态 {(vehicle or {}).get('status') or '在用'} 仍发生大额维修 ¥{cost:,.2f}，存在残值倒挂风险")
    if r08_reasons:
        detail = "；".join(r08_reasons)
        add_hit(
            "R08",
            "R08",
            "高价厂集中/残值倒挂",
            "medium",
            20,
            detail,
            f"{detail}。建议启动定点修理厂比价，或由车管员发起报废置换经济性评估。",
        )

    # ---------- R09: 合同违约（非定点厂 / 超期 / 违规单列外协加工费 / 超¥5,000未询价） ----------
    if contract_ctx and contract_ctx.get("contracts"):
        contracts: list[dict] = contract_ctx["contracts"]  # type: ignore[assignment]
        matched_c = next(
            (c for c in contracts if vendor and (c["vendor_name"] == vendor or vendor in c["vendor_name"])),
            None,
        )
        r09_reasons: list[str] = []
        r09_score = 0
        if vendor and vendor != "手写维修清单卡" and not matched_c:
            r09_reasons.append(f"承修厂「{vendor}」不在中标定点维修合同库内（非定点厂）")
            r09_score = max(r09_score, 40)
        elif matched_c and matched_c.get("status") == "已清退":
            r09_reasons.append(f"承修厂「{vendor}」已被清退，禁止继续派单")
            r09_score = max(r09_score, 40)
        if re.search(r"外协加工费|外协费", joined_items + " " + str(rec.get("remark") or "")):
            r09_reasons.append("单据另列「外协加工费」，违反招标合同（外协加工费已含在材料管理费率中，严禁重复收取）")
            r09_score = max(r09_score, 35)
        if r09_reasons:
            detail = "；".join(r09_reasons)
            add_hit(
                "R09",
                "R09",
                "合同工时/管理费/外协费违规",
                "high",
                r09_score,
                detail,
                f"承修厂涉嫌违反定点维修合同条款（{detail}），请核查定点资格并全额核减违规费用。",
            )

        # ---------- R10: 配件报价超合同固定价 / 超网购市场基准上限 ----------
        # 对单项目明确配件名且金额显著高于网购基准折算上限或合同固定价时触发
        if len(clean_items) == 1 and cost > 0:
            item_only = clean_items[0]
            mode = (matched_c or {}).get("pricing_mode") or ("fixed_catalog" if vtype in ("摩托车", "电动车") else "market_benchmark")
            if mode == "fixed_catalog":
                best_fp, best_sc = None, 0
                for fp in contract_ctx.get("fixed_parts", []):  # type: ignore[union-attr]
                    if fp["vehicle_type"] != vtype:
                        continue
                    sc = _match_kw_score(item_only, fp["keywords"], fp["part_name"])
                    if sc > best_sc:
                        best_sc, best_fp = sc, fp
                if best_fp and best_sc >= 10:
                    fp_lim = float(best_fp["fixed_price"]) * 1.35  # 留出小额工时余量
                    if cost > fp_lim and (cost - float(best_fp["fixed_price"])) >= 150:
                        add_hit(
                            "R10",
                            "R10",
                            "配件超合同固定价目表",
                            "high",
                            38,
                            f"两轮车合同固定价「{best_fp['part_name']}」仅 ¥{float(best_fp['fixed_price']):,.2f}，本单总价 ¥{cost:,.2f} 超出合同锁定价+合理工时上限（¥{fp_lim:,.2f}）",
                            f"合同已锁定「{best_fp['part_name']}」含税价 ¥{float(best_fp['fixed_price']):,.2f}，本单收费 ¥{cost:,.2f} 显著超标，请按合同固定价目表核减。",
                        )
            else:
                mat_disc = float((matched_c or {}).get("material_discount_rate") or 0.94)
                mgmt_r = float((matched_c or {}).get("material_mgmt_rate") or 0.06)
                matched_bms = []
                for bm in contract_ctx.get("benchmarks", []):  # type: ignore[union-attr]
                    if bm["vehicle_type"] != vtype:
                        continue
                    sc = _match_kw_score(item_only, bm["keywords"], bm["part_name"])
                    if sc >= 10:
                        matched_bms.append((sc, bm))
                if matched_bms:
                    matched_bms.sort(key=lambda x: -x[0])
                    # 若单条描述同时含多个配件（如“全合成机油及三滤保养”），累加全部命中部件基准上限避免误判
                    sum_bm = sum(float(bm["benchmark_price"]) for _, bm in matched_bms)
                    sum_hi = sum(float(bm["price_high"]) for _, bm in matched_bms)
                    ceiling = round(sum_hi * mat_disc * (1.0 + mgmt_r) * 1.35 + 220.0, 2)
                    if cost > ceiling and (cost - sum_hi) >= 350:
                        top_bm = matched_bms[0][1]
                        names = "+".join(bm["part_name"] for _, bm in matched_bms[:3])
                        add_hit(
                            "R10",
                            "R10",
                            "配件超网购市场基准上限",
                            "high",
                            38,
                            f"参考【{top_bm['source_platform']}】「{names}」基准合计 ¥{sum_bm:,.2f}（高值合计 ¥{sum_hi:g}），按合同折算含工时容忍上限 ¥{ceiling:,.2f}，本单实付 ¥{cost:,.2f} 显著虚高",
                            f"对照{top_bm['source_platform']}基准价（约 ¥{sum_bm:,.2f}），本单收费 ¥{cost:,.2f} 明显虚高，请修理厂提供原厂进货发票及官方旗舰店比价截图。",
                        )

    # ---------- E01: 抢修重载正常工况豁免 ----------
    if is_emergency_heavy and ({"R06", "R08"} & hit_codes):
        add_hit(
            "E01",
            "E01",
            "抢修重载正常工况豁免",
            "info",
            -15,
            f"台账标注：{usage_note}（对高额离群/高龄损耗自动降权 15 分，防止误伤一线应急保障）",
            "提示：该车为抢维修组重载车，高磨损属正常工况，建议重点核查单价与旧件真实性。",
        )

    final_score = max(0, min(100, score))
    level = _risk_level(final_score, hit_codes)
    return {
        "approval_no": rec_no,
        "vehicle_id": rec.get("vehicle_id"),
        "plate": (vehicle or {}).get("plate") or rec.get("plate_raw") or "",
        "vehicle_type": vtype,
        "repair_type": rtype,
        "cost": cost,
        "draft_time": rec.get("draft_time") or "",
        "sender": rec.get("sender") or "",
        "vendor": vendor or "未标注",
        "items_clean": joined_items,
        "doc_url": rec.get("doc_url") or "",
        "risk_score": final_score,
        "risk_level": level,
        "risk_label": _level_label(level),
        "hits": hits,
        "hit_rule_ids": sorted({h["rule_id"] for h in hits}),
        "audit_questions": questions,
    }


def scan_database_risks(
    db_path: str | Path,
    *,
    plate: str | None = None,
    min_level: str = "low",
) -> dict[str, object]:
    """全库（或单车）跑完 8 维风控规则，返回汇总 KPI、规则目录、单据风险列表与车辆风险排行."""
    conn = connect(db_path, row_factory=True)
    ensure_repair_schema(conn)
    try:
        vehicles_list = [dict(r) for r in conn.execute("SELECT * FROM vehicles ORDER BY plate")]
        records_list = [dict(r) for r in conn.execute("SELECT * FROM repair_records ORDER BY draft_time")]
        contract_ctx = _load_contract_ctx(conn)
    finally:
        conn.close()

    vehicles = {v["id"]: v for v in vehicles_list}
    baselines = _compute_baselines(vehicles, records_list)

    by_vid: dict[int, list[dict]] = {}
    for r in records_list:
        if r.get("vehicle_id") is not None:
            by_vid.setdefault(r["vehicle_id"], []).append(r)

    evaluated: list[dict[str, object]] = []
    veh_agg: dict[int, dict[str, object]] = {}

    for r in records_list:
        if r.get("match_method") == "non_vehicle":
            continue
        vid = r.get("vehicle_id")
        v = vehicles.get(vid) if vid is not None else None
        if plate and (not v or v["plate"].upper() != plate.strip().upper()):
            continue
        res = evaluate_record(
            r,
            vehicle=v,
            vehicle_history=by_vid.get(vid, []) if vid is not None else [],
            baselines=baselines,
            contract_ctx=contract_ctx,
        )
        evaluated.append(res)
        if vid is not None:
            agg = veh_agg.setdefault(
                vid,
                {
                    "vehicle_id": vid,
                    "plate": v["plate"],
                    "vehicle_type": v["vehicle_type"],
                    "brand_model": v.get("brand_model") or "",
                    "dept": v.get("dept") or "",
                    "team": v.get("team") or "",
                    "owner": v.get("owner") or "",
                    "status": v.get("status") or "",
                    "usage_note": v.get("usage_note") or "",
                    "record_count": 0,
                    "total_cost": 0.0,
                    "max_risk_score": 0,
                    "high_count": 0,
                    "medium_count": 0,
                    "rule_ids": set(),
                },
            )
            agg["record_count"] = int(agg["record_count"]) + 1
            agg["total_cost"] = round(float(agg["total_cost"]) + float(r.get("cost") or 0.0), 2)
            agg["max_risk_score"] = max(int(agg["max_risk_score"]), int(res["risk_score"]))
            if res["risk_level"] == "high":
                agg["high_count"] = int(agg["high_count"]) + 1
            elif res["risk_level"] == "medium":
                agg["medium_count"] = int(agg["medium_count"]) + 1
            agg["rule_ids"].update(res["hit_rule_ids"])  # type: ignore[union-attr]

    # 按风险分数降序排序
    order_rank = {"high": 2, "medium": 1, "low": 0}
    min_rank = order_rank.get(min_level, 0)
    filtered_records = [
        x for x in evaluated if order_rank.get(str(x["risk_level"]), 0) >= min_rank
    ]
    filtered_records.sort(key=lambda x: (-int(x["risk_score"]), str(x["draft_time"])), reverse=False)

    veh_risks: list[dict[str, object]] = []
    for agg in veh_agg.values():
        rule_ids = sorted(agg["rule_ids"])  # type: ignore[arg-type]
        lvl = "high" if int(agg["high_count"]) > 0 else ("medium" if int(agg["medium_count"]) > 0 else "low")
        veh_risks.append(
            {
                **{k: v for k, v in agg.items() if k != "rule_ids"},
                "rule_ids": rule_ids,
                "risk_level": lvl,
                "risk_label": _level_label(lvl),
            }
        )
    veh_risks.sort(key=lambda x: (-int(x["high_count"]), -int(x["max_risk_score"]), -float(x["total_cost"])))

    # 规则触发频次分布
    rule_counts: dict[str, int] = {}
    for rec in evaluated:
        for rid in rec["hit_rule_ids"]:  # type: ignore[union-attr]
            rule_counts[str(rid)] = rule_counts.get(str(rid), 0) + 1

    high_recs = [x for x in evaluated if x["risk_level"] == "high"]
    med_recs = [x for x in evaluated if x["risk_level"] == "medium"]
    high_cost = round(sum(float(x["cost"]) for x in high_recs), 2)
    med_cost = round(sum(float(x["cost"]) for x in med_recs), 2)

    return {
        "summary": {
            "total_evaluated": len(evaluated),
            "high_risk_records": len(high_recs),
            "medium_risk_records": len(med_recs),
            "low_risk_records": len(evaluated) - len(high_recs) - len(med_recs),
            "high_risk_cost": high_cost,
            "medium_risk_cost": med_cost,
            "high_risk_vehicles": sum(1 for v in veh_risks if v["risk_level"] == "high"),
            "medium_risk_vehicles": sum(1 for v in veh_risks if v["risk_level"] == "medium"),
            "rule_counts": rule_counts,
        },
        "rules_catalog": get_rule_catalog_dicts(),
        "baselines": baselines,
        "records": filtered_records,
        "vehicles": veh_risks,
    }


def evaluate_pending_candidate(
    db_path: str | Path,
    *,
    plate: str,
    repair_type: str,
    cost: float,
    items_text: str,
    vendor: str = "",
    draft_time: str = "",
    approval_no: str = "PENDING",
) -> dict[str, object]:
    """对尚未入库的待审单据/报修草稿实时跑完 8 维确定性风控规则（供 user 预检与 admin 审单调用）."""
    conn = connect(db_path, row_factory=True)
    ensure_repair_schema(conn)
    try:
        vehicles_list = [dict(r) for r in conn.execute("SELECT * FROM vehicles")]
        records_list = [dict(r) for r in conn.execute("SELECT * FROM repair_records ORDER BY draft_time")]
        contract_ctx = _load_contract_ctx(conn)
    finally:
        conn.close()

    vehicles = {v["id"]: v for v in vehicles_list}
    baselines = _compute_baselines(vehicles, records_list)
    v = next((x for x in vehicles_list if x["plate"].upper() == plate.strip().upper()), None)
    vid = v["id"] if v else None
    hist = [r for r in records_list if vid is not None and r.get("vehicle_id") == vid]

    candidate = {
        "approval_no": approval_no,
        "vehicle_id": vid,
        "plate_raw": plate,
        "repair_type": repair_type,
        "cost": cost,
        "items": items_text,
        "remark": f"维修单位：{vendor}" if vendor else "",
        "draft_time": draft_time or date.today().isoformat(),
    }
    return evaluate_record(candidate, vehicle=v, vehicle_history=hist, baselines=baselines, contract_ctx=contract_ctx)


def main(argv: list[str] | None = None) -> int:
    from vehicle_mgmt.config import get_settings

    settings = get_settings()
    ap = argparse.ArgumentParser(description="车辆维修 8 维异常与套现风控扫描（确定性规则引擎）")
    ap.add_argument("--db", default=str(settings.repair_db), help="维修库路径")
    ap.add_argument("--plate", default=None, help="仅扫描指定车牌")
    ap.add_argument("--min-level", choices=("low", "medium", "high"), default="medium", help="输出最低风险等级")
    args = ap.parse_args(argv)

    res = scan_database_risks(args.db, plate=args.plate, min_level=args.min_level)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
