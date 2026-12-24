# Anylo NO-First 架构 Phase 1 交付报告

- 日期：2026-12-24（2026-12-25 复核与收口）
- 仓库：`C:\AI\Anylo`（远端 `https://github.com/wyfchina/AnyWhere.git`）
- 工作分支：`refactor/phase1-no-first-cleanup`（基线 `9db6b30`；本轮改动已提交并合入 `main`，见文末「复核与收口记录」）
- 范围：仅 Phase 1（步骤 0 收口与基线标签、步骤 1 删支线、步骤 2 前端 6 页、步骤 3 P3.3 运行前输入硬门禁）；未启动 Phase 2 的 `engine/no/` 求解器重写
- 结论：四步均已实施完成；自动化回归 286 项中 1 项因环境失败，复核阶段单独重跑通过；UI 隔离环境取证 45 项全部通过；经用户明确要求后已提交、合入 `main` 并推送 `main` 与基线标签

---

## 步骤执行摘要

| 步骤 | 内容 | 状态 |
| --- | --- | --- |
| 0 | 架构文档入库、P3.2 成果合入 `main`、打基线标签、建重构分支 | 完成（仅本地） |
| 1 | 先解耦再删除 Simio L2 / 运营数字孪生 / 旧厂际快循环支线 | 完成（含 1 处偏离，见验收材料 5） |
| 2 | 前端一级导航 11 页收口为 6 页 | 完成 |
| 3 | P3.3 运行前输入硬门禁（持久化、确认与门禁 API、前端接入） | 完成 |

### 步骤 3 门禁覆盖

挂门禁的 14 个运行入口：

| 模块 | 入口 |
| --- | --- |
| DES | `/des/run`、`/des/optimize`、`/des/variation`、`/des/risk-analysis`、`/des/compare-scenarios` |
| S&OP | `/sop/plan`、`/sop/diagnose-iis`、`/sop/calibrate`、`/sop/reconcile-alx-no`、`/sop/export-erp-review`、`/sop/plan-vs-actual` |
| 其他 | `/runs/monte-carlo`、`/routing/gfa`、工坊基线校准任务提交 |

判定优先级：`VALIDATION_ERROR` 422 高于 `CSV_SYNC_PENDING` 409，高于 `NOT_CONFIRMED` 409，高于 `DATA_CHANGED` 409，最后才是 `OK` 200；`WARNING` 只留痕、不放行。输入哈希版本为 `p33-input-v1`，覆盖 16 张情景表、班次阶梯表、库存策略配置四表与两个情景参数。

---

## 验收材料 1：`main` 合并记录、基线标签与变更清单

### 1.1 Git 记录（步骤 0 基线）

| 项 | 值 |
| --- | --- |
| 任务书给出的分支顶端 | `ad3f218` |
| 实际分支顶端（合并前） | `58eb244`（比任务书多 1 个 Slice C 折衷汇总文档提交） |
| 架构文档提交 | `2e20162` `docs(arch): add NO-First architecture and phased evolution plan v2.0` |
| 合并方式 | `git merge --no-ff`，合并提交 `9db6b30`，父提交 `3675fd6` 与 `2e20162` |
| `main` 顶端 | `9db6b30` `merge: bring P3.1/P3.1.1/P3.1.2 and P3.2 Slice A-C3a into main`（2026-12-24 16:15） |
| 合并前快速核心测试 | 9 个文件 138 项通过 |
| 基线标签 | `archive/pre-no-first-v1`（附注标签对象 `a68556c`，说明 `Archive baseline before NO-First Phase 1 cleanup (Simio/Twin/fast-loop)`），指向 `9db6b30` |
| 重构分支 | `refactor/phase1-no-first-cleanup`，步骤 0 时位于 `9db6b30`；本轮改动已提交并合入 `main`（见文末「复核与收口记录」） |
| `origin/main` | 步骤 0 时为 `3675fd6`（`main` 领先 13 个提交：12 个分支提交 + 1 个合并提交） |

