# Phase 4 / 4.2-3 Q8-A 真实旧库副本三向验证报告（台账全类型：新增两张独立表）

- 生成时间（UTC）：2026-12-26T11:27:54.996574+00:00
- 原件：`output/project.sqlite`（sha256 `57005a9906e52374…`，35422208 字节）
- 原件未被改动：**是**（全部操作在临时副本上执行）
- 假设集哈希版本：`p423-assumption-v2`
- 结论：**通过**

## ① 升级（只增新表，既有表零变化）

- 基线表数 39 → 升级后 59
- 4.2-3 新增表（2）：business_assumption_site_states, business_assumption_run_params
- 4.1-2 既有台账表同批补齐（4）：business_assumption_sets, business_assumptions, aop_targets, assumption_set_confirmations
- 同批幂等补齐的其他 ORM 表（14）：assets_constraints, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 既有表差异（DDL / 列 / 索引 / 行数 / 内容摘要）：无（全等）

## 读写往返、确认门禁与库内编译（无绕过）

- 写入：{'project_id': 'P_Q8A', 'scenario_id': 'BASE', 'assumption_set_id': 'AS_Q8A', 'assumptions': 2, 'aop_targets': 2, 'site_states': 1, 'run_params': 1}
- 读回五表：['aop_targets', 'business_assumption_run_params', 'business_assumption_sets', 'business_assumption_site_states', 'business_assumptions']
- 未确认：{'reason_code': 'NOT_CONFIRMED', 'status_code': 409}；确认：{'reason_code': 'OK', 'status_code': 200, 'version_hash': 'd00063b12f7aaceda1de347613394055f1cd75aeea9ab471c9bddcfbc52c26a0'}
- 确认后评估：{'reason_code': 'OK', 'status_code': 200}；确认后修改：{'reason_code': 'DATA_CHANGED', 'status_code': 409}
- 库内五表编译 overlay：{'demand_multiplier': 1.1, 'tariff_multiplier': 1.05, 'candidate_site_states': {'PLT_NORTH': 'EXCLUDE'}, 'initially_open': {'PLT_NORTH': False}}
- 库内五表编译 config：{'wacc_annual_rate': 0.08, 'objective_mode': 'MAX_PROFIT'}（留痕 6 条）
- 写入后既有表差异：无（全等）

## ② 回滚（DROP 本次升级新增的全部表）

- 已 DROP（20）：aop_targets, assets_constraints, assumption_set_confirmations, business_assumption_run_params, business_assumption_sets, business_assumption_site_states, business_assumptions, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 与升级前基线对比：无差异（含索引，逐表全等）

## ③ 重建（再次升级，幂等）

- 补回新表（20）：aop_targets, assets_constraints, assumption_set_confirmations, business_assumption_run_params, business_assumption_sets, business_assumption_site_states, business_assumptions, facility_capacity_tiers, headless_batch_items, headless_batches, headless_jobs, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 既有表差异：无
- 新表为空：是
