# Phase 4 切片 4.1-1 验收记录：`engine/no/postprocess/financial_gap.py` 无状态纯计算

> **状态**：首轮实现 → 用户源码复核提出 3 处实质口径与门禁缺陷 → **本轮已在工作树修复并补齐回归测试、全部复跑通过**，停在 **4.1-1 复验点**——代码**未提交、未推送**，未启动 4.1-2。
> **分支**：`feat/phase4-executive-assumptions`（自 `main@07a2d83`；4.0 设计基线提交 `6eb705a`，未推送）。
> **日期**：2026-12-26

## 1. 范围与边界

- **新增（仅两个文件，均为新增，未改任何既有代码）**
  - `engine/no/postprocess/financial_gap.py`
  - `tests/test_financial_gap.py`
- **边界（实测核验）**：零 DDL（未建表、未改库）；未改 `engine/no/kernel.py`（仍 250 行）；未改 `NoRunConfig` / `NoModelInput` 字段结构与 `fingerprint()`；未改 `engine/no/postprocess/__init__.py` 导出面（与 `path_reconstructor` 一致，按模块路径直接引用）；**不改写任何输入对象**（`NoPlanResult.kpi_publishable` / `kpi_gate_reason` 与输入表均只读，单测已断言）。

## 2. 实现要点

- **口径**：`shortfall > 0` 统一表示未达标；收入 / 毛利 / OTIF 越高越好（`目标 − 实际`），库存资金占用越低越好（`实际 − 目标上限`）；OTIF 实际值取 **DES `otif_band` P10**（交付风险下界），不以 NO `service_level` 顶替。
- **经营状态**：`ON_TRACK` / `AT_RISK` / `GAP_EXCEEDED`（阈值 `on_track_tolerance=0.0` / `at_risk_tolerance=0.05`，相对目标比例，显式可配；目标为 0 时按绝对缺口并区分方向）；无任何已判定指标时为 `UNKNOWN`。
- **瀑布**：仅对**毛利缺口**做可加分解（收入效应 = Δ收入 × 实际毛利率；毛利率效应 = 目标收入 × Δ毛利率；恒等式成立，浮点残差 > 1e-6 时显式保留残差段）；库存资金占用差额与 OTIF 下界差额标记 `additive=False`，**不参与金额求和**；AOP 未给目标销量，收入效应不拆量/价并在 `note` 中说明。
- **门禁分离（拍板 2）**：经营缺口**绝不**纳入 `kpi_publishable`；仅口径残缺时输出独立字段 `gap_publishable=false` + 中文 `gap_gate_reason`；**只有设了目标的指标**命中残缺才阻断。
- **方案来源不写死（拍板 3）**：`evaluate_financial_gap(target, plans, ...)` 接收任意 1..N 套 `PlanFinancials`（可选附 DES 摘要），基线用 `baseline_plan_id` 指定，输出利润 / 资金占用 / OTIF P10 的基线差额与确定性规则生成的行动建议（非 AI）。
- **适配器**：`plan_financials_from_no_result(result, *, plan_id, label, reconstruction, des_summary, unit_values=None)` 从 `revenue` / `working_capital`（或 `inventory` + `unit_values`）表与 `path_detail` 成本列、`otif_band` / `ttr_band` 构造口径。
- **假设集确认标注（拍板 5）**：`assumption_set_confirmed` 为显式入参，默认 `false` 并在报告 `notes` 中留痕「无状态沙盘试算，未经过假设集版本确认门禁」。

## 3. 源码复核 3 处缺陷与本轮修复

### 3.1 缺陷 ①：多期库存资金占用重复累加（存量被当作流量求和）

- **修复前**：`working_capital` 表按 `(site_id, sku_id, period)` 逐期展开，资金占用额直接全表 `sum`，3 期持平库存会被记成 3 倍。
- **修复后**：先按 `period` 汇总每期全网库存资金占用（`ending_qty × unit_value_cny`），再走 `_time_weighted_occupancy`——有 `period_days` 且全为正时做**时间加权平均**，缺该列（或非数值）时按**期间数求均值**；`working_capital_cost_cny` 仍为**全期合计**（流量），并在 `notes` 追加中文口径说明。
- **新增可选入参** `unit_values: Mapping[str, float] | None = None`：`wacc=0`（无 `working_capital` 表）但存在 `inventory` 表且传入 `unit_values` 时，按期间均值口径计算库存资金占用（`_occupancy_from_inventory`）；`unit_values` 非数值/非有限判残缺、未覆盖全部 SKU 判残缺并列出缺失 SKU；**不传 `unit_values` 时保持原残缺判定不变**（未改 IR 与模块）。
- **新增单测**：`test_multi_period_occupancy_is_stock_not_flow`（3 期持平：占用额 = 单期值、显式断言 ≠ 3 倍、成本 = 3 期合计）、`test_occupancy_is_time_weighted_by_period_days`（30/60 天不等长：加权 1000 ≠ 期间均值 900）、`test_occupancy_falls_back_to_period_mean_without_period_days`、`test_inventory_unit_values_fallback_when_wacc_zero`、`test_inventory_fallback_requires_full_unit_value_coverage`、`test_inventory_without_unit_values_keeps_caliber_gap`。

### 3.2 缺陷 ②：方案毛利未扣减网络成本（多方案对比失真）

