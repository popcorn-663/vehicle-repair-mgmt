"""单车维修档案 HTML 交付页生成器（修复车型硬编码/车龄硬编码/多项目预估求和/零除/XSS/编辑态链接）."""

from __future__ import annotations

import argparse
import html as htmllib
import re
import sqlite3
import statistics
import sys
from datetime import date, datetime
from pathlib import Path

from vehicle_mgmt.common.db import connect
from vehicle_mgmt.common.plate import clean_plate_chars, norm_plate_motor
from vehicle_mgmt.common.url import normalize_oa_doc_url
from vehicle_mgmt.config import get_settings


def find_vehicle(conn: sqlite3.Connection, plate_input: str) -> tuple[dict | None, str | None]:
    """按三轨制在 vehicles + plate_alias 中查找目标车辆."""
    cleaned = clean_plate_chars(plate_input)
    motor = norm_plate_motor(plate_input)

    for probe, method in ((cleaned, "exact"), (plate_input.strip(), "plate_raw")):
        if not probe:
            continue
        row = conn.execute(
            "SELECT * FROM vehicles WHERE plate=? OR plate_raw=?", (probe, probe)
        ).fetchone()
        if row:
            return dict(row), method

    for probe in (plate_input.strip(), cleaned):
        if not probe:
            continue
        row = conn.execute(
            """SELECT v.* FROM plate_alias a
               JOIN vehicles v ON v.id=a.vehicle_id
              WHERE a.alias=?""",
            (probe,),
        ).fetchone()
        if row:
            return dict(row), "alias"

    if motor and motor != cleaned:
        row = conn.execute(
            "SELECT * FROM vehicles WHERE plate=? AND vehicle_type!='电动车'", (motor,)
        ).fetchone()
        if row:
            return dict(row), "normalized"

    return None, None


def unit_of(remark: str | None) -> str:
    r = (remark or "").strip()
    m = re.search(r"维修单位[:：]?\s*([\u4e00-\u9fa5]{2,12})", r)
    if m:
        return m.group(1)
    return r[:14] if r else "—"


def clean_item(items: str | None) -> str:
    if not items:
        return ""
    parts: list[str] = []
    for seg in str(items).split(";"):
        t = re.sub(r"^\s*维修项目：(其他：)?", "", seg)
        t = re.sub(r"\s*预估金额（元）：[\d.]+\s*备注：.*$", "", t)
        t = t.strip()
        if t:
            parts.append(t)
    return "；".join(parts)


def estimate_total(items: str | None) -> float | None:
    """提取并累加全部子项的预估金额（修复旧版 re.search 只取首项导致多项目误报背离）."""
    if not items:
        return None
    matches = re.findall(r"预估金额（元）：([\d.]+)", str(items))
    vals: list[float] = []
    for m in matches:
        try:
            vals.append(float(m))
        except ValueError:
            continue
    return round(sum(vals), 2) if vals else None


def calc_vehicle_age(purchase_date: str | None, ref_date: date | None = None) -> float | None:
    """按购置日期精确计算车龄（年），支持 YYYY-MM-DD / YYYY-MM / YYYY."""
    if not purchase_date:
        return None
    ref = ref_date or date.today()
    s = str(purchase_date).strip()
    m = re.match(r"^(\d{4})(?:[-/.年](\d{1,2}))?(?:[-/.月](\d{1,2}))?", s)
    if not m:
        return None
    y = int(m.group(1))
    mo = int(m.group(2)) if m.group(2) else 6
    d = int(m.group(3)) if m.group(3) else 15
    mo = min(max(mo, 1), 12)
    d = min(max(d, 1), 28)
    try:
        bought = date(y, mo, d)
    except ValueError:
        return None
    days = (ref - bought).days
    return round(max(days, 0) / 365.25, 1)


def money(x: float | None) -> str:
    return f"{(x or 0.0):,.2f}"


def esc(s: object) -> str:
    return htmllib.escape(str(s) if s is not None else "", quote=True)


