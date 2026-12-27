# 4.4 前端「决策总览与方案对比」高管闭环 验收证据（2026-12-26）

> 状态：前端高管闭环 + 后端最小卫生修复 + 唯一 1 条只读下载路由 + 新增单测 + 既有回归 + `ruff` + `npm run build` + **隔离临时工程库真实浏览器端到端（干净会话 `consoleErrors=0`）全部通过**；
> 停在 **4.4 验收点**——代码**未提交、未推送、未合入 main**，未启动 4.4 之后工作。
> 4.3（`be2d679`）已按用户拍板提交到 `feat/phase4-executive-assumptions`（**未推送**）。

## 1. 范围与实现要点

| 项 | 落地 |
| --- | --- |
| 承载位置（6 页架构零回归） | `web/ui/src/pages/OverviewPage.tsx` **只新增 1 个页签**「高管决策闭环」+ 早返回渲染 `ExecutiveWorkspace`，既有「总览与方案对比 / 财务 P&L 与对账 / 库存、运输与碳排」三页签与一级菜单 6 页**未动**；子组件全部落在 `web/ui/src/components/executive/`（1 编排 + 5 区域面板 + 1 文案模块 + 1 草稿/载荷模块 + 1 折叠块，共 9 个文件） |
| 前端不重写判定 | `web/ui/src/api/client.ts` 新增 `HEADLESS_BASE='/api/v1/headless'` + 18 个 headless 方法 + `headlessBriefDownloadUrl`，**严格复用 4.1–4.3 既有端点**；校验、缺口、双门禁、质询结论一律取后端返回，前端只做「枚举 → 中文」「数值 → 业务单位」呈现映射与任务轮询；**无任何强制绕过按钮** |
| ① 商业假设台账与 AOP 目标 | 表单化增改 5 类核心假设（原料价 / 需求增减 / 关税 / 候选站点取舍 / WACC 与经营目标）与 AOP 四项指标；「校验（不写库）」「保存到工程库」「读取已保存版本」「确认假设集版本」；后端统一校验的中文出错定位逐条展示；未确认 / 未保存态显示版本状态与确认要求 |
| ② 方案生成与一键压测 | 基于已确认假设集（或无状态沙盘）发起 NO 批跑：三向经营权衡预设（后端描述 + 必填槽位）+ **计划期口径**（计划起点 / 每期天数 / 计划期数，按工程 `horizon_start` / `horizon_weeks` 预填）+ 选择既有已解 NO 任务；对选定方案「一键压测」走 `POST /des/from-no`，真实任务进度 + OTIF P10/P50/P90、TTR P90 风险带回填 |
| ③ AOP 缺口瀑布与多方案权衡卡 | 毛利缺口**可加**瀑布（明确标注非可加的库存资金占用与 OTIF 下界单列、不并入合计）+ 1..N 张并列权衡卡（毛利、库存资金占用额与营运资金成本**分列**、OTIF P10、TTR P90、确定性行动建议） |
| ④ 双门禁醒目分离 | 「模型计算可发布性」与「AOP 缺口口径可发布性」分开以三态中文徽标（可发布 / 不可发布 / 未判定）与原因展示，**绝不把不可发布静默美化为可发布**；另列假设集确认门禁；无状态沙盘显式标注草稿态 |
| ⑤ 分权式 AI 质询与简报导出 | 四角色隔离质询清单（异常诊断 / 规则合规 / 对抗式前提证伪 / 知识拓展）+ 必答质询项 + 后端固定权限声明（「仅强制质询、无商业否决权、不改写输入与求解数值、不含大模型估算」）；一键导出网页版简报（Blob 下载）与 Excel 核对包（走新增只读下载路由） |
| 前台文案红线 | 默认前台通俗中文业务语言；门禁与阻断提示采用「什么时候触发 → 系统会做什么 → 现场怎么处理」三段式；`job_id` / 版本哈希 / 原始 JSON / 后端口径说明（`card.notes`、`gap.notes`、瀑布 `segment.note`）全部收进「查看技术细节」折叠块；内部方案标识 `plan-N` 统一映射为「方案 N」 |
| 后端最小卫生修复（4.3 披露项 10） | `web/api/routers/headless.py`：`solve_no` 与 `des/from-no` 的非成功分支改用 `jsonable_encoder`（原先直接序列化含 `datetime` 的 job 字典会 500），现返回 **409**；补 1 条单测覆盖该分支 |
| 持久化 | **零 DDL**：未新增任何表、未改任何既有表列；仅新增 1 条**只读**下载路由（零写库、不列目录） |
| 入口边界 | Headless API 沿用统一 Token 鉴权；有状态正式简报沿用假设集确认门禁，无状态沙盘简报显式标草稿态；CLI / SDK / MCP **未新增任何工具**（MCP 仍 6 个只读 / 计算型，`git diff HEAD -- engine/headless/mcp_server.py` 为空） |

