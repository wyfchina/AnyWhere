# P3.2 Slice C3-2b 验收证据：需求依据补齐（BOM 消耗）+ 显式最低库存保底

本目录同时存放 **C3-1（落库与迁移）**、**C3-2（引擎与成本）** 与 **C3-2b（需求依据补齐 + 显式最低库存保底）** 的验收证据；C3-1 说明见 `README.md`，C3-2 说明见 `README-c3-2.md`，本文件只记录 C3-2b。

C3-2b 是 C3-3 之前插入的一个**补丁提交**（版本数临时 +1），只改引擎与存储，**不改 ALX 导出、不改前端界面**。

## 1. 环境与基线

| 项 | 值 |
| --- | --- |
| 仓库 / 分支 | `C:\AI\Anylo` / `feat/p3-2-data-studio-ab` |
| 基线提交 | `e1bf9fa`（C3-2 引擎与成本） |
| Python | `C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，`PYTHONPATH=C:\AI\Anylo` |
| 对照案例 | `cases/benchmarks/bm_t1_single_chain`（1 情景、2 条库存策略行；`bom.csv` 仅 `BOM_FG_A,FG_A,RM_01,1.0`；亦为 ALX 对标基线案例） |
| 旧结果对照方式 | `git worktree` 稀疏检出 `e1bf9fa`（仅 `engine/`），与当前工作树跑同一组配置后逐叶节点比较 |
| 旧库验证方式 | 用基线 `e1bf9fa` 的 engine 构建**真实旧库副本**（37 张表、无保底表），在当前 engine 下做四向验证 |

## 2. 本轮变更

**触发**：C3-2 严格实现 Q4 后，含 BOM 的案例上 DOS 对工厂原料组合实际不可用。根因是编译期日均需求只沿首选供货路径按**成品**传递（客户 → 主仓 → 工厂），**不含 BOM 消耗**，工厂原料 / 半成品组合的日均需求恒为 0；旧口径靠隐式回退 (s,S) 掩盖了这一点。用户拍板「**② 为主、③ 补充**」。

**② 需求依据补齐（主）** — `engine/des/compiler.py`

* 订单传播之后先快照 `propagated = list(avg_daily)`，再**只在 FACTORY 站点**上从订单驱动的原始需求出发递归展开 BOM；
* `_BOM_EXPLODE_MAX_DEPTH = 16`，按路径 `seen: frozenset[int]` 做环保护；组件需求累加到**同站点**组件组合并继续展开其自身 BOM；
* **不跨站点**传递组件需求；快照避免把上一步折算出的组件需求当作独立需求重复展开。

**③ 显式最低库存保底（补充）**

| 文件 | 改动 |
| --- | --- |
| `engine/storage/models.py` | 新增 `InventoryPolicyFloorRow`（`inventory_policy_floors`，唯一约束 `uq_inv_policy_floor` = (scenario_pk, facility_id, sku_id)） |
| `engine/storage/repository.py` | 新增 `INVENTORY_POLICY_FLOORS_TABLE` / `_POLICY_FLOOR_COLUMNS` / `load_inventory_policy_floors`；`load_inventory_policy_config` 返回值新增 `floors` |
| `engine/schema_registry.py` | 新增 `NO_FLOOR_SOURCE = "not_configured"` 并加入 `INVENTORY_VALUE_SOURCES` |
| `engine/inventory_policy.py` | `min_stock_floor` 进入 `RESOLVED_FIELDS`（第 10 项）/ `PairPolicy` / `to_dict` / 解析 / `counts["floor_pairs"]`；仅**独立配置级**，未配置为 `(0.0, LEVEL_BASE_ROW, not_configured)`；负值按 0 并留 note |
| `engine/des/policy_binding.py` | `BoundPolicy.min_stock_floor`、`build_plan_for_network` 透传 `cfg.get("floors")` |
| `engine/des/policies.py` | 三策略与 Protocol 新增 `min_stock_floor: float = 0.0`（Ss / Rq 忽略）；DOS 零需求时 `floor > 0` → 补 `floor - inv_pos`，`min_batch > 1.0` 时向上取整，否则 0 |
| `engine/des/kernel.py` | `pair_min_floor`、`dos_floor_state`；`_review_site_sku` 仅在 `no_demand_basis and floor_v <= 0.0` 时早退并标注 Q4；结果新增 `dos_floor_orders` / `dos_floor_pairs` |
| `engine/des/contracts.py` | `SingleRepResult` 新增 `dos_floor_orders` / `dos_floor_pairs` |
| `engine/des/runner.py` | `policy_summary` 聚合保底统计 |

**口径要点**

* 保底**只在 DOS 且日均需求 ≤ `DOS_MIN_DEMAND_EPS`** 时生效，**绝不读取基础行 s / S**；未配置保底时保持 Q4「不补货 + 标注缺少需求依据」；
* 保底**不会激活**无基础行组合（Q2 红线）；不参与站点默认 / 全局默认 / 运行级兜底继承；
* 保底表**不做迁移回填、不隐式生成**，只能用户显式录入（`source` 默认 `user_entered`）；**不登记**为规范字段模型表（`tables-summary` 与对象树契约不变）；
* 标注区分：`dos_floor_pairs` / `dos_floor_orders` =「按显式保底补货」，`dos_zero_demand_pairs` / `dos_zero_demand_skipped` =「缺少需求依据，未触发」。

## 3. 自动化验证（真实执行）

| 命令 | 结果 | 证据 |
| --- | --- | --- |
| `pytest tests/test_p3c3_policy_demand_basis.py -q`（新增 15 项） | **15 项通过**（与 C3-2 引擎测试合计 31 项，退出码 0） | 见核心回归日志首段 |
| 核心回归 11 文件（C3-2 的 10 文件 + 本轮新增） | **145 项通过，失败 0 / 错误 0 / 跳过 0，退出码 0** | `pytest-c3-2b-core-2026-12-22.log` |
| DES 回归 3 文件（`test_des_engine` / `test_des_benchmarks` / `test_des_experiments`） | **26 项通过，退出码 0** | `pytest-c3-2b-des-2026-12-22.log` |
| 广域回归 5 文件 | **20 项通过，退出码 0** | `pytest-c3-2b-wide-2026-12-22.log` |
| `ruff check`（本轮 10 个改动文件 + 新增测试） | **All checks passed!** | `ruff-changed-files-c3-2b-2026-12-22.txt` |
| 需求依据诊断（`avg_daily_demand` 与四组配置关键指标） | `PLT_01/RM_01` 日均需求 **0 → 14.285714**；`dos_zero_demand_pairs=[]` | `demand-basis-c3-2b-2026-12-22.log` |

> 说明：本环境 pytest 不输出末行汇总，项数一律以 `--junitxml` 统计（失败 0 / 错误 0 / 跳过 0）。
> 本轮无前端改动，**未执行 `npm run build`**（不记 PASS）。

## 4. 基线对照（真实执行）

以 `git worktree` 稀疏检出基线 `e1bf9fa`（仅 `engine/`）与当前工作树跑同一案例、同一组配置（`n_replications=3, base_seed=42, demand_cv=0.05, lead_time_cv=0.0, serial`），逐叶节点比较全部结果字段。证据：`baseline-compare-c3-2b-2026-12-22.log`。

| 配置组 | 差异 | 说明 |
| --- | --- | --- |
| `ss_rev0`（(s,S) 连续） | **0 处差异（逐位一致）** | ② / ③ 均不影响 (s,S) |
| `rq_rev0`（(R,Q) 连续） | **0 处差异（逐位一致）** | ② / ③ 均不影响 (R,Q) |
| `ss_rev7`（(s,S) 7 天周期） | **0 处差异（逐位一致）** | 同上 |
| `dos_rev0`（DOS 连续） | **23 处差异** | 全部来自 ②：工厂原料组合获得真实需求依据后 DOS 恢复补料 |

`dos_rev0` 关键指标（基线 `e1bf9fa` → 当前 C3-2b）：

| 指标 | 基线 `e1bf9fa` | 当前 C3-2b |
| --- | --- | --- |
| 订单准时率 `service_level_summary.orders_end_mean` | 0.5 | **1.0** |
| 完工生产单 `production_orders_completed` | 3 | **8** |
| 总产量 `total_produced_qty` | 387.63 | **1155.5** |
| 利润 `pnl.Profit` | 33591.45 | **107643.1** |
| 收入 `pnl.Revenue` | 151906.37 | **301918.33** |
| 库存持有成本 `pnl.Inventory Carrying Cost` | 5159.0 | **14238.66** |
| 库存均值 `inventory_summary.mean` | 46.66 | **128.19** |
| `dos_zero_demand_pairs` | `['PLT_01/RM_01']` | `[]` |

**口径提示（不是回归）**：该组与 C3-1 之前的隐式 (s,S) 回退版也不同——C3-1 之前为利润 91690.6 / 持有 20371.72 / 库存均值 195.79；现在按真实 BOM 消耗补料，而不再按基础行 s=200 / S=600 备料，库存均值降至 128.19、持有成本下降约 30%。三个口径的差异均属口径变更。

## 5. 旧库零破坏验证（真实执行）

用基线 `e1bf9fa` 的 engine 构建真实旧库副本（**37 张表、无 `inventory_policy_floors`**），在当前 engine 下完成**升级 / 契约 / 录入交接 / 删表降级**四向验证。证据：`floor-table-zero-impact-c3-2b-2026-12-22.log`（脚本 `verify_floor_table_zero_impact.py`，退出码 0）。

* **升级**：保底表按需创建、列与预期一致、**0 行（不回填）**；既有 37 张表（含 16 张业务表）建表 SQL / 列集合 / 行数全部不变；`inventory_policies` 逐行内容摘要不变；既有扩展行未被改动；迁移幂等（再次执行 `created=0`）；读取接口返回空保底。
* **契约**：`registry.has_table("inventory_policy_floors")` 为 False；`tables-summary` 不含保底表与 4 张策略配置表。
* **录入交接**：唯一约束拒绝重复（情景, 站点, 产品）保底行；读取接口与策略配置聚合均返回该行；**新建应用实例（模拟重启 / 交接）后保底行仍在**。
* **删表降级**：DROP 保底表后既有表预览仍 200 且有数据；下次访问按需重建**空表**（自愈）。**删表会丢失保底配置行，回滚前需先备份。**
* 脚本只操作副本，结束时校验传入案例目录逐文件哈希未变。

## 6. 复现步骤

```powershell
$env:PYTHONPATH='C:\AI\Anylo'; Set-Location C:\AI\Anylo
$py='C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe'

