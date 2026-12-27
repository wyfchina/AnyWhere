# Phase 4 / 4.1-2 验收材料：商业假设台账 + AOP 目标 + 原料价格 overlay + 确认门禁

> 状态：**代码已落地并全量复跑通过，停在 4.1-2 验收点（未提交、未推送、未启动 4.2-1）**。
> 分支 `feat/phase4-executive-assumptions`（自 `main@07a2d83`），HEAD `ebd1456`（4.1-1）。

## 1. 落地范围（相对仓库根的路径）

| 类别 | 路径 | 说明 |
| --- | --- | --- |
| 规范登记 | `engine/schema_registry.py` | 3 张 `TableRule` + 4 个枚举元组 + `BUSINESS_ASSUMPTION_TABLE_NAMES`；`ConditionalRule` 新增 `then_le` / `then_lt` 并在 `describe_table_meta` 导出 |
| 统一执行 | `engine/validation_service.py` | 条件规则支持 `then_gt/then_ge/then_le/then_lt`（**不新增第二套校验**） |
| 统一执行（脚本侧同源） | `scripts/p31_data_health_scan.py` | 同一条件规则判定扩展 |
| 门禁 | `engine/assumption_gate.py`（新增） | 规范化 / 校验 / 版本哈希 / 确认门禁（零绕过） |
| Q8-A 持久化 | `engine/storage/models.py`、`engine/storage/repository.py` | 4 张新 ORM 表 + 读取 / 整集覆盖写入 / 确认记录读写；**不改任何既有表列** |
| 原料价格 overlay | `engine/headless/inputs.py` | 全局与按 `raw_sku_id` 乘子，缩放 `supply_edges.unit_cost_cny` 与 `supplier_catalog.unit_cost_cny` |
| Headless OpenAPI | `web/api/routers/headless.py` | 6 条新路由 + `/batches` 可选 `assumption_set_id` 门禁；同步业务体供 CLI 复用 |
| 既有端点保护 | `web/api/routers/projects.py` | 表清单遍历排除 3 张假设表（避免污染「已登记但未建库表」列表） |
| CLI | `engine/headless/cli.py` | `assumptions {validate,put,get,confirm,evaluate-gap}`；Local / Remote 后端均强制门禁 |
| Python SDK | `engine/headless/client.py` | 5 个假设集 / 缺口方法；`create_batch(assumption_set_id=...)` |
| MCP Server | `engine/headless/mcp_server.py` | 2 个**只读 / 计算型**新工具，`SERVER_VERSION="4.1.2"`，**不暴露任何写库工具** |
| 测试 | `tests/test_assumption_ledger.py`（新增）、`tests/test_headless_api.py`、`tests/test_headless_cli.py`、`tests/test_headless_sdk.py`、`tests/test_headless_mcp.py` | 规则 / 门禁 / overlay / 持久化单测 + 四入口真实端到端 |
| 三向验证 | `docs/evidence/phase4/4.1-2-assumptions-aop/verify_q8a_assumption_tables_three_way.py` | 旧库**副本**升级 / 回滚 / 重建 |

## 2. 口径与契约

1. **单一真相源**：假设集三表（`business_assumption_sets` / `business_assumptions` / `aop_targets`）的字段、枚举、范围、条件规则全部登记在 `engine/schema_registry.py`，由 `engine/validation_service.py`（`coerce_rows` / `validate_frame`）统一执行；API 与无状态入口**不另写第二套校验**。`AOP_METRICS` 与 `financial_gap.METRIC_*` 的一致性有单测守护。
   - 枚举：`ASSUMPTION_SET_STATUSES=("DRAFT","ACTIVE","ARCHIVED")`、`ASSUMPTION_TYPES=("RAW_MATERIAL_PRICE",)`、`ASSUMPTION_SCOPES=("GLOBAL","BY_RAW_SKU")`、`AOP_METRICS=("revenue_cny","gross_profit_cny","working_capital_cny","otif_ratio")`。
   - 实现期修正：`coerce_rows` 对 `required=True` 且带默认值的字段仍报 `E_REQUIRED`（默认值只回填**可空**字段），故 `version` / `status` / `multiplier` 改为 `required=False` + `has_default=True`（默认 `1` / `"DRAFT"` / `1.0`）。