- **修复前**：直接取 NO `revenue` 表的 `gross_profit_cny`（仅「售价 − 标准单位成本」，不含运费 / 关税 / 仓储 / 开办固定费 / 生产委外等网络成本），同交付量、异网络成本的方案利润差额恒为 0。
- **修复后**：按真实全网经营利润核算 `gross_profit_cny = revenue_cny − total_network_cost_cny`；`total_network_cost_cny` 从 `result.cost_breakdown` 汇总**全部成本科目**，并显式剔除 `tariffs_and_finance.REVENUE_LABEL`（「收入」）负收入项以避免双算——**MIN_COST 与 MAX_PROFIT 均适用**；`cost_breakdown` 为空且传入非空 `reconstruction` 时取 `path_detail["profit_cny"].sum()`；两者皆无则标**毛利口径残缺**，**不退回标准单位价差**；成功路径在 `notes` 注明口径。
- **新增单测**：`test_gross_profit_deducts_network_costs`（参数化 MIN_COST / MAX_PROFIT，两套同收入、异运费 / 关税方案：毛利 850 / 620，`profit_delta_vs_baseline_cny = -230`，且不取标准价差 400）、`test_gross_profit_caliber_gap_when_no_cost_source`（两者皆无 → 残缺并阻断发布）。

### 3.3 缺陷 ③：`actual` 非 None 时 `caliber_gaps` 被门禁忽略

- **修复前**：门禁仅在「指标缺实际值」时才检查 `caliber_gaps`，`actual` 为 `0.0` 或部分正值时会漏放口径残缺。
- **修复后**：只要某指标**设了 AOP 目标**，命中 `plan.caliber_gaps.get(metric)` 非空**或** `gap.actual is None` **任一条件**，一律写入 `gap_gate_reason` 并置 `gap_publishable=False`（口径残缺优先于「有值」）；`kpi_publishable` 保持原值、**不被改写**。
- **新增单测**：`test_caliber_gap_blocks_even_when_actual_present`（参数化 `actual=0.0` / `500.0` + 非空 `caliber_gaps[METRIC_REVENUE]` → 阻断，且 `kpi_publishable is True`）、`test_adapter_caliber_gap_blocks_even_with_non_empty_revenue`（`revenue` 表非空、`actual=1000.0`，但 `reconstruction.notes` 报「收入单价」残缺 → 阻断，`kpi_publishable` 不变）。

## 4. 实测结果（真实执行，复审修复后复跑）

| 项 | 命令 | 结果 | 日志 |
| --- | --- | --- | --- |
| 新增单测 | `python -m pytest tests/test_financial_gap.py -o addopts="" -q` | **34 passed / 0 failed / 2.26 s** | `financial-gap-pytest.log` |
| 核心回归（4 文件） | `python -m pytest tests/test_no_postprocess_kpi_gate.py tests/test_no_path_reconstructor_direct_supply.py tests/test_no_assumptions_refresh.py tests/test_engine_decoupling.py -o addopts="" -q` | **25 passed / 0 failed / 5.81 s** | `regression-core.log` |
| NO-L2 / L3 回归 | `python -m pytest tests/test_no_l3_engine.py tests/test_no_l2_kernel.py -o addopts="" -q` | **48 passed / 0 failed / 2.22 s** | `regression-no-l2-l3.log` |
| 静态检查 | `python -m ruff check .` | **All checks passed!** | `ruff-check.txt` |

环境：`C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，`PYTHONPATH=C:\AI\Anylo`，pytest 加 `-o addopts=""`。

## 5. 红线核验（真实执行）

- `engine/no/kernel.py`：**250 行**（红线 < 400，未改动）。
- `output/project.sqlite`：sha256 `57005a9906e52374f50d37458dd9382b3cf1693638fcfb1c2910c604fa633bf4`，**35,422,208 字节，未变**。
- 零 DDL：未建表、未改既有表列；`git status --porcelain` 仅显示 ` M docs/implementation-plan.md`、`?? docs/evidence/phase4/`、`?? engine/no/postprocess/financial_gap.py`、`?? tests/test_financial_gap.py`。
- 零案例硬编码：`tests/test_engine_decoupling.py` 通过；新单测不依赖任何案例包。
- 未改 `NoRunConfig` / IR 字段结构与 `fingerprint()`，L0 基线指纹口径不受影响（本切片不产生任何求解输入变化）。

## 6. 如实披露

- **首轮 1 项新单测失败，根因是测试期望写反方向**（`test_zero_target_uses_absolute_rule`）：目标为 0 时收入属「越高越好」，实际大于目标应记 `ON_TRACK`；实现方向语义正确，已按方向语义改写**本切片新增的这条测试**（未触碰任何既有断言，非静默修改）。
- **本轮按新口径调整了 2 条本切片新增测试的断言**（非既有断言）：`test_adapter_reads_tables_and_des_bands_without_mutation` 的毛利期望由标准价差 `400.0` 改为全路径还原口径 `370.0`（`cost_breakdown` 为空 → 取 `path_detail["profit_cny"]` 合计）；`test_adapter_flags_empty_revenue_table_and_reconstruction_note` 的 `notes` 由全等断言改为包含性断言（新口径会追加营运资金 / 毛利口径说明）。
- **未重跑 17 分钟全仓回归**：本切片仅新增独立模块与新单测，未修改任何既有代码路径；已按受影响面跑核心回归（25 项）+ NO-L2/L3 回归（48 项）+ `ruff check .`。
- **未验证项**：4.1-2 的入库（Q8-A 新表 + 旧库三向验证）、原料价格变体字段、Headless / CLI / SDK / MCP 暴露、4.2 / 4.3 / 4.4 全部未开始；本切片不含前端。

## 7. 停步点

停在 **4.1-1 复验点**：代码**未提交、未推送**，未启动 4.1-2，等待确认后再决定是否提交。
