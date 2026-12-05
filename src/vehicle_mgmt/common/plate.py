"""车牌三轨制规范化与匹配引擎.

铁律：
- 汽车 + 摩托车：机动车标准牌（如 粤Xxxxx），合轨匹配。清洗：繁简/错字归一化（粵/甹->粤）、去空白、大写、按默认前缀归正。
- 电动车：独立编号体系（如 EV3968 / EV8794），原样去空白大写比对，**绝不补机动车地域前缀**。
- 匹配失败：绝不静默模糊挂接（避免 1 位之差错挂他车），仅给出候选建议写入 match_review 待人工裁决，裁决后写入 plate_alias 永久生效。
"""

from __future__ import annotations

import difflib
import re
import sqlite3
from dataclasses import dataclass

_VARIANT_MAP = str.maketrans({"粵": "粤", "甹": "粤", "　": ""})


def clean_plate_chars(raw: str | None) -> str:
    """基础字符清洗：去空白、繁简/常见错字归正、字母转大写（不补前缀）."""
    if not raw:
        return ""
    s = str(raw).translate(_VARIANT_MAP)
    s = re.sub(r"\s+", "", s).upper()
    return s


def norm_plate_ev(raw: str | None) -> str:
    """电动车轨：仅去空白大写，不补机动车前缀."""
    return clean_plate_chars(raw)


def norm_plate_motor(raw: str | None, *, default_prefix: str = "粤X") -> str:
    """机动车轨（汽车/摩托车）：去空白、归正省字、转大写、补默认前缀."""
    s = clean_plate_chars(raw)
    if not s:
        return ""
    prov = default_prefix[0]
    city = default_prefix[1]
    if re.match(r"^[\u4e00-\u9fff][A-Z][A-Z0-9]{5,6}$", s):
        return s
    if re.match(rf"^{prov}[A-Z0-9]{{5,6}}$", s):
        # 漏写城市字母，例如 粤8820A -> 粤X8820A
        return default_prefix + s[1:]
    if re.match(rf"^{city}[A-Z0-9]{{5,6}}$", s):
        # 漏写省字，例如 X8820A -> 粤X8820A
        return prov + s
    if re.match(r"^[A-Z0-9]{5,6}$", s):
        # 纯后段号牌，例如 8820A -> 粤X8820A
        return default_prefix + s
    return s


@dataclass(frozen=True)
class PlateMatch:
    vehicle_id: int | None
    method: str  # exact / normalized / alias / pending
    suggestion: str = ""  # 匹配失败时的候选建议（写入 match_review，不自动挂接）


def build_plate_index(conn: sqlite3.Connection) -> tuple[dict[str, tuple[int, str]], dict[str, int]]:
    """构建 (车辆主表索引, 别名表索引).

    - vehicles_idx: plate -> (vehicle_id, vehicle_type)
    - alias_idx: 原始/清洗别名 -> vehicle_id
    """
    vehicles_idx: dict[str, tuple[int, str]] = {}
    for vid, plate, vtype in conn.execute("SELECT id, plate, vehicle_type FROM vehicles"):
        vehicles_idx[plate] = (vid, vtype)

    alias_idx: dict[str, int] = {}
    for alias, vid in conn.execute("SELECT alias, vehicle_id FROM plate_alias"):
        alias_idx[alias] = vid
        cleaned = clean_plate_chars(alias)
        if cleaned and cleaned not in alias_idx:
            alias_idx[cleaned] = vid
    return vehicles_idx, alias_idx


def match_vehicle(
    raw_plate: str | None,
    vehicles_idx: dict[str, tuple[int, str]],
    alias_idx: dict[str, int],
) -> PlateMatch:
    """按三轨制匹配车辆主表，严禁静默模糊挂接."""
    if not raw_plate or not str(raw_plate).strip():
        return PlateMatch(None, "pending")

    raw_s = str(raw_plate).strip()
    cleaned = clean_plate_chars(raw_s)

    # 1. 别名表优先（精确原串 -> 清洗串）
    if raw_s in alias_idx:
        return PlateMatch(alias_idx[raw_s], "alias")
    if cleaned in alias_idx:
        return PlateMatch(alias_idx[cleaned], "alias")

    # 2. 精确匹配（包含电动车原样编号，如 EV3968 / EV8794，绝不先加机动车前缀）
    if raw_s in vehicles_idx:
        return PlateMatch(vehicles_idx[raw_s][0], "exact")
    if cleaned in vehicles_idx:
        method = "exact" if cleaned == raw_s else "normalized"
        return PlateMatch(vehicles_idx[cleaned][0], method)

    # 3. 电动车去地域前缀兜底（如 星城EV3968 -> 仅当目标确实是电动车时匹配，绝不补机动车前缀）
    ev_stripped = re.sub(r"^(?:星城|园区|粤[A-Z])", "", cleaned)
    if ev_stripped and ev_stripped != cleaned and ev_stripped in vehicles_idx:
        vid, vtype = vehicles_idx[ev_stripped]
        if vtype == "电动车":
            return PlateMatch(vid, "normalized")

    # 4. 机动车轨规范化（仅匹配汽车/摩托车，绝不误挂电动车）
    motor = norm_plate_motor(raw_s)
    if motor and motor in vehicles_idx:
        vid, vtype = vehicles_idx[motor]
        if vtype != "电动车":
            return PlateMatch(vid, "normalized")

    # 5. 未命中：生成相似度候选供人工裁决，绝不自动挂接
    candidates: list[str] = []
    for probe in dict.fromkeys([cleaned, motor]):
        if not probe:
            continue
        for hit in difflib.get_close_matches(probe, vehicles_idx.keys(), n=2, cutoff=0.80):
            if hit not in candidates:
                candidates.append(hit)
    suggestion = ",".join(candidates[:3])
    return PlateMatch(None, "pending", suggestion=suggestion)
