# NO-First Phase 4 设计规格：高管商业假设层 + AOP 财务缺口 + GFA→NO→DES 全链路闭环（v0.2 设计基线）

> **文档状态**：v0.2 —— 已按 2026-12-26 五项拍板修订，作为 **4.0 设计基线**提交到分支 `feat/phase4-executive-assumptions`（自 `main@07a2d83`，**暂不推送**）。
> **命名说明**：`docs/phase4-design.md` 是**已归档的旧「阶段 4」（M4.1–M4.4 本地 Web 分析工作台）**，与 NO-First Phase 4 无关，本文件另起名、不覆盖归档件。
> **依据**：`docs/no-first-architecture-v2.md` §5.1 / §5.2 / §5.3 / §6（Phase 4 行）与 §7 全局红线。
> **基线**：`main = origin/main = 07a2d83`（标签 `milestone/phase3-headless-complete`），Phase 3 全部收口。
> **勘查方式**：只读（`Glob` / `Grep` / `Read`），下列「现状」均标注可复核的文件位置。

---

## 1. 目标与验收（引自架构 §6 Phase 4 行）

- **核心目标**：补齐商业决策语言与 GFA→NO→DES 零建模闭环。
- **关键交付物**：① 商业假设台账与 AOP 缺口瀑布图 + 3 方案权衡卡；② GFA 候选点 → NO 优化 → DES 一键压测（OTIF 置信带 / TTR）→ AI 分权质询端到端贯通。
- **独立验收门槛**：业务用户**无需手改底层 CSV/YAML** 即可完成「改假设 → 对比 AOP 缺口 → 一键压测候选方案 → 输出带风险下界与门禁状态的决策简报」。

---

## 2. 现状勘查结论（已复核）

| 能力 | 已有底座（可复用） | 缺口 |
| --- | --- | --- |
| **商业假设台账** | 无任何实现；Headless 已有变体旋钮 `engine/headless/inputs.py:51 VARIANT_FIELDS`（`variant_id` / `label` / `demand_multiplier` / `period_demand_multipliers` / `tariff_multiplier` / `candidate_site_states` / `initially_open`）与 `apply_variant_overlay`（L348，底表缺失即 **fail-closed**） | 台账实体、录入校验、与 `ScenarioOverlay` 的映射均缺；**原料价格波动、库存资金成本 WACC、新厂/新仓投产延期**三类假设无对应旋钮（原料价格按拍板 1 纳入，见 ADR-P4-01） |
| **AOP 缺口瀑布 + 3 方案权衡卡** | `engine/no/postprocess/` 已有 `kpi_gate.py`、`path_reconstructor.py`；**`financial_gap.py` 缺失**（架构 §3.2 已规划）。财务口径数据源已具备：NO-L3 `engine/no/modules/tariffs_and_finance.py` 收入明细（`revenue` 表：`revenue_cny` / `gross_profit_cny`，**仅在 IR 登记收入单价时产出**）与营运资金明细（`working_capital` 表：`ending_qty` × `unit_value_cny` → `working_capital_cost_cny`，**仅在 `wacc_annual_rate > 0` 时产出**）、`path_reconstructor.py` 全路径 4 视图（`revenue_cny` / `profit_cny`）、3.3 DES `otif_band` / `ttr_band` | 缺口计算、瀑布分解、权衡卡与 AOP 目标录入全缺 |
| **GFA → NO** | `engine/no/gfa_bridge.py` **已存在**（`gfa_result_to_no_l2_inputs` / `apply_gfa_inputs_to_bundle`，单测 `tests/test_no_l2_kernel.py`）；站点三态 `FACILITY_INCLUSION_TYPES`（INCLUDE / CONSIDER / EXCLUDE）与 `site_facility_options` 已在 `engine/schema_registry.py` 登记；NO-L2 `facility_open_close` 可用 | **无任何 API / Headless / UI 入口调用该桥接**（全仓引用仅 `gfa_bridge.py` 自身与 `tests/test_no_l2_kernel.py`）；已知硬约束——桥接**不生成车道**（避免臆造距离与费率） |
| **NO → DES 一键压测** | 3.3 已交付 `POST /api/v1/headless/des/stress-test`（OTIF P10/P50/P90 + TTR + `run_manifest.json`） | **DES 不消费 NO 方案**：`engine/des/compiler.py:212 compile_case_to_des_network` 把 `bundle.sites` 全量编入网络，**不识别 `site_facility_options.inclusion_type` / 开闭决策** → NO 选出的「不开/关闭」站点在 DES 中仍可用，必须显式桥接且 fail-closed |
| **AI 分权质询 + 决策简报** | `engine/ai_governance/`（四分权代理、前提证伪、强制质询清单）+ `web/api/routers/governance.py`（`/review`、`/reviews`、`/reviews/{id}`、`/reviews/{id}/signoff`）；`web/api/routers/reports.py` 已有 `POST /api/reports/export`（HTML 简报 + Excel 核对包） | 未接商业假设台账 / AOP 缺口 / DES 置信带；简报**未含缺口瀑布、风险下界（OTIF P10）与 `kpi_publishable` / `kpi_gate_reason` / `gap_publishable` 门禁状态** |
| **运行后发布门禁** | `engine/no/postprocess/kpi_gate.py::evaluate_no_kpi_gate` 已实现 5 判据：求解状态非最优、**MIP Gap 超阈值（`mip_gap > max_mip_gap` 已实现，即架构 §5.3 所述「Gap 超阈值」）**、松弛被触发、无供给信息原料、有效产能振荡 | 无「AOP 经营缺口」判据——按拍板 2 **不新增**（经营缺口是业务事实，不是计算失效，见 ADR-P4-05） |

