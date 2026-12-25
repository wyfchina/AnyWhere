# Phase 2 终验（NO-First / 2.5c 切流 + S4 退场 legacy planner + S5 采购计价）

- 日期：2026-12-26
- 仓库：`C:\AI\Anylo`，分支 `refactor/phase2-no-engine`，HEAD `626573d`（与 `origin/refactor/phase2-no-engine` 齐平，**无未推送提交**）
- 状态：**全程未提交、未推送、未合入 `main`**；工作区 51 项未提交条目（含 ` D engine/sop/planner.py`）
- 结论：**Phase 2 终验通过，停在终验点等待确认**（确认前不提交、不推送、不合入）

---

## 1. 终验结论一览

| # | 验收项 | 结果 | 证据 |
| --- | --- | --- | --- |
| 1 | 全量后端回归 | **488 项 / 1 失败 / 0 错误 / 0 跳过**（1032.91 s）；唯一失败为路网环境依赖，**不计 PASS** | `pytest-phase2-final-full-s5.xml` |
| 2 | 8 个 S&OP 测试文件（含 `test_blackbox_invariants.py` 切流后） | **37 项 / 0 失败**（93.74 s） | `pytest-2.5c-s5-sop.xml` |
| 3 | 切流守护 5 文件 + KPI 门禁 + `tests/test_engine_decoupling.py` + S5 新增 3 项 | **91 项 / 0 失败**（56.09 s） | `pytest-2.5c-s5-guards.xml` |
| 4 | 纯分销用例 `tests/test_pure_distribution_pipelines.py` | **1 项 / 0 失败**（99.00 s，**L146 断言未修改**） | 本轮实跑 |
| 5 | `ruff check .`（全仓） | **All checks passed!** | 本轮实跑 |
| 6 | `npm run build`（`web/ui`） | **通过**（tsc -b + vite build，2271 modules，14.44 s，仅 chunk size 警告） | 本轮实跑 |
| 7 | `engine/no/kernel.py` 行数 | **243 行**（红线 < 400） | 本轮实跑 |
| 8 | `planner.py` 全仓死导入清零 | **0 命中**（扫描 197 个 `*.py`）；`import_module("engine.sop.planner")` 抛 `ModuleNotFoundError`；三个公开名均解析到 `engine.sop.no_adapter` | §4 |
| 9 | 输入指纹基线 `51e238a93c61a92beba541622ad455094284c0ea04e842ec71d5d5c7179327b9` | **未漂移**（`test_existing_fingerprint_is_byte_identical` 绿） | `pytest-2.5c-s5-guards.xml` |
| 10 | NO-only 对账（对照锁定 `reconciliation.json`） | `numeric_all_ok = true`；`no_360` 26,178.666666666664 / `no_365` 26,178.118721461185（`abs_diff = 0.0`）；12 张表、19 个成本科目全部 `ok`；锁定基线 SHA256 未变 | `../no-l1/reconciliation-no-only-verify.json` |
| 11 | 路网用例 `tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints` | **环境依赖未满足**（GraphHopper `127.0.0.1:8989`、OSRM `127.0.0.1:5000` 均未监听，`ANYLO_*` 环境变量 0 个）；已在基线树复核非切流回归；**不计 PASS**（拍板 A，本轮不重启路网容器） | §5 |

---

## 2. S5：纯分销供应商起点采购计价（2026-12-26 拍板①）

### 2.1 缺口

S3 收口后全量回归暴露 `tests/test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines`
L146 `procurement_cost_cny > 0` 失败（`assert 0.0 > 0`）。根因：`distribution_only` 模板零工厂 / 零 BOM / 无 `supply_edges`，
供应商 `SUP_SRC_01` 经 `DE_SUP_DC_EAST` / `DE_SUP_DC_NORTH` 直供两个 DC；legacy `planner.py` 对「起点为供应商站点的干线发运」
计采购成本，NO 侧 `procurement_cost_cny` 只来自 `BUY` 采购变量 → 恒 0。基线工作树（detached `626573d`）确认 HEAD 上该用例通过，
即**切流引入的真实业务缺口**（纯分销采购成本归零、毛利被放大 4.3 倍）。

