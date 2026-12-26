# Phase 3 / 3.2 版本化 Headless OpenAPI（`/api/v1/headless/*`）验收记录

- 日期：2026-12-26
- 仓库：`C:\AI\Anylo`（远端 `github.com/wyfchina/AnyWhere.git`）
- 分支：`feat/phase3-headless-server`，HEAD `2baff1d`（3.0 + 3.1 已推送）
- 3.2 改动状态：**未提交、未推送**（按验收点约定停在确认前）
- 工具链：Python `C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，`PYTHONPATH=C:\AI\Anylo`，pytest 加 `-o addopts=""`

## 1. 挂载路由（实测 10 条，全部在 `/api/v1/headless` 前缀下）

| 方法 | 路径 |
| --- | --- |
| POST | `/api/v1/headless/validate` |
| POST | `/api/v1/headless/no/solve` |
| POST | `/api/v1/headless/batches` |
| GET | `/api/v1/headless/batches/{batch_id}` |
| POST | `/api/v1/headless/batches/{batch_id}/cancel` |
| GET | `/api/v1/headless/jobs` |
| GET | `/api/v1/headless/jobs/{job_id}` |
| POST | `/api/v1/headless/jobs/{job_id}/cancel` |
| GET | `/api/v1/headless/jobs/{job_id}/manifest` |
| GET | `/api/v1/headless/jobs/{job_id}/result` |

既有 `/api/*`（`/api/health`、`/api/projects`、`/api/sop/*`、`/api/runs/*` 等）路由清单与行为不变；
headless 路由只挂在 `api_router` 下的 `/v1/headless` 子前缀，二者互不冲突。

## 2. 六组端到端验收（`tests/test_headless_api.py`）

实跑：**15 passed / 0 failed / 115.84 s**（日志：`headless-api-pytest.log`）

| 组 | 用例 | 结论 |
| --- | --- | --- |
| ① 鉴权矩阵 | `test_auth_matrix_loopback_token_and_remote` | 未配 token：回环 200、非回环 `403 FORBIDDEN`；配置后无头/错头 `401`（带 `WWW-Authenticate: Bearer`）、正确 Bearer 200；配置后回环不再豁免 |
| ② 无状态 `/validate` + `/no/solve` | `test_validate_json_ok_and_error_input_blocked`、`test_solve_json_sync_returns_paths_and_manifest`、`test_solve_zip_package_sync`、`test_solve_blocks_error_input_even_with_skip_gate`、`test_infeasible_case_returns_structured_chinese_iis` | JSON 与 ZIP 均跑通并产出全路径 4 视图（`tables/paths/*.csv`）+ `run_manifest` 摘要；含 ERROR 输入 `422` 硬阻断（请求体带 `skip_gate` / `force` / `allow_errors` 仍阻断，且**未创建任何任务**）；不可行案例任务 `SUCCEEDED`、求解状态 `INFEASIBLE`、返回结构化中文 IIS（`constraints` 带 `description_zh` + `suggested_action_zh`，`var_bounds` 带 `description_zh`） |
| ③ 幂等 | `test_solve_idempotency_key_returns_same_job`、`test_batch_idempotency_key_returns_same_batch` | 相同 `Idempotency-Key` 重复 `POST /no/solve` 与 `POST /batches` 返回原 ID（`created=false`），任务总数不增加、不重复求解 |
| ④ 批跑与取消 | `test_batch_matrix_runs_concurrently_with_pareto_table`、`test_batch_requires_run_gate_confirmation`、`test_cancel_running_job_via_api_kills_process_tree`、`test_cancel_batch_via_api_kills_running_children` | 8 组情景矩阵（需求乘子 4 组 + 显式变体：不允许缺货 / 候选站点三态 CONSIDER / EXCLUDE / 首期需求乘子）并发跑通，8/8 `SUCCEEDED`；返回子项进度、横向对比表与帕累托非支配标记（轴：`objective_total` 最小化 × `service_level` 最大化，`recommended` 唯一）；未确认输入版本的工程被 `enforce_run_gate` 拒绝（`409`）；运行中 `POST /jobs/{id}/cancel` 与 `POST /batches/{id}/cancel` 真实终止 worker 与派生辅助进程（`tasklist` 核验进程消失），清单状态 `CANCELLED` |
| ⑤ Webhook | `test_webhook_success_retry_and_unreachable_target`、`test_webhook_rejects_non_http_scheme` | 本地临时 HTTP 接收器：前 2 次 500、第 3 次 200 → 3 次尝试后成功投递并留痕；目标不可达（`http://127.0.0.1:9/hook`）3 次尝试全失败但任务仍 `SUCCEEDED`；非 http/https 地址 `422 WEBHOOK_INVALID` 且不创建任务 |
| ⑥ 既有 `/api/*` 零破坏 | `test_existing_api_routes_untouched` + 回归套件 | headless 路由集合恰为上表 10 条且全部在 `/api/v1/headless` 下；`/api/health`、`/api/projects` 正常 |

取消用例说明：长耗时任务通过协调器直接登记（3.1 诊断性 `hold_seconds` / `hold_child` 钩子），
**被测对象是 HTTP 取消端点本身**——必须真实终止子进程树；公开 API 请求体不暴露任何诊断钩子。

夹具说明：真实案例 `cases/benchmarks/bm_t1_single_chain` 在**临时副本**中补 DEFAULT 班次阶梯行
（`cases/` 只读目录未改动）；`/batches` 用**临时 project DB + 临时 cases_dir**（`sync_workspace_to_db` 导入）
后调用 `confirm_scenario_inputs` 确认输入版本，**未指向** `output/project.sqlite`。

## 3. 回归与质量门

| 项 | 结果 |
| --- | --- |
| 既有 `/api/*` 与 3.1 回归（`test_m41_api.py`、`test_p33_run_gate.py`、`test_solver_backends_and_iis.py`、`test_engine_decoupling.py`、`test_headless_manifest.py`、`test_headless_coordinator.py`） | **58 passed / 0 failed / 208.50 s**（日志：`regression-existing-api.log`） |
| `ruff check .`（全仓） | All checks passed |
| `engine/no/kernel.py` 行数 | 250（阈值 < 400） |
| `output/project.sqlite` | sha256 `57005a9906e52374f50d37458dd9382b3cf1693638fcfb1c2910c604fa633bf4`，35,422,208 字节（与锁定基线一致，未被改动） |
| 分支 / HEAD | `feat/phase3-headless-server` / `2baff1d`（未新增提交） |

## 4. 3.2 改动清单（未提交）

新增：
- `engine/headless/inputs.py`（JSON 表字典物化 / ZIP 解压 / `BundleView` / 变体 overlay）
- `engine/headless/validation.py`（零 ERROR 硬门禁校验组合 + `report_payload`）
- `engine/headless/webhook.py`（`deliver_webhook` + `WebhookNotifier`）
- `web/api/routers/headless.py`（10 条路由 + 鉴权依赖 + 门禁 + 批跑/帕累托 + manifest/result）
- `tests/test_headless_api.py`（6 组端到端验收）

修改：
- `engine/headless/jobs.py`（`resolve_extra_frames` / `compile_no_ir(..., extra=)` / `run_no_job` 的 variant、include_paths、service、solution_pool、no_tables_path）
- `engine/headless/coordinator.py`（可选 `notifier` + 终态回调钩子；3.1 行为不变）
- `engine/headless/__init__.py`（导出扩展）
- `web/api/config.py`（`headless_state_db` / `headless_max_concurrency` / `headless_enabled` + `resolve_headless_state_db`）
- `web/api/main.py`（lifespan 内建协调器与通知器生命周期 + 挂载 headless 路由）

## 5. 本轮两处实现修正（验收过程中发现）

1. **布尔参数归一**：ZIP / multipart 路径的 `sync`、`include_paths` 来自查询串/表单字符串，
   原实现 `bool("false")` 恒为真；新增 `_as_bool`（`1/true/yes/on` 为真），并允许 `config` 以 JSON 字符串传入。
2. **批次读端点先推进调度**：`GET /batches/{id}` 原先直接读库，批次汇总状态可能落后于子任务终态
   （实测全部子项终态时批次仍为 `RUNNING`）；改为读之前先 `coordinator.poll()`（与取消端点一致）。

## 6. 遗留与边界（未在本切片处理）

- `/batches` 的 DB 来源只支持 L0（`warehouse_capacities` / `transport_capacity_pools` / `monthly_demand_plan`
  不是 DB 表；班次阶梯与 11 张 NO 表由 worker 侧补齐）——验收矩阵按 L0 实跑；
- 取消/超时验收沿用 3.1 诊断钩子，公开 API 不暴露；
- 3.3（CLI / SDK / MCP）**未启动**。