# 1) 回归
& $py -m pytest tests/test_p3c3_policy_demand_basis.py tests/test_p3c3_policy_engine.py tests/test_p3c3_policy_storage.py tests/test_p3c2_csv_sync_state.py tests/test_p3c_shift_tiers.py tests/test_p32_data_studio_api.py tests/test_p31_input_validation.py tests/test_p32_damping_materials_granularity.py tests/test_engine_decoupling.py tests/test_m_s1_sop_18m.py tests/test_m_s2_sop_alx_calibration.py -q --junitxml=<tmp>\junit.xml
& $py -m pytest tests/test_des_engine.py tests/test_des_benchmarks.py tests/test_des_experiments.py -q
& $py -m pytest tests/test_blackbox_invariants.py tests/test_excel_onboarding.py tests/test_m41_api.py tests/test_contracts.py tests/test_project_templates.py -q
& $py -m ruff check engine/des/compiler.py engine/schema_registry.py engine/storage/models.py engine/storage/repository.py engine/inventory_policy.py engine/des/policy_binding.py engine/des/policies.py engine/des/kernel.py engine/des/contracts.py engine/des/runner.py tests/test_p3c3_policy_demand_basis.py

# 2) 基线对照（基线稀疏工作树 + 当前工作树各跑一次，再逐叶比较）
& 'C:\Program Files\Git\cmd\git.exe' worktree add --no-checkout C:\AI\wt-c3-2b-base e1bf9fa
& 'C:\Program Files\Git\cmd\git.exe' -C C:\AI\wt-c3-2b-base sparse-checkout init --cone
& 'C:\Program Files\Git\cmd\git.exe' -C C:\AI\wt-c3-2b-base sparse-checkout set engine
& 'C:\Program Files\Git\cmd\git.exe' -C C:\AI\wt-c3-2b-base checkout e1bf9fa
#   之后分别以 PYTHONPATH=C:\AI\wt-c3-2b-base 与 PYTHONPATH=C:\AI\Anylo 运行同一导出脚本，再比较两份 JSON

