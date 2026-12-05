"""车队维修维保合理性知识库（结构化规则字典，供确定性风控引擎与 Agent 共用）.

解决“非专业人员管专业维修”的核心底座：
将车辆维保领域的专业常识沉淀为可版本管理、可审计、可追溯的结构化知识资产：
1. 三轨车型禁用部件黑名单（跨车型物理错配检测，拦截串车套票/虚构套现）
2. 维修科目合规边界（日常保养/年审允许与禁止夹带项目）
3. 核心零部件最短合理更换周期（拦截拆旧换新/超频重复换件）
4. 临界拆单审批授权阈值（拦截化整为零规避高阶审批）
5. 笼统黑箱项目关键词库（拦截“配件一批/杂项”套现黑箱）
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class RuleMeta:
    rule_id: str
    name: str
    category: str  # 科目异常 / 项目异常 / 可疑维修 / 套现嫌疑 / 工况豁免
    severity: str  # high / medium / info
    score: int
    criterion: str
    audit_question: str


# 8 大确定性风控规则 + 1 项业务工况豁免元数据（同步展示于 HTML 工作台与白皮书）
RISK_RULE_CATALOG: list[RuleMeta] = [
    RuleMeta(
        rule_id="R01",
        name="跨车型物理错配",
        category="项目异常 / 套现嫌疑",
        severity="high",
        score=45,
        criterion="对照三轨车型物理禁忌词典：电动车出现发动机/机油/变速箱/四轮定位/水箱等机动车专属部件，或摩托车出现四轮定位/空调压缩机/挡风玻璃等汽车专属部件。",
        audit_question="该车属于【{vtype}】，报价单却包含【{parts}】等跨车型部件，请核查是否存在串车套票或虚开发票套现？",
    ),
    RuleMeta(
        rule_id="R02",
        name="维修科目错挂/夹带大修",
        category="科目异常",
        severity="medium",
        score=25,
        criterion="申报「日常保养」却夹带缸盖/变速箱/钣金喷漆/事故修复等大修项目，或单笔保养费超出同车型保养 P90 的 1.6 倍；申报「年审」金额超出同车型年审基线 2.0 倍或夹带大修件。",
        audit_question="本单申报科目为「{repair_type}」，但出现非本科目大修项或金额显著超标，请说明原因并拆单转入「故障维修」审批。",
    ),
    RuleMeta(
        rule_id="R03",
        name="同部件超频重复换件",
        category="可疑维修 / 套现嫌疑",
        severity="high",
        score=35,
        criterion="同一车辆在《核心部件最短合理寿命周期表》规定周期内重复更换同一部件（如电瓶<365天、轮胎<365天、刹车片<180天、控制器<180天、离合器/发电机/压缩机<365天、发动机大修<730天）。",
        audit_question="本车距上次更换【{part}】（单号 {prev_no}）仅隔 {days} 天，远低于标准周期 {cycle} 天，是否在质保期内？请提供旧件照片与异常损坏说明。",
    ),
    RuleMeta(
        rule_id="R04",
        name="临界拆单规避审批",
        category="套现嫌疑",
        severity="high",
        score=35,
        criterion="同一车辆 14 天内出现 ≥2 笔维修单，单笔金额均卡在审批授权阈值（汽车 ¥2,000 / 摩托 ¥800 / 电动 ¥400）的 70%~100% 临界区间，且合并总额突破阈值。",
        audit_question="本车 14 天内连续发生多笔略低于审批限额（¥{threshold}）的单据，合并达 ¥{sum_cost}，疑似化整为零规避高阶审批，请说明为何不合并送修。",
    ),
    RuleMeta(
        rule_id="R05",
        name="笼统黑箱项目/无明细大额",
        category="套现嫌疑",
        severity="high",
        score=30,
        criterion="维修明细为空，或仅填写「其他/杂项/维修一批/配件一批/检修一批/工时费」等无具体部件名称与数量的笼统描述，且金额达高危门槛（汽车≥¥800 / 摩托≥¥300 / 电动≥¥200）。",
        audit_question="单据明细仅写“{raw_items}”缺少具体部件名称、型号与单价，无法核价，请承修厂补充逐项明细报价单后再审。",
    ),
    RuleMeta(
        rule_id="R06",
        name="价格离群 / 预实严重背离",
        category="可疑维修",
        severity="medium",
        score=28,
        criterion="① 实付金额 ÷ 预估总额 ≥ 1.5× 且差额 ≥ ¥500（事后大幅增项）；② 单笔金额超过全库同车型同类型 P90 分位数的 1.5 倍（或中位数的 2.5 倍）。",
        audit_question="本单费用显著偏离预估或同车型历史 P90 基准（{detail}），请提供拆检增项照片及第二家修理厂比价参考。",
    ),
    RuleMeta(
        rule_id="R07",
        name="短期同额重复 / 14日连修",
        category="可疑维修 / 重复报销",
        severity="high",
        score=38,
        criterion="① 7 天内同车同金额（误差 < ¥1）疑似重复建单（+38分）；② 14 天内连续故障维修（+20分），须排查前次承修厂未修好却重复收费。",
        audit_question="短期内存在同额重复单或连续返修（关联单号 {prev_no}，间隔 {days} 天），请核实是否重复提交或属前次维修质保范围。",
    ),
    RuleMeta(
        rule_id="R08",
        name="高价厂异常集中 / 高龄残值倒挂",
        category="套现嫌疑 / 资产失能",
        severity="medium",
        score=20,
        criterion="① 单车或送修人（≥4单）有 ≥80% 维修集中于单一修理厂且该厂同车型均价高于车队均值 25%+；② 车龄 ≥12 年或已报废/拟报废仍发生高额故障大修（汽车 ≥¥3,000）。",
        audit_question="该车存在单一高价修理厂过度集中或高龄资产残值倒挂（{detail}），建议启动第三方比价或报废置换评估。",
    ),
    RuleMeta(
        rule_id="R09",
        name="合同工时/管理费/外协费违规",
        category="合同违约",
        severity="high",
        score=40,
        criterion="对照中标维修合同与《标准工时定额》：① 非定点/超期厂承修；② 报价工时单价超合同限价或申报工时超定额 20%+；③ 材料管理费率超合同约定，或违规单列「外协加工费」（已含在管理费中）；④ 单次报价超 ¥5,000 未触发第三方询价。",
        audit_question="承修厂报价涉嫌违反定点维修合同条款（{detail}），请按合同核减超标工时/外协费，超 ¥5,000 项目须补充第三方比价单。",
    ),
    RuleMeta(
        rule_id="R10",
        name="配件超合同固定价 / 超网购基准价",
        category="虚高报价 / 套现嫌疑",
        severity="high",
        score=38,
        criterion="① 固定价目表合同（摩托/电动车）：配件报价超过合同锁定含税价即判违规；② 市场基准折扣合同（汽车）：以定期采集的京东自营/途虎养车/开思B2B/天猫旗舰基准价按公式「基准价×材料采购折扣率×(1+管理费率)」测算合同上限，超出 15%+ 即标红拦截。",
        audit_question="该配件报价显著高于合同固定价或网购基准价测算上限（{detail}），请修理厂提供原厂进货发票及京东自营/官方旗舰店同型号比价截图。",
    ),
    RuleMeta(
        rule_id="E01",
        name="抢修重载正常工况豁免",
        category="工况豁免（防误伤）",
        severity="info",
        score=-15,
        criterion="车辆台账 usage_note 明确标注为抢修重载车（长期满载+拖拽柴油发电机），对 R06 高额离群与 R08 高频损耗自动降权 15 分并留痕说明。",
        audit_question="提示：该车属台账登记的抢修重载车，高磨损属正常业务工况，建议重点核查单价与旧件真实性，避免机械拦截。",
    ),
]


# 1. 跨车型物理禁忌部件词典（用于 R01）
IMPOSSIBLE_PARTS_BY_VTYPE: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    "电动车": [
        ("发动机/缸盖", re.compile(r"发动机|气缸|缸盖|缸垫|活塞|曲轴|正时")),
        ("机油/三滤", re.compile(r"机油|三滤|机滤|空滤|汽滤|柴滤")),
        ("变速箱/离合器", re.compile(r"变速箱|变速器|离合器|压盘|波箱")),
        ("四轮定位/动平衡", re.compile(r"四轮定位|动平衡|胎压传感器")),
        ("水箱/防冻液/节温器", re.compile(r"水箱|防冻液|节温器|散热器")),
        ("汽车空调/压缩机", re.compile(r"空调压缩机|冷媒|氟利昂|空调滤芯")),
        ("排气/DPF/三元催化", re.compile(r"排气管|消声器|DPF|颗粒捕捉|三元催化")),
        ("挡风玻璃/雨刮", re.compile(r"挡风玻璃|前风挡|雨刮")),
    ],
    "摩托车": [
        ("四轮定位/胎压传感器", re.compile(r"四轮定位|胎压传感器")),
        ("汽车空调/压缩机", re.compile(r"空调压缩机|冷媒|空调滤芯")),
        ("挡风玻璃/雨刮", re.compile(r"前挡风玻璃|前风挡|雨刮器")),
        ("DPF/柴油后处理", re.compile(r"DPF|颗粒捕捉器|柴油滤")),
        ("传动轴/半轴/差速器", re.compile(r"传动轴|差速器|半轴")),
    ],
    "汽车": [
        ("电动车控制器/铅酸电池组", re.compile(r"电动车无刷控制器|电动车控制器|铅酸电池组")),
        ("摩托边箱/链条牙盘", re.compile(r"摩托边箱|链条牙盘")),
    ],
}

# 2. 科目错挂词典（用于 R02）：报「日常保养」却夹带明显大修/事故/总成更换
MAJOR_REPAIR_IN_MAINT_RE = re.compile(
    r"大修|缸盖|气缸垫|变速箱|总成|压缩机|钣金|喷漆|事故|撞击|水箱总成|离合器压盘|车架|大梁|挡风玻璃|控制器"
)
MAJOR_REPAIR_IN_AUDIT_RE = re.compile(
    r"大修|缸盖|变速箱|离合器|水箱|压缩机|轮胎|刹车片|钣金|喷漆|电瓶|控制器"
)

# 3. 核心部件标准识别 + 最短合理寿命周期（天）（用于 R03）
COMPONENT_LIFECYCLE_DAYS: list[tuple[str, re.Pattern[str], int]] = [
    ("电瓶/蓄电池", re.compile(r"电瓶|蓄电池|锂电池|铅酸电池"), 365),
    ("轮胎", re.compile(r"轮胎|外胎"), 365),
    ("刹车片/制动蹄", re.compile(r"刹车片|制动片|刹车鼓|刹车盘"), 180),
    ("离合器总成", re.compile(r"离合器|压盘"), 365),
    ("发电机/整流桥", re.compile(r"发电机|整流桥"), 365),
    ("启动电机/马达", re.compile(r"启动机|启动电机|起动机|马达"), 365),
    ("空调压缩机", re.compile(r"压缩机"), 365),
    ("水箱/散热器", re.compile(r"水箱|散热器"), 365),
    ("减震器/避震", re.compile(r"减震|避震"), 365),
    ("电动车控制器", re.compile(r"控制器|ECU|电脑板"), 180),
    ("前挡风玻璃", re.compile(r"挡风玻璃|前风挡"), 365),
    ("发动机大修/缸垫", re.compile(r"发动机大修|气缸垫|缸盖"), 730),
]

# 4. 临界拆单审批授权阈值（元）（用于 R04）
SPLIT_ORDER_THRESHOLD: dict[str, float] = {
    "汽车": 2000.0,
    "摩托车": 800.0,
    "电动车": 400.0,
}

# 5. 笼统黑箱项目检测（用于 R05）
VAGUE_ITEM_RE = re.compile(
    r"^(?:其他|杂项|维修一批|配件一批|检修一批|维修费|工时费|材料一批|耗材一批|综合维修|底盘杂项维修一批|其他维修|维修项目|保养一批|若干配件)$"
)
VAGUE_CONTAINS_RE = re.compile(r"一批|杂项|若干|笼统|其他费用|综合费用")
VAGUE_COST_THRESHOLD: dict[str, float] = {
    "汽车": 800.0,
    "摩托车": 300.0,
    "电动车": 200.0,
}
# 具体正常部件词（若包含这些具体词，则不判为黑箱）
CONCRETE_PART_RE = re.compile(
    r"机油|滤芯|滤清器|轮胎|刹车|制动|电瓶|电池|离合|发动机|气缸|缸垫|水箱|防冻液|压缩机|冷媒|空调|"
    r"减震|避震|转向|半轴|传动轴|万向节|轴承|皮带|张紧轮|发电机|启动机|马达|火花塞|节气门|油泵|"
    r"排气管|消声器|DPF|传感器|大灯|灯泡|玻璃|雨刮|控制器|充电器|链条|边箱|年审|检测|定位|动平衡|补胎"
)


def extract_clean_items(items_raw: str | None) -> list[str]:
    """从数据库标准 items 字符串中拆出纯净子项名称列表."""
    if not items_raw:
        return []
    out: list[str] = []
    for seg in str(items_raw).split(";"):
        t = re.sub(r"^\s*维修项目：(其他：)?", "", seg)
        t = re.sub(r"\s*预估金额（元）：[\d.]+\s*备注：.*$", "", t)
        t = t.strip()
        if t:
            out.append(t)
    return out


def extract_vendor(remark: str | None) -> str:
    """从 remark 中提取承修单位名称."""
    r = (remark or "").strip()
    m = re.search(r"维修单位[:：]\s*([^;；\n]+)", r)
    if m:
        return m.group(1).strip()
    return ""


def get_rule_catalog_dicts() -> list[dict[str, object]]:
    """导出可供前端 HTML / JSON / Agent 直接消费的规则矩阵字典."""
    return [
        {
            "rule_id": r.rule_id,
            "name": r.name,
            "category": r.category,
            "severity": r.severity,
            "score": r.score,
            "criterion": r.criterion,
        }
        for r in RISK_RULE_CATALOG
    ]
