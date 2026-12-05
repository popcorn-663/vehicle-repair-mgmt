"""从 OA 单据查看态/编辑态页面渲染文本解析「维保项目明细」与真实「起草时间」，并做金额自洽校验."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from vehicle_mgmt.config import get_settings

NO_RE = re.compile(r"CLWXWB\d+")
DRAFT_RE = re.compile(r"起草\s+(\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}:\d{2})")
DATE_RE = re.compile(r"日期：\s*(\d{4}年\d{1,2}月\d{1,2}日)")
TOTAL_RE = re.compile(r"费用合计[：:]\s*[\t ]*\n?\s*([\d,.]+)")

SEG_START = "维保项目"
SEG_END = "费用是否由公司承担"


def _safe_float(raw: str | None) -> float | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^\d.]", "", raw)
    if not cleaned or cleaned.count(".") > 1:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_page(text: str | None) -> dict[str, object]:
    """从单据页面 innerText 提取编号 / 表头日期 / 真实起草时间 / 维保项目明细 / 费用合计校验."""
    s = text or ""
    rec: dict[str, object] = {
        "no": None,
        "date": None,
        "draft_time": None,
        "items": [],
        "items_sum": None,
        "page_total": None,
        "total_match": None,
    }

    if m := NO_RE.search(s):
        rec["no"] = m.group(0)
    if m := DATE_RE.search(s):
        rec["date"] = m.group(1)
    if m := DRAFT_RE.search(s):
        rec["draft_time"] = m.group(1)

    i0, i1 = s.find(SEG_START), s.find(SEG_END)
    items: list[dict[str, str]] = []
    if i0 >= 0 and i1 > i0:
        seg = s[i0:i1]
        for line in seg.split("\n"):
            cells = [c.strip() for c in line.split("\t")]
            if len(cells) >= 3 and re.fullmatch(r"\d+", cells[0]) and cells[1]:
                items.append(
                    {
                        "seq": cells[0],
                        "proj": cells[1],
                        "amt": cells[2],
                        "note": cells[3] if len(cells) > 3 else "",
                    }
                )
    rec["items"] = items

    nums = [v for it in items if (v := _safe_float(it["amt"])) is not None]
    if nums:
        items_sum = round(sum(nums), 2)
        rec["items_sum"] = items_sum
        if m_tot := TOTAL_RE.search(s):
            page_total = _safe_float(m_tot.group(1))
            rec["page_total"] = page_total
            if page_total is not None:
                rec["total_match"] = abs(items_sum - page_total) < 0.01
    return rec


def merge_into_pending(
    parsed: list[dict[str, object]],
    scratch_dir: str | Path,
) -> tuple[list[tuple[str, object, int]], list[str]]:
    """将解析结果写回 pending-audit/<编号>.json."""
    scratch = Path(scratch_dir)
    done: list[tuple[str, object, int]] = []
    missing: list[str] = []
    for rec in parsed:
        no = rec.get("no")
        if not no:
            continue
        jf = scratch / f"{no}.json"
        if not jf.is_file():
            missing.append(str(no))
            continue
        data = json.loads(jf.read_text(encoding="utf-8"))
        if rec.get("draft_time"):
            data["draft_time"] = rec["draft_time"]
        if rec.get("items"):
            data["items"] = rec["items"]
        jf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        done.append((str(no), rec.get("draft_time"), len(rec.get("items") or [])))
    return done, missing


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    ap = argparse.ArgumentParser(description="从 OA 页面 innerText 补齐明细与起草时间")
    ap.add_argument("--raw", required=True, help="browser-harness 抓取的原文 JSON（{tag: innerText}）")
    ap.add_argument("--scratch", default=str(settings.pending_dir), help="pending-audit 目录")
    ap.add_argument("--merge", action="store_true", help="解析后合并写回 pending-audit/<编号>.json")
    args = ap.parse_args(argv)

    raw_path = Path(args.raw)
    if not raw_path.is_file():
        print(f"[err] 未找到 {raw_path}", file=sys.stderr)
        return 1

    raws = json.loads(raw_path.read_text(encoding="utf-8"))
    parsed: list[dict[str, object]] = []
    for tag, text in raws.items():
        rec = parse_page(text)
        parsed.append(rec)
        print(
            f"### {tag}  {rec.get('no') or '?'}  表头日期={rec.get('date') or '-'}  "
            f"起草={rec.get('draft_time') or '-'}"
        )
        items = rec["items"]
        for it in items:
            print(f"     {it['seq']}. {it['proj']}  预估¥{it['amt']}  {it['note']}")
        if not items:
            print("     ⚠️ 未解析到维保项目明细，请检查页面是否渲染完成或是否为作废件")
        if rec["items_sum"] is not None:
            flag = "✅" if rec["total_match"] else "⚠️"
            tot = rec["page_total"] if rec["page_total"] is not None else "?"
            print(f"[校验] {rec.get('no')} 明细加总 {rec['items_sum']:,.2f} vs 费用合计 {tot} {flag}")
        print()

    if args.merge:
        done, missing = merge_into_pending(parsed, args.scratch)
        print("[merged]")
        for no, dt, n in done:
            print(f"   {no}  起草={dt}  明细 {n} 项")
        if missing:
            print("[skip] pending 中无对应 json：", ", ".join(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
