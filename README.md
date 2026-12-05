# 车辆维修维保整体管理智能体（vehicle-repair-mgmt）

基于 **Agent-Native（GitHub 技能包分发 + 多模态视觉门禁 + 8 维确定性异常/套现风控引擎 + 零依赖本地 HTML 工作台 + 高仿真模拟 OA）** 架构的企业多品类车队维修维保整体管理系统。

> ### 🌟 两大核心展示入口（开箱即看，零内网依赖）
> 1. **离线单文件 HTML 工作台（不用装 Python，双击即开）**：直接打开仓库根目录 [workbench_demo.html](workbench_demo.html)
>    - 顶部常驻**「🚗 单车档案快速查询栏」**（自动补全 80 辆三轨车队 + 一键切换 6 大明星案例）
>    - 内置 **🚨 异常与套现风控中心**（完整展示 **R01~R08 确定性量化判定标准 + E01 抢修车豁免 + 在线实时风控试算器**，直接输出给非专业审批人的白话追问话术）
>    - 内置 **🚗 单车全生命周期深度诊断**、**📋 维修记录检索**、**📈 统计分析与修理厂均价对比**
> 2. **本地联机双工作台（支持 Agent 对话写入后实时热刷新）**：
>    ```bash
>    pip install -e ".[all,dev]"
>    python -m vehicle_mgmt web workbench --open
>    ```
>    同时启动 **维修管理与风控工作台（`http://127.0.0.1:8591`）** 与 **高仿真模拟 OA 审批系统（`http://127.0.0.1:8592`）**。
>
> - **Agent 自动接管协议**：[AGENTS.md](AGENTS.md)
> - **本地部署与完整演示交接手册**：[docs/AGENT_HANDOFF.md](docs/AGENT_HANDOFF.md)
> - **系统架构与双角色工作流**：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
> - **工程审计报告**：[docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md)

---

## 核心亮点一：8 维确定性异常与套现风控引擎（破解“非专业人员管专业维修”）

**绝不只靠大模型自由“拍脑袋”！** 系统将一线维保专家经验沉淀为 `src/vehicle_mgmt/repair/knowledge.py`（结构化维保知识库）+ `risk_engine.py`（确定性 Python 评分引擎），对每一笔待审/历史单据执行 **8 维量化规则 + 1 项工况豁免**，输出可审计的红黄绿灯评分、证据链与**白话追问话术**：

| 规则 | 风险维度 | 针对问题 | 确定性量化判定标准 | 分值 |
|---|---|---|---|---|
| **`R01`** | **跨车型物理错配** | 项目异常 / 串车套现 | 对照三轨车型物理禁忌词典：电动车出现机油/发动机/四轮定位，或摩托出现空调压缩机/挡风玻璃等 | **+45（直接红灯）** |
| **`R02`** | **维修科目错挂/夹带** | 科目异常 | 报「日常保养/年审」却夹带缸盖/变速箱/钣喷等大修项，或金额超同车型 P90 的 1.6× / 2.0× | **+25** |
| **`R03`** | **同部件超频重复换件** | 可疑维修 / 拆旧换新 | 同一车在核心件最短寿命周期内（电瓶/轮胎/离合器 365 天、刹车片/控制器 180 天、发动机大修 730 天）重复换件 | **+35** |
| **`R04`** | **临界拆单规避审批** | 套现嫌疑（化整为零） | 14 天内同车 ≥2 笔单据卡在审批授权阈值（汽车 ¥2,000 / 摩托 ¥800 / 电动 ¥400）的 70%~100% 区间且合计超线 | **+35** |
| **`R05`** | **笼统黑箱项目大额** | 套现嫌疑（虚列杂项） | 明细为空或仅写「配件一批/杂项/其他维修」，且达门槛（汽车 ≥¥800 / 摩托 ≥¥300 / 电动 ≥¥200） | **+30** |
| **`R06`** | **价格离群 / 预实背离** | 虚高报价 / 事后增项 | 实付÷预估 ≥ 1.5× 且差额 ≥ ¥500，或超全库同车型同类型 P90 的 1.5× / 中位数的 2.5× | **+22~32** |
| **`R07`** | **7日同额重复 / 14日连修** | 重复报销 / 质保返修 | 7 天内同车同金额误差 <¥1（+38，直接红灯）；14 天内连续故障维修（+20） | **+20 / +38** |
| **`R08`** | **高价厂集中 / 残值倒挂** | 利益输送 / 报废前大修 | ≥4 单且 ≥80% 集中于溢价 25%+ 单一修理厂，或车龄 ≥12 年/已报废仍大额维修（≥¥3,000） | **+20** |
| **`E01`** | **抢修重载工况豁免** | 防止误伤一线保障 | 台账 `usage_note` 标注为抢修重载车（长期拖拽发电机）时对高额损耗自动降权并留痕 | **-15** |

