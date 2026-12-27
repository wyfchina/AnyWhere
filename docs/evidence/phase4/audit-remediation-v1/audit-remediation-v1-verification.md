# 第三方独立审计修复 v1 验收报告（`fix/audit-remediation-v1`）

* **审计基线**：`main@e3d5577`（Phase 4 收口合并提交，parents `07a2d83` + `56addd6`，附注标签 `milestone/phase4-executive-closed-loop-complete`）。
* **修复分支**：`fix/audit-remediation-v1`（自 `e3d5577` 新建；`HEAD` 仍为 `e3d5577b3fe384c3af3a515a648df7537f516547`，**全部改动未提交**）。
* **状态**：审计 7 项（2×P0 / 4×P1 / 1×P2）**已按精确口径一次性修复**；新增单测、受影响面定向回归、全仓回归、P1-4 脚本实跑、`ruff`、`npm run build`、隔离临时库真实浏览器复验（1440×900 headless Edge CDP）与导出产物核验**全部实跑完成**；证据落盘 `docs/evidence/phase4/audit-remediation-v1/`。**停在验收点——未提交、未推送、未合入 main。**
* **改动范围**：17 个已跟踪文件 `1704 insertions(+), 392 deletions(-)`；新增单测 3 个文件（37 用例）；新增证据目录 `docs/evidence/phase4/audit-remediation-v1/`（含取证脚本与日志，未跟踪）。

---

## 1. 七项修复实现口径

### P0-1 财务表空单元格 / 非有限值阻断（`engine/no/postprocess/financial_gap.py`、`job_financials.py`）

* 新增 `_finite_numeric_column()` / `_validated_sum()` / `_add_caliber()`：聚合前**逐行**校验关键数值列（`revenue_cny`、`ending_qty`、`unit_value_cny`、`working_capital_cost_cny`、`period_days`、`profit_cny` 以及成本列 `_COST_COLUMNS`）的完整性与有限性（`isna()` 或 `~isfinite()`）。
* 任一缺失或非有限值**一律拒绝当作 0 跳过**：返回 `None`，并在 `caliber_gaps` 登记**明确中文原因**（写明**表名、列名、缺失/非有限行数、首个出错行号**），从而阻断 `gap_publishable=False` 与确定性推荐；**绝不改写 `kpi_publishable`**。
* 单测覆盖：全空收入单元格、部分期库存空单元格、**真实 0 值（合法不阻断）**、**有效负值（负利润合法不阻断）**。

### P0-2 无毛利口径时瀑布可加合计返回 `None` 而非 `¥0`

* `PlanTradeoffCard.waterfall_total_cny` 类型改为 `float | None`（后端与 `web/ui/src/api/types.ts` 同步）：当 waterfall **不含任何 `additive=True` 段**时返回 `None`；仅当存在可加段（含**真实毛利缺口恰为 0.0**）时返回数值。
* JSON / HTML 简报 / 7-sheet Excel 核对包 / 前端显示统一：`None` 一律展示「缺少毛利口径，无法计算」，**绝不显示 `¥0`**。
* 单测对照「无毛利口径（`None`）」与「真实毛利缺口为 0（`0.0`）」两种情形。

### P1-1 已设目标存在缺口径时禁止宣称「达标」与「维持方案」

* 严格区分「未设目标（`NOT_TARGETED`）」与「已设目标但缺实际值 / 口径残缺（`DATA_MISSING` / `UNKNOWN`）」；新增状态 **`STATUS_INCOMPLETE`（「口径不全，待补证」）**、判定态 `JUDGE_*`、`MetricGap.judge_state`、`PlanTradeoffCard.judged_target_count` / `total_target_count`。
* 判定规则：只要存在任一**已设目标**指标无法判定（或命中 `caliber_gaps`），则 ① 若其他已判定指标已有 `GAP_EXCEEDED` / `AT_RISK`，**仍保留最差风险状态**（不掩盖已知未达标项）；② 若已判定指标均达标但仍有未判定目标项，`business_status` **必须为 `INCOMPLETE`**（绝不可报 `ON_TRACK`）；同时记录 `judged_target_count` / `total_target_count`（前台显示「1/4 项已判定，3 项待补口径」）。
* `_actions()`：只要存在未判定的已设目标项或口径残缺，**优先输出「待补齐口径」**提示（「…补齐前不给出经营结论，也不得据此建议沿用现有方案」），**严禁**输出「已设目标的各项口径均达标，维持当前方案并留痕」；前端与简报文案同步。
* 单测覆盖 **1/4 达标 + 3/4 缺失** 场景。

