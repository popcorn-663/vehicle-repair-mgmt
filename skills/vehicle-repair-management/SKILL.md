---
name: vehicle-repair-management
description: "[角色: admin / 车管管理员] 车辆维修维保整体管理——维修数据库建设、月度数据导入、台账同步、单车维修档案 HTML 生成、多维统计分析、结算清单核对与本地 HTML 管理工作台。触发词：车辆维修、维保数据、车辆台账、车辆维修数据库、CLWXWB、维修分析、维修费用、置换评估、车辆维修档案、维修工作台。"
---

# 车辆维修维保整体管理（`admin` 角色技能）

面向车管管理员（`admin`）的车队维保全生命周期治理技能：统一维修事实库 → 周期性数据导入与台账同步 → 单车档案诊断与结算对账 → 本地 HTML 管理工作台。

> 数据库表结构详见 [references/schema.md](references/schema.md)。
> **前置多模态说明**：涉及无文本层扫描 PDF 结算清单识别时，须先通过 `assets/vision_probe.png` 校验当前模型具备原生多模态读图能力；纯结构化建库、分析、档案生成与 HTML 工作台不依赖多模态。

## 核心能力与命令速查

> **Windows 提示**：若仓库内存在 `.venv`，请使用 `.venv\Scripts\python.exe -m vehicle_mgmt ...`。

| 能力 | 命令 | 说明 |
|---|---|---|
| **一键启动双工作台** | `python -m vehicle_mgmt web workbench --open` | 同时启动维修管理 HTML 工作台 (`:8591`) + 模拟 OA 审批系统 (`:8592`) |
| **单车维修档案生成** | `python -m vehicle_mgmt repair profile <车牌>` | 自动跑 6 项标准检查（预估/实付背离、同类比价、重复单、同车型三层排名、完整性五查、短期连修），输出 HTML |
| **月度维保增量导入** | `python -m vehicle_mgmt repair import-excel <Excel> --analyze / --commit` | 两阶段映射确认 + 自动备份 + `approval_no` 幂等落库 + 未知列进 `extra_fields` |
| **车辆台账同步更新** | `python -m vehicle_mgmt repair update-ledger --ledger <台账> [--apply]` | 干跑输出差异，确认后备份落库；永不覆盖 `usage_note` 与 `id`；三轨精确捞回孤儿记录 |
| **定点企业与合同台账** | `python -m vehicle_mgmt contract list / add / benchmarks` | 采购完成即录入中标合同（工时单价/折扣/管理费率/两轮固定价/汽车网购基准），作为全生命周期核价起点 |
| **合同与网购基准核价** | `python -m vehicle_mgmt contract check-quote ...` | 核验工时单价、标准工时定额、禁收外协费与配件固定价/京东自营基准价，自动算建议核减额 |
| **10 维异常/套现风控扫描** | `python -m vehicle_mgmt repair risk-scan [--plate <车牌>]` | 全库或单车运行 R01~R10 确定性风控规则 + E01 抢修车豁免，输出红黄绿灯、证据链与白话追问话术 |
| **数据库健康审计** | `python -m vehicle_mgmt repair audit-db [--fix-hygiene --apply]` | 体检外键/完整性/重复单/0元单；可选无损留痕规范化格式 |
| **环境与技能自检** | `python -m vehicle_mgmt doctor` | 一键验证双库完整性、多模态探针图与技能包就绪状态 |

## 车牌三轨制与分析铁律

1. **三轨车牌匹配**：汽车 + 摩托车合轨（归正繁简/错字、去空白大写、允许补前缀）；电动车独立编号（如 `EV3968` / `EV8794`），**绝不补机动车前缀**；未命中只写候选建议进 `match_review`，严禁静默模糊挂接。
2. **口径规范**：
   - 费用结构必须区分「故障维修 / 日常保养 / 年审」；
   - 车均分母为**同车型在用车辆总数（含 0 维修车）**；
   - 排除 `match_method='non_vehicle'` 非车辆记录；
   - `vehicles.usage_note` 标注的抢修车（重载拖拽柴油发电机）高损耗属正常工况，不得误判为异常。
3. **写前备份与不擅自改数**：所有写库操作先自动备份至 `runtime/backups/`，异常单据一律交人工裁决。
