# 4.2-3 商业假设台账全类型补齐 + 台账自动驱动求解 验收证据（2026-12-26）

> 状态：实现 + 新增单测 + 四入口真实端到端 + NO/DES 核心回归 + Q8-A 旧库副本三向验证 + `ruff` **全部复跑通过**；
> 停在 **4.2-3 验收点**——代码**未提交、未推送**，未启动 4.3。
> 4.2-2（`a41d229`）已按用户拍板提交到 `feat/phase4-executive-assumptions`（**未推送**，本轮已 `git log` 核验）。

## 1. 范围与实现要点

| 项 | 落地 |
| --- | --- |
| 台账类型补齐（单一真相源 `engine/schema_registry.py`） | `ASSUMPTION_TYPES=("RAW_MATERIAL_PRICE","DEMAND_CHANGE","TARIFF_RATE")`、`ASSUMPTION_SCOPES=("GLOBAL","BY_RAW_SKU","BY_PERIOD")`、`ASSUMPTION_OBJECTIVE_MODES=("MIN_COST","MAX_PROFIT")`、声明式 `ASSUMPTION_TYPE_SCOPES`（`RAW_MATERIAL_PRICE`→GLOBAL/BY_RAW_SKU；`DEMAND_CHANGE`→GLOBAL/BY_PERIOD；`TARIFF_RATE`→GLOBAL），由其**程序化派生** `business_assumptions` 的 3 条 `ConditionalRule`（`code="E_CONDITIONAL"`、`when_field="assumption_type"`、`then_field="scope"`、`then_in=…`、severity ERROR）；`ConditionalRule` 新增 `then_in`（与数值阈值互斥、`then_in` 优先、空值不判定），`engine/validation_service.py` 与 `scripts/p31_data_health_scan.py::check_conditional_rules` 同源扩展，`describe_table_meta` 导出 `then_in`；`BUSINESS_ASSUMPTION_TABLE_NAMES` 扩为五表并纳入 `TABLES` / `__all__` |
| 五类核心假设的落点 | ① 需求增减 → `demand_multiplier` / `period_demand_multipliers`；② 关税 → `tariff_multiplier`；③ 候选站点取舍与初始状态 → `candidate_site_states`（`INCLUDE`/`CONSIDER`/`EXCLUDE`）+ 可选 `initially_open`；④ WACC → `NoRunConfig.wacc_annual_rate`；⑤ 目标模式 → `NoRunConfig.objective_mode` |
| Q8-A 持久化 | 乘子类（需求增减、关税）**零 DDL** 复用既有 `business_assumptions`；站点三态 + `initially_open`、WACC、目标模式既有列无法承载 → **新增两张独立表**（**绝不修改既有表列**）：`business_assumption_site_states`（key `assumption_set_id, site_id`；列 `id, project_id, scenario_id, assumption_set_id, site_id, inclusion_type, initially_open, note, source` + `UNIQUE (project_id, scenario_id, assumption_set_id, site_id)`）与 `business_assumption_run_params`（key `assumption_set_id`；列 `id, project_id, scenario_id, assumption_set_id, wacc_annual_rate, objective_mode, note, source`）；`load_business_assumption_set` 返回五表（不存在仍 `None`），`save_business_assumption_set` 整集覆盖写五表并返回 `site_states` / `run_params` 计数 |
| 确定性纯函数编译器（新建 `engine/assumption_compiler.py`，零 DB、零求解） | `compile_assumption_frames(frames) -> AssumptionCompilation(variant, config, applied_assumptions)`；`merge_ledger_with_variant(compilation, variant, *, base_config)`；`build_assumption_block` / `validate_assumption_block`；`TRADEOFF_PRESETS` / `tradeoff_presets(params)` / `tradeoff_batch_variants(params)`；错误 `AssumptionCompileError(code, message)`，`REASON_CONFLICT="ASSUMPTION_CONFLICT"`、`REASON_INVALID="ASSUMPTION_INVALID"`，`to_dict()` = `{"error":"ASSUMPTION_COMPILE_ERROR","reason_code":…,"message":…}`。**冲突与非法值一律 fail-closed**（同一站点既 INCLUDE 又 EXCLUDE、全局 WACC 填两个不同值、类型↔作用域错配、重复同键等），**绝不静默按顺序覆盖** |
| 零变更恒等 | 乘子 `1.0` / WACC `0.0` / `MIN_COST` **不产生覆盖键**，仅以 `effect="IDENTITY"` 留痕；空假设明细或全默认 → 不产生多余覆盖，NO-L0 基线指纹 `51e238a9…` 逐字节不变（指纹守护随核心回归通过） |
| 有状态 `/batches` 驱动 | 传 `assumption_set_id` → `router._stateful_assumption_context` **先门禁后编译**（未确认 `409 NOT_CONFIRMED`、确认后改台账 `409 DATA_CHANGED`）→ `router._build_batch_requests(..., assumption=None)`（CLI `LocalBackend.batch` 复用）注入；`engine/headless/jobs.py::_assumption_payload_fields` 校验后写入 payload 键 `assumption_set_id` / `assumption_version_hash` / `assumption_set_confirmed` / `applied_assumptions` / `assumption_merge_conflicts`（**无台账块时一个键都不写**，与既有行为完全一致；块非法 → `JobExecutionError("ASSUMPTION_INVALID")`） |
| 与 `variants` / `matrix` 的合并规则 | **台账作公共商业假设底座、变体矩阵作策略叠加**：变体同字段**整体覆盖**台账（不逐键合并）；台账 `config` 胜出请求级 `base_config`；变体 `config` 胜出台账；每条冲突记入 `merge_conflicts`（`channel` / `field` / `ledger_value` / `override_value` / `winner` / `rule`），可追溯 |
| 无状态沙盘 | `/no/solve` 支持可选 `assumption_ledger`（端点与 CLI 共用 `_apply_stateless_ledger`），结果显式标注 `assumption_set_confirmed=false`；**不开放裸 `variant`**，也不要求入库确认 |
| 三向经营权衡预设（不改 NO 内核） | `PROFIT_FIRST`（`objective_mode=MAX_PROFIT`，无必填槽位）、`CASH_FIRST`（`MAX_PROFIT` + 必填 `wacc_annual_rate>0`）、`DELIVERY_RESILIENCE`（`allow_unmet_demand=True` + 必填 `min_service_level∈(0,1]`）；缺参 / 非法值 fail-closed、**不臆造数值**；物化后 `variant_id` 依次为 `tradeoff_profit_first` / `tradeoff_cash_first` / `tradeoff_delivery_resilience` |
| 入口 | Headless API + CLI + SDK（沿用统一 Token 鉴权、运行硬门禁与假设集确认门禁，零绕过）；CLI `assumptions compile` / `assumptions tradeoff-presets`、`solve no --assumption-ledger`（Local / Remote 双后端）；SDK `compile_assumption_set` / `get_tradeoff_presets`、`solve_no(..., assumption_ledger=...)`；**MCP 未新增任何工具**（仍 6 个只读 / 计算型，`assert_read_only_tools()` 全绿） |

