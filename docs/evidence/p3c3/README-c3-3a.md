# C3-3a 证据说明：ALX 导出取值、来源标注与阻断（2026-12-23）

> 范围：P3.2 Slice C 第三段的**第一半 C3-3a（纯后端）**——ALX 仿真导出的库存策略取值口径、来源标注、
> fail-closed 阻断，以及 ALX 对标基线重建与新旧并排留证。
> **不含** C3-3b（策略配置写入接口与「策略管理」界面），本轮无前端改动，**未执行 `npm run build`**（不记 PASS）。

## 1. 用户拍板（2026-12-23）

1. 取消 `0.35 × s` 的安全库存推导，**不保留兼容开关**；
2. 导出取值：Min = 再订货点、Max = 目标上限、Safety stock = **用户填的安全库存**；
3. (R,Q) / DOS 遇到即**阻断导出并列出受影响组合**（fail-closed），不近似成 (s,S)；
4. C3-3 拆成 **C3-3a（导出与基线，纯后端）/ C3-3b（写入接口与界面，含 UI 取证）** 分别验收；
5. 提交但不 push；旧目录 `C:\AI\GPT\Anylo` 保留不动。

> 本轮我自行决定的一条**可回退**规则：**显式周期检查也阻断导出**（ALX 盘点列语义未实跑核对，见
> `alx-inventory-policy-types-c3-3a.md` §5）。用户若更希望「按未验证映射导出并标注」，改
> `engine/exporters/alx_inventory_policy.py` 中一处判断即可。

## 2. 变更清单

| 文件 | 变更 |
| --- | --- |
| `engine/exporters/alx_inventory_policy.py` | **新增**：解析（继承解析 → 导出行取值）、阻断判定、来源标注行与 sidecar 写出 |
| `engine/exporters/alx_excel.py` | 改：新增 `policy_config` 入参；入口处解析并 fail-closed；`Inventory` 段改为按解析值写 Min/Max/Safety stock（**删除 0.35 × s**）；新增「被配置激活但不在既有覆盖范围内」的组合导出行；结尾写 sidecar |
| `web/api/routers/runs.py` | 改：导出端点读取情景策略配置并传入；阻断返回 **422** 且列出组合；`fmt` 新增 `policy_sources`（取回来源标注 CSV） |
| `tests/test_p3c3_alx_export_policy.py` | **新增** 13 项单测 |
| `docs/evidence/p3c3/*` | 本轮证据（本文件、策略类型盘点、pytest / ruff / 扫描 / 基线对照） |

## 3. 口径落地

- **取值来源唯一**：导出行取值全部来自 `engine.inventory_policy`（`PolicyResolver` + `build_policy_plan`），
  与 DES 引擎同一套解析结果；导出没有「运行请求」，运行级取模块默认（等价于基础行 (s,S) 语义）。
- **组合枚举与引擎一致**：DC + 工厂 × 全部 SKU（`has_base_row` 取自既有 16 表 `inventory_policies`）。
- **行集合**（保证无配置时基线工作簿不变）：
  1. 既有 16 表基础行（顺序与旧导出一致）；
  2. 工厂 × 成品中无基础行的组合：未激活 → `InventoryPolicyOnDemand`（沿用旧行为）；被配置激活 → (s,S) 行；
  3. 其余被配置激活的组合（DC×原料、DC×成品无基础行等）→ (s,S) 行（**新增能力**）。
- **阻断条件**（任一命中即抛 `AlxPolicyExportBlocked`，**不写工作簿、不写 sidecar**）：
  1. 生效策略类型为 `rq` / `dos`（ALX 无等价映射）；
  2. 显式周期检查（`review_mode = periodic`）；
  3. 组合已生效但缺少再订货点或目标上限（无基础行且默认值未给出 s/S）。
- **来源标注**：每个导出行的每个值都记录**取值级别**（`independent` / `site_default` / `global_default` /
  `run_fallback` / `run_config` / `base_row`）与**来源标记**（`user_entered` / `migrated` / `migrated_unconfirmed` /
  `derived` / `inherited` / `template` / `not_configured`），写入工作簿旁的 `<工作簿名>_policy_sources.csv`。
  **不改动 ALX 工作簿结构**（不加表、不加列），以免影响 ALX 导入。