### 1.2 工作树清单（提交前，`git status --porcelain=v1`，共 90 项）

完整清单见 `docs/evidence/phase1/git-status-2026-12-24.txt`。

**删除 21 项**

- Simio L2：`data/simio_template/Anylo_ISA95_Reference.backup`、`data/simio_template/Anylo_ISA95_Reference.spfx`、`engine/adapters/simio_isa95_mapper.py`、`engine/adapters/simio_shopfloor.py`、`engine/adapters/simio_transports.py`、`web/api/routers/simio.py`、`web/ui/src/pages/SimioLabPage.tsx`、`tests/test_m51_simio_adapter.py`、`scripts/run_simio_exchange.py`
- 运营数字孪生：`engine/twin/__init__.py`、`engine/twin/alerts.py`、`engine/twin/countermeasures.py`、`engine/twin/snapshot.py`、`web/api/routers/twin.py`、`web/ui/src/pages/DigitalTwinPage.tsx`、`tests/test_m6_digital_twin.py`、`scripts/run_digital_twin.py`
- 旧厂际快循环：`engine/orchestrator.py`、`engine/solvers/interplant_fast.py`、`web/ui/src/pages/ShopfloorTracePage.tsx`、`scripts/run_fast_loop.py`

**新增 11 项（未跟踪）**

- 门禁域与接口：`engine/run_gate.py`、`web/api/run_gate.py`
- 迁移产物：`engine/sop/fast_loop.py`、`engine/sop/interplant.py`
- 规则模块：`engine/no/`（仅 `postprocess/kpi_gate.py` 与 `modules/capacity_damping.py`，未建内核）
- 测试：`tests/test_p33_run_gate.py`、`tests/test_no_postprocess_kpi_gate.py`、`tests/test_no_modules_capacity_damping.py`
- 前端：`web/ui/src/components/RunGateBar.tsx`
- 证据目录：`docs/evidence/phase1/`
- 本报告：`docs/phase1-no-first-delivery.md`

**修改 58 项**，集中在：`engine/adapters/`（仅清理 Simio 导出）、`engine/sop/contracts.py` 与 `engine/sop/rolling.py`（快照契约迁入后的导入）、`engine/storage/models.py` 与 `engine/storage/repository.py`（确认记录）、`web/api/main.py` 与 `web/api/routers/{des,sop,runs,routing,studio,projects}.py`（门禁与路由清理）、前端 `App.tsx` / `AppShell.tsx` / `workspaceStore.ts` / 数据工坊与 NO、DES 页面、受影响测试的导入迁移，以及 `data/README.md`、`output/README.md`、`docs/implementation-plan.md` 三份文档同步。

### 1.3 步骤 1 的四处实质冲突（已按红线先汇报，用户逐项拍板）

1. `engine/orchestrator.py` 被保留模块依赖，采用「先迁移再删除」，迁为 `engine/sop/fast_loop.py`。
2. `OperationalSnapshot` 实际依赖 5 处、5 个模型，迁入 `engine/sop/contracts.py` 并改 5 处导入。
3. 6 个非快循环测试运行时导入 orchestrator，采用「同步改造」。
4. 阻尼与 5 天工作制规则迁入最小 `engine/no/modules/capacity_damping.py`，不触碰 kernel / ir。

---

## 验收材料 2：全仓残留检索证明

完整记录见 `docs/evidence/phase1/residual-search.md`（ripgrep，2026-12-24）。

| 检索对象 | 命中 | 结论 |
| --- | --- | --- |
| `engine.orchestrator` 导入 | 0 | 无死导入 |
| `engine.solvers.interplant_fast` 导入 | 0 | 无死导入 |
| `interplant_fast` 字样 | 19 | 全部为迁移后的函数名 `solve_interplant_fast`、其调用与说明性 docstring |
| `digital_twin` / `/api/twin` / `rolling-forecast` | 0 | 后端与前端引用清零 |
| `web/api/routers/*.py` | 11 个文件 | 无 `simio.py`、无 `twin.py` |
| `/runs/fast-loop` 端点 | 0 | 已下线；`runs.py` 仅保留 `/runs/monte-carlo` |
| `simio`（不区分大小写） | 16 | 全部为用户拍板保留项（工具名前缀黑名单、`contracts_ext` 保留函数、落库函数默认后端标签、注释与导航留痕、配套测试） |