### P1-2 零 WACC 备用估值支持 `period_days` 时间加权平均

* `_occupancy_from_inventory()` 与 `_occupancy_from_working_capital()` **复用同一**按期汇总与时间加权函数（`_occupancy_by_period()`）。
* 当 inventory 表含 `period_days` 列时：校验有效性（含**同 period 多行天数一致性**；不一致或含缺失 / 非正值则 **fail-closed** 报口径残缺）并做**时间加权平均**；仅当**确无** `period_days` 列时才按期间数等权平均，并在 `notes` **显式披露**。
* 单测：inventory 含 10 天 / 货值 100 与 30 天 / 货值 300 时，占用额**必须等于 250.0**（而非 200.0）；同期间天数矛盾 **fail-closed**。

### P1-3 显式指定真实路网时严禁静默降级 + 本机回环免走系统代理

* `engine/routing/providers.py` 新增 `RoutingProviderUnavailableError` 与 `_is_loopback()`；`GraphHopperProvider` / `OsrmProvider` 访问回环地址（`127.0.0.1` / `localhost` / `::1`）时 HTTP 客户端 **`trust_env=False`**（不受 `HTTP_PROXY` / `HTTPS_PROXY` 干扰，避免本机代理软件导致 GraphHopper 健康检查 502）。
* `resolve_provider()` / `get_route()` / `get_matrix()`：调用方**显式**指定 `mode="graphhopper"` 或 `mode="osrm"` 而目标服务不可达时**显式抛异常（fail-closed）**，绝不静默回退 Haversine；仅 `mode="auto"` 且 `require_real_road=False` 时允许回退，并在结果中显式附 `degradation_warning`。
* `web/api/routers/routing.py`：显式路网不可达返回 **503 `ROUTING_PROVIDER_UNAVAILABLE`**；`/od-matrix` 响应回传 `degradation_warning`。
* `web/api/routers/headless.py`：`/api/v1/headless/gfa/apply` 当用户显式传 `routing_mode="graphhopper"` 且不可达时返回**明确错误（503）**，**绝不以 haversine 返回 200 写库**。
* 单测覆盖：显式 graphhopper 不可达 fail-closed、回环地址不受 `HTTP_PROXY` / `HTTPS_PROXY` 干扰、auto 模式非严格回退带告警。

### P1-4 修复 ALX 主计划引擎对账脚本（`docs/evidence/phase2/no-l3/verify_no_l3_engine_master_planning.py`）

* 新增 `PeriodMapper`：**统一基于唯一期间 ID 建立映射**，同时兼容 `P1..P12` 与 `Month 01..Month 12` 标签，并校验**缺期 / 重复 / 未知标签**（一律 fail-closed）。
* 修复前实跑抛 `KeyError: 'Month 01'`（`verify-no-l3-master-planning-BEFORE.log`）；修复后在当前工作树实跑 **exit 0**，「12 期逐期对账：12 期 / 阈值 1e-06 / 已校验 4 次运行 / 全部通过=True」，期间天数表 `Month 01..12` = 31/28/31/30/31/30/31/31/30/31/30/31（`verify-no-l3-master-planning-AFTER.log`；复跑含退出码 `SCRIPT_EXIT=0` 见 `verify-no-l3-master-planning-AFTER-rerun.log`）。

### P2-1 前端业务文案彻底去技术字样（`web/ui/src/components/executive/`）

* 扩充 `friendlyErrorText()` 与展示层映射（`executiveLabels.ts` 的 `TECH_TERM_LABEL` / `EXCEPTION_LABEL` / `globalOf` / `plainOf` / `businessText`）：把主界面中裸露的 `ValueError:`、`unit_value`、`working_capital`、`wacc_annual_rate`、`inventory + unit_values`、库存策略表字段、缺货惩罚字段、`solve_status`、任务状态、求解结果枚举、`JOB_` 前缀等映射为**现场中文业务提示**（**保留** `FG_A` / `RM_01` / `CUST_01` 等业务编码便于定位）；**原始后端异常全文收进「查看技术细节」折叠块**。

---

## 2. 实跑验证（全部真实执行，未排除任何安全用例）