- **标注但不导出**：保底 `min_stock_floor`、独立批量 `order_qty`（仅 (R,Q) 适用）在 ALX 侧无等价映射，
  只在 sidecar 标注，**不静默填 0**。

### sidecar 列（21 列）

`alx_row_id, facility_id, sku_id, alx_policy_type, anylo_policy_type, policy_type_level, policy_type_source,
min_value, min_level, min_source, max_value, max_level, max_source, safety_stock_value, safety_stock_level,
safety_stock_source, min_stock_floor, min_stock_floor_source, has_base_row, active, notes`

样例（`bm_t1_single_chain`，无策略配置）：

```csv
alx_row_id,facility_id,sku_id,alx_policy_type,anylo_policy_type,policy_type_level,policy_type_source,min_value,min_level,min_source,max_value,max_level,max_source,safety_stock_value,safety_stock_level,safety_stock_source,min_stock_floor,min_stock_floor_source,has_base_row,active,notes
Inventory 1,DC_01,FG_A,InventoryPolicyMinMaxSafetyStock,ss,run_config,inherited,120.0,base_row,migrated,320.0,base_row,migrated,0.0,base_row,migrated_unconfirmed,0.0,not_configured,True,True,
Inventory 2,PLT_01,RM_01,InventoryPolicyMinMaxSafetyStock,ss,run_config,inherited,200.0,base_row,migrated,600.0,base_row,migrated,0.0,base_row,migrated_unconfirmed,0.0,not_configured,True,True,
Inventory 3,PLT_01,FG_A,InventoryPolicyOnDemand,ss,run_config,inherited,,base_row,migrated,,base_row,migrated,0.0,base_row,derived,0.0,not_configured,False,False,Anylo 侧未配置（不补货）；ALX 侧按需补货，等价性未核对
```

## 4. 自动化验证（真实执行）

| 组 | 项数 | 结果 |
| --- | --- | --- |
| 新增 `tests/test_p3c3_alx_export_policy.py` | 13 | 全部通过 |
| 导出器相关回归（`test_engine_decoupling` / `test_graph_edges_universality` / `test_m21_storage_lmo_sqlite` / `test_m41_api` / `test_m_s2_sop_alx_calibration` / `test_pure_distribution_pipelines` / `test_p3c3_policy_demand_basis`） | 37 | 全部通过 |
| 严格对标导出回归 `test_des_benchmarks.py::test_alx_exporter_benchmark_strict_mode` | 1 | 通过 |
| **合计** | **51** | 失败 0 / 错误 0 / 跳过 0 |

`ruff check`（本轮 4 个改动文件）：`All checks passed!`。
明细：`pytest-c3-3a-2026-12-23.log`（由 junit XML 生成）、`junit-c3-3a-*.xml`、`ruff-changed-files-c3-3a-2026-12-23.txt`。

## 5. ALX 对标基线重建与新旧并排对照（真实执行）

方法：`git worktree` 稀疏检出基线 `9ec36ab`（C3-2b，仅 `engine/`）作为**旧侧**，当前工作区为**新侧**；
两侧都用主仓库同一案例目录 `cases/benchmarks/bm_t1_single_chain` 与同一模板
`data/alx_export_template/sim/带产线切换的太阳能板生产.xlsx` 导出「严格 / 常规」两版，逐表逐格比对。

| 对照 | 表名一致 | 差异总数 | 说明 |
| --- | --- | --- | --- |
| 现有基线工作簿 vs 旧代码严格导出 | 是 | **0** | 证明案例目录仍与官方构建器输出一致，本次直接导出可代表官方基线 |
| 旧代码严格 vs 新代码严格 | 是 | **0** | **严格对标基线数值完全不变**（严格模式安全库存本来就是 0.0） |
| 旧代码常规 vs 新代码常规 | 是 | **2** | 全部在 `Inventory` 安全库存列：`J2 42 → 0`、`J3 70 → 0`（即取消 0.35 × s：120×0.35=42、200×0.35=70） |