### 2.2 实施（全部未提交）

- `engine/no/ir.py`：`NoArc.supply_unit_costs: tuple[tuple[str, float], ...] = ()` + `supply_unit_cost(sku_id)`（未登记返回 0.0）；
  `fingerprint()` 在既有 `tie_costs` 剔除循环内追加「为空则 `pop("supply_unit_costs")`」→ **基线指纹逐字节不变**。
- `engine/no/modules/flow_balance.py`：新增 `DIRECT_SUPPLY_COLUMNS` 与 `SUPPLY_PROCUREMENT_LABEL = "采购成本"`；
  `register_objective` 对每个流量变量额外 `ctx.add_objective(var, arc.supply_unit_cost(sku))`（与运输成本分两次累加、**不混算**）；
  `extract` 累计 `procurement_cost`，**仅在存在直供单价时**才新增结果表 `direct_supply_procurement` 与成本科目「采购成本」
  （未登记时结果包 / 表键 / 科目逐字不变）。
- `engine/sop/no_adapter.py`：`_ROLLUP_SPECS` 增 `direct_supply_procurement`；新增 `_supplier_direct_supply_prices`
  （只对 `_allowed_trunk_skus` 中**起点为 SUPPLIER 站点**的 `(origin, dest)` 通道定价，**不覆盖供应商→工厂入厂车道**，避免与 L1
  `BUY` 重复计价；单价优先 `supplier_catalog.unit_cost_cny`，缺失回退 `products.unit_value`，缺省 100.0，回退时输出必需 warning）
  与 `_apply_supply_unit_costs`（按 SKU 升序只登记该车道实际承运且 `> 0` 的单价）；管线在 `_apply_lane_sparsification` 之后调用并把
  `supply_price_warnings` 并入 warnings；`_build_monthly_pnl_df` / `_build_weekly_bucket_detail` 的 `procurement_cost_cny`
  并入直供采购（与运费分列）。

### 2.3 单价缺省口径与披露（实测原文）

> 采购口径：纯分销供应商报价缺失，已按物料货值计提采购成本（supplier_catalog 无对应 (供应商, SKU) 报价，回退
> products.unit_value）：SUP_SRC_01/SKU_FG_1, SUP_SRC_01/SKU_FG_2。

S5 后未出现「成本分解合计与 NO 目标值相差」告警（目标分解自洽）。

### 2.4 新增单测（`tests/test_no_cutover_s5_supplier_direct_supply.py`，3 项全绿）

1. **多供应商比价**：复制第二家供应商（同运价、异采购价：低价 150/190、高价 200/260），断言全部货量走低价货源、
   高价货源流量为 0、采购成本 = 低价 × 交付量，且**不出现**回退披露。
2. **报价缺失回退**：`supplier_catalog` 为空时按 SKU 货值（180/240）计提，warnings 含必需措辞。
3. **指纹守护**：`supply_unit_costs` 为空时 `fingerprint()` 与未登记时逐字节相同；登记后指纹变化。

`tests/test_pure_distribution_pipelines.py` **L146 断言未做任何修改**，用例已恢复全绿。

### 2.5 数值差异（旧值 → 新值 → 原因）

完整登记见 `2.5c-s3-diff-list.md` §6；摘要（同一 `distribution_only` 工程、horizon 18、`mip_optimal`）：

| 科目 | legacy（HEAD 626573d） | NO（S5 前） | NO（S5 后） | 原因 |
| --- | ---: | ---: | ---: | --- |
| `procurement_cost_cny` | 7,260,902.40 | 0.00 | **7,260,902.40** | S5 补直供采购单价并进目标函数 |
| `holding_and_handling_cny` | 88,159.03 | 53,887.03 | 53,887.03 | 既有已登记差异（持货基数 365 + 装卸口径） |
| `contract_transport_cny` | 1,335,906.75 | 1,335,906.75 | 1,335,906.75 | — |
| **`total_cost_cny`** | **8,684,968.18** | 1,389,793.78 | **8,650,696.18** | 采购科目逐位闭合，仅剩持货口径差 **−34,272.00** |
| `gross_margin_cny` | 2,233,100.30 | 9,528,274.70 | **2,267,372.30** | 随 `total_cost_cny` 联动（派生收入不变 10,918,068.48） |

