# NO-First Phase 4 终验报告（4.0 → 4.4）

* **日期**：2026-12-27（终验执行 06:19–08:22，UTC+8）
* **仓库**：`C:\AI\Anylo`（远端 `https://github.com/wyfchina/AnyWhere.git`）
* **分支**：`feat/phase4-executive-assumptions`，`HEAD = eb8f203f2124616fd52d1c276653ef377b6735f6`（**已提交、未推送**）
* **基线**：`main = 07a2d83620c4a0276b2779e0a6941a8b8481066d`（NO-First Phase 3 合入 main）
* **工作树**：终验执行时 `git status --porcelain` 仅 `?? docs/evidence/phase4/phase4-final/`（本次终验证据）；**源码零改动**
* **状态**：**Phase 4 终验通过**；用户已批准按 §六 顺序收口（本报告、`docs/implementation-plan.md` 终验段与 `phase4-final/` 证据随收口第 1 步**单独提交**入库）

---

## 一、结论摘要

1. Phase 4 的 4.0 设计基线与 4.1-1 / 4.1-2 / 4.2-1 / 4.2-2 / 4.2-3 / 4.3 / 4.4 共 **8 个提交**已全部按**逐路径暂存**入库到 `feat/phase4-executive-assumptions`（累计 `145 files changed, 26761 insertions(+), 80 deletions(-)`，对比 `main`），**均未推送**。
2. 架构 §6 Phase 4 独立验收门槛已由 4.4 前端闭环落地：业务用户在「决策总览与方案对比」页即可完成「改假设 → 确认版本 → 批跑 / 对比方案 → 一键压测 → 对比 AOP 缺口 → 查看 AI 质询 → 导出决策简报」，真实浏览器干净会话端到端 `consoleErrors=0`（4.4 证据）。
3. 本轮终验 **6 项实测全部通过**：全仓后端回归 793 passed、解耦 + L0 指纹守护 26 passed、GIS / 路网文件 5 passed（分两轮单列）、`ruff check .` 全绿、`npm run build` exit 0、MCP 仍 6 个只读工具且 `assert_read_only_tools()` 通过。
4. **红线全部守住**：`engine/no/kernel.py` 250 行、`output/project.sqlite` 原件 sha256 未变、MCP 零改动、零 DDL、`cases/` 只读、L0 基线指纹 `51e238a9…` 未漂移、headless 路由快照 27 路径 / 28 路由（仅追加）、全程未使用 `git add .` / `-A`。
5. 历史遗留的 GIS 折线项（`test_routing_and_gfa_api_endpoints` 的 `route_coords is None`）**本轮未复现**（该用例本轮 PASSED）；但本轮**未改动** `engine/routing/*`，且该用例依赖真实 GraphHopper、单次耗时 45 分钟，因此**不能据此判定该项已修复**，仍按「环境依赖 + 待查 GIS 折线项」管理。

---

## 二、Phase 4 切片提交与交付清单

