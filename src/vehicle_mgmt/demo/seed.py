"""全流程脱敏仿真数据、模拟 OA 待办库、仿真 Excel 与报价单/探针图片一键生成器.

用法:
  python -m vehicle_mgmt demo seed
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from vehicle_mgmt.common.db import connect, now_str
from vehicle_mgmt.config import get_settings
from vehicle_mgmt.repair.schema import ensure_repair_schema

MOCK_OA_SCHEMA = """
CREATE TABLE IF NOT EXISTS oa_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_no TEXT UNIQUE NOT NULL,
    unid TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending / approved / rejected
    plate TEXT NOT NULL,
    sender TEXT NOT NULL,
    drafter TEXT NOT NULL,
    create_dept TEXT NOT NULL,
    repair_type TEXT NOT NULL,
    is_major TEXT DEFAULT '否',
    cost REAL NOT NULL,
    cost_by_company TEXT DEFAULT '是',
    vendor TEXT DEFAULT '',
    remark TEXT DEFAULT '',
    items_json TEXT NOT NULL,
    attachments_json TEXT NOT NULL DEFAULT '[]',
    flow_log_json TEXT NOT NULL DEFAULT '[]',
    draft_time TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _load_font(size: int, *, bold: bool = False, hand: bool = False):
    from PIL import ImageFont

    candidates: list[str]
    if hand:
        candidates = [
            r"C:\Windows\Fonts\simkai.ttf",
            r"C:\Windows\Fonts\STKAITI.TTF",
            r"C:\Windows\Fonts\msyh.ttc",
        ]
    elif bold:
        candidates = [
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
            r"C:\Windows\Fonts\msyh.ttc",
        ]
    else:
        candidates = [
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\Deng.ttf",
            r"C:\Windows\Fonts\simsun.ttc",
        ]
    for path in candidates:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _draw_red_stamp(draw, cx: int, cy: int, radius: int, org_name: str, sub_label: str = "报价专用章") -> None:
    color = (205, 38, 38)
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=color, width=4)
    draw.ellipse((cx - radius + 6, cy - radius + 6, cx + radius - 6, cy + radius - 6), outline=color, width=1)
    # 中心五角星
    pts = []
    for i in range(10):
        ang = math.radians(-90 + i * 36)
        r = 16 if i % 2 == 0 else 7
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    draw.polygon(pts, fill=color)
    f_small = _load_font(13, bold=True)
    short_org = org_name[:10]
    draw.text((cx - 60, cy - radius + 16), short_org, fill=color, font=f_small)
    draw.text((cx - 32, cy + 20), sub_label, fill=color, font=f_small)


def generate_vision_probe(out_path: Path) -> Path:
    """生成多模态视觉能力前置验证探针图（供 Agent 执行前校验模型读图能力）."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 260), (248, 250, 252))
    d = ImageDraw.Draw(img)
    d.rectangle((14, 14, 626, 246), outline=(30, 80, 160), width=3)
    d.rectangle((14, 14, 626, 64), fill=(30, 80, 160))

    d.text((32, 26), "多模态视觉能力前置校验探针 / Vision Pre-flight Probe", fill=(255, 255, 255), font=_load_font(20, bold=True))
    d.text((36, 92), "测试车牌号：粤X0000T", fill=(20, 30, 45), font=_load_font(26, bold=True))
    d.text((36, 138), "校验金额：¥1,234.56", fill=(185, 28, 28), font=_load_font(26, bold=True))
    d.text((36, 188), "探针校验码：PROBE-OK-2026    （仅用于验证模型多模态读图能力）", fill=(71, 85, 105), font=_load_font(16))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


def generate_formal_quotation(
    out_path: Path,
    *,
    vendor: str,
    doc_no: str,
    plate: str,
    entry_date: str,
    items: list[tuple[str, str, int, float]],
    total_lower: float,
    total_upper: str,
    note: str = "",
) -> Path:
    """生成带红章的正规修理厂维修报价单 PNG."""
    from PIL import Image, ImageDraw

    height = 430 + len(items) * 38
    img = Image.new("RGB", (920, height), (255, 255, 255))
    d = ImageDraw.Draw(img)

    d.rectangle((24, 24, 896, height - 24), outline=(51, 65, 85), width=2)
    d.text((220, 42), vendor, fill=(15, 23, 42), font=_load_font(26, bold=True))
    d.text((355, 80), "车辆维修费用报价单", fill=(30, 64, 175), font=_load_font(22, bold=True))

    f_meta = _load_font(16)
    f_bold = _load_font(16, bold=True)
    d.text((48, 126), f"报价单号：{doc_no}", fill=(30, 41, 59), font=f_meta)
    d.text((380, 126), f"车牌号码：{plate}", fill=(30, 41, 59), font=f_bold)
    d.text((660, 126), f"进厂日期：{entry_date}", fill=(30, 41, 59), font=f_meta)

    # 表格头
    y = 162
    cols = [(48, "序号"), (105, "维修/更换项目名称"), (470, "单位"), (550, "数量"), (640, "单价(元)"), (760, "金额(元)")]
    d.rectangle((42, y, 878, y + 36), fill=(238, 242, 247), outline=(148, 163, 184))
    for x, title in cols:
        d.text((x, y + 8), title, fill=(30, 41, 59), font=f_bold)

    y += 36
    for idx, (name, unit, qty, price) in enumerate(items, 1):
        amt = round(qty * price, 2)
        d.rectangle((42, y, 878, y + 36), outline=(203, 213, 225))
        d.text((54, y + 8), str(idx), fill=(51, 65, 85), font=f_meta)
        d.text((105, y + 8), name, fill=(15, 23, 42), font=f_meta)
        d.text((478, y + 8), unit, fill=(51, 65, 85), font=f_meta)
        d.text((560, y + 8), str(qty), fill=(51, 65, 85), font=f_meta)
        d.text((640, y + 8), f"{price:,.2f}", fill=(51, 65, 85), font=f_meta)
        d.text((760, y + 8), f"{amt:,.2f}", fill=(15, 23, 42), font=f_bold)
        y += 36

    # 合计行
    d.rectangle((42, y, 878, y + 42), fill=(248, 250, 252), outline=(148, 163, 184))
    d.text((54, y + 10), f"金额大写：{total_upper}", fill=(15, 23, 42), font=f_bold)
    d.text((620, y + 10), f"费用合计（小写）：¥{total_lower:,.2f}", fill=(185, 28, 28), font=_load_font(18, bold=True))

    y += 60
    if note:
        d.text((48, y), f"备注：{note}", fill=(71, 85, 105), font=f_meta)
        y += 28
    d.text((48, y + 18), "送修单位确认（签字）：________________", fill=(71, 85, 105), font=f_meta)
    d.text((520, y + 18), f"承修单位（盖章）：{vendor}", fill=(71, 85, 105), font=f_meta)

    _draw_red_stamp(d, 745, y + 26, 56, vendor)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


def generate_handwritten_card(
    out_path: Path,
    *,
    card_no: str,
    plate: str,
    entry_date: str,
    items: list[tuple[str, str, int, float]],
    total_lower: float,
    sender: str = "周明",
) -> Path:
    """生成仿纸质手写「维修清单卡（无修理厂抬头、无公章）」PNG."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (820, 420), (252, 248, 236))
    d = ImageDraw.Draw(img)
    d.rectangle((22, 22, 798, 398), outline=(120, 100, 75), width=2)

    d.text((255, 38), "车 辆 维 修 清 单 卡", fill=(60, 45, 30), font=_load_font(28, hand=True))
    d.text((585, 48), "（二联 · 财务联）", fill=(150, 70, 50), font=_load_font(15))

    f_hand = _load_font(21, hand=True)
    f_lbl = _load_font(17)
    d.text((46, 98), f"单号：{card_no}", fill=(70, 55, 40), font=f_lbl)
    d.text((280, 98), f"车牌号：{plate}", fill=(25, 45, 110), font=f_hand)
    d.text((545, 98), f"日期：{entry_date}", fill=(25, 45, 110), font=f_hand)

    y = 140
    d.rectangle((42, y, 778, y + 36), fill=(242, 234, 214), outline=(150, 130, 100))
    for x, t in [(54, "序号"), (120, "维修配件/项目"), (440, "单位"), (520, "数量"), (610, "单价(元)"), (705, "金额")]:
        d.text((x, y + 8), t, fill=(70, 55, 40), font=f_lbl)

    y += 36
    for idx, (name, unit, qty, price) in enumerate(items, 1):
        d.rectangle((42, y, 778, y + 40), outline=(180, 165, 140))
        d.text((60, y + 10), str(idx), fill=(25, 45, 110), font=f_hand)
        d.text((120, y + 8), name, fill=(25, 45, 110), font=f_hand)
        d.text((448, y + 10), unit, fill=(25, 45, 110), font=f_hand)
        d.text((532, y + 10), str(qty), fill=(25, 45, 110), font=f_hand)
        d.text((610, y + 10), f"{price:.2f}", fill=(25, 45, 110), font=f_hand)
        d.text((712, y + 10), "—", fill=(140, 130, 115), font=f_lbl)
        y += 40

    d.rectangle((42, y, 778, y + 44), outline=(150, 130, 100))
    d.text((54, y + 10), f"合 计：人民币 {total_lower:.2f} 元", fill=(180, 35, 35), font=_load_font(23, hand=True))
    d.text((430, y + 14), "注：无抬头手写清单卡（按单价合计结算）", fill=(120, 105, 90), font=_load_font(14))

    d.text((50, 345), f"经办/送修人：{sender}", fill=(25, 45, 110), font=f_hand)
    d.text((460, 345), "（无修理厂抬头及公章）", fill=(160, 90, 60), font=_load_font(15))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