明细：`alx-baseline-diff-summary-c3-3a.json`。

**全量基线重建**（`scripts/build_des_benchmarks.py::build_all_benchmarks`，8 个基准案例）：

- 先在**临时根目录**重建并与主仓库比对：案例包 **113 个文件逐文件哈希一致**（0 差异）；
  8 个 ALX 输入工作簿逐表逐格 **0 差异**（`alx-rebuild-all-compare-c3-3a.json`）。
- 确认无副作用后，在主仓库正式重建：8 个 ALX 输入全部重新生成，并各自新增
  `<名称>_policy_sources.csv`；重建后 `git status --porcelain` 仅剩本轮 4 个代码/测试文件（案例包未被改动）。
- 基线工作簿位于 `output/`（`.gitignore` 忽略），**不入库**；重建结果与 sidecar 仅本地存在。

## 6. 导出端点变化

`GET /projects/{project_id}/scenarios/{scenario_id}/export-alx`

- `fmt=xlsx`（默认）：读取情景库存策略配置并传入导出器；阻断时返回 **422**，
  `detail = {"message": ..., "blockers": [{"facility_id", "sku_id", "reason"}, ...]}`，且不产生文件。
- `fmt=policy_sources`（新增）：返回该工作簿对应的来源标注 CSV。
- `fmt=sqlite`：不变。

**测试覆盖说明（如实）**：成功路径由既有端到端用例 `tests/test_m41_api.py::test_fastapi_end_to_end_workbench_flow`
（调用 `export-alx?fmt=xlsx`，已在本轮回归中通过）覆盖；**422 阻断响应与 `fmt=policy_sources` 目前只在导出器层
有单测覆盖**（`tests/test_p3c3_alx_export_policy.py`），端点级用例待 C3-3b 具备策略配置写入接口后再补
（本轮尚无写入接口，无法在端点层构造受阻断的配置）。

## 7. 已知缺口（如实记录）

1. 未配置组合在 Anylo 是「不补货」，导出仍写 `InventoryPolicyOnDemand`，**等价性未核对**（ALX 虽有
   `InventoryPolicyNoReplenishment`，但样本仅 1 个文件，本轮不改）。
2. DC × 成品无基础行且未被配置激活时，导出**仍不写任何行**（与旧行为一致）。
3. ALX 盘点相关列语义未实跑核对 → 显式周期检查**阻断**而非导出。
4. 保底与独立批量在 ALX 侧无等价映射 → 只标注、不导出。
5. `inventory_policy_extensions` 仍缺 `order_up_to_S` / `dos_target_days` / `dos_rop_days` 列（存储冻结）。
6. `/des/optimize`、`/des/variation`、`/des/risk-analysis`、`/des/compare-scenarios` 仍未接入库存策略计划；
   `safety_stock_mean` KPI 仍取再订货点均值；进程池（pickle）路径未单独验证；全量测试与 GraphHopper 集成未跑。

## 8. 复现步骤

```powershell
$env:PYTHONPATH='C:\AI\Anylo'
# 1) 单测与回归
& python -m pytest tests/test_p3c3_alx_export_policy.py -q
& python -m pytest tests/test_engine_decoupling.py tests/test_graph_edges_universality.py `
  tests/test_m21_storage_lmo_sqlite.py tests/test_m41_api.py tests/test_m_s2_sop_alx_calibration.py `
  tests/test_pure_distribution_pipelines.py tests/test_p3c3_policy_demand_basis.py -q
& python -m pytest 'tests/test_des_benchmarks.py::test_alx_exporter_benchmark_strict_mode' -q
# 2) 策略类型盘点
& python <scratch>\c3_3_alx_inventory_scan.py C:\AI\Anylo
# 3) 基线重建
& python -c "from pathlib import Path; from scripts.build_des_benchmarks import build_all_benchmarks; build_all_benchmarks(Path(r'C:\AI\Anylo'))"
```

新旧对照脚本（会话 scratch，未入库）：`c3_3a_export.py`（在指定 PYTHONPATH 指向的代码版本上导出）、
`c3_3a_compare.py`（bm_t1 三组对照）、`c3_3a_compare_all.py`（全量重建核对）。