> **勘误记录（v0.1 → v0.2）**：v0.1 第 2 节末行误述「架构 §5.3 所述『Gap 超阈值』判据未实现」。经复核，`evaluate_no_kpi_gate` **已实现** `mip_gap > max_mip_gap` 判据；v0.1 混淆了「MIP Gap 判据」与「AOP 经营缺口判据」。本行已更正。

**已复核的关键约束（设计必须遵守）**

1. **指纹红线**：`engine/no/contracts.py:116 NoRunConfig.fingerprint()` 对 `solution_pool_size == 1` / `objective_mode == "MIN_COST"` / `wacc_annual_rate == 0.0` 采取「默认值即从载荷剔除」。Phase 4 **不改 `NoRunConfig`、不改 `NoModelInput` IR 字段结构**；任何数据层覆盖只在输入侧生效，无覆盖时基线指纹 `51e238a9…` 必须逐字节不变。
2. **零破坏持久化（红线 2 / Q8-A）**：新增实体一律新增独立表，不改既有表列，须在旧库副本完成升级 / 回滚 / 重建三向验证。
3. **单一规则真相源（红线 1）**：新字段与校验先登记 `engine/schema_registry.py`，由 `engine/validation_service.py` 统一执行；前端与无状态接口不得另写第二套校验。
4. **禁止静默退化（红线 4）**：GraphHopper 不可达、车道缺失、站点未开、口径残缺一律显式 fail-closed 或留痕。
5. **零案例硬编码（红线 3）**：`tests/test_engine_decoupling.py` 必须保持通过。

---

## 3. 拍板结论（2026-12-26）

| # | 议题 | 结论 |
| --- | --- | --- |
| 1 | 原料价格波动 | **本轮纳入建模，不跳过**：走数据层内存覆盖（`BundleView` / `apply_variant_overlay`），缩放 `supply_edges.unit_cost_cny` 与 `supplier_catalog.unit_cost_cny`，支持**全局或按物料（`raw_sku_id`）乘子**；**不改** `NoModelInput` IR 字段结构与 `NoRunConfig`；未传或乘子 = 1.0 时零变更、基线指纹 `51e238a9…` 逐字节不变；采购底表缺失 **fail-closed** |
| 2 | AOP 缺口与发布门禁 | **经营缺口不纳入 `kpi_publishable`**（业务事实 ≠ 计算失效），改由 `financial_gap` 输出独立经营状态（`ON_TRACK` / `AT_RISK` / `GAP_EXCEEDED`）；**仅**财务口径残缺（如产品未配售价导致收入归零）时输出 `gap_publishable = false` + 中文 `gap_gate_reason`，**绝不静默改变既有 `NoPlanResult.kpi_publishable`** |
| 3 | 3 套备选方案来源 | 计算层抽象为**接收任意 1..N 套已解 NO 方案**（可选附 DES 压测结果），**不写死来源**；编排层同时支持两类来源且**均不改 NO 内核**：① L2/L3 结构备选（复用既有 `solution_pool_size` K ≤ 3）；② L0–L3 通用的三向经营权衡变体（利润优先 / 现金流优先 / 交付韧性优先，复用既有批跑机制，避免纯 LP 场景解池只有 1 套解） |
| 4 | 前端范围 | 本轮依次落地 **4.1-1 → 4.1-2 → 4.2-1 → 4.2-2 → 4.3**（后端 + Headless / CLI / SDK / MCP + 简报导出）；**4.4 前端「决策总览与方案对比」单列为 Phase 4 最后切片**；4.3 完成后如实标注「待 4.4 闭环」，不提前宣称前端验收完成 |
| 5 | 假设台账版本与确认 | **有状态正式批跑与正式简报**需要「假设集版本哈希 + 确认记录」（Q8-A 新增独立表，沿用 `scenario_confirmations` 的 `409 NOT_CONFIRMED` / `DATA_CHANGED` 硬阻断、**无绕过开关**）；**无状态沙盘试算**走零 `ERROR` 校验即可，但输出中显式标注 `assumption_set_confirmed = false` |
| 6 | 分支与节奏 | 自 `main@07a2d83` 创建 `feat/phase4-executive-assumptions`；4.0 设计基线提交到该分支（**暂不推送**）；随后进入 4.1-1，完成单测 / 相关回归 / `ruff check` / 证据落盘后**停在 4.1-1 验收点**（未获确认不提交、不推送） |

