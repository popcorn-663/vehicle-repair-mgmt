"""零依赖 WPS 容错 XLSX 读取器.

背景：车辆台账等 WPS 导出的 xlsx 样式表常导致 openpyxl 报
`TypeError: Fill() takes no arguments`。本模块直接解析 OOXML 内部 XML
（workbook.xml / sharedStrings.xml / sheetN.xml），绕过样式表并确保文件句柄安全关闭。
"""

from __future__ import annotations

import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def cell_str(value: object) -> str:
    """将任意单元格值清洗为字符串，空值/NaN 转空串."""
    if value is None:
        return ""
    s = str(value).strip()
    return "" if s.lower() in ("none", "nan", "nat") else s


def cell_date(value: object) -> str:
    """Excel 序列日期（如 46188.45）转 YYYY-MM-DD[ HH:MM]，文本日期规范分隔符."""
    s = cell_str(value)
    if not s:
        return ""
    if re.match(r"^\d{4}[-/年]", s):
        return s.replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
    try:
        f = float(s)
        if 20000 < f < 80000:
            dt = datetime(1899, 12, 30) + timedelta(days=f)
            return dt.strftime("%Y-%m-%d %H:%M") if (f % 1) else dt.strftime("%Y-%m-%d")
    except ValueError:
        pass
    return s


def _col_index(ref: str) -> int:
    n = 0
    for ch in ref:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return max(n - 1, 0)


def list_sheets(path: str | Path) -> list[str]:
    """列出工作簿内全部 sheet 名称."""
    with zipfile.ZipFile(path) as zf:
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        sheets_el = wb_root.find(f"{NS}sheets")
        if sheets_el is None:
            return []
        return [sh.get("name", "") for sh in sheets_el]


def read_sheet(
    path: str | Path,
    sheet: str | None = None,
    header_row: int | None = None,
) -> tuple[list[str], list[list[str]]]:
    """读取指定 sheet（默认第一个）为 `(header, rows)`."""
    with zipfile.ZipFile(path) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall(f"{NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rels = {r.get("Id"): r.get("Target") for r in rel_root}

        sheets_el = wb_root.find(f"{NS}sheets")
        if sheets_el is None:
            return [], []

        target: str | None = None
        for idx, sh in enumerate(sheets_el):
            name = sh.get("name")
            if (sheet is None and idx == 0) or (sheet is not None and name == sheet):
                rid = sh.get(f"{RNS}id")
                target = rels.get(rid)
                break
        if target is None:
            raise ValueError(f"sheet 不存在: {sheet}")

        target = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        sheet_root = ET.fromstring(zf.read(target))

    grid: list[list[str]] = []
    for row in sheet_root.iter(f"{NS}row"):
        vals: dict[int, str] = {}
        max_col = -1
        for c in row.findall(f"{NS}c"):
            ref = c.get("r", "A1")
            ci = _col_index(ref)
            if ci > max_col:
                max_col = ci
            t = c.get("t")
            v = c.find(f"{NS}v")
            isv = c.find(f"{NS}is")
            if t == "s" and v is not None and v.text is not None:
                val = shared[int(v.text)]
            elif t == "inlineStr" and isv is not None:
                val = "".join(x.text or "" for x in isv.iter(f"{NS}t"))
            elif v is not None:
                val = v.text or ""
            else:
                val = ""
            vals[ci] = cell_str(val)
        if max_col >= 0:
            grid.append([vals.get(i, "") for i in range(max_col + 1)])

    if not grid:
        return [], []

    if header_row is None:
        header_row = 1
        for i, r in enumerate(grid[:5]):
            joined = "|".join(r)
            if ("车牌" in joined) or ("编号" in joined and ("序号" in joined or "送修" in joined)) or ("OA审批流程ID" in joined):
                header_row = i + 1
                break

    if header_row - 1 >= len(grid):
        return [], []
    return grid[header_row - 1], grid[header_row:]