2. **Q8-A 零破坏**：只新增独立表 `business_assumption_sets` / `business_assumptions` / `aop_targets` / `assumption_set_confirmations`（每假设集至多一行确认记录，覆盖式）；`APPROVED_TABLE_NAMES` 首期集合**未加入**新表（既有等值断言不变）。
3. **原料价格 overlay**：`raw_material_price_multiplier`（全局）与 `raw_material_price_multipliers`（按 `raw_sku_id`）；**不改** `NoModelInput` IR 与 `NoRunConfig`；未传或全部 `=1.0` 时**恒等返回空摘要**（不校验底表、不写任何覆盖帧）；采购底表缺失 / 列缺失 / 乘子 `<=0` / 非有限 / `bool` / 未登记物料一律 **fail-closed**。
4. **门禁与鉴权**：
   - 有状态正式假设集（落库后运行 / 缺口评估 / `/batches` 给出 `assumption_set_id`）强制校验「版本哈希 + 确认状态」：未确认 `409 NOT_CONFIRMED`、确认后修改 `409 DATA_CHANGED`、存在 `ERROR` `422 VALIDATION_ERROR`（拒绝确认且不写确认记录）；**无任何强制绕过开关**（单测对函数签名做口径级守护）。
   - 无状态沙盘试算走零 `ERROR` 校验，不要求入库确认，输出显式标注 `assumption_set_confirmed=false`。
   - 经营缺口**绝不**改写 `NoPlanResult.kpi_publishable`；口径残缺只经 `gap_publishable` / `gap_gate_reason` 阻断（4.1-1 既有口径，4.1-2 端点只做透传）。
5. **四入口**：Headless OpenAPI 沿用统一 Token 鉴权；CLI / SDK 按职责暴露全部 5 个能力；MCP **严格只读 / 计算型**（`assert_read_only_tools()` 全绿），落库与确认只经 REST / CLI / SDK。

## 3. 新增路由清单（显式登记）

`/api/v1/headless/*` 由 **11 路径 → 16 路径 / 17 条路由**（`PUT` 与 `GET` 共用 `/assumptions/{assumption_set_id}`）：

| 方法 | 路径 |
| --- | --- |
| POST | `/api/v1/headless/assumptions/validate` |
| POST | `/api/v1/headless/assumptions/evaluate-gap` |
| PUT | `/api/v1/headless/assumptions/{assumption_set_id}` |
| GET | `/api/v1/headless/assumptions/{assumption_set_id}` |
| POST | `/api/v1/headless/assumptions/{assumption_set_id}/confirm` |
| POST | `/api/v1/headless/assumptions/{assumption_set_id}/evaluate-gap` |

作用域（`project_id` / `scenario_id`）来自**请求体或查询串**（`_read_optional_json` 合并；GET 用查询串）；缺两者一律 `422`。路径 `assumption_set_id` 与载荷头表不一致 → `422 ASSUMPTION_SET_ID_MISMATCH`；载荷作用域与请求不一致 → `422 ASSUMPTION_SCOPE_MISMATCH`；假设集不存在 → `404 ASSUMPTION_SET_NOT_FOUND`。

## 4. 本轮既有断言变更清单（显式登记，非静默）