# 3) 旧库四向验证（先用基线 engine 构建旧库，再在当前 engine 下验证）
& $py docs/evidence/p3c3/verify_floor_table_zero_impact.py <旧库 project.sqlite> <案例目录>
```

> 对照用中间产物（两份结果 JSON、junit XML、基线稀疏工作树）属临时文件，未入库；需要复现时按上述步骤重新生成。

## 7. 已知限制

* 保底**仅独立配置级**（未扩展到站点默认 / 全局默认 / 运行级兜底 / 模板，属「先小后大」的取舍）；
* 保底仅对 **DOS 零需求**组合生效，不对 (s,S) / (R,Q) 或有需求依据的组合生效；
* ② **不跨站点**传递组件需求（跨站点半成品供给的组件需求不在本轮范围）；
* `inventory_policy_floors` **暂无写入接口与界面**（属 C3-3）；
* 本轮新增测试使用 `parallel_mode="serial"`，进程池（pickle）路径未单独验证；
* `inventory_policy_extensions` 仍缺 `order_up_to_S` / `dos_target_days` / `dos_rop_days` 列（保持存储冻结）；
* `/des/optimize`、`/des/variation`、`/des/risk-analysis`、`/des/compare-scenarios` 仍未接入按组合计划；
* 全量测试与 GraphHopper 集成未跑。

## 8. 下一步

C3-3 导出与界面：ALX 仿真导出取消 0.35 × s（Min = 再订货点、Safety stock = 用户填的安全库存）、来源标注、按同案例 `bm_t1_single_chain` 重建 ALX 对标基线并新旧并排留证、策略配置表与保底表的写入接口与界面（保底参数在 ALX 侧无等价映射，**不得静默填 0**）。
