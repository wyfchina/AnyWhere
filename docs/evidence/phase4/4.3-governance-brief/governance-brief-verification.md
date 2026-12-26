# 4.3 分权式 AI 质询接入 + 高管决策简报扩展 验收证据（2026-12-26）

> 状态：实现 + 新增单测 + 四入口真实端到端 + 既有治理/报告与 NO/DES 核心回归 + `ruff` **全部复跑通过**；
> 停在 **4.3 验收点**——代码**未提交、未推送**，未启动 4.4。
> 4.2-3（`b6ccdb1`）已按用户拍板提交到 `feat/phase4-executive-assumptions`（**未推送**，本轮已 `git log` 核验）。

## 1. 范围与实现要点

| 项 | 落地 |
| --- | --- |
| 分权质询管线（新建 `engine/ai_governance/executive.py`，**零破坏**既有 `agents.py` / `orchestrator.py` / `isolation.py` / `contracts.py`） | `EXECUTIVE_ENGINE_VERSION="executive-deterministic-rules-v1"`；入口 `run_executive_governance_review(evidence, *, thresholds=None)` **先深拷贝再只读切片**（`MappingProxyType` + canonical JSON `sha256` + `slice_bytes` + `snapshot_preview`），四角色复用既有 `_ROLE_SPECS` 白名单与 `RoleIsolationAudit`；产出 `ExecutiveReviewPacket`（`draft` / `assumption_set_confirmed` / `evidence_sha256` / `gate_summary` / `isolation_audits` / 四角色产出 / `mandatory_challenges` / `non_veto_statement` / `no_mutation_statement` / `notes`）。**零 LLM、零网络、零 DB**：全部为确定性规则 |
| 四角色隔离口径 | 异常诊断（`anomaly_diagnoser`）、规则合规（`compliance_auditor`）、对抗式前提证伪（`premise_falsifier`）、知识拓展（`knowledge_expander`）；每角色只拿白名单字段切片，门禁判定与明细互不泄露 |
| 治理红线（代码级保证） | AI **仅行使强制质询权**：无任何"否决/放行"写回路径，`gate_status ∈ {CHALLENGE_REQUIRED, CLEAR}` 只表述质询状态，`non_veto_statement` 与 `no_mutation_statement` 随包输出；**不修改**输入表 / 假设台账 / 求解数值（入口深拷贝 + 只读切片，测试断言输入逐键不变）；**禁止大模型估算任何业务数字**——所有数值直接引用确定性计算结果并附 `evidence_refs` / `technical_detail` |
| 必答质询覆盖（`mandatory_challenge=True`） | 合规：`COMP_ASSUMPTION_CONFIRMED`（未确认假设集草稿态）、`COMP_KPI_PUBLISHABLE`、`COMP_GAP_PUBLISHABLE`（不可发布警示）、`COMP_DES_EVIDENCE`（未做 DES 压测仅用 NO 服务率代理）、`COMP_OTIF_FLOOR`；`COMP_TTR_CEILING` 为 WARN 非必答。前提挑战：`PREM_DRAFT_LEDGER`、`PREM_PROXY_OTIF`、`PREM_SINGLE_POINT_CLOSURE`（高单点关站/断供致 OTIF P10 下界风险）、`PREM_EXTREME_MULTIPLIER`、`PREM_MERGE_CONFLICT`（合并冲突） |
| 异常与洞察 | 异常 `ANOM_OTIF_P10_FLOOR` / `ANOM_TTR_P90_CEILING` / `ANOM_AOP_GAP` / `ANOM_OTIF_CALIBER_MISSING`（`causal_status="NOT_ESTABLISHED"`，逐条带 `evidence_refs` 指回 facts 字段）；洞察 `KI_SITE_CONCENTRATION` / `KI_PROXY_VS_BAND` / `KI_ASSUMPTION_TRACEABILITY` |
| 阈值（可配、fail-closed） | `ExecutiveThresholds`：`min_otif_p10=0.90`、`max_ttr_p90_days=30.0`、`max_excluded_site_ratio=0.30`、`extreme_multiplier_deviation=0.20`、`max_merge_conflicts=0`；越界 → `422 EXECUTIVE_THRESHOLDS_INVALID` |
| 证据适配（新建 `engine/no/postprocess/executive_evidence.py`，`EXECUTIVE_EVIDENCE_VERSION="4.3.0"`） | `build_plan_evidence_from_jobs(sources, *, resolve_job_dir)` 以 4.2-2 已校验的 `plan_sources` 为输入，产出 `plan_id → {no_job_id, des_job_id, iteration, solve_status, des_attached, otif_band, ttr_band, des_overlay{overlay_version, source, state_source, included_site_ids, excluded_site_ids, validation}, no_service_level, variant, assumption{assumption_set_id, version_hash, confirmed, applied_assumptions, merge_conflicts}, kpi_publishable, kpi_gate_reason, des_kpi_*}`；`no_service_level` 只在 `iteration ∈ (None, 1)` 时取 `summary.service.service_level`（**候选解不外推**）；`merge_assumption_evidence(ledger_block, plan_evidence)` **以台账为准**，job 侧 `merge_conflicts` 仅作证据附加、不覆盖台账 `applied_assumptions` |
| 高管决策简报（新建 `engine/no/postprocess/executive_brief.py`，`BRIEF_VERSION="4.3.0"`） | `build_executive_brief(gap_report, *, plans, assumption, plan_evidence, governance, title, plan_sources, forced_draft)` → frozen `ExecutiveBrief` + `as_dict()`；五段内容齐备：① 台账摘要与确认态/版本哈希 ② AOP 缺口瀑布（毛利**可加**分解 + **非可加**的营运资金占用与 OTIF 下界，分列且合计＝可加段之和）③ 1..N 套方案权衡卡（毛利、库存资金占用与营运资金成本**分列**、OTIF P10 / TTR P90、确定性行动建议）④ 双门禁醒目标识（`kpi_*` 与 `gap_*` **严格分离**，徽标三态 `PUBLISHABLE` / `BLOCKED` / `UNDECIDED`）⑤ 分权式 AI 质询清单与前提挑战；**确定性推荐**只在同时通过双门禁的方案中按「毛利降序 → OTIF P10 降序 → 库存资金占用升序 → `plan_id` 升序」取首项，否则**不给推荐**并说明 |
| 导出 | `render_executive_brief_html(...)`（自包含 HTML，六节 + `<details>` 折叠工程细节 + 附表）与 `write_executive_brief_xlsx(brief, out_path)`（7 sheet：`简报摘要` / `方案权衡卡` / `缺口瀑布` / `双门禁` / `AI质询` / `假设台账` / `工程附表`）+ 结构化 JSON；**前台通俗中文业务语言**，job_id / 哈希 / 原始口径说明折叠或归入附表 |
| 持久化 | **零 DDL**：纯计算 + 产物/文件导出（`exports/briefs/executive_brief_<hex8>.{html,xlsx}`），未新增任何表、未改任何既有表列，**不写工程库** |
| 入口 | Headless API 4 条新路由 + CLI `governance executive-review` / `briefs executive`（Local / Remote 双后端）+ SDK `executive_governance_review` / `export_executive_brief`；**MCP 未新增任何工具**（仍 6 个只读 / 计算型，`assert_read_only_tools()` 随回归全绿，**不暴露任何写库工具**） |
| 零破坏对象 | 既有 `/api/governance/*`（`web/api/routers/governance.py`）与 `POST /api/reports/export`（`web/api/routers/reports.py`）**一行未改**；4.3 不复用既有落库路径（`/api/governance/review` 硬依赖 `SimulationRunRow.run_id`，而 NO headless job 不是 `SimulationRunRow`） |

