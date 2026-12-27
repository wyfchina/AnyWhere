# 第三方独立审计修复 v2 验收报告（`fix/audit-remediation-v2`）

* **基线**：`main@4572710d1ee2f7444b4b2afd261fbadeb21dd70b`（parents `e3d5577` + `8e64641`；附注标签 `milestone/phase4-audit-remediated`）
* **分支**：`fix/audit-remediation-v2`（自 `main@4572710` 新建；**HEAD 仍为 `4572710`，`git rev-list --count main..HEAD = 0`**）
* **范围**：第二轮第三方独立复验唯一遗留项 **P1-3「自动回退降级告警透传」** + 顺手小修「SDK 回环地址免走系统代理」+ 端点级 A/B/C 回归单测
* **状态**：**停在验收点——未提交、未推送、未合入 main**
* **时间**：2026-12-27（北京时间）

---

## 1. 修复口径与实现（最小范围）

改动共 **6 文件 / +385 −6**（源文件 5 个：**+41 −3**；测试文件 1 个：**+344 −3**，含模块 docstring 与 import 段）。

| 文件 | 改动 |
| --- | --- |
| `engine/routing/gfa.py` | `GfaResult` 新增 `degradation_warning: str \| None = None` 并纳入 `to_dict()`；`_solve_gfa_from_matrix` 新增入参 `degradation_warning: str \| None = None`，**非空时**写入结果字段并向 `notes` 追加一条中文警示 `路网降级告警：…`（便于现有读取 `notes` 的前端 / 日志自动呈现）；`run_greenfield_analysis` 与 `run_gfa_k_sweep` 传入 `mat.degradation_warning` |
| `web/api/routers/routing.py` | `POST /api/routing/gfa` 顶层响应补充 `"degradation_warning": res.degradation_warning`（与 `/api/routing/od-matrix` 同口径；`result.degradation_warning` 亦有值） |
| `web/api/routers/headless.py` | `POST /api/v1/headless/gfa/apply` 的 `gfa` 块与顶层响应均补充 `"degradation_warning": result.degradation_warning`（dry_run 早退与正式落库共用同一 `body`，两条路径均覆盖） |
| `engine/headless/cli.py` | `gfa apply` 在 `degradation_warning` 非空时打印到 **stderr**（`[anylo] 路网降级告警：…（当前结果为球面近似降级结果）`） |
| `engine/headless/client.py` | `client is None` 且 `base_url` 的 hostname 为回环地址（`localhost` / `::1` / `127.*`）时给 `httpx.Client` 传 `trust_env=False`（与 `GraphHopperProvider._is_loopback` 同口径）；**注入外部 client 时行为不变**；远端 `base_url` 仍 `trust_env=True` |
| `tests/test_audit_remediation_routing.py` | 新增 v2 端点级 A/B/C 场景与 SDK 回环免代理单测（**全部为新增用例，未改动任何既有断言**） |

**口径约束（已严格遵守）**：不改任何其他路由或求解逻辑；无降级（如正常 GraphHopper）时 `degradation_warning` 为 `None`；未静默修改任何既有断言。

---

## 2. 新增单测（`tests/test_audit_remediation_routing.py`）

