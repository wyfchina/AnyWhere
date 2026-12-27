# 4.2-2 NO → DES 桥接 + 一键压测 + job 结果转缺口评估 验收证据（2026-12-26）

> 状态：实现 + 新增单测 + 四入口真实端到端 + NO/DES 核心回归 + `ruff` **全部复跑通过**；
> 停在 **4.2-2 验收点**——代码**未提交、未推送**，未启动 4.2-3。
> 4.2-1（`9bb6d49`）已按用户拍板提交（未推送）；4.2-3「台账多类假设 + 自动翻译 overlay/config」按用户要求单列，本轮不做。

## 1. 范围与实现要点

| 项 | 落地 |
| --- | --- |
| NO → DES 显式 overlay（新建 `engine/no/des_bridge.py`） | 纯函数、零 DB、不 import `engine.headless`；`DES_OVERLAY_VERSION="4.2-2.1"`。`load_no_result_tables(job_dir, iteration)`：`None/1` 读 `tables/*.csv`，`>1` 读 `tables/pool_iter_XX/`（`pool_iteration_dirname(it)=f"pool_iter_{it:02d}"`）。`build_des_overlay(...)` 把 NO 已解方案的设施开闭决策转成显式 overlay：状态来源优先 `operating_sites.status`，否则 `site_state.new_state`，两者皆无则 `state_source="none"` 并全站点标 `NO_STATE_ABSENT_ALWAYS_OPEN`；判定顺序 EXCLUDE→CLOSED / 无状态→常开 / 全 Open / 全 Closed（INCLUDE 却 Closed → `NO_SITE_STATE_CONFLICT`）/ 跨期不一 → `NO_SITE_STATE_MIXED` |
| 编译前过滤（不再全量保留为可用） | `apply_des_overlay(view, overlay)` → `(view, trace)`：`DES_SITE_SCOPED_TABLES` 覆盖 sites / transport_lanes / distribution_edges / supply_edges / supplier_catalog / manufacturing_edges / production_lines / inventory_policies / facility_expenses；`sourcing_rules` 目标被剔整行删、来源令牌剔除后删空整行否则记 `trimmed`；`events` 按 `target_object` 剔除；`demand_orders` 不剔除（需求侧不因关站被静默丢弃） |
| 编译前校验（fail-closed） | `prepare_des_with_overlay(view, overlay)` → `DesOverlayPrepared(overlay, view, network, filter_trace, validation)`；校验顺序：车道缺失 `DES_LANE_MISSING` → BOM 感知需求可达 `DES_DEMAND_UNREACHABLE` → 剔除后孤岛 `DES_NETWORK_DISCONNECTED`；`validation` 键：`sites_total` / `sites_kept` / `sites_excluded` / `demand_orders` / `lanes_declared` / `lanes_in_network` / `missing_lanes` / `unreachable_demands` / `isolated_by_overlay` / `checks{lane_registered,demand_reachable,site_connectivity}` / `preexisting_isolated_sites` |
| 车道 / 运价红线 | **绝不自动生成车道、绝不臆造运价**：过滤后仍被引用但缺登记车道的站点对直接 `DES_LANE_MISSING`（比既有 DES 编译器「合成车道」更严格，遵循红线） |
| 一键压测（复用 3.3） | `engine/headless/jobs.py::run_des_stress_job` 新增可选 `variant`（`build_no_config` + `resolve_extra_frames` + `apply_variant_overlay` → `BundleView`，失败 `VARIANT_INVALID`）与 `des_overlay_source={no_job_id,no_job_dir,iteration}`（`load_no_result_tables` → `build_des_overlay` → `prepare_des_with_overlay`，`DesBridgeError` 转 `JobExecutionError(code,message)`）；写 `job_dir/des_overlay.json` = `{overlay_version, source, des_overlay, filter, validation}` 并登记进 `artifact_rel_paths`；`summary` 仅在存在时追加 `variant` / `des_overlay`（**普通 DES 任务字节不变**）；产出沿用 3.3 的 OTIF P10/P50/P90 + TTR + `run_manifest.json` |
| 解池候选落盘 | `run_no_job` 对 `solution_pool` 中 `iteration>1` 的候选另写 `tables/pool_iter_XX/`，`summary.solution_pool` 每条新增 `mip_gap` 与 `cost_breakdown` |
| job → 缺口闭环（新建 `engine/no/postprocess/job_financials.py`） | `GAP_ADAPTER_VERSION="4.2-2.1"`；`load_no_job_snapshot`（要求 `job_type==NO_SOLVE`、`status==SUCCEEDED`、`solve_status in ("OPTIMAL","FEASIBLE")`；`iteration>1` 读 `tables/pool_iter_XX` + 解池 `cost_breakdown`，`kpi_publishable=None` 并注明「未单独执行 KPI 发布门禁」）、`load_des_job_snapshot`（要求 `DES_STRESS` + `SUCCEEDED`，从 `summary.des_overlay.source` 取 `{no_job_id, iteration}`）、`plan_financials_from_job`、`build_gap_inputs_from_jobs(plans, *, resolve_job_dir)`；**复用 4.1-1 `financial_gap.py`，经营缺口绝不改写 `kpi_publishable`，口径残缺只走 `gap_publishable` / `gap_gate_reason`** |
| 多方案来源 | 支持单 job、`solution_pool` 指定 iteration（`job_id#iterNN`）、以及批跑产出的多套策略变体（每项独立 `no_job_id` / 可选 `des_job_id` / `iteration` / `plan_id` / `label`） |