## 2. 错误码（确定性 fail-closed）

* 质询：`EXECUTIVE_EVIDENCE_INVALID` / `EXECUTIVE_GAP_REPORT_INVALID` / `EXECUTIVE_THRESHOLDS_INVALID`（`ExecutiveGovernanceError.to_dict()`）。
* 简报：`BRIEF_GAP_REPORT_INVALID`（`ExecutiveBriefError`）。
* API：缺 `gap_report` → `422 EXECUTIVE_GAP_REPORT_REQUIRED`；`plans` / `assumption` / `plan_evidence` 类型非法 → `422 EXECUTIVE_PAYLOAD_INVALID`；`fmt` 非 `json|html|xlsx` → `422 BRIEF_FORMAT_INVALID`；有状态入口未确认 → `409 NOT_CONFIRMED`、确认后被改 → `409 DATA_CHANGED`；引用无状态 job → `422 PLAN_SCOPE_MISMATCH`；未知 job → `404 JOB_NOT_FOUND`。

## 3. 新增路由清单与既有断言变更（显式登记，非静默）

* **新增 4 条路由 / 4 个路径**（沿用 headless 统一 Token 鉴权）：
  1. `POST /api/v1/headless/governance/executive-review`（无状态，强制草稿态）
  2. `POST /api/v1/headless/assumptions/{assumption_set_id}/executive-review`（有状态，过假设集确认门禁 + `_ensure_gap_plan_scope` + job 闭环）
  3. `POST /api/v1/headless/briefs/executive`（无状态，`fmt=json|html|xlsx`，产物落 `exports/briefs`）
  4. `POST /api/v1/headless/assumptions/{assumption_set_id}/briefs/executive`（有状态，job 闭环）