| 切片 | 提交 | 时间 | 关键交付 | 证据目录（相对仓库根） |
| --- | --- | --- | --- | --- |
| 4.0 设计基线 | `6eb705a` | 12-26 11:10 | 契约勘查 + 五项拍板修订的设计基线 | `docs/evidence/phase4/`（设计随文档入库） |
| 4.1-1 AOP 财务缺口与多方案权衡 | `ebd1456` | 12-26 11:38 | `engine/no/postprocess/financial_gap.py`（无状态纯计算）：毛利缺口**可加**瀑布、库存资金占用 / OTIF 下界非可加单列、`gap_publishable` 与 `kpi_publishable` **门禁分离**、1..N 方案权衡 + 确定性行动建议 | `docs/evidence/phase4/4.1-1-financial-gap/`（5 文件） |
| 4.1-2 商业假设台账 + AOP 目标 + 确认门禁 | `6bb46b6` | 12-26 14:18 | 假设集三表 + 确认表（4 张**新增独立表**，既有表 DDL / 列 / 索引 / 行数差异为空）、原料价格 overlay、版本哈希 + 确认门禁（零绕过）、四入口暴露（API / CLI / SDK / MCP 2 个只读工具） | `docs/evidence/phase4/4.1-2-assumptions-aop/`（9 文件） |
| 4.2-1 GFA → NO 一键入口 | `9bb6d49` | 12-26 16:04 | `engine/no/gfa_apply.py`（纯计划、零 DB）；只落**新增候选**站点与选址属性；**绝不生成车道与费率**（只报待补清单）；timezone 显式 > 继承 > fail-closed | `docs/evidence/phase4/4.2-1-gfa-apply/`（10 文件） |
| 4.2-2 NO → DES 桥接 + 一键压测 + job → 缺口 | `a41d229` | 12-26 18:48 | `engine/no/des_bridge.py`（fail-closed 过滤、车道 / 运价红线）、`run_des_stress_job` 桥接来源、`engine/no/postprocess/job_financials.py`（job → `PlanFinancials` → 缺口）；新增 3 条路由 | `docs/evidence/phase4/4.2-2-no-to-des/`（10 文件） |
| 4.2-3 台账全类型 + 编译器 + 台账驱动求解 | `b6ccdb1` | 12-26 20:13 | 台账补齐需求 / 关税 / 候选站点 / WACC 等全类型（Q8-A 两张新表）、台账 → overlay / config **确定性编译器**、台账驱动 `/batches` 与无状态沙盘双通道、三向权衡预设 | `docs/evidence/phase4/4.2-3-assumption-compiler/`（22 文件） |
| 4.3 分权式 AI 质询 + 高管决策简报 | `be2d679` | 12-26 21:29 | 四角色隔离质询 + 必答项（**仅强制质询、无商业否决权、不改写求解数值**）、高管简报构建与 HTML / Excel / JSON 导出 | `docs/evidence/phase4/4.3-governance-brief/`（15 文件） |
| 4.4 前端「决策总览与方案对比」高管闭环 | `eb8f203` | 12-27 05:56 | `OverviewPage.tsx` 新增 1 个页签（6 页一级菜单与既有三页签零回归）+ `web/ui/src/components/executive/` 9 个文件（5 联动区域 + 文案 + 草稿 / 载荷 + 技术细节折叠块）；`client.ts` 复用既有 headless 端点；后端唯一 1 条只读下载路由 + 4.3 披露项 10 卫生修复（`jsonable_encoder`，非成功分支返回 **409** 而非 500）；`.gitignore` 追加 `*.tsbuildinfo` 并取消跟踪 `web/ui/tsconfig.app.tsbuildinfo` | `docs/evidence/phase4/4.4-executive-ui/`（24 文件） |

**4.4 提交规模**：`41 files changed, 4988 insertions(+), 6 deletions(-)`（含 `delete mode web/ui/tsconfig.app.tsbuildinfo`，本地文件保留、已被忽略）；逐路径暂存 **40 条路径**，未使用 `git add .` / `-A`。

---

## 三、终验实测结果（全部真实执行）

| # | 核验项 | 命令 / 口径 | 结果 | 证据（相对仓库根） |
| --- | --- | --- | --- | --- |
| 1 | 全仓后端回归（排除 GIS / 路网文件） | `pytest -q -o addopts="" --ignore=tests/test_routing_and_gfa.py` | **793 passed, 486 warnings in 1338.28s (0:22:18)**，`PYTEST_EXIT=0` | `docs/evidence/phase4/phase4-final/pytest-full-repo.log` |
| 2 | 解耦 + L0 指纹守护单列复核 | `pytest -q -o addopts="" tests/test_engine_decoupling.py tests/test_no_assumptions_refresh.py tests/test_no_cutover_compiler_l3.py` | **26 passed, 14 warnings in 5.77s** | `docs/evidence/phase4/phase4-final/pytest-decoupling-fingerprint.log` |
| 3a | GIS / 路网文件（除 API 端点外的 4 条） | `pytest -v -o addopts="" tests/test_routing_and_gfa.py -k "not api_endpoints"` | **4 passed, 1 deselected, 6 warnings in 1117.67s (0:18:37)** | `docs/evidence/phase4/phase4-final/pytest-routing-and-gfa-nonsApi.log` |
| 3b | GIS / 路网文件（历史待查项单列） | `pytest -v -o addopts="" tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints` | **1 passed, 6 warnings in 2743.24s (0:45:43)**，`PYTEST_EXIT=0`；**`route_coords is None` 本轮未复现** | `docs/evidence/phase4/phase4-final/pytest-routing-and-gfa-api-endpoints.log` |
| 4 | 静态检查 | `ruff check .` | **All checks passed!**（exit 0） | `docs/evidence/phase4/phase4-final/ruff-check.log` |
| 5 | 前端严格构建 | `web/ui` 下 `npm run build`（`tsc -b && vite build`） | **exit 0**；2280 modules transformed；主包 `dist/assets/index-C6MIvqa5.js` 705.85 kB；built in 23.84s | `docs/evidence/phase4/phase4-final/npm-build.log` |
| 6 | MCP 只读自检 | 导入 `engine.headless.mcp_server` → `assert_read_only_tools()` | **TOOL_COUNT=6**（`validate_network` / `run_no_scenario` / `diagnose_infeasibility` / `stress_test_des` / `validate_assumption_set` / `evaluate_financial_gap`），**ASSERT_READ_ONLY=PASS** | `docs/evidence/phase4/phase4-final/mcp-readonly-check.log` |

