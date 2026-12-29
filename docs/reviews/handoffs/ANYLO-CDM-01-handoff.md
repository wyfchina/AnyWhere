# 交接包：ANYLO-CDM-01 `Anylo` 边界适配层（`BL-006` Phase 3）

- 仓库：`wyfchina/AnyWhere`（本地 `C:\AI\Anylo`）
- 分支：`agent/cdm-uns-adapter-v03`（基于 `main@e0ebb3c`）
- 依赖契约：`sc-cdm-core == 0.3.0`（wheel）+ Python 标准库
- 声明交互模式（R2）：模式 A（消费主档）、模式 B（只读消费 FDL 实绩校准）、模式 D（`network_gis_cost`/`solver_opt` 仿真回流）
- 新增文件（零改动既有 `engine/`、`cases/`、`data/`）：
  - `integrations/cdm_uns/__init__.py`
  - `integrations/cdm_uns/network_adapter.py`
  - `integrations/cdm_uns/README.md`
  - `tests/test_bl006_cdm_uns_integration.py`
  - `docs/reviews/handoffs/ANYLO-CDM-01-handoff.md`

## 自检结果
| 命令 | 环境 | 状态 | 结果摘要 |
| --- | --- | --- | --- |
| `py -3.12 -m pytest tests/test_bl006_cdm_uns_integration.py -v` | Windows Python 3.12（`sc-cdm-core 0.3.0`） | PASS | `2 passed`（R6 G1–G6、回环免代理、模式 A/B/D 全覆盖） |
| `py -3.12 -m pytest tests/test_contracts.py -v` | Windows Python 3.12（干净 worktree） | 6 passed / 2缺构建产物 | 2 失败为 gitignored 的 `output/alx/sandbox_24w/inputs/sim/baseline.xlsx` 不存在，与本次改动无关 |
| 全链真实 `VALVE-X200` 联调（`run_phase3_e2e.py`） | Windows Python 3.12 + CDM_UNS `.venv` | PASS | `sites=5, products=7, bom=2, production_lines=5, customer_demand_orders=1`、`calibrationFeedVersion="fdl-calibration/v1"`、Mode D `anchorSha256` 不变且 CDM_UNS 复验 `valid=true` |