* headless 路由快照：**22 路径 / 23 条路由 → 26 路径 / 27 条路由**（实测 `headless-routes.json` + `headless-routes-dump.txt`），**仅追加上述 4 条**；路由快照断言 `tests/test_headless_api.py::test_existing_api_routes_untouched` 已**显式同步**，其余既有断言未改动。
* `tests/test_headless_cli.py` / `tests/test_headless_sdk.py`：各新增 1 条 4.3 用例，CLI 模块 docstring 补第 9 条（仅文档化本切片新增用例）。
* **未改动任何既有断言的期望值**（除上述路由快照集合按约定追加）。

## 4. 实测（真实执行）

| 组 | 结果 | 日志 |
| --- | --- | --- |
| 新增单测 `tests/test_executive_governance.py`（20）+ `tests/test_executive_brief.py`（15） | **35 passed / 0 failed / 2.45 s** | `executive-unit-pytest.log` |
| 4.3 定向端到端：API（3 条新用例 + 路由快照） | **4 passed / 0 failed / 42.89 s** | `e2e-4.3-api-pytest.log` |
| 4.3 定向端到端：CLI（`governance executive-review` + `briefs executive --fmt html` + 缺 `gap_report` 非零退出） | **1 passed / 0 failed / 40.63 s** | `e2e-4.3-cli-pytest.log` |
| 4.3 定向端到端：SDK（`executive_governance_review` + `export_executive_brief(fmt=xlsx)` + `422` 断言） | **1 passed / 0 failed / 18.02 s** | `e2e-4.3-sdk-pytest.log` |
| 既有治理/报告/台账/MCP 回归（`test_ai_governance` + `test_governance_evaluation` + `test_financial_gap` + `test_job_financials` + `test_des_bridge` + 4.3 两文件 + `test_assumption_compiler` + `test_assumption_ledger` + `test_headless_mcp`） | **209 passed / 0 failed / 47.83 s**（含 MCP 只读自检 `assert_read_only_tools()`） | `regression-governance-report-mcp.log` |
| NO/DES 核心回归（NO L0/L1/L2/L3 引擎与 kernel + cutover + 路径还原 + KPI 门禁 + 假设刷新 + 解耦零硬编码 + DES 引擎/实验/基准 + 求解后端 + coordinator + manifest + 运行门禁 + 输入校验） | **325 passed / 0 failed / 518.90 s** | `regression-no-des-core.log` |
| 四入口全量端到端（API 30 + CLI 11 + SDK 17） | **57 passed / 1 failed / 629.43 s**（失败项见 §6 环境性 flake，单跑与整文件复跑均全绿） | `e2e-four-entries-pytest.log` |
| 失败项单跑复验 `test_batch_matrix_runs_concurrently_with_pareto_table` | **1 passed / 0 failed / 26.24 s** | `e2e-api-batch-matrix-rerun-pytest.log` |
| API 文件整文件复跑 | **30 passed / 0 failed / 205.58 s** | `e2e-four-entries-api-rerun-pytest.log` |
| `ruff check .` | **All checks passed** | `ruff-check.txt` |
| headless 路由快照 | `27 routes / 26 paths` | `headless-routes.json`、`headless-routes-dump.txt` |
| 红线核验 | 见 §5 | `redlines.txt` |

## 5. 红线核验

