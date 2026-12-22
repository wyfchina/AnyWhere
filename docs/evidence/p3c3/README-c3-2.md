# P3.2 Slice C3-2 验收证据：引擎与成本（继承解析 / 独立批量 / DOS 零需求 / 安全库存持有成本）

本目录同时存放 **C3-1（落库与迁移）** 与 **C3-2（引擎与成本）** 的验收证据；C3-1 说明见 `README.md`，本文件只记录 C3-2。C3 按用户拍板拆成「落库与迁移 → 引擎与成本 → 导出与界面」三次提交、分别验收；本轮**只做引擎与成本**，不改 ALX 导出、不改前端界面。

## 1. 环境与基线

| 项 | 值 |
| --- | --- |
| 仓库 / 分支 | `C:\AI\Anylo` / `feat/p3-2-data-studio-ab` |
| 基线提交 | `f51e9f0`（C3-1 落库与迁移） |
| Python | `C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，`PYTHONPATH=C:\AI\Anylo` |
| 对照案例 | `cases/benchmarks/bm_t1_single_chain`（1 情景、2 条库存策略行；亦为 ALX 对标基线案例） |
| 旧结果对照方式 | `git worktree` 稀疏检出 `f51e9f0`（仅 `engine/`），与当前工作树跑同一组配置后逐叶节点比较 |

## 2. 本轮变更

**新增模块**

| 文件 | 作用 |
| --- | --- |
| `engine/inventory_policy.py` | 继承解析纯计算模块：级别常量、`RunLevelDefaults`、`PairPolicy`、`PolicyPlan`、`PolicyResolver`、`build_policy_plan`（不访问数据库、不依赖 DES 编译结果） |
| `engine/des/policy_binding.py` | 解析结果 → 内核按组合扁平数组的唯一适配层（`BoundPolicy` / `build_plan_for_network` / `bind_policy_plan`） |

**改动文件**：`engine/des/policies.py`（`DOS_MIN_DEMAND_EPS`、`order_qty` / `min_batch` 关键字参数、RQ 独立批量与最小批量取整、DOS 零需求返回 0）、`engine/des/contracts.py`（`SingleRepResult` +4 字段、`DesExperimentResult` +3 字段）、`engine/des/kernel.py`（计划绑定、按组合策略实例、按组合盘点分组与事件评审门控、DOS 零需求标注、口径 A 计提与拆分）、`engine/des/runner.py`（`policy_plan` 串行与进程池双路径、聚合 `carrying_cost_summary` / `policy_summary` / `policy_snapshot`）、`engine/storage/repository.py`（`load_inventory_policy_config` 一次性读取三张配置表、`save_des_run_to_db` 写运行快照与策略统计）、`web/api/routers/des.py`（`/des/run` 解析并传入计划、返回策略统计与成本拆分；新增 `GET /des/runs/{run_id}/policy-snapshot`）。

**口径落地**

* **继承优先级（Q1 / INV-01）**：独立配置 > 站点默认 > 全局默认 > 情景运行级兜底 > 运行请求全局设置 > 既有 16 表基础行；**按字段**回退，逐字段记录取值级别（`field_levels`）与来源标记（`value_sources`）。运行请求全局设置永不覆盖独立项。
* **默认值默认关闭（Q2）**：未启用的全局 / 站点默认不参与解析；无基础行组合在无显式默认时仍不主动补货；显式启用的全局 / 站点默认会激活无基础行组合；**情景运行级兜底不激活无基础行组合**（保持旧行为）。
* **独立批量（Q3）**：仅 (R,Q) 适用；用户填了就用它，实际下单量 = 独立批量 × 批数并**向上取整到最小生产批量**（工厂取 `production_batch_size`，其他站点取 1）；推导值路径逐位不变。
* **DOS 零需求（Q4）**：日均需求 ≤ `DOS_MIN_DEMAND_EPS` 时**不补货**并标注「缺少需求依据，未触发」，不再隐式回退 (s,S)；显式「最低库存保底参数」本期不实现。
* **安全库存持有成本（⑤-a 口径 A）**：计提基数取 `max(实际在库, 安全库存)`，费率来源沿用现状；成本明细单列「其中：安全库存占用」= `min(基数, 安全库存) × 费率`，拆分项之和等于持有成本总额（不重复计算）；安全库存为 0 时基数等于实际库存，旧案例逐位不变。
* **检查方式按组合生效（INV-04）**：连续检查组合沿用事件驱动评审 + 期初启动评审；周期检查组合按各自周期分组调度；**显式声明周期检查**的组合屏蔽事件驱动的即时评审（客户订单、工厂原料、上游拉动），`run_config` 级别的旧门控行为保持不变。
* **不静默修正**：目标上限 < 再订货点时按 `max` 修正并记入 `policy_clamped_pairs`。
* **运行快照**：计划 `to_snapshot()` 随 `save_des_run_to_db` 同一 session 写入 `run_policy_snapshots`，可经 `GET /des/runs/{run_id}/policy-snapshot` 回读。

## 3. 自动化验证（真实执行）

| 命令 | 结果 | 证据 |
| --- | --- | --- |
| `pytest tests/test_p3c3_policy_engine.py -q`（新增 16 项） | **16 项通过，退出码 0** | 见核心回归日志首段 |
| 核心回归 10 文件（C3-1 的 9 文件 + 本轮新增） | **130 项通过，失败 0 / 错误 0 / 跳过 0，退出码 0** | `pytest-c3-2-core-2026-12-22.log` |
| DES 回归 3 文件（`test_des_engine` / `test_des_benchmarks` / `test_des_experiments`） | **26 项通过，退出码 0** | `pytest-c3-2-des-2026-12-22.log` |
| 广域回归 5 文件 | **20 项通过，退出码 0** | `pytest-c3-2-wide-2026-12-22.log` |
| `ruff check`（本轮 8 个改动文件 + 新增测试） | **All checks passed!** | `ruff-changed-files-c3-2-2026-12-22.txt` |

> 留证说明：本环境 pytest 不向管道输出末行汇总行，项数由 `--junitxml` 统计后按末尾补记；本轮**无前端改动**，因此**未执行** `npm run build`（不记 PASS）。

新增单测覆盖：继承优先级与字段级回退、来源标记、默认值默认关闭与激活规则（含运行级兜底不激活）、模板版本钉住与行内覆盖、计划统计与快照形态、RQ 独立批量与最小批量取整、DOS 零需求返回 0、无配置时计划路径与旧路径逐位一致、口径 A 基数与拆分（逐日核对 28 天 × 200 × 100 × 0.18/365）、DOS 零需求组合不补货并标注、独立批量在引擎中生效、显式周期检查屏蔽事件驱动补货、目标上限低于再订货点留痕、三种补货规则与按组合混合策略守恒、`load_inventory_policy_config` 三表读取、`/des/run` 计划生效与运行快照回读。

## 4. 旧案例结果不变对照（真实执行）

日志：`legacy-invariance-c3-2-2026-12-22.log`。

| 配置组 | 结论 |
| --- | --- |
| `ss` + 连续检查 | **逐位一致**（0 处差异） |
| `rq` + 连续检查 | **逐位一致**（0 处差异） |
| `ss` + 7 天周期检查 | **逐位一致**（0 处差异） |
| `dos` + 连续检查 | **存在 23 处差异**（见下） |

**DOS 差异是已确认的 Q4 行为变更，不是回归**：该案例中 `PLT_01/RM_01`（工厂原料）日均需求为 0——编译期日均需求只沿首选供货路径按**成品**向下游→主仓→工厂传递，**不含 BOM 消耗**，因此原料组合在 DOS 下属于「缺少需求依据」。旧口径会隐式回退 (s,S) 继续补料；新口径按 Q4 不补货并标注，导致原料断供、产量与准时率下降（该组 OTIF 由 1.0 降至 0.5，利润由约 9.17 万降至约 3.36 万）。

> **需业务拍板**：这意味着在含 BOM 的案例上，DOS 策略对工厂原料组合实际不可用。三个可选方向（详见交付说明）：① 维持现状（忠实 Q4），② 把 BOM 消耗计入日均需求以补齐「需求依据」，③ 允许真实下游拉动触发时按显式保底参数补货（v4 提到的方向，本期未实现）。

## 5. 契约与兼容性

* **旧案例结果不变**：无策略配置时，`/des/run` 不构建计划，完全走旧路径；即使构建空计划，内核行为与旧路径逐位一致（单测断言 + 上表三组对照）。
* **既有 16 张表零 DDL**：本轮未改表结构；`inventory_policy_extensions` 未新增列（见已知限制）。
* **接口向后兼容**：`/des/run` 仅**新增**响应字段 `carrying_cost_summary` / `policy_summary`；新增只读端点 `GET /des/runs/{run_id}/policy-snapshot`（无快照时 404）。
* **KPI 口径未改**：`safety_stock_mean` 仍取再订货点均值（守红线），新增字段另计。

## 6. 已知限制与遗留

* `inventory_policy_extensions` **未补** `order_up_to_S` / `dos_target_days` / `dos_rop_days` 列（保持 C3-1 存储冻结）：独立行的目标上限与 DOS 天数只能来自「钉住的模板版本 → 站点/全局默认 → 情景运行级兜底 → 基础行 / 运行请求」；独立内联 (s,S) 的 S 目前无法表达。
* `/des/optimize`、`/des/variation`、`/des/risk-analysis`、`/des/compare-scenarios` 本轮**未接入**按组合计划（仍走旧路径）。
* 显式启用的全局 / 站点默认会激活「无基础行」组合（Q2 条件句），属可回退决策；情景运行级兜底不激活。
* DOS 零需求「一律不补货」包含 `extra_demand > 0`（下游真实拉动）路径，见第 4 节影响与待拍板项。
* 三种补货规则的最小同源样例目前只在引擎层（案例目录与 ALX 工作簿版本属 C3-3）。
* 显式「最低库存保底参数」本期不实现。
* 全量测试与 GraphHopper 集成未跑。

## 7. 文件清单

* `pytest-c3-2-core-2026-12-22.log` / `pytest-c3-2-des-2026-12-22.log` / `pytest-c3-2-wide-2026-12-22.log` — 回归日志
* `ruff-changed-files-c3-2-2026-12-22.txt` — ruff 结果
* `legacy-invariance-c3-2-2026-12-22.log` — 旧结果对照与 DOS 影响面诊断
* `README-c3-2.md` — 本说明