## 2. 错误码（确定性 fail-closed）

* 桥接层（`des_bridge.py`）：`NO_RESULT_TABLES_MISSING` / `NO_SITE_STATE_INVALID` / `NO_SITE_STATE_MIXED` / `NO_SITE_STATE_CONFLICT` / `DES_OVERLAY_NO_SITE_LEFT` / `DES_NETWORK_COMPILE_FAILED` / `DES_LANE_MISSING` / `DES_DEMAND_UNREACHABLE` / `DES_NETWORK_DISCONNECTED`；`DesBridgeError(error_code, message, detail).to_dict()`。
* 适配层（`job_financials.py`）：`NO_JOB_INVALID` / `NO_JOB_NOT_SOLVED` / `NO_JOB_RESULT_MISSING` / `NO_POOL_ITERATION_NOT_FOUND` / `POOL_ITERATION_ARTIFACTS_MISSING` / `DES_JOB_INVALID` / `DES_JOB_NOT_SUCCEEDED` / `DES_JOB_NOT_BRIDGED` / `DES_JOB_PLAN_MISMATCH` / `PLAN_SPEC_INVALID`。
* API（`/des/from-no`）：缺 `no_job_id` → `422 NO_JOB_ID_REQUIRED`；未知 job → `404 JOB_NOT_FOUND`；`job_type != NO_SOLVE` → `422 NO_JOB_TYPE_INVALID`；未成功 → `409 NO_JOB_NOT_SUCCEEDED`；非 OPTIMAL/FEASIBLE → `409 NO_JOB_NOT_SOLVED`；输入不存在 → `409 INPUT_NOT_FOUND`；`iteration` 非整数 → `422 DES_FROM_NO_INVALID`；解池无该候选 → `422 NO_POOL_ITERATION_NOT_FOUND`；`DesBridgeError` → `422 exc.to_dict()`；等待终态非 SUCCEEDED → `409`。
* API（缺口）：未知 job → `404 JOB_NOT_FOUND`；有状态评估校验 plans 引用的 NO job 必须是 DB 来源且 project/scenario 与假设集一致，否则 `422 PLAN_SCOPE_MISMATCH`；`JobFinancialsError` → `422`；`TypeError/ValueError` → `422 GAP_EVALUATION_INVALID`。

## 3. 新增路由清单与既有断言变更（显式登记，非静默）

* **新增 3 条路由 / 3 个路径**（沿用 headless 统一 Token 鉴权）：
  1. `POST /api/v1/headless/des/from-no`
  2. `POST /api/v1/headless/assumptions/evaluate-gap-from-jobs`
  3. `POST /api/v1/headless/assumptions/{assumption_set_id}/evaluate-gap-from-jobs`
