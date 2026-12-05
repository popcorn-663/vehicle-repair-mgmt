# 迁移指南与退役文件清单

本仓库由历史未结构化车队维修管理工具包按软件工程规范重组与全面脱敏而来，聚焦 **企业多品类车队维修维保整体管理**。以下列出新旧结构映射关系与退役项说明。

## 一、目录映射对照

| 旧工具包路径 | 新仓库路径 | 变更说明 |
|---|---|---|
| `01_技能_Skills/车辆维修管理/SKILL.md` + `references/` | `skills/vehicle-repair-management/` | 修正能力编号顺序与数据口径，脱敏个人路径与联系方式 |
| `01_技能_Skills/车辆维修管理/scripts/*.py` | `src/vehicle_mgmt/repair/` + `common/` | 模块化重构、补齐 `usage_note`、修复单车档案多处 bug |
| `01_技能_Skills/车辆维修待办审核/SKILL.md` | `skills/vehicle-repair-audit/` | 对齐统一 CLI、`.env` 配置与多模态视觉前置门禁 |
| `01_技能_Skills/车辆维修待办审核/scripts/*.py` | `src/vehicle_mgmt/oa_audit/` | 修复三轨制、token 过期提示、查看态 URL，新增模拟 OA 适配 |
| （新增）一线送修人发起审批技能 | `skills/vehicle-repair-submit/` | `user` 角色拍照识别报价单 → 复核 → Hook 发起 OA 审批 |
| `03_交互程序/车辆维修查询_HTTP/` | `src/vehicle_mgmt/web/repair_app/` | 修复缓存不刷新、Referer 403、硬编码车数、重复图例与车龄桶 bug |
| （新增）高仿真模拟 OA 审批系统 | `src/vehicle_mgmt/web/mock_oa/` | 零内网演示专用模拟 OA（`:8592`）与双开工作台启动器 |
| `02_数据库/oa-vehicle-repair/vehicles.db` | `data/repair/vehicles.db` | 仓库内置 100% 脱敏仿真库；生产环境通过 `.env` 挂载真实库 |
| `02_数据库/oa-vehicle-repair/inbox/*` | `data/repair/inbox/` | 脱敏仿真月度 IT 提取 Excel 样例 |
| `04_HTML页面/` | `examples/html-deliverables/` | 脱敏仿真单车维修档案 HTML 样例 |
| `05_数据样例/` | `data/samples/` | 脱敏仿真月度结算对账 Excel 样例 |

## 二、已退役 / 未纳入版本库的文件

| 旧路径 | 退役原因 |
|---|---|
| `02_数据库/oa-vehicle-repair/vehicles.db.bak_*` | 历史过期备份，备份文件统一由 `.gitignore` 排除并归档至 `runtime/backups/` |
| 非本域的一次性历史 UNID 办结脚本与验证 JSON | 错放于维修库目录下且硬编码个人 OA 待办库名，无复用价值 |
| `06_审核暂存/` 下历史单据与批次临时 JSON | 经核验已全部入库且携带本机绝对路径；运行期暂存统一落于 `.gitignore` 忽略的 `runtime/pending-audit/` |

## 三、接入生产环境（可选）

仓库默认运行在 **模拟 OA + 仿真维修库** 演示模式（`VM_OA_MODE=mock`）。若后续接入企业生产环境，无需修改代码，只需在 `.gitignore` 忽略的 `.env` 中指定真实库路径与 OA 配置：

```dotenv
VM_OA_MODE=rest
VM_OA_API_URL=http://oa.example.com/api
VM_REPAIR_DB=/path/to/your/production/vehicles.db
```