## 2. 错误码（确定性 fail-closed）

* 编译器：`ASSUMPTION_COMPILE_ERROR` + `reason_code ∈ {ASSUMPTION_CONFLICT, ASSUMPTION_INVALID}`。
* API：编译冲突或类型↔作用域错配 → `422`，`detail.error ∈ {"VALIDATION_ERROR","ASSUMPTION_COMPILE_ERROR"}`；未知变体字段 → `422 VARIANT_INVALID`；`assumption_ledger` 非对象 / 非法 JSON → `422 ASSUMPTION_PAYLOAD_INVALID`；预设缺参 / 非法值 → `422 ASSUMPTION_COMPILE_ERROR`；未确认假设集驱动 `/batches` → `409 NOT_CONFIRMED`；确认后改台账 → `409 DATA_CHANGED`。

## 3. 新增路由清单与既有断言变更（显式登记，非静默）

* **新增 2 条路由 / 2 个路径**（均为无状态计算型，无写库能力，沿用 headless 统一 Token 鉴权）：
  1. `POST /api/v1/headless/assumptions/compile`
  2. `POST /api/v1/headless/assumptions/tradeoff-presets`
* headless 路由快照：**20 路径 / 21 条路由 → 22 路径 / 23 条路由**（实测 `headless-routes.json`），**仅追加上述 2 条**；路由快照断言 `test_existing_api_routes_untouched` 已显式同步，其余既有断言未改动。
* `tests/test_assumption_ledger.py`：`NEW_TABLES` 由三表扩为五表、`NEW_ORM_TABLES` 同步扩展；`test_registry_registers_three_tables_and_enums` 更名为 `test_registry_registers_ledger_tables_and_enums`，`ASSUMPTION_TYPES` / `ASSUMPTION_SCOPES` 精确相等断言改为 4.2-3 口径并新增 `ASSUMPTION_OBJECTIVE_MODES` / `ASSUMPTION_TYPE_SCOPES` / 条件规则派生断言；新增 `test_new_ledger_tables_are_additive_and_registry_driven`、`test_persistence_round_trip_with_all_ledger_tables`、`test_normalize_blocks_on_type_scope_mismatch`。
* `tests/test_headless_cli.py` / `tests/test_headless_sdk.py`：模块 docstring 用例条数分别补为 8 条 / 10 条（仅文档化本切片新增用例）。