* `engine/no/kernel.py`：**250 行**，`git diff HEAD -- engine/no/kernel.py` **为空**（未改动）。
* `output/project.sqlite`：sha256 `57005A9906E52374F50D37458DD9382B3CF1693638FCFB1C2910C604FA633BF4`、35,422,208 字节，**与基线一致、未被触碰**。
* `cases/` 只读、零案例硬编码：`tests/test_engine_decoupling.py` 随核心回归通过。
* NO-L0 基线指纹 `51e238a9…` 守护随核心回归通过（本轮未改 NO 内核与求解路径）。
* 未使用 `git add .` / `-A`；本轮**未提交、未推送**（`git status --porcelain` 见 `redlines.txt`）。
* 既有 `/api/governance/*` 与 `POST /api/reports/export` 零改动；MCP 无新增工具、无写库工具。

## 6. 自行决定的边界与如实披露（须复核）

1. **口径比要求更严**：`kpi_publishable is not True`（含 `None`）一律按"不可发布/未判定"处理，`gap_publishable` 同理；简报徽标区分 `BLOCKED` 与 `UNDECIDED`，**绝不静默放行**。
2. **无状态入口强制草稿态**：`/governance/executive-review` 与 `/briefs/executive` 输出恒 `draft=true`、`assumption_set_confirmed=false`（即使入参声称已确认，另以 `source_assumption_confirmed` 如实回显输入态）；有状态入口必须过假设集确认门禁。
3. **确定性推荐**只在双门禁同时通过的方案中产生，否则不给推荐并说明理由；排序规则写入简报，不含任何 AI 判断。
4. **版本哈希等工程细节**（`job_id` / `version_hash` / 字段名 / 阈值）只进折叠块与附表，前台可见区不堆英文变量名与布尔判定式。
5. **极端乘子识别口径**：按"字段名含 `multiplier`"扫描（覆盖单值与按对象/按期字典），偏离 1.0 ≥ 阈值或取值 ≤ 0 判为极端。
6. **MCP 不新增工具**：4.3 能力经 Headless API / CLI / SDK 暴露；MCP 维持 6 个只读/计算型工具，`assert_read_only_tools()` 全绿（本轮未改 `engine/headless/mcp_server.py`）。
7. **零 DDL**：未新增任何持久化表；产物只落 `exports/briefs/`。若后续需要"简报留痕入库"，须按 Q8-A 另立切片。
8. **不复用既有治理落库路径**：`/api/governance/review` 硬依赖 `SimulationRunRow.run_id`，NO headless job 不是 `SimulationRunRow`，故 4.3 采用纯计算 + 产物导出；既有治理接口与签批链路未改。
9. **环境性 flake（未改断言与产品代码）**：四入口全量首轮出现 1 项失败 `tests/test_headless_api.py::test_batch_matrix_runs_concurrently_with_pareto_table`——8 个子任务全部 `SUCCEEDED`，但轮询在"子项全终态"时即跳出，批级 `batch.status` 仍为 `RUNNING`（聚合刷新时序）；该用例单跑 **1 passed / 26.24 s**，随后 **API 文件整文件复跑 30 passed / 205.58 s**。该用例与 4.3 代码无交集（4.3 未改批跑聚合）。
10. **开发过程观察到的一处既有健壮性缺口（本轮未修、未改断言）**：`web/api/routers/headless.py::solve_no` 在 `status != SUCCEEDED` 分支用 `JSONResponse(content={... job 行 ...})` 直接序列化，`headless_jobs` 的 `created_at/started_at/finished_at` 为 `DateTime` 列，FastAPI 的 `jsonable_encoder` 不参与 `JSONResponse`，该分支会把本应 `409` 的响应变成 `500 Object of type datetime is not JSON serializable`。该现象在一次运行中复现，当时我**边跑测试边改源码**（子任务因此失败并进入该分支），**推断**为自造干扰所致但**未确证**；此后两轮全量与单跑均未复现。属 3.2 既有代码，建议在后续切片单独收口。
11. **本轮未重跑 17 分钟全仓回归**，按受影响面跑上表各组；`tests/test_routing_and_gfa.py` 仍按 4.2-1 结论单列为"待查 GIS 折线项"，本轮不动 `engine/routing/*`、未重跑该文件。
12. 本轮不含前端；4.4 仍为 Phase 4 最后切片。

## 7. 停步点

停在 **4.3 验收点**（不提交、不推送、不启动 4.4），等待确认。