**环境补充**：本机 `anylo-graphhopper` 路网容器已恢复运行并迁回主仓库 `infra/graphhopper`，供 4.2-1 实测使用。

---

## 4. 关键设计决策（ADR）

### ADR-P4-01 假设台账 → 计算的通道（不新造求解口径、不改 IR / Config 结构）
| 假设类型 | 通道 | 现状 / 落地方式 |
| --- | --- | --- |
| 区域需求增减 | 数据层 overlay | 复用既有 `demand_multiplier` / `period_demand_multipliers`（作用于 `demand_orders.order_qty`） |
| 关税税率 | 数据层 overlay | 复用既有 `tariff_multiplier`（作用于 `no_tariffs.ad_valorem` / `fixed_per_unit`） |
| 新厂/新仓投产延期、候选站点取舍 | 数据层 overlay | 复用既有 `candidate_site_states` / `initially_open`（upsert 到 `site_facility_options`） |
| **原料价格波动** | **数据层 overlay（新增变体字段，4.1-2 落地）** | 新增全局乘子 + 按 `raw_sku_id` 乘子，缩放 `supply_edges.unit_cost_cny`（`engine/contracts.py:268`）与 `supplier_catalog.unit_cost_cny`（`engine/contracts.py:682` 必填列）；**未传或乘子 = 1.0 → 零变更**；两张采购底表缺失或目标物料不在表内 → **fail-closed**（沿用 `apply_variant_overlay` 既有口径，不静默空转）；**不改 IR 字段结构、不改 `NoRunConfig`** |
| 库存资金成本 WACC | config 旋钮 | 复用既有 `NoRunConfig.wacc_annual_rate`（L3 已实现；默认 0 不入指纹；> 0 才产出 `working_capital` 明细） |
| 目标模式（成本 vs 利润） | config 旋钮 | 复用既有 `objective_mode`（`MIN_COST` / `MAX_PROFIT`） |

### ADR-P4-02 AOP 四项口径的数据来源（占用额与成本分离）
- **收入 / 毛利**：NO-L3 `revenue` 明细（`revenue_cny` / `gross_profit_cny`）+ `path_reconstructor` 的 `product_profitability` / `destination_profitability`（`revenue_cny` / `profit_cny`）。
- **营运资金**：**占用额** = Σ `ending_qty × unit_value_cny`；**成本** = 现有 `working_capital_cost_cny`（占用额 × WACC × 期间天数 / `holding_day_count_basis`）。两者在简报中**分列**，不混用。**口径前提**：`working_capital` 表仅在 `wacc_annual_rate > 0` 时产出——目标设了营运资金但表缺失 → 口径残缺（见 ADR-P4-05）。
- **OTIF**：以 **DES `otif_band`（P10 / P50 / P90）** 为准；NO 侧 `service_level` 仅作代理指标，且必须在简报中标注「NO 满足率 ≠ OTIF」。
- **收入为 0 的情形**：`revenue` 表缺失或 `path_reconstructor` 留痕「IR 未登记收入单价：收入与毛利按 0 归因」→ 视为**财务口径残缺**，阻断 AOP 缺口发布，不得把 0 收入当作真实缺口。