* headless 路由快照：**17 路径 / 18 条路由 → 20 路径 / 21 条路由**（实测 `headless-routes.json`），**仅追加上述 3 条**；路由快照断言 `test_existing_api_routes_untouched` 已显式同步（headless 路径 17 → 20），其余既有断言未改动。
* **MCP 未改动**：`engine/headless/mcp_server.py` 仍 6 个只读 / 计算型工具（`diagnose_infeasibility` / `evaluate_financial_gap` / `run_no_scenario` / `stress_test_des` / `validate_assumption_set` / `validate_network`），`SERVER_VERSION="4.1.2"`，`assert_read_only_tools()` 与 `WRITE_TOOL_KEYWORDS` 自检全绿，**未新增任何写库工具**。

## 4. 入口暴露

* **Headless API**：`/des/from-no`（同步业务体 `des_from_no_submit(...) -> (status_code, body)`，`dry_run` → 200 且不建任务；`wait=None` 读 payload `sync`，缺省异步 202）；`/assumptions/evaluate-gap-from-jobs`（无状态，`assumption_set_confirmed=false`）与 `/assumptions/{id}/evaluate-gap-from-jobs`（有状态，强制假设集确认门禁）。DB 来源输入一律再走 `enforce_run_gate`（零绕过）。
* **CLI**：`anylo stress-test from-no <no_job_id> [--iteration --replications --seed --des-config --dry-run --timeout-seconds --max-threads]`（Local / Remote 双后端；`--dry-run` 打印站点保留 / 剔除数与 `state_source`，正式跑打印 `NO→DES overlay：保留站点…剔除站点…`）；`anylo assumptions evaluate-gap-from-jobs`（打印 `plan_sources`）。
* **Python SDK**：`AnyloHeadlessClient.stress_test_des_from_no(no_job_id, *, iteration, replications, seed, des_config, dry_run=False, sync=True, timeout_seconds, max_threads, idempotency_key, webhook_url)`、`evaluate_financial_gap_from_jobs(payload, *, project_id, scenario_id, assumption_set_id)`。
* **MCP**：不暴露（严格只读 / 计算型）。

## 5. 实测（真实执行）

| 组 | 结果 | 日志 |
| --- | --- | --- |
| 新增单测 `tests/test_des_bridge.py`（23 条）+ `tests/test_job_financials.py`（18 条） | **41 passed / 0 failed / 4.05 s** | `no-to-des-pytest.log` |
| 4.2-2 定向端到端：API（3 条新用例 + 路由快照） | **4 passed / 0 failed / 48.03 s** | `e2e-4.2-2-only-api-pytest.log` |
| 4.2-2 定向端到端：CLI（第 8 组） | **1 passed / 0 failed / 38.80 s** | `e2e-4.2-2-only-cli-pytest.log` |
| 4.2-2 定向端到端：SDK（第 9 组） | **1 passed / 0 failed / 16.47 s** | `e2e-4.2-2-only-sdk-pytest.log` |
| 四入口全量端到端（`test_headless_api` + `test_headless_cli` + `test_headless_sdk` + `test_headless_mcp`） | **54 passed / 0 failed / 462.88 s** | `e2e-four-entries-pytest.log` |
| MCP 只读自检单跑（`tests/test_headless_mcp.py`，含 `test_mcp_initialize_ping_and_read_only_tool_list` 的 `assert_read_only_tools()` / `WRITE_TOOL_KEYWORDS` 断言） | **9 passed / 0 failed / 30.40 s** | `mcp-read-only-pytest.log` |
| NO/DES 核心回归（NO L0/L1/L2/L3 引擎与 kernel + cutover + 路径还原 + KPI 门禁 + 假设刷新 + DES 引擎/实验/基准 + 4.1-1 缺口 + 4.1-2 台账 + 4.2-1 GFA + 4.2-2 新增 + 解耦 + coordinator + manifest） | **333 passed / 0 failed / 262.97 s** | `regression-no-des-core.log` |
| `ruff check .` | **全绿（All checks passed!）** | `ruff-check.txt` |
| headless 路由清点 | **20 路径 / 21 条路由** | `headless-routes.json` |

## 6. 红线核验

