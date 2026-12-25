# 2.5a Q8-A 真实旧库副本三向验证报告

- 生成时间（UTC）：2026-12-25T07:24:09.742478+00:00
- 原件：`output/project.sqlite`（sha256 `57005a9906e52374…`，35422208 字节）
- 原件未被改动：**是**（副本上执行全部操作）
- 情景：`LOK_223` / `LOK_223_Baseline`；哈希口径版本：`p33-input-v2`
- 结论：**通过**

## ① 升级（只增 11 张新表）

- 基线表数 39 → 升级后 50
- 新增表（11）：assets_constraints, facility_capacity_tiers, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 既有表差异：无（DDL / 列 / 行数 / 内容摘要全等）
- 新表列清单 = `id + scenario_pk + 规范字段模型字段`：全部一致

## 情景级读写往返与哈希覆盖

- `site_facility_options` 写入 1 行、`no_business_rules` 写入 1 行，均读回一致
- 写入新表后输入快照哈希变化：**是**（`6704a734fb7f…` → `6763d49c6d32…`）
- 清空新表后哈希回到写入前：**是**
- 门禁（新表有行时）：`NOT_CONFIRMED` / 409，来自新表的问题 0 条

## ② 回滚（DROP 11 张新表）

- 与升级前基线对比：无差异（逐表 DDL / 行数 / 内容摘要全等）
- 表数：39；既有读取链路可用：是

## ③ 重建（再次升级，幂等）

- 补回新表（11）：assets_constraints, facility_capacity_tiers, no_business_rules, no_carbon_factors, no_outage_windows, no_piecewise_rates, no_planning_buckets, no_revenue_rates, no_safety_stock_targets, no_tariffs, site_facility_options
- 既有表差异：无
- 新表为空：是
- 门禁（重建后）：`NOT_CONFIRMED` / 409，ERROR 0 条，来自新表的问题 0 条