| 用例 | 口径 |
| --- | --- |
| `test_p13_v2_scenario_a_graphhopper_reachable_has_no_warning` | **场景 A**：设置 `HTTP_PROXY` / `HTTPS_PROXY` / `http_proxy` / `https_proxy` 指向不可达端口且删除 `NO_PROXY`，起**真实回环 mock GraphHopper**（`/health` + `/info` + `/nearest` + `POST /matrix`）→ `/api/v1/headless/gfa/apply` 与 `/api/routing/gfa` 均 200、`routing_provider="graphhopper"`、`degradation_warning is None`（gfa 块 / result / 顶层三处） |
| `test_p13_v2_scenario_b_explicit_unreachable_503_and_zero_writes` | **场景 B**：显式 `routing_mode="graphhopper"` 且不可达 → `dry_run=false` 返回 **503 `ROUTING_PROVIDER_UNAVAILABLE`**（`/api/routing/gfa` 同为 503），并断言数据库 `sites` / `site_facility_options` **零写入** |
| `test_p13_v2_scenario_c_auto_fallback_carries_warning` | **场景 C**：`routing_mode="auto"` 且不可达 → `/api/routing/gfa` 200 + `haversine` + 告警非空；headless `dry_run=true` 与 `dry_run=false` **两条路径**均 200 + `haversine` + `gfa.degradation_warning` 与顶层 `degradation_warning` 非空且一致，`notes` 含「降级」中文警示 |
| `test_sdk_loopback_base_url_ignores_env_proxy` | SDK 回环 `base_url` 在 `HTTP_PROXY` / `HTTPS_PROXY` 下 `trust_env is False` 且真实请求打到回环服务成功；远端 `base_url` 仍 `trust_env is True`（口径不变） |

---

## 3. 实测结果（真实执行）

| 项目 | 结果 | 证据 |
| --- | --- | --- |
| `tests/test_audit_remediation_routing.py` | **13 passed** / 62.95 s（v1 9 项 + v2 4 项） | `pytest-audit-remediation-routing.log` |
| `tests/test_gfa_apply.py` | **11 passed** / 13.05 s | `pytest-test_gfa_apply.log` |
| `tests/test_engine_decoupling.py` | **4 passed** / 12.71 s | `pytest-test_engine_decoupling.log` |
| `tests/test_headless_cli.py` | **11 passed** / 340.18 s | `pytest-test_headless_cli.log` |
| `tests/test_headless_api.py`（含 `auth_matrix`） | **32 passed** / 297.39 s | `pytest-test_headless_api.log` |
| `tests/test_headless_sdk.py`（含 `sdk_auth_errors`） | **17 passed** / 134.58 s | `pytest-test_headless_sdk.log` |
| **默认代理环境**（`HTTP_PROXY=HTTPS_PROXY=http://127.0.0.1:7897`、**不设** `NO_PROXY`）下 `sdk_auth_errors` | **1 passed** / 9.44 s | `pytest-sdk-auth-errors-proxy-env.log` |
| 同环境 `auth_matrix` | **1 passed** / 4.72 s | `pytest-api-auth-matrix-proxy-env.log` |
| L0 基线指纹守护（`test_no_assumptions_refresh.py` + `test_no_cutover_compiler_l3.py`） | **22 passed** / 2.81 s | `pytest-l0-fingerprint-guards.log` |
| `ruff check .` | **All checks passed!** | `ruff-check.log` |

### 3.1 反向对照（证明新增用例非空转）

在 `main@4572710` 的**隔离 worktree**（修复前源码 + 本轮新增测试）中复跑 v2 4 项：

```
F.FF   → 3 failed, 1 passed, 9 deselected, 53.18 s
```

* 场景 A：`KeyError: 'degradation_warning'`（gfa 块缺字段）
* 场景 C：`KeyError: 'degradation_warning'`（`result` 缺字段）
* SDK：`assert True is False`（`trust_env` 仍为 `True`）
* 场景 B：**通过**（fail-closed 为 v1 既有行为，属回归守护）

隔离 worktree 已 `git worktree remove --force` + `git worktree prune`，`git worktree list` 仅剩主工作区 `C:/AI/Anylo`。证据：`negative-control-pre-fix.log`。

### 3.2 代理环境反事实

```
ENV_HTTP_PROXY=http://127.0.0.1:7897   ENV_NO_PROXY=None
trust_env=True  -> HTTP 502
trust_env=False -> HTTP 200
```

同一回环服务下，修复前口径（`trust_env=True`）会被系统代理劫持返回 502，修复后口径直连 200——与 `sdk_auth_errors` 在默认代理环境通过的结果互为印证。证据：`redline-check.log`（末段）与 `check_proxy_counterfactual.py`。