文档中的过期引用（顾问手册、客户试用指南、phase3–6 设计、roadmap 等）超出本轮批准的文档同步范围，未改，完整清单已登记在残留检索记录第 3 节。

---

## 验收材料 3：真实执行的测试与静态检查

### 3.1 全量后端回归

- 命令：`pytest tests -q -p no:cacheprovider --junitxml=$env:TEMP\p1_full.xml`
- 权威结果（junit）：**286 项、1 失败、0 错误、0 跳过**，覆盖 38 个测试文件
- 证据：`docs/evidence/phase1/pytest-full-2026-12-24.xml`、`docs/evidence/phase1/pytest-full-2026-12-24.log`

关键文件全部通过：

| 测试文件 | 项数 | 失败 |
| --- | --- | --- |
| `tests/test_p33_run_gate.py`（新增） | 22 | 0 |
| `tests/test_engine_decoupling.py`（红线：不引入案例硬编码） | 4 | 0 |
| `tests/test_no_postprocess_kpi_gate.py`（新增） | 9 | 0 |
| `tests/test_no_modules_capacity_damping.py`（新增） | 6 | 0 |
| `tests/test_m41_api.py` | 4 | 0 |
| `tests/test_m23_orchestrator.py` | 2 | 0 |
| `tests/test_pure_distribution_pipelines.py` | 1 | 0 |

唯一失败：`tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`，断言 `gis_body["arcs"][0]["route_coords"] is not None`（第 501 行）。原因是本机 GraphHopper 容器 `anylo-graphhopper` 状态为 `Exited (143)`、`localhost:8989/health` 不可达。该文件本轮只有两处必要改动（orchestrator 导入迁移、门禁确认调用），**失败断言未改动、未放宽，未记 PASS**。

复核复测（2026-12-25）：GraphHopper 容器恢复健康（`/health` 返回 200）后单独重跑该文件，junit 权威结果 **5 项 / 0 失败 / 0 错误 / 0 跳过**（总耗时 3524.234 秒），全量回归中唯一的失败项已解除，详见 3.4。

### 3.2 静态检查与前端构建

- `ruff check .`：输出 `All checks passed!`，退出码 0
- `npm run build`（`tsc -b && vite build`）：退出码 0，主 bundle 为 `index-eVTRm5sa.js`（最终轮 UI 取证所用即该产物）

说明：全量回归之后只改了前端文件（`StudioWorkspace.tsx`、`StudioDataGrid.tsx`、`AppShell.tsx`），后端代码未再变动，因此后端回归结论对当前工作树仍然适用；前端在最终改动后重新构建并重新取证。

### 3.3 Q8-A 真实旧库三向验证

- 证据：`docs/evidence/phase1/q8a-real-old-db-three-way.md`、`docs/evidence/phase1/verify_q8a_real_db.py`
- 源库 `output/project.sqlite`（SHA-256 `dc4534eb…6015d`）只读，脚本只操作临时副本
- 结果：**16 PASS / 0 FAIL**。升级只新增 `scenario_confirmations` 一张表；既有表 DDL、列顺序、行数零变化；回滚、再次升级、重建均通过；源库 SHA-256 前后一致

### 3.4 路网测试单独重跑（2026-12-25）