```bash
# 一键全库运行 8 维确定性异常/套现风控扫描
python -m vehicle_mgmt repair risk-scan --min-level medium

# 单车实时风控试算（输出证据链 + 给非专业人员的白话核查追问）
python -m vehicle_mgmt audit check-risk --plate EV3968 --repair-type 日常保养 --cost 1280 --items "更换全合成机油及四轮定位"
```

---

## 核心亮点二：双角色闭环（`user` + `admin`）与多模态门禁

| 角色 | 技能包 | 核心闭环 |
|---|---|---|
| **`user`**（一线送修人） | `skills/vehicle-repair-submit/` | 拍照上传报价单 → 多模态视觉校验与识别 → 确定性金额/车牌/风控预检 → `user` 人工复核 → 自动 Hook 发起模拟 OA 审批并上传附件 |
| **`admin`**（车管管理员） | `skills/vehicle-repair-audit/`<br/>`skills/vehicle-repair-management/` | 扫描 OA 待办 → 多模态报价单三项校验 → **8 维确定性异常/套现风控引擎** → 人工拍板办结/驳回 → 幂等入库 → 单车诊断档案与 HTML 工作台实时联动 |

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
#    - 车辆维修管理与智能风控工作台：http://127.0.0.1:8591
#    - 高仿真模拟 OA 审批系统：http://127.0.0.1:8592
python -m vehicle_mgmt web workbench --open
```

---

## 目录结构

```text
vehicle-repair-mgmt/
├── workbench_demo.html              # 【双击即开】离线单文件维修管理与 8 维风控工作台（零后端依赖）
├── AGENTS.md                        # Agent 自动读取的入口交接协议
├── pyproject.toml                   # Python 包定义与 CLI 入口 `vm`
├── .env.example                     # 运行时配置模板（默认 mock 模拟 OA 模式，可切换标准 rest 网关）
├── assets/
│   └── vision_probe.png             # 多模态视觉能力前置校验探针图
├── skills/                          # 可按角色安装的标准化 Agent 技能包
│   ├── vehicle-repair-submit/       # [user] 拍照识别报价单 -> 复核 -> Hook 发起 OA 审批
│   ├── vehicle-repair-audit/        # [admin] OA 待办五要素 + 8 维风控半自动审核与入库
│   └── vehicle-repair-management/   # [admin] 维修库建设、台账同步、单车档案、8 维风控与工作台
├── src/vehicle_mgmt/                # 唯一权威 Python 源码包
│   ├── ops.py                       # doctor 自检 + install-skills 按角色安装
│   ├── demo/seed.py                 # 一键生成全套脱敏仿真数据、模拟 OA、高清报价单与离线工作台
│   ├── common/                      # 公共设施：安全备份、三轨车牌引擎、WPS 容错 XLSX、URL 规范化
│   ├── repair/
│   │   ├── knowledge.py             # 多品类车队维保合理性知识库（跨车型禁忌/部件寿命/拆单阈值/黑箱词典）
│   │   ├── risk_engine.py           # 确定性 8 维异常与套现风控引擎（红黄绿灯 + 证据链 + 白话追问话术）
│   │   ├── profile.py               # 单车全生命周期维修档案 HTML 生成器
│   │   └── ...                      # 建库、增量导入、台账同步、健康审计
│   ├── oa_audit/                    # 审批域：user 发起 Hook (submit.py) + admin 审核客户端 (client.py)
│   └── web/
│       ├── repair_app/              # 零依赖本地 HTML 维修管理与风控工作台 (:8591)
│       ├── mock_oa/                 # 高仿真模拟 OA 审批系统 (:8592)
│       └── workbench.py             # 一键双开启动器
├── data/
│   ├── repair/vehicles.db           # 100% 脱敏仿真维修库（80 辆三轨车队 / 187 条记录含 8 维风控案例）
│   ├── mock_oa/                     # 模拟 OA 数据库 + 5 张高清仿真报价单/手写清单卡 PNG
│   └── samples/                     # 仿真月度结算汇总对账样例 Excel
├── docs/                            # 交接手册、架构说明、审计报告、迁移清单、作业 6 全套交付物
├── examples/html-deliverables/      # 仿真单车维修档案 HTML 样例
└── tests/                           # pytest 全流程自动化测试套件
```