需求 / 交付 36,730.24、fill_rate 1.0 三组一致。

---

## 3. 切流数值差异清单（闭合性）

- **S3 主清单**：`2.5c-s3-diff-list.md`（D1–D8 + 断言变更逐项登记 + 性能与规模）。micro 3 节点 × 2 期案例
  legacy **19,640.00** vs NO **19,397.26**，差 **−242.74**（采购 −240.00 + 持货 −2.74）**精确闭合**。
- **S5 补记**：同文档 §6（纯分销采购 0.00 → 7,260,902.40，与 legacy 逐位相同；与 legacy 仅剩既有持货口径差 −34,272.00）。
- **性能（零放宽阈值）**：100×12 NO 适配层 25.953 s（稀疏化前）→ 1.719 s → 2.062 s（B1 后）→ **2.688 s**（S4 NO-only 复跑，
  阈值 15.0 s）；开源 IIS 用例 10.016 s → **1.01 s**（阈值 < 5.0 s）；变量 474,300 → 30,780 → 28,980，`S` 族 75,600 → 1,800 → 0，
  守恒行 96,012 → 6,408，`holding_pairs` 630 → 208。证据 `perf-100x12-timing-presparse.json` /
  `-sparse-preb1.json` / `perf-100x12-timing.json` / `perf-100x12-timing-s4-no-only.json`。

---

## 4. `planner.py` 全仓死导入清零证明

只读探针实跑输出（扫描范围排除 `docs` / `node_modules` / `dist` / 缓存目录）：

```
扫描 *.py 文件数（排除 docs/node_modules/dist/缓存）：197
planner 导入命中数：0
importlib.import_module('engine.sop.planner') -> ModuleNotFoundError: No module named 'engine.sop.planner'
engine.sop.solve_sop_plan -> engine.sop.no_adapter.solve_sop_plan_via_no
engine.sop.diagnose_sop_infeasibility -> engine.sop.no_adapter.diagnose_sop_infeasibility_via_no
engine.sop.compare_sop_strategies -> engine.sop.no_adapter.compare_sop_strategies_via_no
planner.py 是否存在： False
```

删除对象：`engine/sop/planner.py`（删除前 1,990 行，SHA256
`b0e2b78b0971e48a0cb94a3ad8784783101dba98b0db33632a21e703893ba9a1`，已被 git 跟踪、可从 HEAD `626573d` 恢复，
`git status` 为 ` D`）。详见 `2.5c-s4-retire-planner.md`。

---

## 5. 全量后端回归与路网用例（如实标注）

- **全量**：`488 项 / 1 失败 / 0 错误 / 0 跳过`，1032.91 s（`pytest-phase2-final-full-s5.xml`）。相较 S5 前
  `485 项 / 2 失败`：新增 3 项 S5 单测，纯分销缺口已修复，**零代码级失败**。
- **唯一失败**：`tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`
  （`tests/test_routing_and_gfa.py:501`，`assert gis_body["arcs"][0]["route_coords"] is not None` → `assert None is not None`，
  86.472 s）。
- **路网环境核验（本轮实跑）**：`127.0.0.1:8989`（GraphHopper）`TcpTestSucceeded = False`；`127.0.0.1:5000`（OSRM）
  `TcpTestSucceeded = False`；`ANYLO_*` 环境变量 0 个。
- **基线复核**：detached 基线工作树（`626573d`，含 `planner.py`）上同一用例同样失败（98.88 s），证实为环境依赖而非切流回归。
- **处置（拍板 A）**：本轮**不重启路网容器**；该项记为「**环境依赖未满足（GraphHopper/OSRM 未监听），已在基线树复核非切流回归，
  不计 PASS**」，需在具备路网服务的环境补跑。