| 文件 | 变更 |
| --- | --- |
| `tests/test_headless_api.py` | headless 路由快照集合 11 路径 → 16 路径（仅追加上表 5 个路径）；新增第 7 组 4 个用例 |
| `tests/test_headless_mcp.py` | `EXPECTED_TOOLS` 4 → 6；逐工具 `schema["required"]` 由固定 `["case_path"]` 改为按工具分支（`payload` vs `case_path`）；`initialize` instructions 文案 4 → 6 个工具；`SERVER_VERSION` `"3.3.0"` → `"4.1.2"`；新增 2 个真实子进程用例 |
| `tests/test_headless_cli.py` | 新增第 6 组（`assumptions` 子命令全链路，真实子进程） |
| `tests/test_headless_sdk.py` | 新增第 7 组（SDK 全链路 + 批跑门禁，真实 uvicorn 服务） |
| `web/api/routers/projects.py` | 表清单遍历新增 `BUSINESS_ASSUMPTION_TABLE_NAMES` 排除（**运行时行为修正**，非断言改写） |

未改动任何其他既有断言；`APPROVED_TABLE_NAMES` 等值断言（`tests/test_p2_policy_config_registry.py`、`tests/test_p31_input_validation.py`）本轮未改且复跑通过。

## 5. 实测结果（真实执行）

| 项 | 结果 | 日志 / 证据 |
| --- | --- | --- |
| 新增单测 + registry / 校验回归（`test_assumption_ledger` + `test_p2_policy_config_registry` + `test_p31_input_validation`） | **71 passed / 0 failed / 42.97 s** | `assumption-ledger-pytest.log` |
| 指纹守护（`test_no_assumptions_refresh` + `test_no_cutover_compiler_l3::test_existing_fingerprint_is_byte_identical`） | **8 passed / 0 failed / 1.79 s** | `fingerprint-guard-pytest.log` |
| NO 侧 + 指纹守护 + 解耦 + 4.1-1 回归（`test_no_assumptions_refresh` / `test_no_cutover_compiler_l3` / `test_no_cutover_q8a` / `test_engine_decoupling` / `test_no_postprocess_kpi_gate` / `test_no_l2_kernel` / `test_no_l3_engine` / `test_financial_gap`） | **133 passed / 0 failed / 33.60 s** | `regression-no-fingerprint.log` |
| 四入口真实端到端（API + MCP + CLI + SDK） | **46 passed / 0 failed / 252.04 s**（API+MCP 28、CLI 6、SDK 12） | `e2e-four-entries-pytest.log` |
| Q8-A 旧库**副本**三向验证（升级 / 回滚 / 重建） | **`passed = true`**，原件未被触碰 | `q8a-assumption-tables-three-way.{json,md}` |
| `ruff check .` | **全绿** | `ruff-check.txt` |

> 上表为**提交前小修（overlay 单表生效）之后**的全量刷新结果；Q8-A 三向验证与 `ruff` 在小修后未重跑（三向验证只涉及表结构与门禁往返，与 overlay 无关；`ruff` 已在小修后复跑全绿）。

Q8-A 关键结论（详见 JSON）：基线 39 表 → 升级新增 4 张 4.1-2 新表（另有 14 张既有 ORM 表按**既有行为**幂等补齐）；**既有表 DDL / 列 / 索引 / 行数 / 内容摘要差异为空**；写入假设集后既有表差异仍为空；回滚（DROP 本次新增全部表）后与基线**逐表全等**；重建幂等补回同一批空表。门禁往返：未确认 `NOT_CONFIRMED` → 确认 `OK` → 确认后修改 `DATA_CHANGED`。

## 6. 红线核验

* `engine/no/kernel.py`：**250 行**（未改）。
* `output/project.sqlite`：sha256 `57005a9906e52374f50d37458dd9382b3cf1693638fcfb1c2910c604fa633bf4`、35,422,208 字节，**原件未变**（三向验证只在临时副本执行，脚本首尾比对指纹）。
* NO-L0 基线指纹 `51e238a9…`：指纹守护回归通过；overlay 未传 / `=1.0` 时零变更（单测断言不写任何覆盖帧、基础 bundle 不被原地修改）。
* `cases/` 只读、零案例硬编码：`tests/test_engine_decoupling.py` 通过。
* 未使用 `git add .` / `-A`；本轮**未提交、未推送**。