## 2. 新增路由清单与既有断言变更（显式登记，非静默）

* **新增 1 条路由 / 1 个路径**：`GET /api/v1/headless/briefs/download?file=<文件名>`
  * 白名单：`^executive_brief_[0-9a-f]{8}\.(?:html|xlsx)$`，只服务 `exports_dir/briefs/`；
  * 不匹配白名单 → `422 BRIEF_FILE_INVALID`；`path.parent != base` 或文件不存在 → `404 BRIEF_FILE_NOT_FOUND`；命中 → `FileResponse`；
  * **零写库、不列目录**，不暴露任何工程库路径。
* headless 路由快照：**26 路径 / 27 路由 → 27 路径 / 28 路由**（实测 `headless-routes.json`）；`tests/test_headless_api.py::test_existing_api_routes_untouched` 集合**显式追加 1 条**（附注释「4.4 新增 1 条只读路由」），其余既有断言**未改动**。
* 新增 2 条单测（第 12 节）：`test_solve_no_non_success_branch_returns_409_not_500`（极小 `timeout_seconds` 触发 TIMED_OUT，断言 409、`error` 以 `JOB_` 开头、`job.status ∈ {TIMED_OUT, FAILED, CANCELLED}`、`job.created_at` 为字符串）与 `test_brief_download_serves_only_whitelisted_exported_files`（越界文件名 422 / 不存在白名单名 404 / 先导出 xlsx 再按产物名下载 200 且内容以 `PK` 开头）。

## 3. 实测（真实执行）

| 组 | 结果 | 日志 |
| --- | --- | --- |
| 新增 2 条单测 | **2 passed / 0 failed / 22.95 s** | `pytest-new-4.4.log` |
| `tests/test_headless_api.py` 整文件（含路由快照） | **32 passed / 0 failed / 302.57 s** | `e2e-4.4-api-pytest.log` |
| `tests/test_executive_governance.py` + `tests/test_executive_brief.py` | **35 passed / 0 failed / 2.96 s** | `executive-unit-pytest.log` |
| 既有治理/报告/台账/MCP/CLI/SDK 回归组 | **204 passed / 0 failed / 389.01 s**（含 MCP 只读自检） | `regression-governance-report-mcp.log` |
| NO/DES 核心回归 | **352 passed / 0 failed / 364.61 s** | `regression-no-des-core.log` |
| `ruff check .` | **All checks passed** | `ruff-check.log` |
| `npm run build`（`tsc -b && vite build`） | **5 次全部 exit 0**；最终产物 `dist/assets/index-C6MIvqa5.js` 705.85 kB | `npm-build.log`、`npm-build-2-horizon.log`、`npm-build-3-notes.log`、`npm-build-4-plantext.log`、`npm-build-5-friendly-error.log` |
| headless 路由快照 | **28 routes / 27 paths** | `headless-routes.json`、`dump_headless_routes.py` |
| 新增下载路由 HTTP 直接核验 | 白名单 html **200**（`text/html`）、xlsx **200**（`PK` 开头）、不存在白名单名 **404**、越界 `../../project.sqlite` **422** | `brief-download-http-check.txt` |
| 真实浏览器端到端（隔离临时工程库 + 干净会话） | 「读取已保存版本 → 批跑 → 一键压测 → 对比 AOP 缺口 → 分权式 AI 质询 → 导出网页版简报 + 核对包」全链路走通；**`consoleErrors=0`（error/warn 均为 0 条）**；浏览器内真实下载核对包 14,055 字节 | `e2e-clean-session.txt`、`03-clean-session-closed-loop.png` |
| 门禁阻断 | 未确认假设集即批跑被拦（红色中文提示 + ④ 区三段式说明） | `01-gate-blocked-before-confirm.png` |
| 红线核验 | 见 §4 | `redlines.txt` |