## 4. 实测（真实执行）

| 组 | 结果 | 日志 |
| --- | --- | --- |
| 新增单测 `tests/test_assumption_compiler.py`（51）+ `tests/test_assumption_ledger.py`（32）+ `tests/test_assumption_ledger_drive.py`（2） | **85 passed / 0 failed / 22.01 s** | `assumption-compiler-pytest.log` |
| 4.2-3 定向端到端：API（4 条新用例 + 路由快照） | **5 passed / 0 failed / 46.67 s** | `e2e-4.2-3-only-api-pytest.log` |
| 4.2-3 定向端到端：CLI（编译预览 + 冲突 fail-closed + 三向预设 + `solve no --assumption-ledger`） | **2 passed / 0 failed / 40.76 s** | `e2e-4.2-3-only-cli-pytest.log` |
| 4.2-3 定向端到端：SDK（`compile_assumption_set` / `get_tradeoff_presets` + `solve_no(assumption_ledger=…)`） | **2 passed / 0 failed / 17.30 s** | `e2e-4.2-3-only-sdk-pytest.log` |
| 四入口全量端到端（API 27 + CLI 10 + SDK 16 + MCP 9） | **62 passed / 0 failed**（API 191.08 s / CLI 182.20 s / SDK 84.85 s / MCP 25.78 s） | `e2e-four-entries-pytest.log`（及同目录各入口原始日志） |
| MCP 只读自检单跑（`tests/test_headless_mcp.py`，含 `assert_read_only_tools()` / `WRITE_TOOL_KEYWORDS` 断言） | **9 passed / 0 failed / 25.78 s** | `mcp-read-only-pytest.log` |
| NO/DES 核心回归 A 组（NO L0/L1/L2/L3 引擎与 kernel + cutover + 路径还原 + KPI 门禁 + 假设刷新 + L0 指纹守护 + 解耦） | **217 passed / 0 failed / 64.85 s** | `regression-no-core.log` |
| NO/DES 核心回归 B 组（DES 引擎/实验/基准 + 4.1-1 缺口 + 4.1-2/4.2-3 台账与编译器 + 4.2-1 GFA + 4.2-2 桥接/适配 + coordinator + manifest + 求解后端 + 输入校验 + 运行门禁） | **285 passed / 0 failed / 480.98 s** | `regression-des-ledger-core.log` |
| Q8-A 真实旧库副本三向验证（两张新表） | **`passed = true`**（升级只增表、既有表零差异；读写往返 + 确认门禁无绕过；回滚与基线逐表全等；重建幂等；原件未触碰） | `verify_q8a_ledger_tables_three_way.py`、`q8a-ledger-tables-three-way.{json,md}` |
| `ruff check .` | **全绿（All checks passed!）** | `ruff-check.txt` |
| headless 路由清点 | **22 路径 / 23 条路由** | `headless-routes.json`（由 `dump_headless_routes.py` 实测生成） |

### 正面闭环（`tests/test_assumption_ledger_drive.py`，2 passed）