**回归合计**：本轮共 **798 条**后端用例通过（793 + 5），**0 failed**。

**关于第 3 项的如实说明**：
* 该文件依赖真实路网（GraphHopper `http://127.0.0.1:8989`，本轮 `/info` 返回 200、profiles=2），因此按用户口径**单列**执行，未计入第 1 项的 793 条。
* 终验期间**首次整文件单列运行 52 分钟未完成**（pytest 非 TTY 输出缓冲，日志不落盘），已**中止**；随后拆分为 3a / 3b 两轮分别落盘，两轮合计 5 passed / 0 failed。中止与拆分过程**未改动任何源码或断言**。
* 历史失败项 `route_coords is None` 属 Phase 2 / 3 即单列的**待查 GIS 折线项**（4.2-1 记录为 `4 passed / 1 failed / 204.21 s`）。本轮该用例 PASSED，但**本轮未改动 `engine/routing/*` 与 `/api/routing/*`**，且耗时与环境强相关，**不判定为已修复**，继续按「环境依赖 + 待查 GIS 折线项」管理，不作为 Phase 4 回归结论依据。

---

## 四、红线核验

| 红线 | 口径 | 终验实测 |
| --- | --- | --- |
| `engine/no/kernel.py` 行数 | < 400 行且未改 | **250 行**；`git diff HEAD -- engine/no/kernel.py` 为空 |
| `output/project.sqlite` 原件 | sha256 严禁改动 | `57005A9906E52374F50D37458DD9382B3CF1693638FCFB1C2910C604FA633BF4`，**35,422,208 字节**；`git diff HEAD -- output/project.sqlite` 为空（与 Phase 2 / 3 基线一致） |
| MCP | 严格 6 个只读工具、不动 | `engine/headless/mcp_server.py` 零改动；`TOOL_COUNT=6`；`assert_read_only_tools()` PASS |
| 零 DDL | 非必须不建新表 | Phase 4 新增表均为**独立新表**（4.1-2 的 4 张假设 / AOP / 确认表、4.2-3 的 2 张台账表），**未改任何既有表列**；原件哈希未变 |
| `cases/` 只读 | 零案例硬编码 | `tests/test_engine_decoupling.py` 通过（随第 2 项 26 passed）；E2E 全程使用隔离临时工程库副本 |
| L0 基线指纹 | `51e238a9…` 未漂移 | 守护断言 `BASELINE_FINGERPRINT = "51e238a93c61a92beba541622ad455094284c0ea04e842ec71d5d5c7179327b9"`（`tests/test_no_assumptions_refresh.py`、`tests/test_no_cutover_compiler_l3.py`）随第 2 项全绿 |
| headless 路由快照 | 仅追加、显式登记 | **27 路径 / 28 路由**（Phase 3 终态 22/23 → 4.3 26/27 → 4.4 27/28），实测 `docs/evidence/phase4/4.4-executive-ui/headless-routes.json` |
| Git 纪律 | 禁 `git add .` / `-A`，逐路径暂存 | 全程逐路径暂存（4.4 为 40 条路径）；提交 / push 仅在明确要求时执行 |
| 发布纪律 | 未确认前不推送 / 不合入 / 不打标签 | 本轮**未推送、未合入 main、未打标签** |

---

## 五、已知遗留与如实披露