- 前置：`anylo-graphhopper` 容器恢复 `Up (healthy)`，`http://localhost:8989/health` 返回 200
- 命令：`pytest tests/test_routing_and_gfa.py -q -p no:cacheprovider --junitxml=docs/evidence/phase1/pytest-routing-rerun-2026-12-25.xml`
- 权威结果（junit）：**5 项、0 失败、0 错误、0 跳过**，总耗时 3524.234 秒
- 证据：`docs/evidence/phase1/pytest-routing-rerun-2026-12-25.xml`、`docs/evidence/phase1/pytest-routing-rerun-2026-12-25.log`
- 说明：本次重跑未改动任何代码与断言；本机 pytest 日志在警告汇总后结束、未写出末行统计（与 12-24 全量日志及 23:32 重跑日志一致），因此以 junit XML 为权威结果

---

## 验收材料 4：UI 6 页导航与 P3.3 硬阻断可复现验证

### 4.1 取证环境与方式

- Playwright-core + Edge headless；独立 uvicorn（端口 8021）同时托管 API 与 `web/ui/dist`
- 数据使用真实旧库副本与真实 `sandbox_24w` 案例副本，目标情景 `Anylo_Sandbox_24W_SIM`；**未触碰真实工程库**
- 脚本：`docs/evidence/phase1/ui/p1_gate_evidence.mjs`（环境变量 `P1_DB` / `P1_PY` / `P1_OUT` / `P1_PORT`）
- 最终轮日志与摘要：`docs/evidence/phase1/ui/p1_gate_run9.log`、`docs/evidence/phase1/ui/p1_gate_summary.json`；截图 18 张同目录

### 4.2 最终结果

第 9 轮（最终）：**PASS 45 / FAIL 0 / INFO 0**，`consoleErrors=0`，`pageErrors=0`；与第 8 轮结果一致，第 9 轮在导航短文案改动后重采。

| 门槛 | 内容 | 结果 |
| --- | --- | --- |
| P1-1 | 一级导航恰为 6 项、顺序与两组分区正确，无 Simio / 数字孪生 / 车间瓶颈入口；6 页均可渲染 | 通过 |
| P1-2 | 未确认态：状态条「尚未确认输入版本」、确认按钮可点、`run-gate` 返回 `NOT_CONFIRMED` / 409 | 通过 |
| P1-3 | NO 页门禁条中文阻断原因；6 个求解 / 标定 / 对账 / 复盘入口全部禁用；纯导出入口保持可用；界面无强制运行入口 | 通过 |
| P1-4 | DES 页主运行与四个子页签运行按钮全部禁用；服务端在 `skip_gate=true&force=true` 下仍返回 409 | 通过 |
| P1-5 | 门禁条按钮跳到数据工坊；确认后 `run-gate` 为 OK / 200 | 通过 |
| P1-6 | 门禁条显示可运行；`/api/sop/plan` 与 `/api/des/run` 均返回 200；入口恢复可用 | 通过 |
| P1-7 | 保存改数据后状态条「数据已修改，需重新确认」、`DATA_CHANGED` / 409、按钮改「重新确认输入版本」、DES 再次禁用；重新确认后回到 OK | 通过 |
| P1-8 | 存在 ERROR 时门禁条阻断、运行禁用、服务端 422 带单元格级报告；一键跳回后落到出错单元格（`[data-cell="0|latitude"]`，焦点为输入框，显示 `[E_RANGE] 纬度（latitude）取值 95.0 超出允许范围`）；确认按钮禁用；恢复数据后回到 OK | 通过 |

### 4.3 取证过程中发现并修复的问题

1. 门禁报告在工坊自动进入编辑态时被 `clearValidation()` 清掉，状态条显示「暂无校验结果」。已加入报告钉住：切表、切工程或情景、草稿改动、撤销重做放弃、保存产生新报告时解除。
2. 跳转在只读态过早消费焦点，进入编辑态后焦点丢失。已在网格加入依赖编辑态的焦点重试。
3. 默认「精简核心列」下 `latitude` 不渲染，目标单元格不存在。已改为：目标列不可见时自动切到「全部字段」；表结构未就绪时等待预览数据到位再定位。
4. 复核阶段小修：左侧一级导航「网络优化与 S&OP（NO）」在侧栏展开时被截断，改为显示短文案「网络优化与 S&OP」，右侧保留 `NO` 徽标（`title` 仍为完整名称）。

