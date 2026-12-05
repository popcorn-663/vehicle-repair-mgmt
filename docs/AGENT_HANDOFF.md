# GitHub 拉取与本地 Agent 部署交接手册（AGENT_HANDOFF）

本手册用于指导**使用者（人）**与 **AI Agent** 在任意电脑上从 GitHub 拉取（或下载 ZIP）本仓库后，5 分钟内完成本地部署、技能包安装、多模态门禁验证及双角色全流程演示。

---

## 一、从 GitHub 获取并初始化

### 方式 A：`git clone`（推荐）

```bash
git clone https://github.com/<your-account>/vehicle-repair-mgmt.git
cd vehicle-repair-mgmt
```

### 方式 B：下载 ZIP 压缩包导入 Agent

在 GitHub 点击 `Code → Download ZIP` 解压到本地目录，直接在任意 Agent 工具（Antigravity / Claude Code / Codex / Cursor / WorkBuddy）中打开该目录。Agent 会自动发现根目录下的 [AGENTS.md](../AGENTS.md)。

### 安装本地环境与自检

```bash
# 创建并激活虚拟环境（Python 3.10+）
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate

# 安装工具包（含可选依赖）
pip install -e ".[all,dev]"

# 一键环境与数据自检
python -m vehicle_mgmt doctor
```

自检输出 `"ok": true` 即表示维修仿真库、模拟 OA 库、多模态探针图与 3 个技能包均已就绪。
如需一键重置全套仿真数据与报价单测试图，随时执行：

```bash
python -m vehicle_mgmt demo seed
```

---

## 二、按角色安装技能包（RBAC 权限隔离）

支持按角色精确安装，满足最小权限原则：

```bash
# 仅安装 user（一线送修人）技能：拍照识别报价单 + 复核 + Hook 发起 OA 审批
python -m vehicle_mgmt install-skills --role user --target antigravity

# 仅安装 admin（车管管理员）技能：待办审核 + 建库分析 + 单车档案 + 工作台
python -m vehicle_mgmt install-skills --role admin --target antigravity

# 演示/教学模式：同时安装全部 3 个技能，在单一 Agent 中完整演示双向闭环
python -m vehicle_mgmt install-skills --role all --target antigravity
```

> `--target` 支持 `antigravity` / `claude` / `codex` / `workbuddy`，也可用 `--dest "<任意路径>"` 安装到其他 Agent 工具的技能目录。

---

## 三、启动双 HTML 工作台（零内网、零 CDN、离线可演示）

```bash
python -m vehicle_mgmt web workbench --open
```

启动后将同时打开两个本地 Web 界面：
1. **车辆维修维保管理工作台**：`http://127.0.0.1:8591`
   - 4 大视图：概览 KPI 与图表 / 维修记录检索与直达审批单 / 单车全生命周期档案 / 车型与车龄统计分析。
   - 内置文件 `mtime` 热刷新：Agent 审核通过并入库后，刷新页面立即看到最新数据。
2. **高仿真模拟 OA 审批系统**：`http://127.0.0.1:8592`
   - 完整模拟企业 OA 车辆维修待办箱、审批单详情页、报价单附件预览、审批流转轨迹、办结/驳回与一键重置演示数据。

---

## 四、多模态能力前置验证（执行前必测）

在 Agent 对话中输入：

> 「请先读取 `assets/vision_probe.png`，验证当前模型是否具备多模态读图能力。」

- **预期通过**：Agent 准确回复测试车牌 `粤X0000T`、金额 `¥1,234.56`、探针码 `PROBE-OK-2026`。
- **若当前模型不支持读图**：系统触发 **Fail-Closed 熔断**，拒绝执行报价单自动核价，提示切换支持视觉的多模态模型（如 Gemini / Claude Vision / GPT-4o）。

---

## 五、全流程端到端演示剧本（5 分钟无缝闭环）

### 场景 1：`user` 角色拍照发起维修审批（解决“纸质单与 OA 割裂”）
- **对话输入**：「我是送修人，帮我识别这张报价单 `data/mock_oa/attachments/USER_DEMO_粤X6612B_baojia.png` 并发起维修审批。」
- **系统表现**：
  1. 先读 `vision_probe.png` 通过多模态门禁；
  2. 视觉提取车牌 `粤X6612B`、星城恒通汽车服务有限公司、3 项明细与合计 `¥1,260.00`；
  3. 调 `submit preview` 做确定性明细加总与台账校验，列出草稿单请 `user` 复核；
  4. `user` 回复「确认提交」→ 自动 Hook 调用 `submit create`，生成新单 `CLWXWB2026000906` 并上传报价单附件 → 刷新模拟 OA (`:8592`) 立刻可见！

### 场景 2：`admin` 角色审核 5 类典型待办（解决“盲审盲批 + 非专业决策”）
- **对话输入**：「切换到管理员角色，帮我扫描并审核当前 OA 维修待办。」
- **预置 5 类经典教学用例**（可直接逐条或批量展示）：
  - `CLWXWB2026000901`（汽车 `粤X8820A`，¥1,480）：正常单 → 建议通过，办结入库后刷新工作台 `:8591` 实时生效；
  - `CLWXWB2026000902`（摩托 `粤XM3021`，OA 报 ¥860 vs 报价单实为 ¥620）：**金额不符** → 建议驳回并自动生成规范驳回理由；
  - `CLWXWB2026000903`（抢修车 `粤X0098Q`，¥5,664.86）：**大写金额笔误但明细自洽 + 抢修车高损耗例外** → 提示笔误但不判驳，建议通过；
  - `CLWXWB2026000904`（电动车 `星城EV3968` → `EV3968`，¥176.40）：**三轨别名不补前缀 + 无抬头手写清单卡 + 7 天同车同额重复单预警** → 高亮预警交人工裁决；
  - `CLWXWB2026000905`（`粤X9999Z`）：**不在台账 + 无报价单附件** → 双重违规直接建议驳回。

### 场景 3：`admin` 单车深度档案诊断（穿透历史数据）
- **对话输入**：「生成 `粤X8820A` 的单车维修档案。」
- **系统表现**：一键生成 HTML 档案，自动标红 `4.29×` 预估/实付背离单（预估 ¥205.8 实付 ¥882.0）与 `8 天` 短期连修预警，并输出同品牌/同购置年/同班组三层排名。
