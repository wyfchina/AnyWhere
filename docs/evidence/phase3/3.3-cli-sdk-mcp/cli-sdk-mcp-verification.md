# Phase 3 / 3.3 三大可编程入口（CLI + Python SDK + 标准 MCP Server）+ DES 压测端点 验收记录

- 日期：2026-12-26
- 仓库：`C:\AI\Anylo`（远端 `github.com/wyfchina/AnyWhere.git`）
- 分支：`feat/phase3-headless-server`，HEAD `519d897`（3.2 已提交并推送）
- 3.3 改动状态：**已提交并推送**，`--no-ff` 合入 `main` 并打附注标签 `milestone/phase3-headless-complete`（按用户确认执行）
- 工具链：Python `C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，`PYTHONPATH=C:\AI\Anylo`，pytest 加 `-o addopts=""`
- 依赖口径：**零新增第三方依赖**（实测本机已装 `httpx` / `pandas` / `uvicorn` / `yaml` / `numpy`，未装 `mcp` / `typer`）→ CLI 用标准库 `argparse`、MCP 用标准库 JSON-RPC 2.0 over stdio、SDK 用 `httpx` + `pandas`

## 1. 交付物与实现要点

| 交付 | 文件（相对仓库根） | 要点 |
| --- | --- | --- |
| DES 压测端点 | `web/api/routers/headless.py`、`engine/headless/jobs.py` | 新增第 **11** 条路由 `POST /api/v1/headless/des/stress-test`；有状态（`project_id` + `scenario_id`）走 `enforce_run_gate` 运行硬门禁、无状态（JSON / ZIP 案例包）走物化 + 逐张校验 + 零 `ERROR` 硬门禁；复用 `HeadlessJobCoordinator` 子进程执行 `engine/des/` 多 Replication；产出 `otif_band`（mean / p10 / p50 / p90）、`ttr_band`（mean_days / p50_days / p90_days / max_days / triggered_mean_days / trigger_rate）与 `run_manifest.json`；`des_config` 非法一律 `422 CONFIG_INVALID`（`DesConfig(**overrides)` 提前 fail-closed） |
| CLI | `engine/headless/cli.py`、`pyproject.toml` | 纯标准库 `argparse`；`[project.scripts] anylo = "engine.headless.cli:main"`，同时支持 `python -m engine.headless.cli`；本地直连（进程内协调器）与远程（`--server` / `--token`，优先 `ANYLO_SERVER_URL` / `ANYLO_API_TOKEN`）双模式；子命令 `validate` / `solve no` / `batch` / `stress-test des` / `job status\|cancel\|manifest\|result`；退出码 `0` 成功 / `1` 运行期错误 / `2` 参数错误 / `3` 门禁阻断 / `4` 鉴权 / `5` 任务终态非 `SUCCEEDED` |
| Python SDK | `engine/headless/client.py`、`engine/headless/__init__.py` | `AnyloHeadlessClient`（`base_url` / `token` / `timeout` / `transport` / `client` 注入、上下文管理器）；方法 `validate` / `solve_no` / `stress_test_des` / `create_batch` / `get_batch` / `wait_batch` / `cancel_batch` / `get_job` / `wait_job` / `cancel_job` / `get_manifest` / `get_result` / `result_to_dataframes`；异常分层 `AnyloAuthError`（401/403）、`AnyloGateBlockedError`（409/422，携带单元格级 `validation_report` / `reason_code` / `error_code`）、`AnyloJobFailedError`；包顶层用 PEP 562 `__getattr__` **惰性导出**（worker 子进程启动不加载 `httpx` / `pandas`） |
| 标准 MCP Server | `engine/headless/mcp_server.py` | 零依赖 newline-delimited JSON-RPC 2.0 over stdio；`initialize`（回显 `protocolVersion`，支持 `2024-11-05` / `2025-03-26` / `2025-06-18`）、`notifications/initialized`（无响应）、`ping`、`tools/list`、`tools/call`；未实现方法 `-32601`、未知工具 / 未知参数 / 缺必填 `-32602`；工具错误走 `isError=true` + `structuredContent`；`main()` 把进程内 `sys.stdout` 改道 `stderr` 保护协议通道；`--mode local\|remote` / `ANYLO_MCP_MODE` 切换后端 |

### MCP 工具清单（严格 4 个只读 / 计算型，无任何写库工具）

| 工具 | 语义 |
| --- | --- |
| `validate_network` | 校验案例 / 案例包，返回结构化 `ValidationReport`（单元格级 `table` / `row_id` / `field` / `severity` / `code` / `message` / `hint`）；只读，不求解、不写库 |
| `run_no_scenario` | 执行 NO-L0~L3，返回目标分解、全路径 4 视图摘要、`kpi_publishable` 与 `run_manifest` 摘要；只计算，不改工程库主数据 |
| `diagnose_infeasibility` | 不可行案例返回结构化中文 IIS（冲突约束含类别 / 期 / 站点 / SKU / 中文描述 / 建议动作 + 变量界限）；可行时如实返回可行结论 |
| `stress_test_des` | 多 Replication 随机压测，返回 OTIF 置信带、TTR 分布与 `run_manifest` 摘要 |

自检：`assert_read_only_tools()` + `WRITE_TOOL_KEYWORDS`（`create` / `update` / `delete` / `remove` / `write` / `insert` / `import` / `commit` / `confirm` / `sync` / `cancel` / `modify` / `patch` / `upsert`）在启动与测试中拦截任何写库工具名。

### 门禁口径统一（无绕过路径）

`web/api/routers/headless.py` 抽取两个模块级共享函数，CLI / MCP 本地后端直接复用，**不另立门禁口径**：

- `_prepare_job_input(payload, zip_bytes, cfg, *, project_id="", scenario_id="")`：有状态走 `enforce_run_gate`，无状态走物化 + `_load_and_validate` + `_enforce_zero_error`；只给一个 id → `422 BAD_REQUEST`；
- `_build_batch_requests(cfg, payload, *, project_id, scenario_id, level, variants, include_paths)`：`des_stress_test` 与 `create_batch` 均改为调用它们，端点行为不变。

## 2. 三套真实端到端测试（全部真实执行）

| 套件 | 结果 | 方式 | 日志 |
| --- | --- | --- | --- |
| `tests/test_headless_cli.py` | **5 passed / 0 failed / 56.18 s** | 真实子进程 `subprocess.run([sys.executable, "-m", "engine.headless.cli", ...])` | `cli-pytest.log` |
| `tests/test_headless_sdk.py` | **10 passed / 0 failed / 47.80 s** | 真实 `uvicorn.Server` 线程 + 真实 lifespan + 真实协调器子进程；另含 `client=TestClient` 无端口注入 | `sdk-pytest.log` |
| `tests/test_headless_mcp.py` | **7 passed / 0 failed / 16.38 s** | 真实 `python -m engine.headless.mcp_server` 子进程，真实 stdin/stdout JSON-RPC 2.0 管道 | `mcp-pytest.log` |

覆盖要点：

- **CLI**：`validate` 通过（exit 0）与含 `ERROR` 案例（exit **3**，stderr 输出单元格级 `[ERROR] E_RANGE demand_orders.trace_id=T1-ORD-001.order_qty`）；`solve no --level L0 --include-paths` 产出 `solve_status=OPTIMAL`、`objective_total=5794.9848`、`service_level=1.0`、`kpi_publishable=True`、全路径 4 视图与 `run_manifest`；`batch` 帕累托推荐；`stress-test des` 返回 `COMPLETED` + `otif_band`；`job status|cancel|manifest|result`；`[project.scripts]` 入口声明校验。
- **SDK**：全部方法实跑；鉴权错误（401/403 → `AnyloAuthError`）；`422` / `409` 门禁异常携带单元格级 `validation_report`；`result_to_dataframes()` 还原全路径 4 视图 `DataFrame`；`cancel_job` 真实终止子进程树；DES 非法配置 `422`；`manifest` JSON 可序列化。
- **MCP**：`initialize → tools/list → tools/call` 全流程；**断言工具清单无任何写库越权工具**；`validate_network` 的 `ERROR` 阻断；`diagnose_infeasibility` 中文 IIS；可行案例如实返回可行；`stress_test_des` 置信带；协议错误（`-32601` / `-32602`）。

共享夹具：`tests/headless_support.py`（`make_case_copy` 临时副本 + DEFAULT 班次阶梯行、`make_error_case`、`make_infeasible_case`、`make_project_config`、`sync_and_confirm`、`prepare_project`、`SOLVE_CONFIG`、`INFEASIBLE_CONFIG`）——`cases/` 只读目录未改动，工程库一律用临时 DB，**未指向** `output/project.sqlite`。

## 3. Phase 3 终验（全仓）

| 项 | 结果 | 证据 |
| --- | --- | --- |
| 全仓后端回归 | **558 passed / 2 failed / 1051.66 s**（断言更新**前**的一轮，见下） | `phase3-full-regression.log` |
| 断言更新后复跑 `tests/test_headless_api.py` | **15 passed / 0 failed / 89.65 s** | `headless-api-pytest.log` |
| `tests/test_engine_decoupling.py` | **4 passed / 0 failed / 6.87 s** | `decoupling-pytest.log` |
| `ruff check .`（全仓，断言更新后复跑） | All checks passed | `ruff-check.txt` |
| `npm run build`（`web/ui`，`tsc -b && vite build`） | 通过（2271 modules，built in 9.77 s） | `web-ui-build.log` |
| `engine/no/kernel.py` 行数 | **250**（红线 < 400） | `quality-gates.txt` |
| `output/project.sqlite` | sha256 `57005a9906e52374f50d37458dd9382b3cf1693638fcfb1c2910c604fa633bf4`，35,422,208 字节（与锁定基线一致，**未改动**） | `quality-gates.txt` |
| 分支 / HEAD | `feat/phase3-headless-server` / `519d897`（3.3 未新增提交） | `quality-gates.txt` |

### 两项失败如实披露

1. **`tests/test_headless_api.py::test_existing_api_routes_untouched`（结构性，已按确认收口）**
   3.2 的快照断言为「headless 路由集合 **恰为** 10 条」，3.3 按要求新增第 11 条 `POST /api/v1/headless/des/stress-test` 后该断言必然失败。实测差异**仅为**「多出 `/api/v1/headless/des/stress-test`」，即 **3.2 既有 10 条路由全部在位、零破坏**。
   经用户确认，**显式**把预期集合更新为 11 条（仅追加 `/api/v1/headless/des/stress-test`，其余断言保持不变，非静默修改）；复跑 `tests/test_headless_api.py` **15 passed / 0 failed / 89.65 s**，`ruff check .` 全绿。
2. **`tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`（路网环境依赖，仍未记 PASS）**
   失败点 `assert gis_body["arcs"][0]["route_coords"] is not None`——本机 GraphHopper 停机，路网几何无法返回（与 Phase 2 终验同一项）。按既有约定如实标注、**不记 PASS**，不重启路网容器。

> 组合回归口径（如实登记）：本轮**未**重跑 17 分钟全仓回归。`phase3-full-regression.log` 是断言更新**前**的一轮（558 passed / 2 failed）；断言更新后按受影响面单独复跑 `tests/test_headless_api.py`（15/15 全绿）+ `ruff check .`（全绿）。除路网环境项外，无其他未复跑验证项。

## 4. 本轮实现修正（验收过程中发现，均已修正并透明留痕）

1. **目录输入保真**：目录若转成 JSON 表字典会丢失 `case.yaml` 的 `horizon_start` / `horizon_weeks` / `scenarios/`，实测导致 worker 报「有 3 条需求超出计划期」。改为 `pack_case_zip(case_dir)` 原样打包目录，`_split_case_input` 对目录一律走 ZIP 案例包（`read_case_tables` 仅供显式 `tables=` 使用）。
2. **协调器构造**：`HeadlessJobCoordinator.__init__` 为全关键字参数（`db_url_or_path=` / `runs_dir=` / `max_concurrency=` / `repo_root=`），初版位置传参触发 `TypeError` 后已改。
3. **SDK 传输注入收敛**：`httpx.ASGITransport` 是异步专用（只有 `aclose()`），注入同步客户端时 `httpx.Client.close()` 抛 `AttributeError`。SDK 侧文档化「`transport` 须为同步可用 transport，ASGI 应用请用 `client=` 注入 `TestClient`」，并改为**按请求附带 `Authorization`**（注入外部客户端时令牌仍生效）；测试同步改为 `client=TestClient` 无端口注入。

## 5. 口径披露与遗留

- DES 任务 `input_sha256` 为 `null`（无 NO IR 指纹口径，**未新造哈希口径**）；DES 摘要新增 `otif_band` / `ttr_band` 会改变 DES 任务 `output_sha256`（无锁定基线），3.1 / 3.2 回归已复跑确认无既有断言受影响。
- 实测 `ttr_band` 全 0 是因为测试 / 冒烟使用 `enable_disruptions=false`；要非零 TTR 需启用中断或注入 `stochastic_disruptions`。
- `/batches` 的 DB 来源仍只支持 L0（延续 3.2 边界）。
- CLI 本地模式语义为「进程内协调器 + 复用 API 端点同一套硬门禁」，远程模式走 SDK；MCP 通过 `--mode` / `ANYLO_MCP_MODE`（默认 `local`）切换。
- 3.3 全部改动**已提交并推送**，`--no-ff` 合入 `main` 并打附注标签 `milestone/phase3-headless-complete`；`tests/test_headless_api.py` 的路由快照断言按确认显式更新为 11 条。

## 6. 3.3 改动清单

新增：

- `engine/headless/cli.py`
- `engine/headless/client.py`
- `engine/headless/mcp_server.py`
- `tests/headless_support.py`
- `tests/test_headless_cli.py`
- `tests/test_headless_sdk.py`
- `tests/test_headless_mcp.py`
- `docs/evidence/phase3/3.3-cli-sdk-mcp/`

修改：

- `engine/headless/__init__.py`（SDK 符号惰性导出 + `__all__`）
- `engine/headless/jobs.py`（`import numpy as np`；`run_des_stress_job` 增加 `otif_band` / `ttr_band`）
- `web/api/routers/headless.py`（`DesConfig` 导入、`_des_config_overrides`、`POST /des/stress-test`；抽取 `_prepare_job_input` / `_build_batch_requests` 供 CLI / MCP 复用）
- `pyproject.toml`（`[project.scripts] anylo = "engine.headless.cli:main"`）
- `tests/test_headless_api.py`（按确认**显式**把 headless 路由快照断言由 10 条更新为 11 条，仅追加 `/des/stress-test`，其余断言不变）