## 7. 本轮测试夹具修正（如实披露，均为本切片新增测试，非既有断言）

1. `test_normalize_requires_exactly_one_header`：第二行头表漏 `name` 触发单元格级 `ERROR`，按「结构性异常不掩盖 ERROR」的实现口径不会抛结构异常；已补全夹具字段，并**新增** `test_normalize_does_not_mask_cell_level_errors` 固化该口径。
2. `tests/test_headless_api.py` 的两处 `PUT`：端点契约要求请求体带 `project_id` / `scenario_id`（SDK / CLI 已带），已补齐夹具。
3. `test_sdk_batch_blocks_unconfirmed_assumption_set`：夹具只改了头表 `assumption_set_id`，明细 / 目标仍指向 `AS-1`，命中 3 个 `E_FK_NOT_FOUND` 被零 `ERROR` 门禁拒绝（fail-closed 行为正确）；已改为整集一致的夹具。

## 8. 自行决定的边界（须复核）

* 假设类型本切片仅登记 `RAW_MATERIAL_PRICE`；需求 / 关税 / 候选站点 / WACC / 目标模式仍走既有变体与 config。
* `/batches` 的 `assumption_set_id` **可选**，但一旦提供即强制门禁；缺省行为与既有契约完全一致。
* **不做**「台账 → 变体字段」自动翻译：4.1-2 只做记录 + 校验 + 哈希 + 门禁，overlay 乘子仍显式传参。
* 缺口评估端点本轮只接受**显式方案财务口径**（`plans` 列表）；job 结果 → `PlanFinancials` 的转换属 4.2 编排层。

## 9. 提交前小修（overlay 单表生效，2026-12-26 复核后追加）

* **缺陷**：`_apply_raw_price_multipliers` 要求 `supply_edges` 与 `supplier_catalog` **同时非空**，导致纯分销（只有 `supplier_catalog`）与精简制造输入（只有 `supply_edges`）无法应用原料价格乘子。
* **修正**：改为**两张采购底表至少其一非空**即可生效——对每个**非空**表校验必需列并按乘子缩放；仅当两表**皆缺失或为空**时 fail-closed；`raw_material_price_multipliers` 仍校验指定物料须存在于**非空表并集**中；未传或全部 `=1.0` 的零变更逻辑**保持不变**（恒等时仍直接返回空摘要、不校验底表、不写覆盖帧）。
* **新增单测**（`tests/test_assumption_ledger.py`）：`test_overlay_applies_with_only_supply_edges_present`、`test_overlay_applies_with_only_supplier_catalog_present`、`test_overlay_fail_closed_when_both_procurement_tables_absent`（含 `DataFrame()` / `None` / 属性缺失三种「全空」形态，全局乘子与按物料乘子各断言一次）。
* **复跑（小修后全量刷新）**：台账 + registry/校验 **71 passed / 42.97 s**；指纹守护 **8 passed / 1.79 s**；NO 侧 + 解耦 + 4.1-1 回归 **133 passed / 33.60 s**；四入口端到端 **46 passed / 252.04 s**；`ruff check .` **全绿**（日志见上表）。
* **影响面**：仅放宽「两表同时非空」的前置条件；全仓仅 `tests/test_assumption_ledger.py` 引用原料价格乘子（已 grep 核对），四入口端到端已随小修重跑且全绿。

## 10. 未复跑项与后续

* 未重跑 17 分钟全仓回归（本切片仅新增独立表 / 独立模块与四入口新路由，按受影响面跑了上表 5 组）；Phase 3 终验记录的 `tests/test_routing_and_gfa.py` 路网环境项与本切片无关。
* 4.2-1（GFA→NO 一键入口）、4.2-2（NO→DES 桥接）、4.3、4.4 均未启动；本轮不含前端。
* 停步点：**4.1-2 验收点**——未获确认不提交、不推送、不启动 4.2-1。
