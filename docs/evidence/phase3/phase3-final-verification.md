# NO-First Phase 3 终验报告（Headless Server 与可编程底座）

- 日期：2026-12-26
- 仓库：`C:\AI\Anylo`（远端 `github.com/wyfchina/AnyWhere.git`）
- 分支：`feat/phase3-headless-server`；`main` = `origin/main` = `15a660a`（标签 `milestone/phase2-no-engine-complete`）
- 提交基线：3.0 + 3.1 = `2baff1d`；3.2 = `519d897`（已提交并推送）；**3.3 已提交并推送，`--no-ff` 合入 `main` 并打附注标签 `milestone/phase3-headless-complete`**
- 工具链：Python `C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，`PYTHONPATH=C:\AI\Anylo`，pytest 加 `-o addopts=""`

## 1. 切片总览

| 切片 | 内容 | 状态 | 证据（相对仓库根） |
| --- | --- | --- | --- |
| 3.0 | Phase 2 遗留顺手补齐：纯分销采购接入 `path_reconstructor`、过时 assumptions 文案清理 | 已提交 `2baff1d` | `docs/evidence/phase3/3.0-path-reconstructor/` |
| 3.1 | 子进程隔离 Worker 池 + 持久化任务状态机 + `run_manifest.json` 审计底座 + 鉴权预留 | 已提交 `2baff1d` | `docs/evidence/phase3/3.1-worker-manifest/` |
| 3.2 | 版本化 Headless OpenAPI（`/api/v1/headless/*` 10 条路由）+ 批跑 / 帕累托 / Webhook | 已提交并推送 `519d897` | `docs/evidence/phase3/3.2-headless-api/` |
| 3.3 | DES 压测端点（第 11 条路由）+ CLI + Python SDK + 标准 MCP Server | **已提交并推送，合入 `main` + 标签** | `docs/evidence/phase3/3.3-cli-sdk-mcp/` |

## 2. 各切片实测结果

### 3.0（零破坏）

- **3.0-1**：`engine/no/postprocess/path_reconstructor.py` 纳入 `direct_supply_procurement`；新增 `tests/test_no_path_reconstructor_direct_supply.py` **5 项全绿**；既有 CTS **113 = 113** 条路径对账复跑，差异收敛至浮点噪声（profit 3.64e-12、purchase 9.09e-13）、notes 未变。
- **3.0-2**：新增 `engine/no/assumptions.py::refresh_unmodeled_assumptions`；`tests/test_no_assumptions_refresh.py` **7 项全绿**（含 L0 基线指纹 `51e238a9…` 守护）；NO-only 锁定对账 `numeric_all_ok = true`、输入 / 输出指纹 identical。

### 3.1（子进程隔离 + 审计底座）

- Q8-A 零破坏持久化：旧库副本三向验证 `passed = true`（原件 sha256 `57005a99…` 未改动，39 表 → 53 表，**既有表差异「无（全等）」**，回滚后逐表全等）。
- 单测：`tests/test_headless_manifest.py` **11 项**、`tests/test_headless_coordinator.py` **12 项**（全部真实子进程）。
- 6 项必测场景（取消杀进程树、1.5 s 短超时 `TIMED_OUT`、`max_concurrency=2` + 幂等、L0/L2/L3 各跑两次指纹逐位一致、三向验证）全部实跑通过。
- 核心回归 14 个文件 **175 项 / 0 失败 / 0 错误**（202.94 s）；`ruff check .` 全绿；`kernel.py` 250 行；L0 指纹未漂移。
- 如实披露：首轮取证实跑期间本地设备连接中断，出现 1 项失败（`test_idempotency_key_returns_same_job_without_solving_twice`）与 2 项 `ruff I001`；ruff 两处已按最小改动修正，该用例单独复跑与全量复跑均通过，**根因未定位**。

### 3.2（版本化 Headless OpenAPI）

- `tests/test_headless_api.py` **15 项 / 0 失败 / 115.84 s**（鉴权矩阵、无状态校验 / 求解、幂等、批跑与取消、Webhook、既有 `/api/*` 零破坏）。
- 回归 `test_m41_api.py` / `test_p33_run_gate.py` / `test_solver_backends_and_iis.py` / `test_engine_decoupling.py` / `test_headless_manifest.py` / `test_headless_coordinator.py` 共 **58 项 / 0 失败 / 208.50 s**。
- 验收过程中两处实现修正（`_as_bool` 布尔归一；`GET /batches/{id}` 读前先 `coordinator.poll()`）。
- 状态：已提交 `519d897` 并带代理推送至 `origin/feat/phase3-headless-server`（`2baff1d..519d897`）。

### 3.3（三大可编程入口）

- `tests/test_headless_cli.py` **5 passed / 56.18 s**（真实子进程 CLI）；`tests/test_headless_sdk.py` **10 passed / 47.80 s**（真实 uvicorn + 真实协调器子进程 + TestClient 无端口注入）；`tests/test_headless_mcp.py` **7 passed / 16.38 s**（真实子进程 stdin/stdout JSON-RPC 2.0）。
- MCP 严格只暴露 4 个只读 / 计算型工具（`validate_network` / `run_no_scenario` / `diagnose_infeasibility` / `stress_test_des`），测试断言**无任何写库越权工具**。
- 详情见 `docs/evidence/phase3/3.3-cli-sdk-mcp/cli-sdk-mcp-verification.md` / `.json`。

## 3. Phase 3 终验门槛（全仓，真实执行）

| 门槛 | 结果 | 证据 |
| --- | --- | --- |
| 全仓后端回归（断言更新**前**） | **558 passed / 2 failed / 1051.66 s** | `docs/evidence/phase3/3.3-cli-sdk-mcp/phase3-full-regression.log` |
| 断言更新后复跑 `tests/test_headless_api.py` | **15 passed / 0 failed / 89.65 s** | `.../headless-api-pytest.log` |
| `tests/test_engine_decoupling.py` | **4 passed / 0 failed / 6.87 s** | `.../decoupling-pytest.log` |
| `ruff check .`（断言更新后复跑） | All checks passed | `.../ruff-check.txt` |
| `npm run build`（`web/ui`） | 通过（`tsc -b && vite build`，2271 modules） | `.../web-ui-build.log` |
| `engine/no/kernel.py` < 400 行 | **250 行** | `.../quality-gates.txt` |
| `output/project.sqlite` 哈希未变 | sha256 `57005a99…`，35,422,208 字节，**未改动** | `.../quality-gates.txt` |
| 3.3 新增路由不破坏 3.2 | 3.2 既有 10 条全部在位，仅多出第 11 条 `/des/stress-test` | `.../phase3-full-regression.log` |

### 两项失败处置

1. `tests/test_headless_api.py::test_existing_api_routes_untouched` —— 3.2 的「headless 路由集合恰为 10 条」快照断言与 3.3 新增第 11 条路由**结构性冲突**，实测差异仅为多出 `/api/v1/headless/des/stress-test`。经确认**显式**更新为 11 条（仅追加该路径，其余断言不变，非静默修改），复跑 `tests/test_headless_api.py` **15/15 全绿**、`ruff check .` 全绿，**已收口**。
2. `tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints` —— `route_coords is None`，本机 GraphHopper 停机的路网环境依赖（与 Phase 2 终验同一项），按既有约定如实标注、**不记 PASS**、不重启路网容器。

> 组合回归口径（如实登记）：断言更新后**未**重跑 17 分钟全仓回归，按受影响面单独复跑 `tests/test_headless_api.py`（15/15）+ `ruff check .`（全绿）；除路网环境项外无其他未复跑验证项。

## 4. 口径披露

- DES 任务 `input_sha256` 为 `null`（无 NO IR 指纹口径，未新造哈希口径）；DES 摘要新增 `otif_band` / `ttr_band` 会改变 DES 任务 `output_sha256`（无锁定基线），3.1 / 3.2 回归已复跑确认无既有断言受影响。
- 实测 `ttr_band` 全 0 因测试使用 `enable_disruptions=false`。
- `/batches` 的 DB 来源仍只支持 L0；取消 / 超时验收沿用 3.1 诊断钩子，公开 API 不暴露。
- 3.3 **零新增第三方依赖**（CLI 用 `argparse`、MCP 用标准库 JSON-RPC、SDK 用既有 `httpx` + `pandas`）。

## 5. 结论与收口

- Phase 3（3.0 / 3.1 / 3.2 / 3.3）实现与验收均已完成；3.3 三套端到端测试 **22 项全绿**，质量门（ruff / npm build / kernel 行数 / `project.sqlite` 哈希 / 解耦守护）全绿。
- 结构性断言（10 → 11 条路由）经确认显式更新并复跑 `tests/test_headless_api.py` **15/15 全绿**；路网环境项按既有约定如实标注、不记 PASS。
- **已收口**：3.3 提交并带代理推送至 `origin/feat/phase3-headless-server`；`--no-ff` 合入 `main`；在合并后的 `main` 节点打附注标签 `milestone/phase3-headless-complete`；`main` 与标签均已推送至 `origin`。
- **停步点**：停在 **Phase 4（高管商业假设层 + AOP 财务缺口 + GFA→NO→DES 全链路闭环）** 启动前，等待下一步指令。