## 4. 红线核验

* `engine/no/kernel.py`：**250 行**（`Get-Content` 逐行口径），`git diff HEAD -- engine/no/kernel.py` **为空**（未改动）。
* `output/project.sqlite`：sha256 `57005A9906E52374F50D37458DD9382B3CF1693638FCFB1C2910C604FA633BF4`、35,422,208 字节，**与基线一致、未被触碰**（E2E 全程使用临时工程库副本）。
* `cases/` 只读、零案例硬编码：E2E 案例取 `cases/benchmarks/bm_t1_single_chain` 的**临时副本**（`serve_4_4_e2e.py`）。
* MCP：`engine/headless/mcp_server.py` **零改动**，仍 6 个只读 / 计算型工具，无写库工具。
* **零 DDL**：4.4 未新增任何持久化表。
* 未使用 `git add .` / `-A`；本轮**未提交、未推送、未合入 main**（`git status --porcelain` 见 `redlines.txt`）。
* 前端无测试框架（无前端单测），验收依据为 `tsc -b` 严格模式构建 + 真实浏览器端到端。

## 5. 本轮（最终构建前）新增的前端修正

1. **计划期口径**：`PlanRunPanel.tsx` 新增「计划起点（日期）/ 每期天数 / 计划期数」三项输入与说明；`ExecutiveWorkspace.tsx` 按工程 `horizon_start` / `horizon_weeks` 预填（每期 30 天），并在发起批跑前做中文整数校验，基础 `config = { time_limit_seconds: 60, period_days, num_periods, start_date? }`。
2. **缺口区后端口径说明收进技术细节**：`GapTradeoffPanel.tsx` 将 `card.notes` / `gap.notes` / 瀑布 `segment.note` 全部移入折叠块，前台不再出现 `JOB_xxx` / `publishable` / `service_level` 等工程字样。
3. **内部方案标识映射**：新增 `planIdText()`，`plan-1` → 「方案 1」，覆盖 ③ 卡片行动建议/指标备注、④ 门禁原因、⑤ 质询各角色文案与门控摘要（纯呈现映射，文案与判定不改）。
4. **导出面板不再互相覆盖**：保留最近一次网页版简报，导出核对包后「下载网页版简报」按钮仍在，下载链接文案按格式区分为「下载核对包（表格）」。
5. **预设缺参中文报错映射**：新增 `friendlyErrorText()`，把后端原文「三向经营权衡预设需要显式参数 'wacc_annual_rate'（不臆造数值，缺参 fail-closed）」映射为「经营权衡预设还缺必填数值「库存资金成本年化率」，请在第 ② 区补齐后再发起批跑；系统不会替你臆造数值。」；命中不了则原样透出，状态码与判定不动。

## 6. 自行决定的边界与如实披露（须复核）