---

## 4. 红线核验

| 红线 | 结果 |
| --- | --- |
| `output/project.sqlite` 原件 | sha256 `57005A9906E52374F50D37458DD9382B3CF1693638FCFB1C2910C604FA633BF4`、35,422,208 字节 —— **未变** |
| `engine/no/kernel.py` | **250 行**（非空 225 行），`git diff` 为空 |
| MCP 只读工具 | **6 只读工具**（`validate_network` / `run_no_scenario` / `diagnose_infeasibility` / `stress_test_des` / `validate_assumption_set` / `evaluate_financial_gap`），`assert_read_only_tools()` **PASS** |
| L0 基线指纹 `51e238a9…` | 守护 **22 passed**，未漂移 |
| 零 DDL | 本轮 diff 内 `CREATE TABLE` / `ALTER TABLE` / `DROP TABLE` 命中 **0** |
| headless 路由快照 | **27 路径 / 28 路由**，与已入库快照 `docs/evidence/phase4/4.4-executive-ui/headless-routes.json` **逐条一致**（`ROUTES_IDENTICAL_TO_SNAPSHOT=True`） |
| `cases/` | **零改动** |
| Git 纪律 | 未执行任何暂存 / 提交 / 推送 / 合入；全程未使用 `git add .` / `-A` |

---

## 5. 如实披露

1. `redline-check.log` 中 `KERNEL_TOTAL_LINES=225` 一行为 PowerShell `Measure-Object -Line` **忽略空行**所致；同文件已追加 Python `splitlines()` 口径复核：**250 行**（非空 225 行，与 v1 记录一致）。
2. 反向对照的 3 项失败为**预期结果**（用于证明新增用例能检出缺失的透传），非本轮缺陷。
3. 场景 A 的 mock GraphHopper 仅覆盖 `/health` + `/info` + `/nearest` + `POST /matrix`；本轮 GFA 配置 `include_route_polylines=False`（`GfaConfig` / `GfaRunRequest` 默认值），不触发 `/route`。
4. 本轮**未重跑**全仓 pytest 与前端构建（上一轮第二轮独立复验已覆盖；本轮改动面仅 5 个源文件 + 1 个测试文件）。
5. 上一轮遗留的临时目录 `C:\Temp\anylo_audit_v2`、`C:\Temp\anylo_audit_v2_base`、`C:\Temp\audit2_work`、`C:\Temp\edge_audit_v2_profile`、`C:\Temp\edge_audit_v2b_profile` **未清理**（上一轮清理询问未获答复）；本轮新增的隔离 worktree 已清理。
6. 上一轮识别的两项**非阻塞观察**（`extract_case_zip` 对 `D:/` 跨盘成员抛未捕获 `FileNotFoundError` → 500；仓库内无 `zip_slip` / `traversal` 命名用例）本轮**未扩大范围处理**。

---

## 6. 证据清单（`docs/evidence/phase4/audit-remediation-v2/`）

* `pytest-audit-remediation-routing.log`
* `pytest-test_gfa_apply.log`
* `pytest-test_engine_decoupling.log`
* `pytest-test_headless_cli.log`
* `pytest-test_headless_api.log`
* `pytest-test_headless_sdk.log`
* `pytest-sdk-auth-errors-proxy-env.log`
* `pytest-api-auth-matrix-proxy-env.log`
* `pytest-l0-fingerprint-guards.log`
* `negative-control-pre-fix.log`
* `ruff-check.log`
* `redline-check.log`
* `check_headless_routes.py`
* `check_mcp_readonly.py`
* `check_proxy_counterfactual.py`

---

## 7. 停步点

停在 **审计修复 v2 验收点**：**未提交、未推送、未合入 main**。等待确认后再按逐路径暂存（严禁 `git add .` / `-A`）提交。
