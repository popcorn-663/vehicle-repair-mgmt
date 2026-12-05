# 系统架构与双角色工作流说明（vehicle-repair-mgmt）

## 一、Agent-Native 总体架构

```mermaid
flowchart TD
    USER["user 角色（一线送修人）<br/>拍照上传维修报价单"] --> GATE["前置安全门禁<br/>assets/vision_probe.png<br/>多模态视觉能力校验"]
    ADMIN["admin 角色（车管管理员）<br/>对话审核与资产分析"] --> GATE

    GATE -->|通过| SK_U["user 技能包<br/>vehicle-repair-submit"]
    GATE -->|通过| SK_A["admin 技能包<br/>vehicle-repair-audit<br/>vehicle-repair-management"]
    GATE -->|不支持读图| BLOCK["Fail-Closed 熔断阻断<br/>提示切换多模态模型"]

    SK_U --> SUB["submit preview / create<br/>确定性校验 + 人工复核确认"]
    SUB -->|Hook POST /api/submit| MOCKOA["高仿真模拟 OA 审批系统<br/>http://127.0.0.1:8592"]

    SK_A --> AUD["audit scan / fetch / check-plate<br/>approve / reject / import-record"]
    AUD <-->|待办拉取与办结/驳回| MOCKOA
    AUD -->|幂等写入| DB[("维修事实库<br/>data/repair/vehicles.db")]

    SK_A --> REP["repair profile / import-excel<br/>update-ledger / audit-db"]
    REP <--> DB

    DB -->|mtime 自动热刷新| WB["本地 HTML 维修管理工作台<br/>http://127.0.0.1:8591"]
    WB -. 点击审批编号直达单据 .-> MOCKOA
```

## 二、双角色工作流闭环

1. **`user` 端（审前发起）**：拍照上传纸质报价单 → 多模态门禁验明视觉能力 → 识别车牌/修理厂/明细/金额 → `submit preview` 确定性校验明细加总与三轨车牌 → `user` 复核确认 → `submit create` 自动 Hook 发起模拟 OA 审批单并上传报价单图片。
2. **`admin` 端（审中核验 + 审后治理）**：`audit scan` 扫描到 `user` 新发起单据及预置测试待办 → `audit fetch` 拉取详情与附件 → 多模态执行三项金额校验与修理厂识别 → `audit check-plate` 查三轨台账与历史异常（90 天频次/7 天重复单/抢修车例外）→ `admin` 拍板办结或驳回 → 通过单据 `import-record` 幂等落库 → 刷新 HTML 维修管理工作台 (`:8591`) 实时可见，并支持一键生成单车维修档案 HTML。