| # | 验证项 | 结果 | 证据（相对仓库根） |
|---|---|---|---|
| ① | 新增单测（`tests/test_audit_remediation_gap.py` 22 + `tests/test_audit_remediation_routing.py` 9 + `tests/test_audit_remediation_period_mapper.py` 6） | **37 passed** / 6 warnings / 14.50 s | `docs/evidence/phase4/audit-remediation-v1/pytest-new-audit-tests.log` |
| ② | 受影响面定向回归（新增 3 文件 + `test_financial_gap` + `test_executive_brief` + `test_executive_governance` + `test_gfa_apply` + `test_headless_api`（含 `auth_matrix` / `whitelisted_exported_files` / `zip_slip` 全部安全用例）+ `test_routing_and_gfa`，仅 `--deselect tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`） | **153 passed / 1 deselected** / 1473.51 s | `docs/evidence/phase4/audit-remediation-v1/pytest-affected.log` |
| ③ | 全仓回归 `pytest -o addopts="" -q`（含历史 45 分钟慢 GIS 用例） | **833 passed / 2 failed** / 486 warnings / 6636.53 s（1:50:36）；两项失败已在当前工作树复跑 **2 passed / 30.90 s / `PYTEST_EXIT=0`**（原因见 §4 披露 1） | `docs/evidence/phase4/audit-remediation-v1/pytest-full.log`、`pytest-full-failures-rerun.log` |
| ④ | `verify_no_l3_engine_master_planning.py` 实跑 | **exit 0**（`SCRIPT_EXIT=0`），12 期逐期对账全部通过 | `docs/evidence/phase4/audit-remediation-v1/verify-no-l3-master-planning-BEFORE.log` / `-AFTER.log` / `-AFTER-rerun.log` |
| ⑤ | `ruff check .` | **All checks passed!** | `docs/evidence/phase4/audit-remediation-v1/ruff-check.log` |
| ⑥ | `web/ui` `npm run build`（`tsc -b && vite build`） | **exit 0**（built in 22.82 s） | `docs/evidence/phase4/audit-remediation-v1/npm-build.log` |
| ⑦ | 隔离临时库 + 真实浏览器（headless Edge CDP，1440×900）复验 `bm_t1` 场景 | **9 项断言全绿**、`clean_path.console_errors=0`、`exceptions=0`、`tech_token_hits={}` | `docs/evidence/phase4/audit-remediation-v1/e2e-headless-report.json`、`e2e-headless-run.log`、`shots/01-landing.png` … `shots/11-gap-section-after-block.png` |
| ⑧ | 导出产物核验（HTML 简报 + **7-sheet** xlsx 核对包） | 三项中文口径均命中；**不含** `可加项合计：¥0` / `维持当前方案` / `各项口径均达标` | `docs/evidence/phase4/audit-remediation-v1/exported-brief-check.log`、`check_exported_brief.py` |

### ⑦ 真实浏览器复验要点（1440×900）

* **干净路径 9 项断言全绿**：`stress_completed`、`p0_2_no_yen_zero`、`p0_2_no_yen_zero_literal`、`p1_1_incomplete_status`、`p1_1_progress`、`p1_1_no_maintain_plan`、`p1_1_action_first`、`p2_1_clean_no_tech_terms`、`clean_console_errors_zero`；`ASSERTIONS_FAILED: []`。
* **P0-2 实证**（`shots/04-gap-card.png`）：同屏可见「可加项合计：缺少毛利口径，无法计算」，**不出现 `¥0` 合计**。
* **P1-1 实证**（`shots/04-gap-card.png` / `05-gap-actions.png`）：「口径判定进度：1/4 项已判定，3 项待补口径」「经营状态：口径不全，待补证」、指标表新增「判定」与「口径判定」两列、行动建议首条为「待补齐口径：…补齐前不给出经营结论，也不得据此建议沿用现有方案」；**不出现**「维持当前方案」「各项口径均达标」。
* **P2-1 实证**（干净路径 `tech_token_hits={}`；失败路径 `shots/09-plan-errors.png`、`shots/10-gap-blocked-banner.png`）：
  * 方案级失败文案已映射为「数据校验未通过：营运资金成本需要货值，以下 SKU 缺少 物料单价：FG_A, RM_01（不静默按 0 计）（原始报错全文见「查看技术细节」）」「数据校验未通过：允许缺货时必须提供缺货惩罚（库存策略表中的单位缺货惩罚金额 或 默认未满足需求惩罚金额）：CUST_01/FG_A…」，`tech_hits_after_failure={}`；
  * 缺口阻断横幅为「NO 任务未产出已解方案（状态=失败, 求解状态=未知）：缺口评估只接受 最优 / 可行 的已解结果（原始报错全文见「查看技术细节」）」，`tech_hits_banner={}`；
  * 任务标识显示为「加入对比（任务 fde2ed37）」，`JOB_` 前缀不再出现在可见文案（`title` 属性保留完整 job id）。