真实 `bm_t2_multi_route_failover` 临时副本 + 临时工程库，`site_facility_options` / `no_revenue_rates` / `production_shift_tiers` 写库并 `confirm_scenario_inputs` 后：

* 基线 L3 批跑（未传 `assumption_set_id`）：`SUCCEEDED / OPTIMAL`，`objective_total=500967.21599999996`，`summary.tables` 含 `operating_sites:6 / site_state:6 / revenue:30 / flows:135 / demand:30`，`cost_breakdown` 无收入项；`/des/from-no` dry_run → `overlay.state_source="operating_sites"`、`excluded_site_ids=[]`。
* 台账驱动 L3 批跑（`AS-423`：DEMAND_CHANGE `1.1` + `site_states PLT_NORTH=EXCLUDE` + `run_params wacc_annual_rate=0.08 / objective_mode=MAX_PROFIT` + AOP `revenue_cny=100000`）：`SUCCEEDED / OPTIMAL`，`objective_total=-2260262.0553599996`，`assumption_set_id=AS-423`、`assumption_version_hash=14ecf6c6…dabbc`、`assumption_set_confirmed=true`、`applied_assumptions` 4 条（含 `source_table/assumption_type/scope/target_id/field/channel/value/effect/note/source`），`variant={variant_id:"ledger_base", demand_multiplier:1.1, candidate_site_states:{PLT_NORTH:"EXCLUDE"}}`，`cost_breakdown` 含 `收入: -2956800.0` 与 `营运资金成本: 0.0`，`summary.tables` 出现 `working_capital:45`；`/des/from-no` dry_run → `overlay.excluded_site_ids=["PLT_NORTH"]` 且 `PLT_NORTH` 不在 `included_site_ids`（**真实关站、未静默保留**）。
* 有状态 `/assumptions/AS-423/evaluate-gap-from-jobs`：`assumption_set_confirmed=true`、`version_hash` 一致、`otif_p50` / `ttr_p90_days` / `revenue_cny` 非空、`kpi_publishable=true`、`gap_publishable=true`（经营缺口**未改写** `kpi_publishable`）。

## 5. 红线核验

* `engine/no/kernel.py` **250 行**（`redlines.txt`）；`git diff HEAD -- engine/no/kernel.py` 为空。
* `output/project.sqlite` sha256 `57005a9906e52374f50d37458dd9382b3cf1693638fcfb1c2910c604fa633bf4`（35,422,208 字节）**未变**（全部测试、三向验证与实测均用临时工程库 / 临时副本）。
* `cases/` 只读、零案例硬编码（`tests/test_engine_decoupling.py::test_engine_has_zero_case_hardcoding` 通过）；NO-L0 基线指纹守护随核心回归通过。
* 未使用 `git add .` / `-A`；本轮**未提交、未推送**；MCP **未新增任何写库工具**。
* 工作树变更面：`engine/assumption_compiler.py`（新）、`engine/schema_registry.py`、`engine/validation_service.py`、`scripts/p31_data_health_scan.py`、`engine/storage/{models,repository}.py`、`engine/assumption_gate.py`、`engine/headless/{jobs,cli,client}.py`、`web/api/routers/headless.py`、`tests/{test_assumption_compiler,test_assumption_ledger_drive}.py`（新）、`tests/{test_assumption_ledger,test_headless_api,test_headless_cli,test_headless_sdk}.py`、`docs/evidence/phase4/4.2-3-assumption-compiler/`、`docs/implementation-plan.md`。

## 6. 自行决定的边界（须复核）