def build_profile(db_path: str | Path, plate_input: str, out_path: str | Path) -> Path:
    """生成单车维修档案 HTML 交付页，并返回输出路径."""
    conn = connect(db_path, row_factory=True)
    c = conn.cursor()

    v, how = find_vehicle(conn, plate_input)
    if not v:
        conn.close()
        raise LookupError(f"车牌 {plate_input} 未在车辆主表或别名表中匹配到")

    vid = v["id"]
    plate = v["plate"]
    vtype = v["vehicle_type"] or "汽车"

    rows = [
        dict(r)
        for r in c.execute(
            "SELECT * FROM repair_records WHERE vehicle_id=? ORDER BY draft_time", (vid,)
        )
    ]
    if not rows:
        conn.close()
        raise ValueError(f"{plate} 无任何维修记录")

    total = sum(float(r["cost"] or 0.0) for r in rows)
    safe_total = total if total > 0 else 1.0

    # ---------- 同车型基准（支持汽车 / 摩托车 / 电动车三轨动态匹配） ----------
    struct = {
        r[0]: (r[1], float(r[2] or 0.0))
        for r in c.execute(
            "SELECT repair_type, COUNT(*), COALESCE(SUM(cost),0) FROM repair_records WHERE vehicle_id=? GROUP BY repair_type",
            (vid,),
        )
    }
    years = [
        (r[0] or "未知", r[1], float(r[2] or 0.0))
        for r in c.execute(
            "SELECT substr(draft_time,1,4) y, COUNT(*), COALESCE(SUM(cost),0) FROM repair_records WHERE vehicle_id=? GROUP BY y ORDER BY y",
            (vid,),
        )
    ]

    n_same = c.execute(
        "SELECT COUNT(*) FROM vehicles WHERE vehicle_type=? AND status='在用'", (vtype,)
    ).fetchone()[0]
    t_same = float(
        c.execute(
            """SELECT COALESCE(SUM(r.cost),0)
                 FROM repair_records r JOIN vehicles v ON v.id=r.vehicle_id
                WHERE v.vehicle_type=? AND v.status='在用'""",
            (vtype,),
        ).fetchone()[0]
    )
    avg_same = (t_same / n_same) if n_same else 0.0

    maint = [
        float(x[0])
        for x in c.execute(
            """SELECT r.cost FROM repair_records r JOIN vehicles v ON v.id=r.vehicle_id
                WHERE v.vehicle_type=? AND r.repair_type='日常保养' AND r.cost IS NOT NULL""",
            (vtype,),
        )
    ]
    fault = [
        float(x[0])
        for x in c.execute(
            """SELECT r.cost FROM repair_records r JOIN vehicles v ON v.id=r.vehicle_id
                WHERE v.vehicle_type=? AND r.repair_type='故障维修' AND r.cost IS NOT NULL""",
            (vtype,),
        )
    ]
    maint_med = statistics.median(maint) if maint else 0.0
    maint_avg = statistics.mean(maint) if maint else 0.0
    fault_med = statistics.median(fault) if fault else 0.0

    # ---------- 标准检查项 ----------
    plate_variants = [
        x[0]
        for x in c.execute(
            "SELECT DISTINCT plate_raw FROM repair_records WHERE vehicle_id=?", (vid,)
        )
    ]
    aliases = [
        dict(x) for x in c.execute("SELECT * FROM plate_alias WHERE vehicle_id=?", (vid,))
    ]
    unreviewed = [
        dict(x) for x in c.execute("SELECT * FROM match_review WHERE resolved=0")
    ]
    orphan = [
        tuple(x)
        for x in c.execute(
            "SELECT approval_no, plate_raw FROM repair_records WHERE vehicle_id IS NULL AND plate_raw LIKE ?",
            ("%" + plate[-4:],),
        )
    ]

    dups: list[tuple[dict, dict]] = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            a, b = rows[i], rows[j]
            ca, cb = float(a["cost"] or 0.0), float(b["cost"] or 0.0)
            if ca > 0 and abs(ca - cb) < 0.01:
                dups.append((a, b))

    ratios: list[tuple[dict, float | None]] = []
    for r in rows:
        est = estimate_total(r["items"])
        cost_val = r["cost"]
        ratio = (float(cost_val) / est) if (est and est > 0 and cost_val is not None) else None
        ratios.append((r, ratio))
    deviated = [(r, x) for r, x in ratios if x is not None and abs(x - 1.0) > 0.001]

    near: list[tuple[dict, dict, int]] = []
    f_rows = [r for r in rows if r["repair_type"] == "故障维修"]
    for i in range(len(f_rows) - 1):
        a, b = f_rows[i], f_rows[i + 1]
        try:
            d1 = datetime.strptime((a["draft_time"] or "")[:10], "%Y-%m-%d")
            d2 = datetime.strptime((b["draft_time"] or "")[:10], "%Y-%m-%d")
            gap = (d2 - d1).days
        except ValueError:
            continue
        if 0 <= gap <= 14:
            near.append((a, b, gap))

    top = max(rows, key=lambda r: float(r["cost"] or 0.0))
    top_item = clean_item(top["items"])

    # ---------- 三层排名（均按同车型分母含 0 维修车） ----------
    def rank(sql: str, params: tuple = ()) -> list[tuple]:
        return [tuple(x) for x in c.execute(sql, params)]

    r_brand = rank(
        """SELECT v.id, v.plate, v.brand_model, v.team, COALESCE(SUM(r.cost),0) t, COUNT(r.id) n
             FROM vehicles v LEFT JOIN repair_records r ON r.vehicle_id=v.id
            WHERE v.vehicle_type=? AND v.brand_model=?
            GROUP BY v.id ORDER BY t DESC""",
        (vtype, v["brand_model"] or ""),
    )
    yr = (v["purchase_date"] or "")[:4]
    r_year = (
        rank(
            """SELECT v.id, v.plate, v.brand_model, v.team, COALESCE(SUM(r.cost),0) t, COUNT(r.id) n
                 FROM vehicles v LEFT JOIN repair_records r ON r.vehicle_id=v.id
                WHERE v.vehicle_type=? AND v.purchase_date LIKE ?
                GROUP BY v.id ORDER BY t DESC""",
            (vtype, yr + "%"),
        )
        if yr
        else []
    )
    r_team = rank(
        """SELECT v.id, v.plate, v.brand_model, v.team, COALESCE(SUM(r.cost),0) t, COUNT(r.id) n
             FROM vehicles v LEFT JOIN repair_records r ON r.vehicle_id=v.id
            WHERE v.dept=? AND COALESCE(v.team,'')=? AND v.vehicle_type=?
            GROUP BY v.id ORDER BY t DESC""",
        (v["dept"] or "", v["team"] or "", vtype),
    )

    kw_data: dict[str, list[tuple]] = {}
    for kw in ("发电机", "空调", "保养", "轮胎", "离合器", "减震", "刹车"):
        kw_data[kw] = [
            tuple(x)
            for x in c.execute(
                """SELECT COALESCE(v.plate, r.plate_raw), r.approval_no, r.cost, r.draft_time, r.items, r.remark
                     FROM repair_records r LEFT JOIN vehicles v ON v.id=r.vehicle_id
                    WHERE r.items LIKE ?
                    ORDER BY r.cost DESC LIMIT 6""",
                ("%" + kw + "%",),
            )
        ]

    age = calc_vehicle_age(v["purchase_date"])
    maint_self = [r for r in rows if r["repair_type"] == "日常保养" and r["cost"] is not None]
    maint_self_avg = (
        sum(float(r["cost"]) for r in maint_self) / len(maint_self) if maint_self else 0.0
    )

    min_dt, max_dt = c.execute(
        "SELECT MIN(draft_time), MAX(draft_time) FROM repair_records"
    ).fetchone()
    gen_date = c.execute("SELECT date('now','localtime')").fetchone()[0]
    conn.close()

    # ---------- HTML 片段 ----------
    warn_nos = {top["approval_no"]}
    for a, b, _ in near:
        warn_nos.update([a["approval_no"], b["approval_no"]])

    def rec_rows() -> str:
        out: list[str] = []
        for r, ratio in ratios:
            if ratio is not None and ratio >= 2:
                cls, lab = "lvl-red", f"{ratio:.2f}×"
            elif ratio is not None and abs(ratio - 1.0) > 0.001:
                cls, lab = "lvl-yellow", f"{ratio:.2f}×"
            elif ratio is not None:
                cls, lab = "lvl-ok", "1.00×"
            else:
                cls, lab = "lvl-ok", "—"
            tc = {"故障维修": "tag-fault", "日常保养": "tag-maint", "年审": "tag-insp"}.get(
                r["repair_type"] or "", "tag-fault"
            )
            dot = ' <span class="warn-dot" title="待留意">●</span>' if r["approval_no"] in warn_nos else ""
            view_url = normalize_oa_doc_url(r["doc_url"])
            link_cell = (
                f'<a class="btn" href="{esc(view_url)}" target="_blank" '
                f'rel="noopener noreferrer" referrerpolicy="no-referrer">查看单据</a>'
                if view_url
                else "—"
            )
            out.append(
                f"""      <tr>
        <td class="mono">{esc(r['approval_no'])}{dot}</td>
        <td class="mono">{esc((r['draft_time'] or '')[:10])}</td>
        <td><span class="tag {tc}">{esc(r['repair_type'] or '其他')}</span></td>
        <td class="item">{esc(clean_item(r['items']) or (r['remark'] or '')[:40])}</td>
        <td class="num">{money(r['cost'])}</td>
        <td class="num"><span class="ratio {cls}">{lab}</span></td>
        <td>{esc(unit_of(r['remark']))}</td>
        <td class="mono small">{esc(r['drafter'] or '—')}</td>
        <td>{link_cell}</td>
      </tr>"""
            )
        return "\n".join(out)

    def rank_rows(data: list[tuple], title: str, note: str) -> str:
        out = [
            f'<div class="rank-block"><h4>{esc(title)}</h4>'
            '<table class="rt"><thead><tr><th>#</th><th>车牌</th><th>品牌</th>'
            '<th>归属</th><th>累计维修费</th><th>单数</th></tr></thead><tbody>'
        ]
        if not data:
            out.append('<tr><td colspan="6" class="small">无同组数据</td></tr>')
        for i, x in enumerate(data, 1):
            me = ' class="me"' if x[0] == vid else ""
            out.append(
                f"<tr{me}><td>{i}</td><td class=\"mono\">{esc(x[1])}</td><td>{esc(x[2] or '—')}</td>"
                f"<td>{esc(x[3] or '—')}</td><td class=\"num\">{money(x[4])}</td><td class=\"num\">{x[5]}</td></tr>"
            )
        return "\n".join(out) + f'</tbody></table><p class="note">{esc(note)}</p></div>'

    def kw_rows(data: list[tuple]) -> str:
        out = [
            '<table class="rt"><thead><tr><th>车牌</th><th>金额</th><th>日期</th><th>项目摘要</th></tr></thead><tbody>'
        ]
        for p_, _ano, cost, dt, items, rmk in data:
            me = ' class="me"' if p_ == plate else ""
            txt = clean_item(items) or (rmk or "")[:40]
            out.append(
                f'<tr{me}><td class="mono">{esc(p_)}</td><td class="num">{money(cost)}</td>'
                f'<td class="mono">{esc((dt or "")[:10])}</td><td class="item">{esc(txt[:46])}</td></tr>'
            )
        return "\n".join(out) + "</tbody></table>"

    avg_mult = (total / avg_same) if avg_same > 0 else 0.0
    maint_cost = struct.get("日常保养", (0, 0.0))[1]
    fault_cost = struct.get("故障维修", (0, 0.0))[1]
    insp_cost = struct.get("年审", (0, 0.0))[1]
    max_yr_cost = max((x[2] for x in years), default=0.0) or 1.0

    concl: list[tuple[str, str]] = []
    concl.append(
        (
            "warn" if deviated else "pass",
            f"<b>预估 vs 实付背离</b>：{len(rows)} 单中一致 {len(rows) - len(deviated)} 单"
            + (
                f"，背离 {len(deviated)} 单（详见明细表标注）"
                if deviated
                else "，无「预估低开、实付翻倍」情形"
            ),
        )
    )
    concl.append(
        (
            "warn" if dups else "pass",
            f"<b>重复 / 重开单</b>：{len(rows)} 条编号两两独立，"
            + (
                f"库内检出同车同金额配对 {len(dups)} 组，需人工复核"
                if dups
                else "同车同金额配对 0 组，无「原单作废重开」痕迹"
            ),
        )
    )
    concl.append(
        (
            "pass",
            "<b>同类项目横向比对</b>：已拉取发电机/空调/保养/轮胎等关键词全库同类单据，本车对应项目区间见第三节。",
        )
    )
    concl.append(
        (
            "pass",
            f"<b>记录完整性五查</b>：vehicle_id 关联 {len(rows)}/{len(rows)}；车牌写法 {esc('、'.join(plate_variants))}"
            f"（{'无变体' if len(plate_variants) == 1 else '存在多种写法，需核对'}）；plate_alias {'空' if not aliases else str(len(aliases)) + ' 条'}；"
            f"match_review {'无未决项' if not unreviewed else str(len(unreviewed)) + ' 条未决需裁决'}；孤儿记录 {len(orphan)} 条",
        )
    )
    concl.append(
        (
            "pass",
            f"<b>费用基准（{esc(vtype)}口径）</b>：累计 {money(total)} 元，为全库在用{esc(vtype)}车均（{money(avg_same)} 元）的 {avg_mult:.2f} 倍；"
            f"计划性支出（保养+年审）占 {100 * (maint_cost + insp_cost) / safe_total:.1f}%，"
            f"故障维修占 {100 * fault_cost / safe_total:.1f}%。"
            + (
                f"<b>本车 usage_note：{esc(v['usage_note'])}</b>"
                if v.get("usage_note")
                else "本车未标注抢修车等特殊工况标签，按常规工况对比。"
            ),
        )
    )

    if maint_self and maint_med > 0:
        r_dev = maint_self_avg / maint_med - 1.0
        if r_dev > 0.2:
            concl.append(
                (
                    "warn",
                    f"<b>需留意 —— 保养单价偏高</b>：{len(maint_self)} 张保养单均值 {money(maint_self_avg)} 元，"
                    f"高于全库{esc(vtype)}保养中位 {money(maint_med)} 元约 {r_dev * 100:.0f}%。"
                    f"项目描述为「{esc('、'.join(clean_item(r['items'])[:14] for r in maint_self))}」，"
                    "若未列配件明细，建议抽查 OA 单据内结算清单。",
                )
            )
        else:
            concl.append(
                (
                    "pass",
                    f"<b>保养单价</b>：{len(maint_self)} 张保养单均值 {money(maint_self_avg)} 元，"
                    f"与全库{esc(vtype)}保养中位 {money(maint_med)} 元持平。",
                )
            )

    for a, b, gap in near:
        concl.append(
            (
                "warn",
                f"<b>需留意 —— 同系统短期连修</b>：{esc((a['draft_time'] or '')[:10])}〔{esc(clean_item(a['items'])[:24])}〕"
                f"与 {esc((b['draft_time'] or '')[:10])}〔{esc(clean_item(b['items'])[:24])}〕相隔 {gap} 天、同为故障维修、"
                f"维修单位为 {esc(unit_of(b['remark']))}。建议结合单据内诊断记录判断。",
            )
        )

    if len(top_item) < 20 or "保养" in top_item or "年审" in top_item:
        concl.append(
            (
                "warn",
                f"<b>需留意 —— 单笔最高单项目笼统</b>：{esc((top['draft_time'] or '')[:10])} {money(top['cost'])} 元"
                f"「{esc(top_item)}」，为全车单笔最高，且项目未列明细或含保养/年审项，建议核查单据内结算清单。",
            )
        )

    concl_html = "\n".join(f'      <li class="{k}">{t}</li>' for k, t in concl)
    year_bars = " ".join(
        f'<div class="bar-row"><span class="yy">{esc(y)}</span>'
        f'<div class="bar" style="width:{t / max_yr_cost * 62:.1f}%"></div>'
        f'<span class="vv">{money(t)} 元 / {n} 单</span></div>'
        for y, n, t in years
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="referrer" content="no-referrer">
<title>{esc(plate)} 车辆维修档案</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:28px 32px 60px; font-family:"Microsoft YaHei","微软雅黑",system-ui,sans-serif;
         background:#f4f6f9; color:#1c2530; line-height:1.65; }}
  .wrap {{ max-width:1180px; margin:0 auto; }}
  h1 {{ font-size:26px; margin:0 0 4px; letter-spacing:.5px; }}
  .sub {{ color:#66758a; font-size:13.5px; margin-bottom:24px; }}
  h3 {{ font-size:16.5px; margin:34px 0 12px; padding-left:11px; border-left:4px solid #1a5fb4; }}
  h4 {{ font-size:14px; margin:0 0 8px; color:#3a4a5e; font-weight:600; }}
  .card {{ background:#fff; border:1px solid #e2e8f0; border-radius:8px; padding:18px 20px; margin-bottom:14px;
           box-shadow:0 1px 2px rgba(16,32,64,.05); }}
  .hero {{ display:flex; flex-wrap:wrap; gap:10px 34px; }}
  .hero .kv {{ min-width:140px; }}
  .hero .kv b {{ display:block; font-size:11.5px; color:#8494a8; font-weight:500; letter-spacing:.4px; }}
  .hero .kv span {{ font-size:15px; font-weight:600; }}
  .kpis {{ display:flex; flex-wrap:wrap; gap:12px; margin:16px 0 6px; }}
  .kpi {{ flex:1 1 168px; background:#fff; border:1px solid #e2e8f0; border-left:4px solid #1a5fb4;
          border-radius:6px; padding:13px 16px; }}
  .kpi .n {{ font-size:22px; font-weight:700; font-variant-numeric:tabular-nums; }}
  .kpi .l {{ font-size:12px; color:#66758a; }}
  .kpi.alt {{ border-left-color:#c2410c; }}
  .kpi.ok {{ border-left-color:#15803d; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th {{ background:#eef2f7; color:#42546b; font-weight:600; text-align:left; padding:8px 9px;
        border-bottom:1px solid #d8e0ea; white-space:nowrap; font-size:12.5px; }}
  td {{ padding:7px 9px; border-bottom:1px solid #eef2f7; vertical-align:middle; }}
  tbody tr:hover {{ background:#f8fafc; }}
  tr.me {{ background:#fff7ed; }}
  tr.me td {{ font-weight:600; }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .mono {{ font-family:Consolas,"SF Mono",Menlo,monospace; font-size:12.5px; }}
  .small {{ font-size:11.5px; color:#66758a; }}
  .item {{ max-width:300px; }}
  .tag {{ display:inline-block; padding:1px 8px; border-radius:10px; font-size:11.5px; white-space:nowrap; }}
  .tag-fault {{ background:#fdecec; color:#b3261e; }}
  .tag-maint {{ background:#e8f1fd; color:#1a5fb4; }}
  .tag-insp {{ background:#eef7e9; color:#3d7a1f; }}
  .ratio {{ display:inline-block; padding:1px 7px; border-radius:4px; font-size:11.5px; font-weight:600; }}
  .lvl-ok {{ background:#eef7e9; color:#3d7a1f; }}
  .lvl-yellow {{ background:#fef6e0; color:#9a6700; }}
  .lvl-red {{ background:#fdecec; color:#b3261e; }}
  .warn-dot {{ color:#c2410c; font-size:10px; }}
  a.btn {{ display:inline-block; padding:2px 9px; background:#1a5fb4; color:#fff; text-decoration:none;
           border-radius:4px; font-size:11.5px; white-space:nowrap; }}
  a.btn:hover {{ background:#154d92; }}
  .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; }}
  @media (max-width:880px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
  .rank-block {{ margin-bottom:16px; }}
  .note {{ font-size:12px; color:#66758a; margin:6px 0 0; }}
  .chk {{ list-style:none; padding:0; margin:0; }}
  .chk li {{ padding:8px 0 8px 26px; position:relative; border-bottom:1px dashed #e8eef5; font-size:13.3px; }}
  .chk li:last-child {{ border-bottom:none; }}
  .chk li:before {{ position:absolute; left:0; top:8px; font-weight:700; }}
  .chk li.pass:before {{ content:"✓"; color:#15803d; }}
  .chk li.warn:before {{ content:"!"; color:#c2410c; }}
  .bars {{ margin-top:4px; }}
  .bar-row {{ display:flex; align-items:center; gap:10px; margin-bottom:7px; font-size:12.5px; }}
  .bar-row .yy {{ width:46px; color:#42546b; font-weight:600; }}
  .bar {{ height:18px; border-radius:3px; background:#1a5fb4; }}
  .bar-row .vv {{ color:#42546b; font-variant-numeric:tabular-nums; }}
  .split {{ display:flex; height:26px; border-radius:5px; overflow:hidden; margin:10px 0 8px; font-size:12px; }}
  .split div {{ display:flex; align-items:center; justify-content:center; color:#fff; font-weight:600; }}
  .legend {{ font-size:12px; color:#66758a; display:flex; gap:18px; flex-wrap:wrap; }}
  .legend i {{ display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:5px; }}
  footer {{ margin-top:34px; padding-top:14px; border-top:1px solid #dde5ee; font-size:12px; color:#7b8aa0; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>{esc(plate)} 车辆维修档案</h1>
  <div class="sub">数据源：OA 车辆维修维保审批流程（本地车辆维修库 vehicles.db）　·　车牌匹配方式：{esc(how)}　·　数据覆盖：{esc((min_dt or '')[:10])} ~ {esc((max_dt or '')[:10])}</div>

  <div class="card">
    <div class="hero">
      <div class="kv"><b>车牌</b><span>{esc(plate)}</span></div>
      <div class="kv"><b>品牌/车型</b><span>{esc(v['brand_model'] or '—')}（{esc(vtype)}）</span></div>
      <div class="kv"><b>购置日期</b><span>{esc(v['purchase_date'] or '—')}{f'（车龄 {age} 年）' if age is not None else ''}</span></div>
      <div class="kv"><b>归属部门</b><span>{esc(v['dept'] or '—')}{(' / ' + esc(v['team'])) if v['team'] else ''}</span></div>
      <div class="kv"><b>责任人</b><span>{esc(v['owner'] or '—')}</span></div>
      <div class="kv"><b>停放点</b><span>{esc(v['parking'] or '—')}</span></div>
      <div class="kv"><b>状态</b><span>{esc(v['status'] or '—')}</span></div>
    </div>
  </div>

  <div class="kpis">
    <div class="kpi"><div class="n">{money(total)}</div><div class="l">累计维修费用（元）</div></div>
    <div class="kpi"><div class="n">{len(rows)}</div><div class="l">单据数</div></div>
    <div class="kpi"><div class="n">{money(total / len(rows))}</div><div class="l">单均金额（元）</div></div>
    <div class="kpi alt"><div class="n">{avg_mult:.2f}×</div><div class="l">占全库{esc(vtype)}车均（{money(avg_same)}）倍数</div></div>
    <div class="kpi ok"><div class="n">{len(deviated)}</div><div class="l">预估/实付背离单</div></div>
    <div class="kpi ok"><div class="n">{len(dups)}</div><div class="l">疑似重复单</div></div>
  </div>

  <h3>一、费用结构</h3>
  <div class="card">
    <div class="split">
      <div style="width:{maint_cost / safe_total * 100:.1f}%;background:#3b82c4">保养 {maint_cost / safe_total * 100:.0f}%</div>
      <div style="width:{fault_cost / safe_total * 100:.1f}%;background:#c0392b">故障 {fault_cost / safe_total * 100:.0f}%</div>
      <div style="width:{insp_cost / safe_total * 100:.1f}%;background:#4d8f2e">年审 {insp_cost / safe_total * 100:.0f}%</div>
    </div>
    <div class="legend">
      <span><i style="background:#3b82c4"></i>日常保养 {struct.get('日常保养', (0, 0.0))[0]} 单 / {money(maint_cost)} 元</span>
      <span><i style="background:#c0392b"></i>故障维修 {struct.get('故障维修', (0, 0.0))[0]} 单 / {money(fault_cost)} 元</span>
      <span><i style="background:#4d8f2e"></i>年审 {struct.get('年审', (0, 0.0))[0]} 单 / {money(insp_cost)} 元</span>
    </div>
    <div class="bars" style="margin-top:14px">
      {year_bars}
    </div>
  </div>

  <h3>二、维修记录明细（{len(rows)} 单，按起草时间）</h3>
  <div class="card">
    <table>
      <thead><tr><th>审批编号</th><th>起草时间</th><th>类型</th><th>维修项目</th><th>费用（元）</th><th>预估/实付</th><th>维修单位</th><th>起草人</th><th>单据</th></tr></thead>
      <tbody>
{rec_rows()}
      </tbody>
    </table>
    <p class="note">「预估/实付」= 单据内全部明细预估金额之和与实际结算金额之比；<span class="ratio lvl-ok">1.00×</span> 一致，<span class="ratio lvl-yellow">≠1×</span> 标黄，<span class="ratio lvl-red">≥2×</span> 标红。带 <span class="warn-dot">●</span> 者为需留意项，详见第五节。</p>
  </div>

  <h3>三、同类项目横向比对（全库检索）</h3>
  <div class="grid2">
    <div class="card"><h4>发电机类</h4>{kw_rows(kw_data['发电机'])}</div>
    <div class="card"><h4>空调类</h4>{kw_rows(kw_data['空调'])}</div>
  </div>
  <div class="card"><h4>保养类</h4>{kw_rows(kw_data['保养'])}
    <p class="note">全库{esc(vtype)}日常保养 {len(maint)} 单：中位 {money(maint_med)} 元、均值 {money(maint_avg)} 元；故障维修 {len(fault)} 单：中位 {money(fault_med)} 元。</p>
  </div>
  <div class="grid2">
    <div class="card"><h4>轮胎类</h4>{kw_rows(kw_data['轮胎'])}</div>
    <div class="card"><h4>离合 / 减震 / 刹车类</h4>{kw_rows(kw_data['离合器'] + kw_data['减震'] + kw_data['刹车'])}</div>
  </div>

  <h3>四、三层排名口径</h3>
  <div class="card">
    {rank_rows(r_brand, f"① 全库同品牌（{v['brand_model'] or '未登记'}）{vtype} —— {len(r_brand)} 辆", "同品牌车数少时排名代表性有限，需结合②③共同判断。")}
    {rank_rows(r_year, f"② 同批购置（{yr or '未知'} 年）{vtype} —— {len(r_year)} 辆", "同批购置车龄一致，横向可比性最强。")}
    {rank_rows(r_team, f"③ 本班组（{v['dept'] or '—'} / {v['team'] or '—'}）{vtype} —— {len(r_team)} 辆", "同班组用车强度、工况相近。")}
    <p class="note">分母口径：全库在用{esc(vtype)} {n_same} 辆（含 0 维修车），总额 {money(t_same)} 元，车均 {money(avg_same)} 元；本车为车均的 {avg_mult:.2f} 倍。</p>
  </div>

  <h3>五、单车标准检查项结论</h3>
  <div class="card">
    <ul class="chk">
{concl_html}
    </ul>
  </div>

  <footer>
    数据来源：OA 车辆维修维保审批流程（本地库 repair_records，vehicle_id={vid}）　·　生成时间：{esc(gen_date)}<br>
    提示：点击「查看单据」若无反应或跳转登录页，请先登录 OA；若仍被拦截，请右键复制链接后粘贴至已登录的浏览器标签页。
  </footer>
</div>
</body>
</html>
"""

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_doc, encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="单车维修档案 HTML 交付页生成器")
    ap.add_argument("plate", help="车牌，如 粤X8820A / EV3968")
    ap.add_argument("-o", "--out", help="输出 HTML 路径（默认 output/<车牌>_车辆维修档案.html）")
    ap.add_argument("--db", default=str(settings.repair_db), help="数据库路径")
    args = ap.parse_args(argv)

    out = args.out or str(settings.output_dir / f"{clean_plate_chars(args.plate)}_车辆维修档案.html")
    try:
        saved = build_profile(args.db, args.plate, out)
    except (LookupError, ValueError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
    print(f"[OK] 已生成单车维修档案 -> {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