* `engine/no/kernel.py` **250 行**（`[IO.File]::ReadAllLines().Count`）；`git diff HEAD -- engine/no/kernel.py` 为空。
* `output/project.sqlite` sha256 `57005a9906e52374f50d37458dd9382b3cf1693638fcfb1c2910c604fa633bf4`（35,422,208 字节）**未变**（全部测试与实测均用临时工程库）。
* `cases/` 只读、零案例硬编码（`tests/test_engine_decoupling.py` 通过）；NO-L0 基线指纹守护随回归通过。
* 未使用 `git add .` / `-A`；本轮**未提交、未推送**。
* 工作树变更面：`engine/no/des_bridge.py`（新）、`engine/no/postprocess/job_financials.py`（新）、`engine/headless/{jobs,cli,client}.py`、`web/api/routers/headless.py`、`tests/{test_des_bridge,test_job_financials}.py`（新）、`tests/test_headless_{api,cli,sdk}.py`、`docs/evidence/phase4/4.2-2-no-to-des/`、`docs/implementation-plan.md`。

## 7. 自行决定的边界（须复核）

1. **跨期开闭不一 → `NO_SITE_STATE_MIXED` fail-closed**（不做「取众数 / 取最后一期」的静默折中）。
2. **过滤后仍被引用但缺登记车道的站点对 → `DES_LANE_MISSING`**：比既有 DES 编译器「合成车道」更严格，遵循「绝不臆造车道 / 运价」红线。
3. **解池 `iteration>1` 候选表自 4.2-2 起随 NO 任务落盘到 `tables/pool_iter_XX/`**；旧任务缺该目录 → `POOL_ITERATION_ARTIFACTS_MISSING`；候选方案 `kpi_publishable=None`（不继承最优解的门禁结论）。
4. **附带 DES job 必须带 NO→DES overlay 来源且 `no_job_id` / `iteration` 与方案一致**，否则 `DES_JOB_NOT_BRIDGED` / `DES_JOB_PLAN_MISMATCH`（防止把无关压测结果挂到方案上）。
5. **MCP 未新增工具**（保持 6 个只读 / 计算型）。
6. `/no/solve` 为无状态端点，**有状态 NO job 只能来自 `/batches`**；因此有状态缺口评估要求 plans 引用的 NO job 是 DB 来源且作用域一致（`422 PLAN_SCOPE_MISMATCH`）。

## 8. 如实披露

1. **环境项（非代码回归）**：首轮回归出现 1 项失败 `tests/test_headless_coordinator.py::test_real_subprocess_solve_writes_manifest_and_artifacts`（`manifest["git_commit"] != "unknown"`），根因是本次会话的 PowerShell **PATH 未包含 git**（`Get-Command git` 为空，`engine/headless/manifest.py::collect_environment` 取不到提交号即记 `unknown`，属既定降级行为）。把 `C:\Program Files\Git\cmd`  prepend 到 PATH 后**全量重跑回归 = 333 passed**，**未改动任何断言或产品代码**。
2. **端到端案例的正面路径限制**：`bm_t1` 在 L0/L2/L3 实测结果表只有 NO 核心表（`demand` / `flows` / `inventory` / `supply` 及 L2/L3 的 `production` / `purchase` 等），**无 `revenue` / `working_capital` / `operating_sites` / `site_state`**（`modules` 不含 `facility_open_close`）；即使 `solution_pool_size=2`，`summary.solution_pool` 仍为空。因此 4.2-2 端到端里 overlay 一律 `state_source="none"` 全开、缺口评估必然命中「财务口径残缺：结果包缺少非空 revenue 明细」（`kpi_publishable=true` + `gap_publishable=false` + `gap_gate_reason`），`iteration>1` 只能走 `422` 负例；**真实「关闭站点 → 过滤 → DES」的正面路径由 `tests/test_des_bridge.py`（bm_t2 等）单测覆盖**。
3. **未重跑 17 分钟全仓回归**，按受影响面跑上表各组（新增单测 41 + 四入口全量 54 + NO/DES 核心 333）。
4. `tests/test_routing_and_gfa.py` 的 `route_coords is None` 仍按 4.2-1 结论单列为「**待查 GIS 折线项（非 4.2-1 回归、非容器停机）**」，本轮不动 `engine/routing/*`，也未重跑该文件（4.2-2 桥接本身离线可跑，不依赖路网）。
5. 本轮不含前端，4.4 仍为 Phase 4 最后切片；4.2-3（台账多类假设 + 自动翻译 overlay/config）按用户要求单列、**本轮未启动**。

## 9. 停步点

停在 **4.2-2 验收点**：不提交、不推送、不启动 4.2-3，等待确认。