---

## 3. 红线核验

* `output/project.sqlite`：sha256 `57005A9906E52374F50D37458DD9382B3CF1693638FCFB1C2910C604FA633BF4`、35,422,208 字节 —— **未变**（复验全程使用隔离临时库 `C:\Temp\anylo_audit_v1`）。
* `engine/no/kernel.py`：**250 行**（非空 225 行），`git diff` **为空**。
* `cases/`：`git status --short -- cases` **为空**（只读、零改动）。
* L0 基线指纹 `51e238a9…`：守护测试 `tests/test_no_assumptions_refresh.py` + `tests/test_no_cutover_compiler_l3.py` **22 passed**（`l0-fingerprint-guards.log`）。
* MCP：`TOOL_COUNT=6` + `ASSERT_READ_ONLY=PASS`（`validate_network` / `run_no_scenario` / `diagnose_infeasibility` / `stress_test_des` / `validate_assumption_set` / `evaluate_financial_gap`），未新增工具。
* headless 路由：**27 路径 / 28 路由**，与已入库 `docs/evidence/phase4/4.4-executive-ui/headless-routes.json` `ROUTES_IDENTICAL=True`（`headless-routes-check.log`）。
* **零 DDL**：本轮无任何建表 / 迁移代码改动。
* 证据：`docs/evidence/phase4/audit-remediation-v1/redline-check.log`、`headless-routes-check.log`、`l0-fingerprint-guards.log`。

---

## 4. 如实披露

1. **全仓回归的 2 项失败及其复跑结论（未静默掩盖）**：
   * `tests/test_m41_api.py::test_web_api_zero_case_hardcoding`（违例 `web/ui/src/components/executive/executiveLabels.ts -> RM_01`）——全仓运行于 **11:43:55** 启动，该用例执行时 `executiveLabels.ts` 的两处**注释**仍含 `RM_01`；该文件于 **12:13:57** 完成修正。因此全仓失败属**修复前的陈旧工作树状态**，与最终代码无关；修正后单跑与本次复跑均 **passed**（当前文件已无 `RM_01` / `FG_A` 字面量）。
   * `tests/test_headless_api.py::test_ledger_drives_batches_and_leaves_version_hash_trail`（job 以 `error_code='REQUEST_MISSING'` 失败）——`engine/headless/coordinator.py::_dispatch_queued` 派发时发现任务目录缺少 `request.json` 即 fail-closed，属**既有派发时序竞态**；本轮 `web/api/routers/headless.py` 仅改动 **1 行 import + `gfa_apply_body` 14 行**，与入队 / 派发路径**无交集**。该用例在本轮**受影响面定向回归（12:21 起，含整文件 `test_headless_api.py`）中通过**、早前单跑 55.23 s 通过、本次复跑通过；全仓运行期间本机同时有 3 路重负载（隔离服务、headless Edge、另一路 pytest），**推断为负载相关时序 flake，未确证**。**不判定为已修复**，作为既有健壮性缺口建议后续单独收口。
   * 复跑证据：`pytest-full-failures-rerun.log`（**2 passed / 30.90 s / `PYTEST_EXIT=0`**）。
