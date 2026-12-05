# 车辆维修维保整体管理智能体（vehicle-repair-mgmt）

基于 **Agent-Native（GitHub 技能包分发 + 对话编排 + 多模态视觉门禁 + 确定性 Python CLI + 零依赖本地 HTML 工作台 + 高仿真模拟 OA）** 架构的企业多品类车队维修维保整体管理系统。

> 仓库内置 **100% 脱敏全流程仿真数据**（80 辆三轨车队、~183 条历史维修记录、5 条典型待办审批、5 张高清仿真报价单/手写清单卡与多模态校验探针图），支持从 GitHub 拉取或下载 ZIP 后导入任意 Agent 本地零内网部署演示。
>
> - **Agent 自动接管协议**：[AGENTS.md](AGENTS.md)
> - **本地部署与完整演示交接手册**：[docs/AGENT_HANDOFF.md](docs/AGENT_HANDOFF.md)
> - **系统架构与双角色工作流**：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
> - **工程审计报告**：[docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md)

---

## 核心特色：双角色闭环（`user` + `admin`）

| 角色 | 技能包 | 核心闭环 |
|---|---|---|
| **`user`**（一线送修人） | `skills/vehicle-repair-submit/` | 拍照上传维修报价单 → 多模态视觉校验与识别 → 确定性金额/车牌自检 → `user` 人工复核 → 自动 Hook 发起模拟 OA 维修审批并上传附件 |
| **`admin`**（车管管理员） | `skills/vehicle-repair-audit/`<br/>`skills/vehicle-repair-management/` | 扫描 OA 待办 → 多模态报价单三项校验 → 三轨制台账与历史异常分析 → 人工拍板办结/驳回 → 幂等入库 → 单车档案 HTML 与本地管理工作台实时联动 |

> **多模态前置门禁**：报价单与手写清单卡识别强依赖模型原生多模态能力。执行前 Agent 会强制读取 `assets/vision_probe.png` 验明读图能力；不支持视觉的模型将触发 Fail-Closed 熔断，杜绝盲审盲批。

---

## 快速开始（3 分钟启动全流程仿真演示）

```bash
# 1. 安装（核心运行零外部依赖；重新生成仿真报价单图需 pillow）
pip install -e ".[all,dev]"

# 2. 环境、双库、多模态探针与技能包一键自检
python -m vehicle_mgmt doctor

# 3. 按角色一键安装技能包至本地 Agent（role 可选 user / admin / all）
python -m vehicle_mgmt install-skills --role all --target antigravity

# 4. 一键同时启动双 HTML 工作台：
#    - 车辆维修管理工作台：http://127.0.0.1:8591
#    - 高仿真模拟 OA 审批系统：http://127.0.0.1:8592
python -m vehicle_mgmt web workbench --open
```

---

## 目录结构

```text
vehicle-repair-mgmt/
├── AGENTS.md                        # Agent 自动读取的入口交接协议
├── pyproject.toml                   # Python 包定义与 CLI 入口 `vm`
├── .env.example                     # 运行时配置模板（默认 mock 模拟 OA 模式，可切换标准 rest 网关）
├── assets/
│   └── vision_probe.png             # 多模态视觉能力前置校验探针图
├── skills/                          # 可按角色安装的标准化 Agent 技能包
│   ├── vehicle-repair-submit/       # [user] 拍照识别报价单 -> 复核 -> Hook 发起 OA 审批
│   ├── vehicle-repair-audit/        # [admin] OA 待办五要素半自动审核与入库
│   └── vehicle-repair-management/   # [admin] 维修库建设、台账同步、单车档案与工作台
├── src/vehicle_mgmt/                # 唯一权威 Python 源码包
│   ├── ops.py                       # doctor 自检 + install-skills 按角色安装
│   ├── demo/seed.py                 # 一键生成全套脱敏仿真数据、模拟 OA 与高清报价单 PNG
│   ├── common/                      # 公共设施：安全备份、三轨车牌引擎、WPS 容错 XLSX、URL 规范化
│   ├── repair/                      # 维修域：建库、增量导入、台账同步、单车档案 HTML、库审计
│   ├── oa_audit/                    # 审批域：user 发起 Hook (submit.py) + admin 审核客户端 (client.py)
│   └── web/
│       ├── repair_app/              # 零依赖本地 HTML 维修管理工作台 (:8591)
│       ├── mock_oa/                 # 高仿真模拟 OA 审批系统 (:8592)
│       └── workbench.py             # 一键双开启动器
├── data/
│   ├── repair/vehicles.db           # 100% 脱敏仿真维修库（80 辆三轨车队 / ~183 条记录）
│   ├── repair/inbox/                # 仿真月度 IT 提取 Excel 样例
│   ├── mock_oa/                     # 模拟 OA 数据库 + 5 张高清仿真报价单/手写清单卡 PNG
│   └── samples/                     # 仿真月度结算汇总对账样例 Excel
├── docs/                            # 交接手册、架构说明、审计报告、迁移清单
├── examples/html-deliverables/      # 仿真单车维修档案 HTML 样例
└── tests/                           # pytest 全流程自动化测试套件
```