### ADR-P4-03 缺口瀑布与权衡卡（计算层与来源解耦）
- **计算层**（`financial_gap.py`）：接收**任意 1..N 套已解 NO 方案**（每套可选附 DES 压测摘要），**不写死方案来源**；输出每套方案的缺口分解 + 权衡卡 + 横向对比。
- **瀑布分解（可追溯、恒等式成立）**：毛利缺口 = **收入效应**（Δ收入 × 实际毛利率）+ **毛利率效应**（目标收入 × Δ毛利率）；营运资金占用差额单列；OTIF 为**非可加项**（`additive = False`，不参与金额求和）。AOP 未给目标销量，故收入效应**不再拆量/价**，在 `basis` / `note` 中显式说明。
- **编排层**（后续切片，均不改 NO 内核）：① L2/L3 结构备选 = 复用既有 `solution_pool_size`（No-Good Cut，K ≤ 3）；② L0–L3 通用三向经营权衡变体 = 利润优先 / 现金流优先 / 交付韧性优先，复用既有批跑机制（避免纯 LP 场景解池只有 1 套解）。
- **权衡卡并列呈现**：利润变化、库存现金占用、交付风险下界（OTIF P10）、行动建议（**确定性规则生成，非 AI**）+ `kpi_publishable` / `kpi_gate_reason` / `gap_publishable` / `gap_gate_reason`。

### ADR-P4-04 NO → DES 桥接（fail-closed）
- NO 方案落成**显式 overlay**：站点开闭（按 `site_facility_options.inclusion_type` 与 NO 开闭决策）+ 产能/班次口径（如适用）。
- DES 编译前按 overlay 过滤站点：**未开 / EXCLUDE 站点一律剔除并留痕**（禁止静默保留为可用）；剔除后若网络不连通或需求不可达，显式 fail-closed。
- **不生成车道、不臆造距离与费率**（沿用 `gfa_bridge.py` 既有硬约束）；车道缺失时显式报错并给出待补清单。

### ADR-P4-05 门禁与经营状态分离（本轮不扩 `kpi_publishable` 判据）
- **经营缺口**（未达 AOP 目标）= 业务事实，**绝不**作为 `kpi_publishable` 阻断项；由 `financial_gap` 输出**经营状态**：`ON_TRACK` / `AT_RISK` / `GAP_EXCEEDED`（阈值显式可配、方向感知：收入/毛利/OTIF 越高越好，营运资金占用越低越好）。
- **口径残缺**（收入单价缺失、营运资金明细缺失、设了 OTIF 目标但未提供 DES 结果等）→ 输出**独立字段** `gap_publishable = false` + 中文 `gap_gate_reason`；**不触碰、不改写** `NoPlanResult.kpi_publishable` 与 `kpi_gate_reason`（`financial_gap` 为纯函数，只读结果表）。
- 现有 `evaluate_no_kpi_gate` 判据保持不变；`mip_gap > max_mip_gap` 已实现，无需新增。

### ADR-P4-06 持久化与假设集确认（Q8-A）
- **4.1-1 先做无状态纯计算**（零 DDL、不建表）。
- **4.1-2 入库**：新增独立表（拟定 `business_assumptions` / `aop_targets` / 假设集版本与确认记录，最终表名与字段以契约勘查为准），不改既有表列，旧库副本完成升级 / 回滚 / 重建三向验证。
- **确认门禁**：有状态正式批跑与正式简报要求「假设集版本哈希 + 确认记录」，沿用 `scenario_confirmations` 的 `409 NOT_CONFIRMED` / `DATA_CHANGED` 硬阻断、**无绕过开关**；无状态沙盘试算只走零 `ERROR` 校验，但输出显式标注 `assumption_set_confirmed = false`。

### ADR-P4-07 指纹与证据保护
- 不改 `NoRunConfig` / IR 字段结构；数据层覆盖仅在输入侧生效，**无覆盖时基线指纹 `51e238a9…` 与 Phase 2 / 3 既有证据逐字节不变**。
- 变体覆盖会改变 `input_fingerprint`（既有 3.2 机制，属预期），但**不得**改变无覆盖基线口径。

### ADR-P4-08 交付通道
- 复用 Phase 3 三大入口：Headless 路由（`/api/v1/headless/*`）+ `anylo` CLI + Python SDK + MCP Server（**仍严格只读 / 计算型，不新增写库工具**）。
- 前端「决策总览与方案对比」= **4.4，Phase 4 最后切片**（合并 `OverviewPage` / `FinancialsPage` / `OperationsCarbonPage`）；4.3 完成后如实标注「待 4.4 闭环」。

