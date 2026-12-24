# Phase 1 残留检索记录（2026-12-24）

检索对象：`C:\AI\Anylo` 工作树（分支 `refactor/phase1-no-first-cleanup`，含未提交改动）。检索工具：ripgrep；标注「不区分大小写」的检索式已加 `-i`。

## 1. 代码检索

| 检索式 | 范围 | 命中 | 结论 |
| --- | --- | --- | --- |
| `engine.orchestrator` / `from engine import orchestrator` | `*.py` | 0 | 旧编排模块无死导入 |
| `engine.solvers.interplant_fast` / `import interplant_fast` | `*.py` | 0 | 旧厂际快循环模块路径无死导入 |
| `interplant_fast` | `*.py` | 19 | 全部是迁入后的**函数名** `solve_interplant_fast`（定义在 `engine/sop/interplant.py`；由 `engine/sop/fast_loop.py`、`tests/test_m22_shopfloor_solvers.py`、`tests/test_no_postprocess_kpi_gate.py`、`tests/test_p32_damping_materials_granularity.py` 调用）与说明性 docstring |
| `digital_twin` / `/api/twin` / `rolling-forecast` | `*.py, *.ts, *.tsx` | 0 | 运营数字孪生后端与前端引用清零 |
| `simio`（不区分大小写） | `*.py, *.ts, *.tsx` | 16 | 全部为拍板保留项，见 §2 |
| `web/api/routers/*.py` | 文件清单 | 11 | `jobs / reports / analytics / governance / projects / des / sop / runs / routing / studio`——**无** `simio.py`、**无** `twin.py` |
| `fast-loop`（端点） | `web/**` | 0 | `/runs/fast-loop` 已下线；`runs.py` 仅保留 `/runs/monte-carlo`，从 `engine.sop.fast_loop` 导入 `run_monte_carlo` |
| `fast_loop`（其余） | `*.py, *.tsx` | — | 仅 `engine/sop/fast_loop.py`、`engine/storage/repository.py::save_fast_loop_run_to_db`、`engine/storage/__init__.py` 导出与 `FinancialsPage.tsx` 的运行指标字段 `fast_loop`（历史运行结果展示，非入口） |

## 2. 按拍板保留的 Simio 字样（无需修改）

| 位置 | 内容 | 保留原因 |
| --- | --- | --- |
| `engine/contracts.py:24` | `FORBIDDEN_SHOPFLOOR_TOOL_PREFIXES` 含 `"simio_"` | 工具名前缀黑名单，属保留的安全约束 |
| `engine/contracts_ext/intralogistics.py:34` | `extract_intralogistics_from_simio_logs` | 用户拍板 ALX 导入导出与 `contracts_ext/` 降级不删 |
| `engine/storage/repository.py:2271` | `save_shopfloor_run_to_db(..., backend: str = "L2_SIMIO")` | 保留的落库函数签名（默认后端标签） |
| `engine/adapters/__init__.py:3`、`engine/adapters/python_shopfloor.py:57`、`engine/parsers/alx_results.py:1029`、`engine/sop/calibrator.py:1`、`engine/reconcile.py:80` | docstring / 注释中的历史说明 | 轻量 L1 与解析链路保留，注释仅说明口径来源 |
| `web/ui/src/components/AppShell.tsx:39` | 注释「已下线：Simio L2 联调、运营数字孪生、车间瓶颈与四段归因」 | 导航变更留痕 |
| `tests/test_m52_contracts_ext.py` | `extract_intralogistics_from_simio_logs` 的测试 | 与保留函数配套 |

## 3. 文档中的过期引用（超出本轮文档同步范围，未改）

本轮文档同步范围经用户拍板为 `data/README.md`、`output/README.md`、`docs/implementation-plan.md` 三份。以下文档仍描述已下线能力或引用已删除脚本，**本轮未改**，列入 Phase 2 文档清理待办：

| 文档 | 过期内容 |
| --- | --- |
| `docs/consultant-workbench-manual.md` | 第 33、51、184–195、261、299–305、338、349–351、406–409 行：Simio L2 联调、`data/simio_template/`、`scripts.run_simio_exchange`；第 50、240、296、301、340、411 行：`运营数字孪生`、`scripts.run_fast_loop`、`scripts.run_digital_twin`（两个脚本已在步骤 1 删除） |
| `docs/customer-trial-guide.md` | 第 27–28、44–45、56–59、74、80–81、96、105、120、193、209、224、251、262、265、277 行：`运营数字孪生`、`Simio L2 联调`、`车间瓶颈与四段归因` 等已下线页面 |
| `docs/case-study-sandbox.md` | 第 141、157–158、184、196–198 行：`Simio L2 联调`、`运营数字孪生` 页面 |
| `docs/phase6-design.md` | 全文为运营数字孪生设计规格；第 67、76–77 行引用 `web/api/routers/twin.py`、`scripts/run_digital_twin.py`、`DigitalTwinPage.tsx` |
| `docs/phase5-design.md` | 第 16、118 行：M5.1 Simio 适配器与 `orchestrator.run_fast_loop` |
| `docs/phase4-design.md` | 第 100 行：`POST /api/runs/fast-loop` 契约 |
| `docs/phase3-design.md` | 第 244 行：`M2.3 run_fast_loop` |
| `docs/roadmap.md` | 第 5 行：阶段 0~6 状态声明含 L2 Simio 适配器与运营级数字孪生 |
| `docs/p3-2-data-studio-redesign-spec.md` | 第 73 行：11 页导航清单含 `运营数字孪生` |
| `docs/p3-input-experience-handoff.md` | 第 13、67 行：把 `/runs/fast-loop` 列为待加门禁入口（已下线） |
| `docs/evidence/p31/*.log`、`docs/p3-1-*.md` | 历史证据与交付记录，按原样保留，不回改 |

说明：`docs/no-first-architecture-v2.md` 中的 Simio / 数字孪生字样是**删除清单**本身，属正确引用。
