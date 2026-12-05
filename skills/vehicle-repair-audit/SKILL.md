---
name: vehicle-repair-audit
description: "[角色: admin / 车管审核员] OA 车辆维修维保审批待办半自动审核——执行前先验多模态读图能力，自动完成车牌三轨台账核对、报价单金额三项校验与修理厂识别、历史维修异常分析，汇总交 admin 裁决后办结或驳回，通过单据幂等录入维修事实库。触发词：车辆维修待办、维修审核、维保审批、车辆维修审批、维修待办审核、CLWXWB。"
---

# 车辆维修维保待办审核（`admin` 角色技能）

车管管理员（`admin`）对 OA「车辆维修维保审批」待办的半自动审核流程。支持 **模拟 OA 模式（`VM_OA_MODE=mock`，默认 `http://127.0.0.1:8592`，开箱即演示）** 与 **标准 REST OA 网关模式（`VM_OA_MODE=rest`）** 无缝切换。

> **权限边界（RBAC）**：本技能仅属于 `admin` 角色。严禁绕过人工裁决自动办结或自动驳回。

## 🔴 前置门禁：多模态视觉能力校验（执行前必做，Fail-Closed）

审核报价单图片与手写维修清单卡**强依赖当前会话模型的原生多模态（Vision）能力**：

1. 开始审核前，先读取仓库探针图 `assets/vision_probe.png`，确认能准确读出 `粤X0000T`、`¥1,234.56` 与 `PROBE-OK-2026`。
2. 若当前模型不支持读图或识别失败 → **立即阻断自动核价流程**，明确提示用户切换多模态模型（如 Gemini / Claude Vision / GPT-4o），**禁止在看不到报价单的情况下盲审放行**。

## 审核五要素（铁律）

1. **车牌台账核对**：走三轨制（`audit check-plate`），电动车严禁补前缀；不在台账 → 驳回。
2. **报价单金额三项校验**：无报价单附件或小写合计 ≠ 审批额 → 驳回；逐项明细加总须自洽；若前两项自洽但大写金额不符，属供应商模板笔误，**提示但不直接判驳**。
3. **修理厂信息提取**：识别报价单抬头与公章；手写「维修清单卡」无抬头/无公章时不直接判驳，但在汇总单中明确标注提醒。
4. **合同合规与 10 维异常/套现风控分析**：调用 `audit check-plate`、`audit check-risk` 与 `contract check-quote`，自动执行 **R01~R10（跨车型错配、科目夹带、同部件超频换件、临界拆单、黑箱项目、价格离群、7日重复/14日连修、高价厂集中/残值倒挂、合同工时单价/工时定额/禁收外协费、配件超合同固定价或京东/途虎/开思网购基准价）** 以及 **E01 抢修重载工况豁免**，直接向非专业审核员输出量化风险分、建议核减金额与白话核查追问话术。
5. **汇总交 `admin` 裁决（Human-in-the-Loop）**：必须等待用户拍板后再执行办结或驳回。

## 标准执行流程（模拟 OA 默认模式，零内网依赖）

> **Windows 提示**：若仓库内存在 `.venv`，请使用 `.venv\Scripts\python.exe -m vehicle_mgmt ...`。

```bash
# 1. 扫描待审核待办（包含 user 角色刚刚新发起的单据）
python -m vehicle_mgmt audit scan

# 2. 拉取单条待办详情与报价单附件至 runtime/pending-audit/
python -m vehicle_mgmt audit fetch <审批编号>

# 3. 使用模型原生多模态能力读取已下载的报价单图片，执行三项金额校验与修理厂识别

# 4. 三轨制核对车辆台账 + 8 维确定性异常/套现风控评估（输出风险红绿灯、证据链与白话追问话术）
python -m vehicle_mgmt audit check-plate <车牌>
python -m vehicle_mgmt audit check-risk --plate <车牌> --repair-type "<科目>" --cost <金额> --items "<明细>" --vendor "<修理厂>"

# 5. 汇总五要素给 admin 拍板，按裁决执行：
#    5a) 通过：办结 + 幂等入库（刷新本地 HTML 工作台即可实时看到！）
python -m vehicle_mgmt audit approve <审批编号> --comment "已审核。台账与报价单核验一致，呈领导审批。"
python -m vehicle_mgmt audit import-record <审批编号>

#    5b) 驳回：退回起草人（未通过单据绝不入库）
python -m vehicle_mgmt audit reject <审批编号> --comment "<具体驳回理由>，请重新核验。"
```

> 若后续对接企业自建审批系统，可在 `.env` 中配置 `VM_OA_MODE=rest`、`VM_OA_API_URL` 与 `VM_OA_API_TOKEN`，以标准 REST 协议无缝切换。