1. **新增 1 条只读下载路由**（`GET /briefs/download`）+ 路由快照 26/27 → 27/28；**不新增**假设集列表端点（假设集编码由界面输入）。
2. **沙盘（无状态）模式**：`/batches` 不带台账（带 `assumption_set_id` 会走确认门禁，沙盘不能绕过）；沙盘缺口 / 质询 / 简报走无状态端点并强制草稿态；① 区在沙盘下禁用「保存 / 读取 / 确认」。
3. **沙盘质询不携带 `plan_evidence`**：合规核查会把所有方案按「缺少随机压测」提示——**不伪造证据、不改 4.3 端点**，如实提示。
4. **批跑基础 config 与计划期口径**：`NoRunConfig` 默认 `period_days=30` / `num_periods=2` / `start_date=None`，引擎**不会**从工程 manifest 推导计划期，台账 `run_params` 也不含计划期；因此由前端显式传计划期口径（默认按工程声明周期预填、每期 30 天）。需求交期超出计划期时后端 fail-closed 拦下并写中文原因，**不静默截断**。
5. **三向预设必填数值的物化口径**：后端 `tradeoff_batch_variants` 会物化**全部**预设，缺任一必填即 422——因此即使只勾选「利润优先」，也需填齐「库存资金成本年化率」「服务水平下限」（界面提示已写明，前台报错已中文化）。
6. **压测默认参数**：`replications=3`、`seed=42`、`record_traces=false`；是否包含中断事件由界面复选框控制（默认勾选）。
7. **`DELIVERY_RESILIENCE` 预设风险（保留）**：只给 `allow_unmet_demand=True`，若工程数据没有缺货惩罚成本则任务失败并写中文原因（界面已提示、默认不勾选）。
8. **已知业务坑（保留）**：台账 EXCLUDE 持有期初库存站点必然 INFEASIBLE；EXCLUDE 有 EXCLUSIVE 客户的 DC 会致需求不可服务；有状态缺口/质询/简报做 `_ensure_gap_plan_scope`，手工加入的无状态 job → `422 PLAN_SCOPE_MISMATCH`。
9. **前台仍会透出的后端原文（未改后端）**：④ 门禁原因中的「缺少收入口径（revenue 明细）」、② 预设说明中的业务术语「WACC」。是否进一步中文化需拍板。
10. **`solve_no` / `des/from-no` 非成功分支**同类 datetime 500 一并用 `jsonable_encoder` 修复，只补 1 条 `solve_no` 单测（`des/from-no` 由既有 `sync` 409 路径覆盖）。
11. **`UNSAVED` 门禁文案**：未保存态按 `reason_code='UNSAVED'` 补三段式中文说明（后端门禁枚举无该值，仅前端展示层使用）。
12. **本轮未重跑** `tests/test_routing_and_gfa.py`（`route_coords is None` 为待查 GIS 项；本轮不动 `engine/routing/*`）。

## 7. 未决项（须拍板）

1. `web/ui/tsconfig.app.tsbuildinfo` 是**被 git 跟踪的构建产物**，`npm run build` 会改动它——随 4.4 逐路径提交，还是改为忽略？
2. ④ 门禁原因中的「revenue 明细」、② 预设说明中的「WACC」是否进一步中文化（需改后端文案或加展示层映射）。
3. 沙盘质询「缺少随机压测证据」的口径是否调整（当前如实提示、不伪造证据）。

## 8. 交付文件（相对仓库根）

* `web/ui/src/components/executive/ExecutiveWorkspace.tsx`
* `web/ui/src/components/executive/AssumptionLedgerPanel.tsx`
* `web/ui/src/components/executive/PlanRunPanel.tsx`
* `web/ui/src/components/executive/GapTradeoffPanel.tsx`
* `web/ui/src/components/executive/DualGatePanel.tsx`
* `web/ui/src/components/executive/GovernanceBriefPanel.tsx`
* `web/ui/src/components/executive/TechDetails.tsx`
* `web/ui/src/components/executive/executiveLabels.ts`
* `web/ui/src/components/executive/executiveState.ts`
* `web/ui/src/api/client.ts`、`web/ui/src/api/types.ts`、`web/ui/src/pages/OverviewPage.tsx`
* `web/api/routers/headless.py`、`tests/test_headless_api.py`
* `docs/evidence/phase4/4.4-executive-ui/`（本目录全部证据）
