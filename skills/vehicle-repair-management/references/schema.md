# 车辆维修数据库 Schema（`data/repair/vehicles.db`）

数据库默认路径：`data/repair/vehicles.db`（内置 100% 脱敏仿真数据，可通过 `python -m vehicle_mgmt demo seed` 一键重建；生产环境可通过 `VM_REPAIR_DB` 指向真实库）。
权威 DDL 定义位于 `src/vehicle_mgmt/repair/schema.py`。

## 表结构

- **`vehicles`**（车辆主表）：`id` / `plate` UNIQUE / `plate_raw` / `vehicle_type`（汽车/摩托车/电动车） / `brand_model` / `purchase_date` / `dept` / `team` / `owner` / `phone` / `parking` / `status`（在用/已报废） / `source_sheet` / `updated_at` / `usage_note`（人工工况标签，如抢修车重载高损耗例外）。
- **`repair_records`**（维修记录表）：`id` / `approval_no` UNIQUE（幂等键） / `vehicle_id` FK / `plate_raw` / `match_method`（`exact`/`normalized`/`alias`/`manual`/`non_vehicle`/`pending`） / `sender` / `repair_type` / `is_major` / `items` / `cost` / `cost_by_company` / `remark` / `draft_time` / `drafter` / `create_dept` / `doc_url`（默认指向本地模拟 OA `/doc/<approval_no>`） / `extra_fields`（未知列与规范化留痕 JSON） / `import_batch` / `imported_at`。
- **`plate_alias`**（车牌三轨别名表）：`alias` PK → `vehicle_id` FK。
- **`extraction_log`**（提取批次日志与水位线）。
- **`match_review`**（待人工裁决车牌表，未命中车牌只写 `suggestion` 不自动挂接）。

## 仿真数据基线（`demo seed` 默认规模）

- `vehicles`：**80 辆**（汽车 30 辆 [含 4 辆抢修车 `usage_note` + 4 辆已报废] / 摩托车 30 辆 / 电动车 20 辆）
- `repair_records`：**183 条**（2024-07 ~ 2026-12，预埋 4.29× 预估背离、8 天短期连修、7 天同车同额重复单与 2 条 `non_vehicle` 非车辆记录）
- `mock_oa.db`：含全部历史已办结单据 + **5 条待审核经典教学待办**（`CLWXWB2026000901` ~ `000905`）+ 1 张 `user` 演示报价单图片