1. **GIS 折线项（历史遗留）**：`tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints` 的 `route_coords is None` 本轮**未复现**（PASSED），但本轮未改 `engine/routing/*`，且该用例依赖真实 GraphHopper、单次 45 分钟；继续按「环境依赖 + 待查 GIS 折线项，非 Phase 4 回归」管理，不计为 Phase 4 修复项。
2. **4.4 披露保留项（用户已拍板保持现状的 3 项）**：① `web/ui/tsconfig.app.tsbuildinfo` 已 `git rm --cached` + `.gitignore` 追加 `*.tsbuildinfo`（本地文件保留）；② 前台仍透出后端原文「缺少收入口径（revenue 明细）」与术语「WACC」——**保持现状，不改后端、不额外返工**；③ 沙盘质询「缺少随机压测」提示**保持现状**（如实提示、不伪造证据）。
3. **4.4 其余披露项（未改动，登记备查）**：只勾选「利润优先」也须填齐「库存资金成本年化率」「服务水平下限」（后端物化全部预设，缺任一必填即 422）；`DELIVERY_RESILIENCE` 预设若工程数据无缺货惩罚成本会失败并写中文原因（默认不勾选）；EXCLUDE 持有期初库存站点必然 INFEASIBLE；EXCLUDE 有 EXCLUSIVE 客户的 DC 致需求不可服务；有状态缺口 / 质询 / 简报对手工加入的无状态 job 返 `422 PLAN_SCOPE_MISMATCH`；沙盘质询不带 `plan_evidence`；计划期口径由前端显式传（引擎不从 manifest 推导）。
4. **前端无测试框架**：验收依据 `tsc -b` 严格构建 + 真实浏览器端到端（4.4 干净会话 `consoleErrors=0`，error / warn 均 0 条），未新增前端单测框架。
5. **本轮终验未重跑 4.4 的浏览器 E2E**：4.4 的浏览器端到端与下载路由 HTTP 核验证据已在 `docs/evidence/phase4/4.4-executive-ui/` 入库（随 `eb8f203`）；本轮终验仅复核后端回归 / 静态检查 / 构建 / 红线，未重复浏览器验收。
6. **终验文档提交口径**：本报告、`docs/implementation-plan.md` 终验段与 `docs/evidence/phase4/phase4-final/` 证据按用户批准**单独提交**到 `feat/phase4-executive-assumptions`（收口第 1 步，逐路径暂存），不与 4.4 代码提交混在一起。

---

## 六、停步点与待确认事项

* **终验点结论**：Phase 4 终验通过（§三 6 项实测 + §四 红线全部守住）。
* **收口顺序（用户 2026-12-27 批准，按序执行）**：
  1. 按**逐路径暂存**（严禁 `git add .` / `-A`）将本报告、`docs/implementation-plan.md` 的 Phase 4 终验段与 `docs/evidence/phase4/phase4-final/` 全部日志**单独提交**到 `feat/phase4-executive-assumptions`；
  2. 以临时代理 `-c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897`（**不写入仓库 git config**）推送 `feat/phase4-executive-assumptions` 到 `origin`；
  3. 切回 `main`，执行 `git merge --no-ff feat/phase4-executive-assumptions` 完成 NO-First Phase 4 合入；
  4. 在 `main` 的合并提交节点打**附注标签** `milestone/phase4-executive-closed-loop-complete`；
  5. 带同一临时代理参数推送 `origin/main` 与该标签；
  6. 核验本地与远端 `main`、`feat/phase4-executive-assumptions`、标签指向一致，工作区为干净的 `main`（`output/project.sqlite` 哈希未变），汇报最终提交 / 合并 / 标签哈希后停步。
* **哈希口径**：收口完成后的提交 / 合并 / 标签哈希在收口汇报中给出，**不回写本报告**——以保持标签节点即最终状态，避免在标签之后再改动 `main`。

---

## 附：本轮终验证据清单（相对仓库根）

* `docs/evidence/phase4/phase4-final-verification.md`（本报告）
* `docs/evidence/phase4/phase4-final/pytest-full-repo.log`
* `docs/evidence/phase4/phase4-final/pytest-decoupling-fingerprint.log`
* `docs/evidence/phase4/phase4-final/pytest-routing-and-gfa-nonsApi.log`
* `docs/evidence/phase4/phase4-final/pytest-routing-and-gfa-api-endpoints.log`
* `docs/evidence/phase4/phase4-final/ruff-check.log`
* `docs/evidence/phase4/phase4-final/npm-build.log`
* `docs/evidence/phase4/phase4-final/mcp-readonly-check.log`