1. **假设集哈希版本递增**：`HASH_VERSION` 由 `p41-assumption-v1` 升为 **`p423-assumption-v2`**（`_PAYLOAD_KEYS` 扩为五键）。**副作用**：升级后此前已确认的假设集会被判 `DATA_CHANGED`，需按新版本**重新确认**。
2. **两张新表形态**：`site_id` **无 DB 级外键**（SQLite `PRAGMA foreign_keys = 0`），写库不会被 FK 拦；`initially_open` 与 `wacc_annual_rate` / `objective_mode` 各自可空，缺失即不产出覆盖。
3. **`ConditionalRule.then_in`**：与数值阈值互斥、`then_in` 优先、空值不判定（`validation_service` 与 `p31_data_health_scan` 同源）。
4. **零变更恒等**：乘子 `1.0` / WACC `0.0` / `MIN_COST` 不产生覆盖键，仅 `effect="IDENTITY"` 留痕。
5. **合并规则**：变体同字段整体覆盖台账（不逐键合并）；台账 `config` 胜请求级 `base_config`；变体 `config` 胜台账；逐条记 `merge_conflicts`。
6. **目标形状校验落在编译器**（零 DB、零求解），API / CLI / SDK 不另写第二套。
7. **`/no/solve` 仅新增 `assumption_ledger` 通道，不开放裸 `variant`**；无状态结果一律标 `assumption_set_confirmed=false`。
8. **`initially_open` 取消 registry 默认值**（原 `default=True` 会静默把库内 `initially_open=False` 改写为 `True`；现仅显式给出才产出覆盖）。
9. **重复键两道拦截**：统一校验先报 `E_DUPLICATE_KEY`（`report.blocking=True`，但返回帧仍保留重复行），编译器保留第二道 `ASSUMPTION_CONFLICT` 兜底；`validate_assumption_block({})` 与 `None` 同为 no-op。

## 7. 如实披露

1. **本轮补齐的实现缺口（4.2-3 自身）**：`/no/solve` 的 ZIP / multipart 通道把标量放在查询参数或表单字段，`assumption_ledger` 此前未做 JSON 字符串解码，导致 SDK `solve_no(case_path=…)` 场景 `422 assumption_ledger 必须是对象`；已与 `_config_overrides` 一致地接受 JSON 字符串（非法 JSON 仍 `422 ASSUMPTION_PAYLOAD_INVALID`，绝不静默忽略）。
2. **本切片新增用例的断言修正（非既有断言）**：CLI 冲突用例原断言 stderr 必含 `ASSUMPTION`，实测统一校验先拦重复主键（`VALIDATION_ERROR` + `E_DUPLICATE_KEY`）即非零退出，已改为「非零退出且命中 `E_DUPLICATE_KEY` 或 `ASSUMPTION_*`」。
3. **环境性 flake（未改断言与产品代码）**：四入口全量首轮 API 文件出现 1 项失败 `test_webhook_success_retry_and_unreachable_target`（目标不可达场景 `wait_idle(60)` 后 `deliveries` 为空，时序 / 负载相关）；该用例单跑 **1 passed / 22.06 s**（`e2e-api-webhook-rerun-pytest.log`），随后**全量复跑 API 文件 = 27 passed / 191.08 s**（首轮日志保留为 `e2e-four-entries-api-pytest.first-run-flaky.log`）。
4. **正面闭环夹具相对原始案例事实的偏离（必要条件）**：在**临时案例副本**的 `base/inventory_policies.csv` 中删除了 `PLT_NORTH` 期初库存行——引擎口径「已关闭站点禁止期末持货 + 流量守恒」使持期初库存的站点强制关站在数学上必然 `INFEASIBLE`（IIS 明确列出 `FACILITY_CLOSED_ZERO` 与 `FLOW_BALANCE` 冲突）；`cases/` 只读目录本身未动。另：`production_shift_tiers` **无案例 CSV 映射**，只能经 `engine.storage.repository.update_production_shift_tiers_in_db` 落库。
5. **正面闭环仅覆盖 L3**（未跑 L2）；L2/L3 解池与 L0–L3 策略变体两类多方案来源沿用 4.2-2 已验收的 job → 缺口适配层，本切片未重跑其单测之外的额外矩阵。
6. **未重跑 17 分钟全仓回归**，按受影响面跑上表各组（新增单测 85 + 四入口全量 62 + NO/DES 核心 217 + 285）。
7. `tests/test_routing_and_gfa.py` 仍按 4.2-1 结论单列为「**待查 GIS 折线项（非 4.2-1 回归、非容器停机）**」，本轮不动 `engine/routing/*`、未重跑该文件。
8. 本轮不含前端，4.4 仍为 Phase 4 最后切片。

## 8. 停步点

停在 **4.2-3 验收点**：不提交、不推送、不启动 4.3，等待确认。
