# Phase 4 / 4.1-2 Q8-A 真实旧库副本三向验证报告（商业假设台账 + AOP 目标）

- 生成时间（UTC）：2026-12-26T04:10:32.142306+00:00
- 原件：`output/project.sqlite`（sha256 `57005a9906e52374…`，35422208 字节）
- 原件未被改动：**是**（全部操作在临时副本上执行）
- 结论：**通过**

## ① 升级（只增新表，既有表零变化）

- 基线表数 39 → 升级后 57
- 4.1-2 新表（4）：business_assumption_sets, business_assumptions, aop_targets, assumption_set_confirmations
- 同批幂等补齐的既有 ORM 表（14）：assets_constraints, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 既有表差异（DDL / 列 / 索引 / 行数 / 内容摘要）：无（全等）

## 读写往返与确认门禁（无绕过）

- 写入：{'project_id': 'P_Q8A', 'scenario_id': 'BASE', 'assumption_set_id': 'AS_Q8A', 'assumptions': 1, 'aop_targets': 2}
- 未确认：{'reason_code': 'NOT_CONFIRMED', 'status_code': 409}；确认：{'reason_code': 'OK', 'status_code': 200, 'version_hash': '43691d0e4081aa62d5366354a7f83c42cd95c463b9a80dd370ab00663d1439c6'}
- 确认后评估：{'reason_code': 'OK', 'status_code': 200}；确认后修改：{'reason_code': 'DATA_CHANGED', 'status_code': 409}
- 写入后既有表差异：无（全等）

## ② 回滚（DROP 本次升级新增的全部表）

- 已 DROP（18）：aop_targets, assets_constraints, assumption_set_confirmations, business_assumption_sets, business_assumptions, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 与升级前基线对比：无差异（含索引，逐表全等）

## ③ 重建（再次升级，幂等）

- 补回新表（18）：aop_targets, assets_constraints, assumption_set_confirmations, business_assumption_sets, business_assumptions, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 既有表差异：无
- 新表为空：是