- 基线工作树已按拍板清理：`git worktree remove C:\AI\Anylo-baseline` 后 `git worktree list` 仅剩
  `C:/AI/Anylo 626573d [refactor/phase2-no-engine]`。

---

## 6. 静态检查、构建与规模

- `ruff check .`（全仓）：`All checks passed!`
- `npm run build`（`web/ui`）：`✓ 2271 modules transformed`，`✓ built in 14.44s`，仅 `Some chunks are larger than 500 kB` 警告。
- `engine/no/kernel.py`：**243 行**（红线 < 400）。

---

## 7. 未提交改动范围与提交状态

- 工作区 **51 项未提交条目**；分支与 `origin/refactor/phase2-no-engine` 齐平（无 ahead 提交）。
- S5 相关：`M engine/no/ir.py`、`M engine/no/modules/flow_balance.py`、`?? engine/sop/no_adapter.py`（S2 起未跟踪）、
  `?? tests/test_no_cutover_s5_supplier_direct_supply.py`、文档 `M docs/evidence/phase2/no-cutover/2.5c-s3-diff-list.md`
  与本文件、`M docs/implementation-plan.md`。
- **未获最终确认前不提交、不推送、不合入 `main`。**

---

## 8. 遗留与边界（不阻塞终验，待后续拍板）

1. 分销份额组成员在 NO 侧按「终到该站点且登记承运该 SKU 的全部车道」判定，比 legacy 略宽。
2. `_share_bounds` 对未匹配 IR 车道的份额边用 warning 披露而非 fail-closed。
3. NO assumptions 中「未建模能力：…供应商份额上下限、最小起订量…」在 `share_bounds` 已注册时仍输出，措辞过时。
4. S5 新增结果表 `direct_supply_procurement` 与成本科目「采购成本」尚未同步到 ALX / ERP 导出与路径归因
   （`engine/no/postprocess/path_reconstructor.py` 目前只读 `purchase` 表）。
5. `engine/sop/interplant.py` / `engine/sop/fast_loop.py` 按 O1 暂留（`test_p32_damping_materials_granularity.py`、
   `test_m22_shopfloor_solvers.py` 仍在用），属 2.5d 范围；**2.5d 未启动**。
6. 路网用例需在具备 GraphHopper / OSRM 的环境补跑后转为 PASS。

---

## 9. 终验点

Phase 2（S3 切流 → S4 退场 legacy planner → S5 纯分销采购计价）终验完成，**停在终验点**：
待用户确认后再执行提交、推送（`-c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897`，代理不写入仓库 config）
与合入 `main`。

---

## 10. 收口记录（2026-12-26，用户确认终验通过）

本文件 §1 / §7 / §9 中「未提交、未推送、未合入 `main`」为**终验时点**状态。用户于 2026-12-26 确认 Phase 2 终验正式通过并授权收口：

1. 本轮全部 2.5（a/b/c/S4/S5）代码、测试、证据与计划更新提交至 `refactor/phase2-no-engine` 并推送至 `origin`；
2. 以 `--no-ff` 合入 `main`，在合并节点打附注标签 `milestone/phase2-no-engine-complete`，并推送 `main` 与该标签；
3. 4 项遗留小项已在 `docs/implementation-plan.md` 备注登记：`_share_bounds` 未匹配车道维持 warning 留痕；分销份额组成员判定与 NO `assumptions` 过时措辞记为后续轻量清理项；`direct_supply_procurement` 接入 `engine/no/postprocess/path_reconstructor.py` 记为 Phase 3 首批顺手补齐项（ALX / ERP 导出按需延后）；2.5d（`interplant.py` / `fast_loop.py`）维持 O1 暂留、留待 Phase 3 / 4 退场。

实际提交 / 合并 / 标签哈希以 git 历史为准；下一阶段停在 **Phase 3（Headless Server 与可编程底座）** 启动前。
