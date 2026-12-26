# Phase 3 / 3.1 Q8-A 真实旧库副本三向验证报告（headless 新表）

- 生成时间（UTC）：2026-12-26T00:37:36.564732+00:00
- 原件：`output/project.sqlite`（sha256 `57005a9906e52374…`，35422208 字节）
- 原件未被改动：**是**（全部操作在临时副本上执行）
- 结论：**通过**

## ① 升级（只增新表，既有表零变化）

- 基线表数 39 → 升级后 53
- headless 新表（3）：headless_jobs, headless_batches, headless_batch_items
- 同批幂等补齐的既有 ORM 表（11）：assets_constraints, facility_capacity_tiers, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
  - 说明：本旧库副本尚未升级到 2.5a 的 NO-L2/L3 规范表，create_all 按既有行为幂等补齐；这些表与 headless 新表一样都是「只增新表」，不改动任何既有表列。
- 既有表差异（DDL / 列 / 索引 / 行数 / 内容摘要）：无（全等）
- `idempotency_key` 唯一索引：`sqlite_autoindex_headless_jobs_2`

## 新表读写往返与幂等

- 首次提交新建任务：True；相同幂等键重复提交新建：False（返回 `JOB_Q8A_1`）
- 状态改写 → `RUNNING` / pid `4321`；读回 `RUNNING`
- 残留任务清扫命中 1 行 → `FAILED` / `PROCESS_INTERRUPTED`

## ② 回滚（DROP 本次升级新增的全部表）

- 已 DROP（14）：assets_constraints, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 与升级前基线对比：无差异（含索引，逐表全等）
- 表数：39；既有读取链路可用：是

## ③ 重建（再次升级，幂等）

- 补回新表（14）：assets_constraints, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 既有表差异：无
- 新表为空：是