前几轮中的脚本标识错误（误用子页签标识、求解中按钮文案、刷新后默认工程复位）已在脚本侧修正，不属于产品缺陷。

### 4.4 未验证或受限项（不记 PASS）

- UI 证据在隔离环境采集，未在真实工程库复验；仅 Edge headless，未覆盖其他浏览器。
- 应用刷新后工程选择会复位，脚本通过重新选择工程与情景完成取证（既有行为，本轮未改）。
- DES「多场景对比实验」前端禁用只依据当前情景，其余被选情景由服务端逐个判定，可能返回 409。
- NO 页「载入 ALX NO 实跑对账」在无实跑目录时原本就禁用，与门禁禁用在界面上无法区分。

---

## 验收材料 5：已知限制与 Phase 2 登记事项

### 5.1 复核拍板（2026-12-24）

1. **本地未回写编辑**：维持现状不阻断，只阻断 `ERROR`、`csv_sync_pending`、未确认与 `DATA_CHANGED`；`docs/implementation-plan.md` 的门禁红线措辞已同步修订为该口径。
2. **旧求解链**：认可 Phase 1 暂留以保住现有调用链，明确登记为 Phase 2 `NO-L1` 承接后即刻删除。
3. **不挂门禁的入口清单**：完全认可，保持不变。
4. **库存策略配置四表**：同意补登记规范字段规则，排入 Phase 2 初期独立小任务，不阻塞本轮收尾。
5. **其他文档过期引用**：留待 Phase 2 统一处理；活跃主文档更新指向 `docs/no-first-architecture-v2.md`，旧阶段文档顶部加归档声明，不逐行重写。
6. **顺手 UI 小修**：左侧一级导航「网络优化与 S&OP」不再截断（右侧保留 `NO` 徽标），已重新构建通过。
7. **GraphHopper 复测与收口提交**：见文末「复核与收口记录」。

### 5.2 偏离任务书的实施

1. 旧快循环求解链未直接删除，而是迁为 `engine/sop/interplant.py` 与 `engine/sop/fast_loop.py`，以保留 `/runs/monte-carlo` 与 calibrator 求解链；Phase 1 暂留，Phase 2 `NO-L1` 承接后删除。
2. 配套测试随求解链暂留：`tests/test_m23_orchestrator.py` 保留并改导入，`tests/test_m41_api.py` 第 3 段直接调用保留的求解器并落库。
3. `engine/no/` 本轮只建两个轻量规则模块，不含内核与 IR。
4. 端点命名与任务书不同：任务书写作 `/api/des/compare`、`/api/des/risk`，实际为 `/des/compare-scenarios`、`/des/risk-analysis`，行为一致。

### 5.3 已知限制

- UI 取证范围与受限项见 4.4；除此之外本轮无其他已知限制。

### 5.4 Phase 2 已登记事项

1. `engine/no/` 的 `NO-L1` 承接后删除 `engine/sop/interplant.py` 与 `engine/sop/fast_loop.py`。
2. 库存策略配置四表补登记规范字段模型规则（Phase 2 初期独立小任务）。
3. 文档清理：活跃主文档更新指向 `docs/no-first-architecture-v2.md`，旧阶段文档顶部加归档声明，不逐行重写。

---

## 红线自查

