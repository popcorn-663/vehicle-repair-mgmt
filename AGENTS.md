# AGENTS.md — Agent 自动接管与协作协议

本文件供任意支持 Agent / Skills 协议的 AI 工具（Antigravity、Claude Code、Codex、Cursor、WorkBuddy 等）在拉取或打开本仓库后自动读取。

## 1. 项目定位

`vehicle-repair-mgmt` 是**企业多品类车队维修维保整体管理智能体系统**，采用 **Agent-Native（Skills-as-Code + 确定性 Python CLI + 零依赖本地 HTML 工作台 + 高仿真模拟 OA）** 架构，解决纸质报价单与 OA 割裂、盲审盲批、月度人工对账低效、非专业人员难以判别维修合理性四大管理瓶颈。

## 2. 双角色权限模型（RBAC）

| 角色 | 技能包 | 核心职责 | 权限红线 |
|---|---|---|---|
| **`user`**（一线送修人） | `skills/vehicle-repair-submit/` | 拍照上传报价单 → 多模态识别 → 确定性校验 → `user` 复核确认 → Hook 发起 OA 维修审批 | 仅限读取台账校验与发起申请；**严禁执行审批办结/驳回或直写维修库** |
| **`admin`**（车管管理员） | `skills/vehicle-repair-audit/`<br/>`skills/vehicle-repair-management/` | 扫描/拉取待办 → 多模态核价 → 历史异常诊断 → 办结/驳回 → 幂等入库 → 单车档案/台账同步/HTML 工作台管理 | **严禁绕过人工确认自动办结或驳回**；写库前必须自动备份 |

## 3. 多模态能力前置门禁（强制执行，Fail-Closed）

凡涉及**报价单拍照件、手写维修清单卡、无文本层扫描 PDF** 识别的任务，执行前必须先读取 `assets/vision_probe.png` 验证当前会话模型具备原生多模态读图能力：
- 预期读出：车牌 `粤X0000T`、金额 `¥1,234.56`、探针码 `PROBE-OK-2026`。
- 若无法读图或报错 → **立即熔断终止识别流程**，明确提示用户切换支持多模态的模型，绝不盲猜金额或跳过报价单核验。

## 4. 首次接管快速初始化命令

> **Windows 执行提示**：如仓库内存在 `.venv`，请统一使用 `.venv\Scripts\python.exe -m vehicle_mgmt ...`（避免命中系统默认 Python 占位程序）。

```bash
# 1. 安装包（核心功能零第三方依赖；生成仿真图需 pillow）
pip install -e .

# 2. 一键环境自检（检查数据库、模拟 OA、多模态探针与技能包）
python -m vehicle_mgmt doctor

# 3. 按角色安装技能包至当前 Agent（role 可选 user / admin / all）
python -m vehicle_mgmt install-skills --role all --target antigravity

# 4. 启动双 HTML 工作台（维修管理工作台 :8591 + 模拟 OA 审批系统 :8592）
python -m vehicle_mgmt web workbench --open
```

## 5. 核心工程红线

1. **确定性计算归代码，语义理解与读图归模型**：明细加总、预估/实付背离、三轨车牌匹配必须调用 `python -m vehicle_mgmt ...` 执行，禁止由模型心算金额或编造审批编号。
2. **Human-in-the-Loop**：`user` 发起审批前须人工复核草稿；`admin` 办结或驳回前须人工拍板裁决。
3. **数据与演示隔离**：仓库默认内置 **100% 脱敏仿真数据**（随时可用 `python -m vehicle_mgmt demo seed` 一键重建），真实业务凭据与生产库路径仅通过 `.gitignore` 忽略的 `.env` 注入。

> 详细部署与演示剧本见 [docs/AGENT_HANDOFF.md](docs/AGENT_HANDOFF.md)。