---

## 5. 切片划分与验收门槛

| 切片 | 范围 | 验收门槛（真实执行） |
| --- | --- | --- |
| **4.0** | 契约勘查 + 设计定稿（本文件 v0.2） | 设计基线提交到 `feat/phase4-executive-assumptions`（不推送）；计划登记同步 |
| **4.1-1** | `engine/no/postprocess/financial_gap.py` **无状态纯计算**（零 DDL、不改 `kernel.py`、不改既有指纹）：AOP 目标 + 1..N 套已解 NO 方案（可选 DES 摘要）→ 缺口瀑布 + 权衡卡 + 经营状态 + `gap_publishable` / `gap_gate_reason` | 单测覆盖四项口径、瀑布恒等式、非可加项、口径残缺阻断、方向与阈值、1..N 与基线对比、**不修改传入结果对象**；`ruff check .` 全绿；相关回归 + `tests/test_engine_decoupling.py` 通过；证据落 `docs/evidence/phase4/4.1-1-financial-gap/`；**未获确认不提交不推送** |
| **4.1-2** | 假设台账 + AOP 目标持久化（Q8-A 新表 + 假设集版本/确认）+ 原料价格等新变体字段 + Headless 端点 + CLI / SDK / MCP 暴露 | 旧库副本三向验证 `passed = true`；确认门禁 `409 NOT_CONFIRMED` / `DATA_CHANGED` 无绕过；无状态输出标注 `assumption_set_confirmed = false`；无覆盖时基线指纹不变 |
| **4.2-1** | GFA → NO 一键入口（复用 `gfa_bridge.py`） | GFA 结果一键写入候选站点与 `site_facility_options`（CONSIDER / `initially_open=False`）；车道缺失显式报错；不覆盖用户已登记行；路网容器（`infra/graphhopper`）实测 |
| **4.2-2** | NO → DES 桥接 + 一键压测（复用 3.3 `des/stress-test`） | 未开站点在 DES 网络中确实剔除且留痕；OTIF P10/P50/P90 + TTR + `run_manifest` 齐备；不连通时 fail-closed |
| **4.3** | AI 分权质询接入假设 / AOP / DES 置信带 + 决策简报扩展（`/api/reports/export`） | 简报含缺口瀑布、OTIF 下界、`kpi_publishable` / `kpi_gate_reason` / `gap_publishable`；AI 仅质询不改输入、不覆盖求解结果；**完成后如实标注待 4.4 闭环** |
| **4.4（最后切片）** | 前端「决策总览与方案对比」页 | 构建通过 + 真实浏览器走通「改假设 → 缺口 → 压测 → 简报」；**不提前宣称前端验收完成** |

**每切片通用要求**：证据落 `docs/evidence/phase4/<切片>/`；改动最小；`ruff check .`、相关回归、`tests/test_engine_decoupling.py`、`output/project.sqlite` 哈希未变；每切片停下等确认。

---

## 6. 风险与遗留（如实登记）

1. **营运资金口径依赖 `wacc_annual_rate > 0`**：现状 `working_capital` 明细仅在 WACC > 0 时产出；若 AOP 设了营运资金目标而运行未配 WACC，4.1-1 只能判为**口径残缺**（`gap_publishable = false` + 中文原因），不做静默估算。
2. **收入口径依赖 IR 收入单价登记**：未登记时 `revenue` 表不产出、`path_reconstructor` 留痕按 0 归因 → 同样判为口径残缺，不把 0 当真实缺口。
3. **OTIF 目标需 DES 结果**：无 DES 摘要时 OTIF 指标不可判定（`UNKNOWN`），不静默用 NO `service_level` 顶替。
4. **原料价格覆盖会改变 `input_fingerprint`**（预期行为），但**不得**影响无覆盖基线；4.1-2 须显式回归基线指纹。
5. **AOP 未给目标销量**：收入效应不拆量/价，瀑布中显式标注。
6. **3 方案来源在编排层**：4.1-1 计算层不实现来源枚举，两类来源在后续切片落地。

---

## 7. 停步点

- **4.0**：设计基线（v0.2）已提交到 `feat/phase4-executive-assumptions`（**未推送**）。
- **当前**：进入切片 **4.1-1**；完成单测 / 相关回归 / `ruff check` / 证据落盘后**停在 4.1-1 验收点**汇报，**未获确认不提交、不推送**。