| 红线 | 结果 |
| --- | --- |
| 不建 `legacy/` 目录 | 未建；旧代码仅靠 Git 历史与基线标签留存 |
| 不改既有库表列（Q8-A） | 只新增 `scenario_confirmations`；旧库三向验证 16 PASS / 0 FAIL |
| 不引入案例硬编码 | `tests/test_engine_decoupling.py` 4 项通过 |
| 门禁不得留绕过开关 | `enforce_run_gate` 无 skip / force / bypass 参数；单测覆盖零绕过；UI 无强制运行入口；服务端带 `skip_gate=true&force=true` 仍 409 |
| 未验证项不得记 PASS | 路网测试失败如实记录；UI 证据标注隔离环境与受限项 |
| 只读目录不修改 | `docs/pdf/`、`data/raw/`、`data/alx_export_template/` 均不在变更清单中 |
| commit / push 仅在明确要求时执行 | 经用户 2026-12-25 明确要求后提交、合入 `main` 并推送 `main` 与基线标签 |

---

## 证据文件索引（`docs/evidence/phase1/`）

| 文件 | 内容 |
| --- | --- |
| `pytest-full-2026-12-24.xml` / `.log` | 全量回归 junit 与日志 |
| `pytest-routing-rerun-2026-12-25.xml` / `.log` | GraphHopper 恢复后单独重跑路网测试（5 项全通过） |
| `residual-search.md` | 代码残留与过期文档清单 |
| `q8a-real-old-db-three-way.md`、`verify_q8a_real_db.py` | 真实旧库三向验证 |
| `git-status-2026-12-24.txt` | 工作树 90 项清单（交付时快照） |
| `git-status-2026-12-25.txt` | 提交前最终工作树清单（90 项） |
| `ui/p1_gate_evidence.mjs` | UI 取证脚本 |
| `ui/p1_gate_run9.log`、`ui/p1_gate_summary.json` | 最终轮日志与摘要（45 PASS / 0 FAIL） |
| `ui/01-nav-6pages.png` 至 `ui/18-studio-restored-confirmed.png` | 18 张截图 |

---

## 复核与收口记录（2026-12-25）

### 收口前复核

| 项 | 结果 |
| --- | --- |
| 门禁红线措辞 | `docs/implementation-plan.md` 运行门禁红线已为精确口径（只阻断 `ERROR`、`csv_sync_pending`、未确认与 `DATA_CHANGED`；本地未回写编辑不阻断），本轮核对一致，未再改动 |
| Phase 2 登记 | 旧求解链（`engine/sop/interplant.py`、`engine/sop/fast_loop.py`）登记为 `NO-L1` 承接后即刻删除；库存策略配置四表补登记规范字段规则排入 Phase 2 初期独立小任务；其他文档过期引用留待 Phase 2 统一处理 |
| 导航小修 | 左侧导航「网络优化与 S&OP」改为短文案显示、右侧保留 `NO` 徽标；`npm run build` 退出码 0，产物 `index-eVTRm5sa.js` |
| UI 复采 | 第 9 轮 45 PASS / 0 FAIL / 0 INFO，`consoleErrors=0`、`pageErrors=0`（`ui/p1_gate_run9.log`） |
| 路网复测 | `tests/test_routing_and_gfa.py` 单独重跑 5 项 / 0 失败 / 0 错误 / 0 跳过（见 3.4） |

### 收口提交

- 在分支 `refactor/phase1-no-first-cleanup` 提交本轮全部改动，提交信息 `refactor(no-first): Phase 1 删支线、6 页导航与 P3.3 运行前输入硬门禁`；提交前工作树 90 项（`docs/evidence/phase1/git-status-2026-12-25.txt`），其中包含被跟踪的前端构建缓存 `web/ui/tsconfig.app.tsbuildinfo`（`npm run build` 产物，按仓库既有跟踪状态随提交入库）
- 以 `git merge --no-ff` 合入 `main`，合并提交信息 `merge: NO-First Phase 1 cleanup into main`
- 推送 `main` 与标签 `archive/pre-no-first-v1` 至 `origin`；标签**未移动**，仍指向 `9db6b30`
- 重构分支 `refactor/phase1-no-first-cleanup` 仅保留在本地，未推送
- 提交与合并哈希以 `git log` 为准

### 收口后状态

- `main` 与 `origin/main` 一致，工作树干净
- Phase 2 未启动，等待下一步指令