def _make_unid(seq: int) -> str:
    return f"48258E90000000000000000000{seq:06X}"


def seed_all(
    *,
    repo_root: Path | None = None,
    mock_oa_base: str = "http://127.0.0.1:8592",
) -> dict[str, object]:
    """一键生成 100% 脱敏的仿真维修库、模拟 OA 数据库、报价单图片、探针图与样例 Excel."""
    settings = get_settings()
    root = repo_root or settings.repo_root
    rng = random.Random(20261205)

    repair_db = root / "data" / "repair" / "vehicles.db"
    mock_oa_db = root / "data" / "mock_oa" / "mock_oa.db"
    att_dir = root / "data" / "mock_oa" / "attachments"
    probe_path = root / "assets" / "vision_probe.png"
    inbox_xlsx = root / "data" / "repair" / "inbox" / "2026-11-30_车队维修维保提取样例.xlsx"
    reconcile_xlsx = root / "data" / "samples" / "2026-11_月度维修结算汇总表_对账样例.xlsx"
    sample_profile_html = root / "examples" / "html-deliverables" / "粤X8820A_车辆维修档案.html"

    for p in (repair_db, mock_oa_db):
        if p.exists():
            p.unlink()
        p.parent.mkdir(parents=True, exist_ok=True)
    att_dir.mkdir(parents=True, exist_ok=True)
    inbox_xlsx.parent.mkdir(parents=True, exist_ok=True)
    reconcile_xlsx.parent.mkdir(parents=True, exist_ok=True)

    # ---------- 1. 生成多模态探针图与 5 张逼真仿真报价单 ----------
    generate_vision_probe(probe_path)

    att_901 = generate_formal_quotation(
        att_dir / "CLWXWB2026000901_baojia.png",
        vendor="星城恒通汽车服务有限公司",
        doc_no="HT-20261201-01",
        plate="粤X8820A",
        entry_date="2026-12-01",
        items=[
            ("全合成机油 5W-30（4L）", "桶", 1, 360.0),
            ("机油滤清器 / 空气滤芯套装", "套", 1, 180.0),
            ("前轮刹车片更换（含工时）", "副", 1, 680.0),
            ("四轮定位及底盘安全检测", "次", 1, 260.0),
        ],
        total_lower=1480.00,
        total_upper="壹仟肆佰捌拾元整",
        note="常规保养及制动安全件更换，旧件已留存。",
    )
    att_902 = generate_formal_quotation(
        att_dir / "CLWXWB2026000902_baojia.png",
        vendor="星城安捷摩配维修中心",
        doc_no="AJ-20261202-09",
        plate="粤XM3021",
        entry_date="2026-12-02",
        items=[
            ("离合器总成（原厂件）", "套", 1, 460.0),
            ("拆装及调试工时费", "项", 1, 160.0),
        ],
        total_lower=620.00,
        total_upper="陆佰贰拾元整",
        note="报价合计 ¥620.00（与 OA 填报 ¥860.00 不符，用于演示金额核验拦截）",
    )
    att_903 = generate_formal_quotation(
        att_dir / "CLWXWB2026000903_baojia.png",
        vendor="星城鑫达特种车维修厂",
        doc_no="XD-20261203-04",
        plate="粤X0098Q",
        entry_date="2026-12-03",
        items=[
            ("拆装缸盖更换气缸垫（含磨平面）", "项", 1, 1420.00),
            ("重载水箱总成 + 副水箱 + 节温器", "套", 1, 1894.86),
            ("前轮内外轴承及刹车片更换", "套", 1, 1350.00),
            ("全车防冻液、机油及清洗工时", "项", 1, 1000.00),
        ],
        total_lower=5664.86,
        total_upper="壹仟贰佰捌拾肆元整",  # 刻意制造模板大写笔误，但小写与明细加总完全自洽
        note="抢修车重载拖拽工况大修；请核对大小写金额口径。",
    )
    att_904 = generate_handwritten_card(
        att_dir / "CLWXWB2026000904_qingdan.png",
        card_no="WXK-261203",
        plate="EV3968",
        entry_date="2026-12-03",
        items=[
            ("电动车无刷控制器更换", "个", 1, 176.40),
        ],
        total_lower=176.40,
    )
    user_demo_quote = generate_formal_quotation(
        att_dir / "USER_DEMO_粤X6612B_baojia.png",
        vendor="星城恒通汽车服务有限公司",
        doc_no="HT-20261205-08",
        plate="粤X6612B",
        entry_date="2026-12-05",
        items=[
            ("后轮轮胎更换（225/55R17）", "条", 2, 460.0),
            ("动平衡及胎压传感器校准", "次", 1, 140.0),
            ("空调滤芯更换与管路检查", "项", 1, 200.0),
        ],
        total_lower=1260.00,
        total_upper="壹仟贰佰陆拾元整",
        note="一线送修人拍照发起演示样例（未提交至 OA，待 user 角色体验发起审批）。",
    )

    # ---------- 2. 构建 100% 仿真车辆主表（80 辆三轨车队） ----------
    conn = connect(repair_db)
    ensure_repair_schema(conn)

    oa_conn = connect(mock_oa_db)
    oa_conn.executescript(MOCK_OA_SCHEMA)

    depts = [
        ("管网运行部", ["东区抢维修组", "西区抢维修组", "管网巡查一组", "管网巡查二组"]),
        ("客户服务部", ["能力执行组", "安检服务组", "营业网格组"]),
        ("市场发展部", ["工程建设组", "市场拓展一组"]),
        ("综合管理部", ["行政车队组", "应急保障组"]),
    ]
    owners = ["张伟", "李强", "王磊", "赵敏", "陈晨", "周明", "刘洋", "吴刚", "孙浩", "林峰", "何涛", "高远"]
    vendors_car = ["星城恒通汽车服务有限公司", "星城鑫达特种车维修厂", "星城瑞丰汽修中心"]
    vendors_moto = ["星城安捷摩配维修中心", "星城顺通两轮车行"]
    car_models = ["江铃全顺工程车", "五十铃皮卡", "东风日产皮卡", "上汽大通V80", "传祺M8商务车"]
    moto_models = ["豪爵125巡检摩托", "五羊本田150", "雅马哈巡检车"]
    ev_models = ["台铃TDZ巡检电动车", "雅迪商用巡检车"]

    now = now_str()
    vehicles_seed: list[tuple] = [
        # 明星演示车辆（固定属性便于答辩记忆）
        ("粤X8820A", "粤X8820A", "汽车", "江铃全顺工程车", "2018-05-12", "客户服务部", "能力执行组", "张伟", "13800001001", "中心办公楼", "在用", "机动车（汽车）", None),
        ("粤X6612B", "粤X6612B", "汽车", "东风日产皮卡", "2020-03-18", "市场发展部", "工程建设组", "李强", "13800001002", "东区站点", "在用", "机动车（汽车）", None),
        ("粤X0098Q", "粤X0098Q", "汽车", "五十铃皮卡", "2019-11-05", "管网运行部", "东区抢维修组", "王磊", "13800001003", "东区抢修基地", "在用", "机动车（汽车）", "抢修车:长期重载+拖拽柴油发电机,高损耗属正常"),
        ("粤X0099Q", "粤X0099Q", "汽车", "五十铃皮卡", "2018-08-20", "管网运行部", "东区抢维修组", "赵敏", "13800001004", "东区抢修基地", "在用", "机动车（汽车）", "抢修车:长期重载+拖拽柴油发电机,高损耗属正常"),
        ("粤X0101Q", "粤X0101Q", "汽车", "江铃全顺工程车", "2017-04-10", "管网运行部", "西区抢维修组", "陈晨", "13800001005", "西区抢修基地", "在用", "机动车（汽车）", "抢修车:长期重载+拖拽柴油发电机,高损耗属正常"),
        ("粤X0102Q", "粤X0102Q", "汽车", "江铃全顺工程车", "2013-06-15", "管网运行部", "西区抢维修组", "刘洋", "13800001006", "西区抢修基地", "在用", "机动车（汽车）", "抢修车:长期重载+拖拽柴油发电机,高损耗属正常"),
        ("粤XM3021", "粤XM3021", "摩托车", "豪爵125巡检摩托", "2021-07-08", "管网运行部", "管网巡查一组", "吴刚", "13800002001", "东区站点", "在用", "机动车（摩托车）", None),
        ("EV3968", "EV3968", "电动车", "台铃TDZ巡检电动车", "2022-09-10", "客户服务部", "安检服务组", "周明", "13800003001", "南区网格点", "在用", "非机动车（电动车）", None),
        ("EV8794", "EV8794", "电动车", "台铃TDZ巡检电动车", "2022-09-08", "管网运行部", "管网巡查二组", "孙浩", "13800003002", "西区网格点", "在用", "非机动车（电动车）", None),
    ]

    # 补充其余 71 辆车（总计 80 辆：30 汽车含 4 已报废 / 30 摩托 / 20 电动）
    for i in range(1, 25):
        dept, teams = rng.choice(depts)
        status = "已报废" if i > 20 else "在用"
        yr = rng.choice([2012, 2013, 2014, 2017, 2018, 2019, 2020, 2022, 2023]) if status == "在用" else rng.choice([2011, 2012, 2013])
        p = f"粤X{1000 + i * 17}{'ABCDEFGH'[i % 8]}"
        vehicles_seed.append((
            p, p, "汽车", rng.choice(car_models), f"{yr}-{rng.randint(1,12):02d}-{rng.randint(1,28):02d}",
            dept, rng.choice(teams), rng.choice(owners), f"13800001{i:03d}", "中心车场",
            status, "已报废清单" if status == "已报废" else "机动车（汽车）", None,
        ))
    for i in range(1, 30):
        dept, teams = rng.choice(depts[:2])
        p = f"粤XM{3100 + i * 7}"
        vehicles_seed.append((
            p, p, "摩托车", rng.choice(moto_models), f"{rng.randint(2019, 2024)}-{rng.randint(1,12):02d}-10",
            dept, rng.choice(teams), rng.choice(owners), f"13800002{i:03d}", "网格站点",
            "在用", "机动车（摩托车）", None,
        ))
    for i in range(1, 19):
        dept, teams = rng.choice(depts[:2])
        p = f"EV{3900 + i * 3}"
        vehicles_seed.append((
            p, p, "电动车", rng.choice(ev_models), f"{rng.randint(2021, 2025)}-{rng.randint(1,12):02d}-15",
            dept, rng.choice(teams), rng.choice(owners), f"13800003{i:03d}", "网格站点",
            "在用", "非机动车（电动车）", None,
        ))

    conn.executemany(
        """INSERT INTO vehicles(plate, plate_raw, vehicle_type, brand_model, purchase_date,
           dept, team, owner, phone, parking, status, source_sheet, updated_at, usage_note)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [v[:12] + (now, v[12]) for v in vehicles_seed],
    )

    plate_to_vid = {r[0]: r[1] for r in conn.execute("SELECT plate, id FROM vehicles")}
    vid_info = {
        r[0]: dict(zip(["id", "plate", "vtype", "dept", "team", "owner", "usage_note"], r))
        for r in conn.execute("SELECT id, plate, vehicle_type, dept, team, owner, usage_note FROM vehicles")
    }

    # 车牌别名表（三轨制实战映射）
    aliases = [
        ("星城EV3968", plate_to_vid["EV3968"]),
        ("7V3968", plate_to_vid["EV3968"]),
        ("粵X8820A", plate_to_vid["粤X8820A"]),
        ("X8820A", plate_to_vid["粤X8820A"]),
        ("M3021", plate_to_vid["粤XM3021"]),
        ("粤X0098", plate_to_vid["粤X0098Q"]),
    ]
    conn.executemany(
        "INSERT INTO plate_alias(alias, vehicle_id, decided_by, decided_at) VALUES(?,?,?,?)",
        [(a, vid, "admin", "2026-10-15 10:00:00") for a, vid in aliases],
    )

    # 提取批次水位线
    conn.executemany(
        """INSERT INTO extraction_log(initiated_at, apply_range, oa_doc_unid, oa_doc_no,
           completed_at, data_range, data_mode, rows_received, rows_imported, rows_pending, status)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        [
            ("2025-12-31 09:00:00", "2024-07-01~2025-12-31 存量初始化", _make_unid(1), "XXXTTQ2025000101", "2025-12-31 15:00:00", "2024-07-01~2025-12-31", "full", 100, 98, 2, "imported"),
            ("2026-06-30 09:00:00", "2026-01-01~2026-06-30 半年度提取", _make_unid(2), "XXXTTQ2026000512", "2026-07-01 16:20:00", "2026-01-01~2026-06-30", "incremental", 50, 50, 0, "imported"),
            ("2026-11-30 09:00:00", "2026-07-01~2026-11-30 月度提取", _make_unid(3), "XXXTTQ2026001130", "2026-11-30 17:10:00", "2026-07-01~2026-11-30", "incremental", 36, 36, 0, "imported"),
        ],
    )

    # ---------- 3. 生成 ~186 条高仿真维修记录（同步写入模拟 OA 历史已办结单据） ----------
    seq = 100

    def add_record(
        *,
        approval_no: str,
        plate_key: str | None,
        plate_raw: str,
        match_method: str,
        repair_type: str,
        items_list: list[tuple[str, float, str]],
        cost: float,
        vendor: str,
        draft_dt: str,
        batch: int = 3,
        is_major: str = "否",
        sender: str | None = None,
        drafter: str | None = None,
    ) -> None:
        nonlocal seq
        seq += 1
        unid = _make_unid(seq)
        vid = plate_to_vid.get(plate_key) if plate_key else None
        vinfo = vid_info.get(vid) if vid else None
        dept = f"{vinfo['team']}/{vinfo['dept']}" if vinfo else "综合管理部/行政车队组"
        snd = sender or (vinfo["owner"] if vinfo else "陈晨")
        drf = drafter or snd
        items_txt = "; ".join(f"维修项目：{p} 预估金额（元）：{a:g} 备注：{n}" for p, a, n in items_list)
        doc_url = f"{mock_oa_base}/doc/{approval_no}"

        conn.execute(
            """INSERT INTO repair_records(
                 approval_no, vehicle_id, plate_raw, match_method, sender, repair_type, is_major,
                 items, cost, cost_by_company, remark, draft_time, drafter, create_dept,
                 doc_url, extra_fields, import_batch, imported_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                approval_no, vid, plate_raw, match_method, snd, repair_type, is_major,
                items_txt, cost, "是", f"维修单位：{vendor}", draft_dt, drf, dept,
                doc_url, None, batch, now,
            ),
        )
        oa_conn.execute(
            """INSERT INTO oa_docs(
                 approval_no, unid, status, plate, sender, drafter, create_dept, repair_type,
                 is_major, cost, cost_by_company, vendor, remark, items_json, attachments_json,
                 flow_log_json, draft_time, updated_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                approval_no, unid, "approved", plate_raw, snd, drf, dept, repair_type,
                is_major, cost, "是", vendor, f"维修单位：{vendor}",
                json.dumps([{"seq": str(i + 1), "proj": p, "amt": f"{a:g}", "note": n} for i, (p, a, n) in enumerate(items_list)], ensure_ascii=False),
                "[]",
                json.dumps([
                    {"step": "1. 起草申请", "actor": drf, "time": draft_dt, "opinion": "提交维修审批"},
                    {"step": "2. 车管员审核", "actor": "车管管理员", "time": draft_dt, "opinion": "已审核，同意呈领导审批。"},
                    {"step": "3. 部门经理审批", "actor": "部门负责人", "time": draft_dt, "opinion": "同意，流程办结。"},
                ], ensure_ascii=False),
                draft_dt, now,
            ),
        )

    # 3.1 预埋明星案例（用于单车档案演示 + 8维风控：跨车型错配/科目夹带/超频换件/临界拆单/黑箱套现/预实背离/重复单/抢修豁免）
    # 粤X8820A：含 4.29 倍预估背离 + 8 天短期连修 + 40 天同部件超频换电瓶 + 保养科目夹带大修
    add_record(approval_no="CLWXWB2024000101", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="日常保养", items_list=[("常规机油三滤保养", 780, "")], cost=780.0, vendor=vendors_car[0], draft_dt="2024-09-10 09:20:00", batch=1)
    add_record(approval_no="CLWXWB2025000201", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="年审", items_list=[("年度检测及灯光调试", 620, "")], cost=620.0, vendor=vendors_car[0], draft_dt="2025-05-12 10:15:00", batch=1)
    add_record(approval_no="CLWXWB2025000315", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="故障维修", items_list=[("空调压缩机检修及冷媒加注", 1450, "")], cost=1450.0, vendor=vendors_car[2], draft_dt="2025-08-18 14:30:00", batch=1)
    add_record(approval_no="CLWXWB2026000112", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="故障维修", items_list=[("更换前挡风玻璃", 205.8, "")], cost=882.0, vendor=vendors_car[2], draft_dt="2026-03-14 11:05:00", batch=2)  # R06: 4.29x 预实背离
    add_record(approval_no="CLWXWB2026000418", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="故障维修", items_list=[("发电机皮带及张紧轮更换", 960, "")], cost=960.0, vendor=vendors_car[0], draft_dt="2026-07-10 09:40:00", batch=3)
    add_record(approval_no="CLWXWB2026000426", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="故障维修", items_list=[("发电机整流桥故障复修", 1180, "")], cost=1180.0, vendor=vendors_car[0], draft_dt="2026-07-18 16:12:00", batch=3)  # R07: 8天短期连修
    add_record(approval_no="CLWXWB2026000604", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="故障维修", items_list=[("电瓶亏电更换原厂蓄电池", 680, "")], cost=680.0, vendor=vendors_car[2], draft_dt="2026-09-12 10:20:00", batch=3)
    add_record(approval_no="CLWXWB2026000720", plate_key="粤X8820A", plate_raw="粤X8820A", match_method="exact", repair_type="日常保养", items_list=[("常规保养及缸盖渗油大修", 1700, ""), ("更换蓄电池", 680, "")], cost=2380.0, vendor=vendors_car[2], draft_dt="2026-10-22 10:00:00", batch=3)  # R02 科目夹带 + R03 电瓶40天超频重复换件！

    # 粤X1017B：典型套现嫌疑案例（R04 临界拆单规避¥2,000审批线 + R05 笼统黑箱项目“配件一批/底盘杂项维修一批”）
    add_record(approval_no="CLWXWB2026000601", plate_key="粤X1017B", plate_raw="粤X1017B", match_method="exact", repair_type="故障维修", items_list=[("底盘杂项维修一批", 1880, "")], cost=1880.0, vendor=vendors_car[2], draft_dt="2026-11-18 11:10:00", batch=3)
    add_record(approval_no="CLWXWB2026000602", plate_key="粤X1017B", plate_raw="粤X1017B", match_method="exact", repair_type="故障维修", items_list=[("配件一批", 1920, "")], cost=1920.0, vendor=vendors_car[2], draft_dt="2026-11-22 15:40:00", batch=3)

    # EV3912：典型串车套票/虚构套现案例（R01 电动车跨车型报汽车发动机机油与四轮定位！）
    add_record(approval_no="CLWXWB2026000603", plate_key="EV3912", plate_raw="EV3912", match_method="exact", repair_type="日常保养", items_list=[("更换全合成机油及四轮定位", 1280, "")], cost=1280.0, vendor=vendors_car[2], draft_dt="2026-11-20 14:05:00", batch=3)

    # 粤X6612B：典型合同违约 + 配件虚高案例（R09 非定点厂+违规另收外协加工费 + R10 刹车片超京东自营基准价上限！）
    add_record(approval_no="CLWXWB2026000605", plate_key="粤X6612B", plate_raw="粤X6612B", match_method="exact", repair_type="故障维修", items_list=[("更换前轮刹车片（另收外协加工费280元）", 1650, "")], cost=1650.0, vendor="路边快捷汽修店", draft_dt="2026-11-24 10:15:00", batch=3)

    # 抢修车 粤X0098Q（高维修费但 usage_note 标注正常工况）
    add_record(approval_no="CLWXWB2025000401", plate_key="粤X0098Q", plate_raw="粤X0098Q", match_method="exact", repair_type="故障维修", items_list=[("重载离合器压盘总成更换", 3850, ""), ("传动轴万向节更换", 1620, "")], cost=5470.0, vendor=vendors_car[1], draft_dt="2025-04-20 15:00:00", batch=1, is_major="是")
    add_record(approval_no="CLWXWB2026000210", plate_key="粤X0098Q", plate_raw="粤X0098Q", match_method="exact", repair_type="故障维修", items_list=[("DPF颗粒捕捉器清洗与传感器更换", 3280, ""), ("重载轮胎4条更换", 3120, "")], cost=6400.0, vendor=vendors_car[1], draft_dt="2026-05-08 09:30:00", batch=2, is_major="是")

    # 电动车 EV3968：2 天前已有同额同项记录（供 CLWXWB2026000904 审核时触发 7 天重复单预警！）
    add_record(approval_no="CLWXWB2026000889", plate_key="EV3968", plate_raw="EV3968", match_method="exact", repair_type="故障维修", items_list=[("电动车无刷控制器更换", 176.4, "")], cost=176.4, vendor="手写维修清单卡", draft_dt="2026-12-01 16:40:00", batch=3, sender="周明", drafter="林峰")
    add_record(approval_no="CLWXWB2026000511", plate_key="EV8794", plate_raw="EV8794", match_method="exact", repair_type="故障维修", items_list=[("更换刹车片及充电器", 147, "")], cost=147.0, vendor=vendors_moto[1], draft_dt="2026-08-08 17:20:00", batch=3)

    # 2 条非车辆记录（match_method='non_vehicle'）
    add_record(approval_no="CLWXWB2025000950", plate_key=None, plate_raw="新购巡检摩托拖车", match_method="non_vehicle", repair_type="故障维修", items_list=[("应急拖车转运服务费", 1200, "")], cost=1200.0, vendor=vendors_car[1], draft_dt="2025-11-24 10:58:00", batch=1)
    add_record(approval_no="CLWXWB2024000306", plate_key=None, plate_raw="柴油发电机", match_method="non_vehicle", repair_type="故障维修", items_list=[("应急柴油发电机机油泵维修", 1850, "")], cost=1850.0, vendor=vendors_car[1], draft_dt="2024-11-30 15:21:00", batch=1)

    # 3.2 随机生成其余 ~170 条均衡分布的历史记录（2024-07 ~ 2026-11）
    car_items = [
        ("日常保养", "全合成机油及三滤保养", (680, 1180)),
        ("年审", "年度环保与安全检测", (450, 980)),
        ("故障维修", "更换前/后轮轮胎", (920, 2400)),
        ("故障维修", "更换刹车片与刹车盘", (850, 1850)),
        ("故障维修", "电瓶亏电更换蓄电池", (580, 980)),
        ("故障维修", "空调系统检修加注冷媒", (620, 1680)),
        ("故障维修", "减震器渗油更换", (1100, 2200)),
        ("故障维修", "转向拉杆球头更换", (750, 1500)),
    ]
    moto_items = [
        ("日常保养", "更换机油及空滤保养", (160, 320)),
        ("故障维修", "更换离合器总成", (480, 680)),
        ("故障维修", "更换前后轮胎及内胎", (240, 420)),
        ("故障维修", "更换前减震一副", (520, 680)),
        ("故障维修", "更换边箱挂架与刹车皮", (280, 480)),
    ]
    ev_items = [
        ("故障维修", "更换控制器总成", (150, 220)),
        ("故障维修", "更换电瓶充电器及刹车片", (120, 190)),
        ("故障维修", "更换后轮真空胎", (110, 160)),
    ]

    all_vids = list(vid_info.values())
    start_day = date(2024, 7, 1)
    span_days = (date(2026, 11, 28) - start_day).days
    yr_seq = {2024: 400, 2025: 500, 2026: 520}

    for _ in range(170):
        v = rng.choice(all_vids)
        d_day = start_day + timedelta(days=rng.randint(0, span_days))
        yr = d_day.year
        yr_seq[yr] += 1
        ano = f"CLWXWB{yr}{yr_seq[yr]:06d}"
        if v["vtype"] == "汽车":
            rtype, desc, (lo, hi) = rng.choice(car_items)
            vendor = rng.choice(vendors_car)
        elif v["vtype"] == "摩托车":
            rtype, desc, (lo, hi) = rng.choice(moto_items)
            vendor = rng.choice(vendors_moto)
        else:
            rtype, desc, (lo, hi) = rng.choice(ev_items)
            vendor = rng.choice(vendors_moto)
        cost = round(rng.uniform(lo, hi), 2)
        dt_str = f"{d_day.isoformat()} {rng.randint(8, 17):02d}:{rng.randint(0, 59):02d}:00"
        batch = 1 if yr <= 2025 else (2 if d_day.month <= 6 else 3)
        add_record(
            approval_no=ano,
            plate_key=v["plate"],
            plate_raw=v["plate"],
            match_method="exact",
            repair_type=rtype,
            items_list=[(desc, cost, "")],
            cost=cost,
            vendor=vendor,
            draft_dt=dt_str,
            batch=batch,
            is_major="是" if cost >= 3000 else "否",
        )

    # ---------- 3.3 写入定点维修企业合同、标准工时定额、两轮车固定配件价与汽车网购市场基准价 ----------
    contracts_seed = [
        ("HT-2026-CAR-01", "星城恒通汽车服务有限公司", "东片区（一标段）", "汽车", "market_benchmark", "2026-03-01", "2027-02-28", 22.0, 0.95, 0.06, 0.94, "京东自营/官方旗舰店（缺货参照天猫官方旗舰/品牌官方价）", 6, 12, 5000.0, 882, "优", "生效中", "中标常规汽车定点厂；24h免费拖车+免费代年审；外协加工费含在管理费内"),
        ("HT-2026-CAR-02", "星城鑫达特种车维修厂", "西片区（二标段）", "汽车", "market_benchmark", "2026-03-01", "2027-02-28", 24.0, 0.95, 0.07, 0.95, "京东自营/官方旗舰店 + 开思B2B特种件", 6, 12, 5000.0, 856, "优", "生效中", "擅长工程皮卡与抢修重载车大修；提供免费上门接送车"),
        ("HT-2026-CAR-03", "星城瑞丰汽修中心", "机动备选", "汽车", "market_benchmark", "2026-01-15", "2027-01-15", 26.0, 1.00, 0.09, 0.98, "京东自营/官方旗舰店", 6, 12, 5000.0, 685, "良", "即将到期", "合同临近到期，历史单均价格略高于车队均值，建议续签前重点比价"),
        ("HT-2026-MOTO-01", "星城安捷摩配维修中心", "全区两轮", "摩托车", "fixed_catalog", "2026-03-01", "2027-02-28", 20.0, 0.90, 0.00, 1.00, "合同固定含税配件价目表（不另收材料管理费）", 6, 12, 2000.0, 845, "优", "生效中", "摩托车定点承修，常见易损件执行合同锁定含税价"),
        ("HT-2026-EV-01", "星城顺通两轮车行", "全区网格", "摩托车,电动车", "fixed_catalog", "2026-03-01", "2027-02-28", 18.0, 0.90, 0.00, 1.00, "合同固定含税配件价目表（不另收材料管理费）", 6, 12, 1500.0, 792, "良", "生效中", "巡检电动车及两轮摩托网格快修定点厂"),
    ]
    conn.executemany(
        """INSERT INTO vendor_contracts(
             contract_no, vendor_name, service_zone, vehicle_types, pricing_mode,
             start_date, end_date, labor_unit_price, labor_discount_rate,
             material_mgmt_rate, material_discount_rate, benchmark_anchor,
             warranty_normal_months, warranty_major_months, inquiry_threshold,
             eval_score, eval_grade, status, notes, created_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [c + (now,) for c in contracts_seed],
    )
    c_id_map = {r[0]: r[1] for r in conn.execute("SELECT contract_no, id FROM vendor_contracts")}

    quotas_seed = [
        ("CAR-MAINT-01", "汽车", "常规保养", "更换机油及三滤保养", "机油,三滤,常规保养,滤芯", "次", 1.0, "含全车液面及底盘目视检查", "市级汽车维修工时定额标准"),
        ("CAR-BRK-01", "汽车", "制动系", "更换前/后轮刹车片（副）", "刹车片,制动片", "副", 1.2, "单轴含清理导销与路试", "市级汽车维修工时定额标准"),
        ("CAR-BRK-02", "汽车", "制动系", "光磨制动鼓/刹车盘", "刹车盘,制动鼓,光盘", "个", 0.4, "3t以下0.3 / 3-5t 0.4 / 5t以上0.5工时", "市级汽车维修工时定额标准"),
        ("CAR-TIRE-01", "汽车", "前桥转向", "更换轮胎及动平衡（单条）", "轮胎,动平衡,胎压", "条", 0.5, "四条同换按2.0工时封顶", "市级汽车维修工时定额标准"),
        ("CAR-TIRE-02", "汽车", "前桥转向", "四轮定位及底盘安全检测", "四轮定位,底盘检测", "次", 1.5, "单次独立工时", "市级汽车维修工时定额标准"),
        ("CAR-ENG-01", "汽车", "发动机附离合器", "拆装气缸盖更换气缸垫", "气缸垫,缸盖,缸垫", "项", 6.0, "跨子块多项小修仅计1次基本工时，禁止重复叠加", "市级汽车维修工时定额标准"),
        ("CAR-ENG-02", "汽车", "发动机附离合器", "磨缸盖下平面", "磨平面,缸盖下平面", "个", 1.0, "V6车型按两个平面计", "市级汽车维修工时定额标准"),
        ("CAR-ENG-03", "汽车", "发动机附离合器", "更换离合器压盘总成", "离合器,压盘", "套", 4.5, "含变速箱拆装与离合行程调试", "市级汽车维修工时定额标准"),
        ("CAR-ENG-04", "汽车", "发动机附离合器", "发电机皮带及张紧轮更换", "皮带,张紧轮,发电机", "套", 1.8, "含皮带张力校准", "市级汽车维修工时定额标准"),
        ("CAR-COOL-01", "汽车", "发动机附离合器", "更换水箱总成及节温器", "水箱,节温器,防冻液,散热器", "套", 3.0, "含冷却系统排空试压", "市级汽车维修工时定额标准"),
        ("CAR-TRN-01", "汽车", "变速器附传动轴", "传动轴万向节更换与动平衡", "传动轴,万向节", "根", 2.5, "传动轴动平衡标准1.0工时", "市级汽车维修工时定额标准"),
        ("CAR-SUS-01", "汽车", "前桥转向", "更换前/后减震器（单支）", "减震器,避震", "支", 1.5, "两侧同换计2.5工时", "市级汽车维修工时定额标准"),
        ("CAR-STR-01", "汽车", "前桥转向", "转向拉杆球头更换", "转向拉杆,球头,转向", "套", 1.4, "建议配套四轮定位", "市级汽车维修工时定额标准"),
        ("CAR-ELE-01", "汽车", "电气空调", "更换蓄电池/电瓶", "蓄电池,电瓶", "个", 0.5, "含电瓶桩头清洁及静态漏电检测", "市级汽车维修工时定额标准"),
        ("CAR-AC-01", "汽车", "电气空调", "空调压缩机检修/更换及加注冷媒", "压缩机,空调,冷媒", "项", 2.8, "含抽真空检漏", "市级汽车维修工时定额标准"),
        ("CAR-EXH-01", "汽车", "发动机附离合器", "DPF颗粒捕捉器清洗及传感器更换", "DPF,颗粒捕捉器,传感器", "项", 3.2, "含电脑诊断再生标定", "市级汽车维修工时定额标准"),
        ("CAR-GLS-01", "汽车", "车身附件", "更换前挡风玻璃", "挡风玻璃,前风挡", "块", 2.0, "含密封胶清理与固化检测", "市级汽车维修工时定额标准"),
        ("MOTO-01", "摩托车", "两轮专项", "摩托车机油及空滤常规保养", "机油,空滤,保养", "次", 0.5, "含链条润滑调整", "两轮车招标工时定额"),
        ("MOTO-02", "摩托车", "两轮专项", "摩托车离合器总成更换", "离合器", "套", 1.5, "含机油放净回装", "两轮车招标工时定额"),
        ("MOTO-03", "摩托车", "两轮专项", "摩托车前后轮胎更换", "轮胎,内胎", "条", 0.6, "含动平衡与胎压检查", "两轮车招标工时定额"),
        ("MOTO-04", "摩托车", "两轮专项", "摩托车前减震器更换（一副）", "减震,前减震", "副", 1.2, "含方向柱紧固检查", "两轮车招标工时定额"),
        ("EV-01", "电动车", "两轮专项", "电动车无刷控制器更换", "控制器,无刷控制器", "个", 0.5, "含线路绝缘测试", "两轮车招标工时定额"),
        ("EV-02", "电动车", "两轮专项", "电动车刹车片/鼓刹更换", "刹车片,刹车皮,制动", "副", 0.4, "含制动手感调试", "两轮车招标工时定额"),
        ("EV-03", "电动车", "两轮专项", "电动车真空胎更换", "真空胎,轮胎", "条", 0.5, "含气门嘴检查", "两轮车招标工时定额"),
    ]
    conn.executemany(
        """INSERT INTO labor_hour_quotas(
             item_code, vehicle_type, subsystem, item_name, keywords, unit, std_hours, base_hours_rule, source_standard
           ) VALUES (?,?,?,?,?,?,?,?,?)""",
        quotas_seed,
    )

    fixed_parts_seed = [
        (c_id_map["HT-2026-MOTO-01"], "摩托车", "原厂离合器总成", "离合器,压盘", "125/150cc通用原厂", "套", 460.0, 6),
        (c_id_map["HT-2026-MOTO-01"], "摩托车", "前后真空轮胎", "轮胎,内胎", "90/90-12 / 3.00-18", "条", 185.0, 6),
        (c_id_map["HT-2026-MOTO-01"], "摩托车", "前液压减震器", "减震,前减震", "原厂一对", "副", 540.0, 6),
        (c_id_map["HT-2026-MOTO-01"], "摩托车", "边箱挂架总成", "边箱,挂架", "加厚不锈钢", "套", 320.0, 6),
        (c_id_map["HT-2026-MOTO-01"], "摩托车", "摩托机油+空滤套餐", "机油,空滤", "半合成1L+滤芯", "套", 145.0, 3),
        (c_id_map["HT-2026-MOTO-01"], "摩托车", "前后刹车皮", "刹车皮,刹车片", "原厂陶瓷", "副", 85.0, 6),
        (c_id_map["HT-2026-EV-01"], "电动车", "无刷控制器总成", "控制器,无刷控制器", "60V/72V 12管原厂", "个", 160.0, 6),
        (c_id_map["HT-2026-EV-01"], "电动车", "电动车真空胎", "真空胎,轮胎", "3.00-10 防扎", "条", 115.0, 6),
        (c_id_map["HT-2026-EV-01"], "电动车", "智能充电器", "充电器", "60V20AH 国标防过充", "个", 78.0, 6),
        (c_id_map["HT-2026-EV-01"], "电动车", "电动车刹车片", "刹车片,制动", "碟刹/鼓刹通用", "副", 48.0, 6),
        (c_id_map["HT-2026-EV-01"], "电动车", "铅酸电池组（整组）", "电池,电瓶,蓄电池", "60V20AH 天能/超威以旧换新", "组", 580.0, 12),
    ]
    conn.executemany(
        """INSERT INTO contract_part_prices(
             contract_id, vehicle_type, part_name, keywords, spec, unit, fixed_price, warranty_months
           ) VALUES (?,?,?,?,?,?,?,?)""",
        fixed_parts_seed,
    )

    benchmarks_seed = [
        ("汽车", "全合成机油 5W-30（4L）", "机油,全合成", "美孚/壳牌/嘉实多 4L", "桶", 320.0, 260.0, 390.0, "京东自营", "京东自营/京东养车定期月度快照", "2026-12-01"),
        ("汽车", "机油滤清器/空气/空调三滤套装", "三滤,滤清器,滤芯", "博世/曼牌/马勒原厂配套", "套", 155.0, 120.0, 210.0, "京东自营", "京东自营官方旗舰店快照", "2026-12-01"),
        ("汽车", "前/后轮刹车片（副）", "刹车片,制动片", "博世/菲罗多陶瓷静音", "副", 420.0, 320.0, 580.0, "途虎养车", "途虎养车按车型官方标价快照", "2026-12-01"),
        ("汽车", "刹车盘（对）", "刹车盘,制动盘", "原厂配套通风盘", "对", 680.0, 520.0, 880.0, "途虎养车", "途虎养车/京东自营比价", "2026-12-01"),
        ("汽车", "工程皮卡/商务车轮胎（单条）", "轮胎", "215/225 R16-R17 朝阳/米其林", "条", 480.0, 360.0, 690.0, "途虎养车", "途虎养车+京东养车轮胎专区", "2026-12-01"),
        ("汽车", "启停/普通蓄电池（电瓶）", "蓄电池,电瓶", "瓦尔塔/骆驼 60AH-80AH 以旧换新", "个", 560.0, 420.0, 780.0, "京东自营", "京东自营蓄电池官方旗舰店", "2026-12-01"),
        ("汽车", "前挡风玻璃（原厂福耀）", "挡风玻璃,前风挡", "福耀原厂夹层玻璃", "块", 780.0, 600.0, 1080.0, "开思B2B", "开思超级EPC / 精友配件参考", "2026-12-01"),
        ("汽车", "空调压缩机总成", "压缩机,空调压缩机", "原厂配套/电装", "台", 1380.0, 1050.0, 1850.0, "开思B2B", "开思B2B+巴图鲁全车件比价", "2026-12-01"),
        ("汽车", "水箱散热器总成+节温器", "水箱,散热器,节温器", "工程车重载铝制总成", "套", 1250.0, 920.0, 1750.0, "开思B2B", "开思B2B+天猫官方旗舰店", "2026-12-01"),
        ("汽车", "离合器三件套（压盘/片/轴承）", "离合器,压盘", "法雷奥/陆克重载配套", "套", 1480.0, 1100.0, 2200.0, "开思B2B", "开思B2B商用皮卡件", "2026-12-01"),
        ("汽车", "前/后减震器总成（对）", "减震器,避震", "KYB/蒙诺原厂配套", "对", 980.0, 720.0, 1450.0, "天猫官方旗舰", "天猫品牌官方旗舰店快照", "2026-12-01"),
        ("汽车", "发电机总成/整流桥", "发电机,整流桥", "博世/法雷奥原厂", "套", 920.0, 680.0, 1350.0, "开思B2B", "开思B2B全车件快照", "2026-12-01"),
        ("汽车", "转向拉杆球头套装", "转向拉杆,球头", "原厂配套左右一对", "套", 520.0, 380.0, 760.0, "开思B2B", "康众汽配/开思B2B参考", "2026-12-01"),
        ("汽车", "DPF颗粒捕捉器/氮氧传感器", "DPF,颗粒捕捉器,传感器", "国六柴油商用原厂件", "套", 2450.0, 1800.0, 3400.0, "精友定损参考", "精友定损库+开思B2B参考", "2026-12-01"),
    ]
    conn.executemany(
        """INSERT INTO parts_price_benchmark(
             vehicle_type, part_name, keywords, spec, unit,
             benchmark_price, price_low, price_high, source_platform, ref_channel, updated_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        benchmarks_seed,
    )

    # ---------- 4. 写入 5 条模拟 OA 待审核单据（覆盖 5 大典型审核场景） ----------
    pending_todos = [
        {
            "approval_no": "CLWXWB2026000901",
            "plate": "粤X8820A",
            "sender": "张伟",
            "drafter": "张伟",
            "create_dept": "能力执行组/客户服务部",
            "repair_type": "日常保养",
            "is_major": "否",
            "cost": 1480.00,
            "vendor": "星城恒通汽车服务有限公司",
            "remark": "常规保养及前刹车片更换",
            "items": [
                {"seq": "1", "proj": "全合成机油 5W-30（4L）", "amt": "360", "note": ""},
                {"seq": "2", "proj": "机油滤清器 / 空气滤芯套装", "amt": "180", "note": ""},
                {"seq": "3", "proj": "前轮刹车片更换（含工时）", "amt": "680", "note": ""},
                {"seq": "4", "proj": "四轮定位及底盘安全检测", "amt": "260", "note": ""},
            ],
            "attachments": [{"name": att_901.name, "url": f"/attachments/{att_901.name}"}],
            "draft_time": "2026-12-01 10:15:00",
        },
        {
            "approval_no": "CLWXWB2026000902",
            "plate": "粤XM3021",
            "sender": "吴刚",
            "drafter": "吴刚",
            "create_dept": "管网巡查一组/管网运行部",
            "repair_type": "故障维修",
            "is_major": "否",
            "cost": 860.00,  # 故意高于报价单 620.00，演示金额不符驳回
            "vendor": "星城安捷摩配维修中心",
            "remark": "离合器打滑维修（审批填报金额与报价单不符测试）",
            "items": [
                {"seq": "1", "proj": "离合器总成及工时", "amt": "860", "note": ""},
            ],
            "attachments": [{"name": att_902.name, "url": f"/attachments/{att_902.name}"}],
            "draft_time": "2026-12-02 14:20:00",
        },
        {
            "approval_no": "CLWXWB2026000903",
            "plate": "粤X0098Q",
            "sender": "王磊",
            "drafter": "王磊",
            "create_dept": "东区抢维修组/管网运行部",
            "repair_type": "故障维修",
            "is_major": "是",
            "cost": 5664.86,
            "vendor": "星城鑫达特种车维修厂",
            "remark": "抢修车重载拖拽发电机导致水温高大修",
            "items": [
                {"seq": "1", "proj": "拆装缸盖更换气缸垫（含磨平面）", "amt": "1420", "note": ""},
                {"seq": "2", "proj": "重载水箱总成 + 副水箱 + 节温器", "amt": "1894.86", "note": ""},
                {"seq": "3", "proj": "前轮内外轴承及刹车片更换", "amt": "1350", "note": ""},
                {"seq": "4", "proj": "全车防冻液、机油及清洗工时", "amt": "1000", "note": ""},
            ],
            "attachments": [{"name": att_903.name, "url": f"/attachments/{att_903.name}"}],
            "draft_time": "2026-12-03 09:35:00",
        },
        {
            "approval_no": "CLWXWB2026000904",
            "plate": "星城EV3968",  # 三轨别名 + 手写清单卡 + 7天重复单
            "sender": "周明",
            "drafter": "周明",
            "create_dept": "安检服务组/客户服务部",
            "repair_type": "故障维修",
            "is_major": "否",
            "cost": 176.40,
            "vendor": "",
            "remark": "手写维修清单卡，电动车无刷控制器更换",
            "items": [
                {"seq": "1", "proj": "电动车无刷控制器更换", "amt": "176.4", "note": ""},
            ],
            "attachments": [{"name": att_904.name, "url": f"/attachments/{att_904.name}"}],
            "draft_time": "2026-12-03 15:10:00",
        },
        {
            "approval_no": "CLWXWB2026000905",
            "plate": "粤X9999Z",  # 不在台账 + 无报价单附件
            "sender": "何涛",
            "drafter": "何涛",
            "create_dept": "行政车队组/综合管理部",
            "repair_type": "故障维修",
            "is_major": "否",
            "cost": 1250.00,
            "vendor": "",
            "remark": "未上传报价单附件且车牌不在台账测试",
            "items": [
                {"seq": "1", "proj": "底盘异响检修", "amt": "1250", "note": ""},
            ],
            "attachments": [],
            "draft_time": "2026-12-04 11:05:00",
        },
    ]

    for idx, td in enumerate(pending_todos, 1):
        oa_conn.execute(
            """INSERT INTO oa_docs(
                 approval_no, unid, status, plate, sender, drafter, create_dept, repair_type,
                 is_major, cost, cost_by_company, vendor, remark, items_json, attachments_json,
                 flow_log_json, draft_time, updated_at
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                td["approval_no"], _make_unid(9000 + idx), "pending", td["plate"], td["sender"],
                td["drafter"], td["create_dept"], td["repair_type"], td["is_major"], td["cost"],
                "是", td["vendor"], td["remark"],
                json.dumps(td["items"], ensure_ascii=False),
                json.dumps(td["attachments"], ensure_ascii=False),
                json.dumps([
                    {"step": "1. 起草申请", "actor": td["drafter"], "time": td["draft_time"], "opinion": "提交车辆维修维保审批"}
                ], ensure_ascii=False),
                td["draft_time"], now,
            ),
        )

    conn.commit()
    oa_conn.commit()
    v_cnt = conn.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0]
    r_cnt = conn.execute("SELECT COUNT(*) FROM repair_records").fetchone()[0]
    conn.close()
    oa_conn.close()

    # ---------- 5. 生成仿真 Excel（月度提取样例 + 结算汇总对账样例）与仿真单车档案 HTML ----------
    import openpyxl

    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    ws1.title = "Sheet1"
    ws1.append(["序号", "编号", "送修人", "车牌", "维保类型", "是否大型维修", "维保项目", "费用合计", "费用是否由公司承担", "备注", "起草时间", "起草人", "创建部门", "单据链接"])
    ws1.append([1, "CLWXWB2026000720", "张伟", "粤X8820A", "日常保养", "否", "维修项目：常规保养 预估金额（元）：1320 备注：", 1320, "是", "维修单位：星城恒通汽车服务有限公司", "2026-10-22 10:00", "张伟", "能力执行组/客户服务部", f"{mock_oa_base}/doc/CLWXWB2026000720"])
    ws1.append([2, "CLWXWB2026000889", "周明", "EV3968", "故障维修", "否", "维修项目：电动车无刷控制器更换 预估金额（元）：176.4 备注：", 176.4, "是", "手写维修清单卡", "2026-12-01 16:40", "林峰", "安检服务组/客户服务部", f"{mock_oa_base}/doc/CLWXWB2026000889"])
    ws1.append([3, "CLWXWB2026000991", "李强", "粤X6612B", "日常保养", "否", "维修项目：常规机油滤芯保养 预估金额（元）：820 备注：", 820, "是", "维修单位：星城恒通汽车服务有限公司", "2026-11-29 09:30", "李强", "工程建设组/市场发展部", f"{mock_oa_base}/doc/CLWXWB2026000991"])
    wb1.save(inbox_xlsx)

    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "2026-11结算汇总"
    ws2.append(["序号", "审批编号", "车牌号", "维修日期", "维修项目", "金额(元)", "维修单位", "备注"])
    ws2.append([1, "CLWXWB2026000720", "粤X8820A", "2026-10-21", "常规保养", 1320.00, "星城恒通汽车服务有限公司", "正常核对"])
    ws2.append([2, "", "EV3968", "2026-12-01", "电动车无刷控制器更换", 176.40, "手写清单卡", "编号空缺待反查补录"])
    ws2.append([3, "CLWXWB2026000999", "粤X6612B", "2026-11-25", "空调蒸发箱深度清洗", 1580.00, "星城瑞丰汽修中心", "库内未匹配待核实"])
    wb2.save(reconcile_xlsx)

    from vehicle_mgmt.repair.profile import build_profile
    from vehicle_mgmt.web.repair_app.server import export_offline_workbench

    build_profile(repair_db, "粤X8820A", sample_profile_html)
    offline_wb = export_offline_workbench(repair_db, root / "workbench_demo.html", oa_url=mock_oa_base)

    return {
        "repair_db": str(repair_db),
        "mock_oa_db": str(mock_oa_db),
        "vehicles": v_cnt,
        "repair_records": r_cnt,
        "mock_pending_todos": len(pending_todos),
        "vision_probe": str(probe_path),
        "user_demo_quote": str(user_demo_quote),
        "attachments_dir": str(att_dir),
        "offline_workbench": str(offline_wb),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="一键生成全流程脱敏仿真数据与报价单图片")
    ap.add_argument("--oa-base", default="http://127.0.0.1:8592", help="模拟 OA 基础地址")
    args = ap.parse_args(argv)
    res = seed_all(mock_oa_base=args.oa_base)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