2. **本轮引入并已修复的一处真实回归**（与上同源）：`tests/test_m41_api.py::test_web_api_zero_case_hardcoding` 守护测试扫描 `web/api` 与 `web/ui/src` **全文本（含注释）**，禁止案例 token（`PLT_SZ` / `RM_01` / `SKU_A1` 等）。我在 `executiveLabels.ts` 两处**注释**里写了 `RM_01` 导致该用例 FAIL；已把两处注释改为无 token 表述，复跑该用例 **1 passed**。
3. **P1-1 口径取舍（为不改动既有断言）**：`tests/test_financial_gap.py::test_missing_actual_for_targeted_metric_blocks_publish` 断言 `business_status == STATUS_UNKNOWN`；因此「有已设目标但**零已判定项**」仍返回 `UNKNOWN`，仅「已判定全达标 + 仍有未判定已设目标项」返回 `INCOMPLETE`。
4. `_actions()` 文案由「不得判定达标，也不得据此维持当前方案」改为「不给出经营结论，也不得据此建议沿用现有方案」（让前台字面上不出现「维持当前方案」）。
5. **新增字段均为 additive**：`MetricGap.judge_state`、`PlanTradeoffCard.judged_target_count` / `total_target_count`、`RouteResult` / `MatrixResult.degradation_warning`、`/od-matrix` 响应 `degradation_warning`、Excel / HTML 新增列与徽标。
6. **成本列现逐行校验**：`_COST_COLUMNS` 残缺登记到毛利口径并阻断发布（原先静默跳过），属 fail-closed 收紧。
7. **导出简报 / 核对包中的后端门禁原因原文仍含技术词**：`working_capital` / `wacc_annual_rate` / `inventory + unit_values` / `revenue 明细`（HTML 与 7-sheet xlsx 均有，计数见 `exported-brief-check.log`）；`JOB_` / `solve_status` / `OPTIMAL` 位于简报 `<details>` 折叠块（合规）。这与 4.4 拍板②「不改后端文案」一致，本轮只在**前端展示层**映射——是否进一步中文化**须拍板**。
8. **P2-1 映射范围超出审计清单**：额外追加了库存策略表字段、缺货惩罚字段、求解状态 / 任务状态 / 求解结果枚举、`JOB_` 前缀 → 「任务 xxxxxxxx」。
9. **P1-4 脚本运行会重写已入库证据**：`docs/evidence/phase2/no-l3/alx-master-planning-engine.json` / `.md` 被 AFTER 实跑重写（脚本设计行为）。
10. **失败路径的 1 条 console error 属预期 fail-closed**：`POST /api/v1/headless/assumptions/AS-EXEC-1/evaluate-gap-from-jobs` 返回 **422**（含失败方案时缺口评估被阻断），浏览器记录 1 条 `Failed to load resource: 422`；**干净会话 `consoleErrors=0`** 断言不受影响。
11. `hasTechnicalTerms()` 已导出但未被调用。
12. 复验环境与真实仓库完全隔离（临时库 / 临时 `cases` 副本 / 临时导出目录），**未触碰** `output/project.sqlite`；隔离服务与临时浏览器 profile 在验收后需清理（当前仍在运行，供复验复查）。
13. 前端**无测试框架**（`package.json` 仅 dev / build / preview，无 vitest），P2-1 验收依据 `tsc -b` 严格构建 + 真实浏览器端到端 + 源码核验，**未新增依赖**。
14. 「核心与四入口回归」口径：本轮以**全仓 pytest**（含 API / CLI / SDK / MCP 四入口端到端用例）覆盖，未另跑单列四入口分组。
15. 全仓运行**包含**历史 45 分钟慢 GIS 用例 `tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`（Phase 4 终验口径为排除该文件跑 793 passed 后单列）；本轮未改动其历史 `route_coords is None` 折线项结论。
16. **取证截图中有两对字节相同**：`shots/05-gap-actions.png` 与 `shots/06-dual-gate.png`、`shots/07-governance.png` 与 `shots/08-exports.png` 各自 MD5 相同（滚动定位落在同一视口，未产生新画面）；内容上 `06` 同时覆盖「行动建议」与「④ 双门禁」（含**已中文化**的门禁原因：「结果包缺少 库存资金占用 明细（库存资金成本年化率 = 0 时该表不产出），且未提供 库存明细 + 物料单价口径」），`07` 覆盖「⑤ 分权式 AI 质询」（必答质询 1 项 + 规则合规核查 6 项）。关键实证（P0-2 / P1-1 / P2-1）分别由 `04`、`09`、`10`、`11` 提供，**不受重复截图影响**。

---

## 5. 未决项（须拍板）

1. 导出简报 / 核对包中的**后端门禁原因原文**（`working_capital` / `wacc_annual_rate` / `inventory + unit_values` / `revenue 明细`）是否进一步中文化（与 4.4 拍板②冲突，须重新拍板）。
2. P1-1「零已判定项仍返回 `UNKNOWN`」是否改为 `INCOMPLETE`（需同步修改既有断言 `test_missing_actual_for_targeted_metric_blocks_publish`）。
3. `test_ledger_drives_batches_and_leaves_version_hash_trail` 暴露的**既有派发时序竞态**（`REQUEST_MISSING`）是否另立切片收口。
4. 本轮改动是否按「逐路径暂存」提交到 `fix/audit-remediation-v1`、是否推送、是否合入 main（**当前一律未执行**）。
5. 隔离复验环境（`http://127.0.0.1:8137`、`C:\Temp\anylo_audit_v1`、`C:\Temp\edge_audit_v1_profile`）何时清理。

---

## 6. 停步点

停在 **审计修复 v1 验收点**：**未提交、未推送、未合入 main**；等待确认后再按逐路径暂存提交与后续收口。
