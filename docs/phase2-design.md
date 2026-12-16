# Anylo 阶段 2 详细技术设计方案（v0.1）

> **制定日期**：2026-12-10
> **依据文档**：`docs/roadmap.md`（v1.0）、`docs/engine-design.md`（v0.2）、`docs/data-dictionary.md`（v0.4）、`data/alx_export_template/shock_disruption.db`（ALX `3.4.3` 原生导出样本）及 `software/extracted/backend-alx/app/app.jar` 内置规范。
> **状态声明**：第 1 章对已运行实验与现状缺陷的诊断为**已核验事实**；第 2 至第 7 章为**阶段 2 规划设计**，待评审确认后按 `M2.1 → M2.2 → M2.3` 分批落地与验证。

---

## 1. 实测基线复盘与待修问题清单

### 1.1 `output/scenarios/runs/` 实跑结果核验
已对用户导出的 `output/scenarios/runs/base` 与 `output/scenarios/runs/shock` 完成只读解析核验（均为 `anyLogistix 3.4.3` 24 周 SIM / Risk 实验真实输出）：

- **财务对比（`Profit and loss`）**：
  - `base`：`Revenue = 2,342,306.69 USD`、`Inventory Spend = 606,722.32 USD`、`Production Cost = 109,292.01 USD`、`Transportation Cost = 50,930.57 USD`、`Facility Cost = 70,249.36 USD`、`Profit = 1,178,103.19 USD`。
  - `shock`：`Inventory Spend = 673,554.67 USD`（`+66,832.35 USD` / `+11.02%`）、`Profit = 1,111,270.83 USD`（`-66,832.36 USD` / `-5.67%`），其余成本与收入在 SIM 确定性样本下保持一致。
- **事件与恢复（`shock/Events and Recovery`）**：已确认 W06 苏州厂停机 2 天（`2027-02-10`–`2027-02-12`）与 W18 `SUP_01` 断供 5 天在 10 次 Replication 中按期触发，且生成了按产品的恢复时长（`Recovery Time`）及 `Bullwhip Effect by Product` 时序。
- **服务水平（`Service Level`）**：`ELT Service Level by Products` 第 168 天期末值分别为 `SKU_A1: 0.8908`、`SKU_A2: 0.7646`、`SKU_B1: 0.9006`、`SKU_B2: 0.9789`、`SKU_C1: 0.7885`、`SKU_C2: 0.8871`。

### 1.2 实测暴露的现有引擎与解析器缺陷

#### A. 结果解析器 `engine/parsers/alx_results.py` 两处缺陷
1. **折线图表头识别缺失**：ALX 导出的折线图工作表（`Service Level`、`Bullwhip Effect`、`Available Inventory` 等）第 7 行首列为 `Statistics name` 而非 `Statistics`。现有 `_extract_sheet_meta_and_df` 仅匹配 `{"Statistics", "ID", "Date", "Product", "Factory", "Object", "Current product"}`，导致所有折线图返回空表，`service_level_mean`、`inventory_summary` 均为 `null`。
2. **产线统计表误匹配覆写换型时长**：`Production lines （所有数据）.xlsx` 的 `Statistics list` 包含 `[Changeover Time, Production Line Busy Time, Production Line Idle Time, Production Line Utilization]`。现有解析器第 162 行以 `"Changeover Time" in stat_tag` 匹配并直接对全表 `Value` 求和，将 `LINE_SZ_1`/`LINE_SZ_2` 整个 168 天周期的空闲与工作时长（合计约 `4,033 h`）覆写进换型时长，掩盖了 `Production changeovers （所有数据）.xlsx` 中的真实换型耗时（实测合计 `115.11 h`）。

#### B. 当前导出模型不支持 `anyLogistix` 原生 LMO 的三项根因
核对 `engine/exporters/alx_excel.py`、`data/alx_export_template/shock_disruption.db` 及 `app.jar` 内置 LMO 文档（`last-mile-optimization-running.html`、`loading-unloading-gates.html`、`time-windows.html`）后，确认以下三处空白：
1. **`Fleets` 表为空**：`alx_excel.py` 仅填充了 `Vehicle Types` 与 `Paths`，未写入各站点（尤其是承担末端配送的 DC）车队配置，LMO 因找不到可用车队无法生成有效行程。
2. **`Loading and Unloading Gates` 与 `Time Windows` 表为空**：`cases/sandbox_24w/base/sites.csv` 已包含 `dock_gates_count` 与 `open_hours_json`，但尚未映射到 ALX 的装卸月台表和营业时间窗表，导致 LMO 及 SIM 无法体现月台排队与客户收货时间窗约束。
3. **`Last mile optimization` 实验默认时间窗仅 1 天**：`alx_excel.py` 第 840 行将 LMO `stopDate` 设为 `horizon_start + 1 day`（`1/4/27`–`1/5/27`）。而沙盘中各客户的 `PeriodicDemand` 订货间隔为 5.2–35 天，1 天窗口内几乎落不到完整同日待配发订单，导致 LMO 无有效多点拼车订单可优化；同时需确认 `Paths` 是否需为末端客户展开 `DC → Customer`、`Customer → Customer`、`Customer → DC` 记录（当前为 `(All locations) → (All locations)`）。

---

## 2. 统一 SQLite 规范工程库设计（`engine/storage/`）

### 2.1 架构定位与数据库选型
- **规范库优先、兼容扩展**：以 SQLAlchemy 2.0 ORM 定义项目规范 Schema，默认落盘为单文件 `project.sqlite`（写入 `output/projects/<case_id>.sqlite` 或用户指定路径），通过连接串切换无缝兼容 `PostgreSQL`（阶段 3+ 多人协作）。
- **与外部交换库隔离**：`project.sqlite` 承载 Anylo 规范主数据、4 张跨层契约表、情景谱系与仿真结果；面向 `anyLogistix` 3.4.3 的 74 表库（`alx_exchange.sqlite`）与未来 `Simio` Data Tables（`simio_exchange.sqlite`）均由独立导出器按需物化，不反向污染规范 Schema。

### 2.2 核心表结构设计

```mermaid
flowchart LR
  subgraph CANON["规范工程库 (project.sqlite)"]
    PRJ["projects & scenarios\n(Base + Overlay 元数据)"]
    MAS["主数据表\n(sites / products / bom / lines\nlanes / fleets / policies)"]
    RUN["simulation_runs\n(run_id / backend / seed / iter)"]
    CTR["4 张跨层契约表 + orders_trace\n(WO / CapFeedback / Flows / LM)"]
    RES["run_kpis & run_timeseries\n(PnL / SL / CO2 / Bullwhip)"]
  end

  CASES["cases/<case_id>/\n(case.yaml + CSV + YAML)"] <-->|"双向同步"| PRJ
  CASES <--> MAS
  RUN --> CTR
  RUN --> RES
  MAS -->|"alx_excel / alx_sqlite"| ALX["anyLogistix 3.4.3"]
  ALX -->|"alx_results 解析回流"| RES
```

| 分组 | 表名 | 主键 / 关键索引 | 核心字段与职责 |
| :--- | :--- | :--- | :--- |
| **项目与场景** | `projects` | `project_id` | 案例元数据（时间范围、币种、汇率、默认模板路径） |
| | `scenarios` | `(project_id, scenario_id)` | 场景名称、类型、YAML Overlay JSON 快照、父基线引用 |
| **主数据与车队** | `sites` | `(scenario_pk, site_id)` | 站点类型、经纬度、`open_hours_json`、`dock_gates_count` |
| | `products`, `bom`, `supplier_catalog` | `(scenario_pk, ...)` | 物料单位/价值、BOM 配方、供应商提前期与可靠性 |
| | `production_lines`, `changeover_matrix` | `(scenario_pk, ...)` | 产线产能/班次、支持族、顺序相关换型时长与成本 |
| | `transport_lanes`, `fleets` | `(scenario_pk, ...)` | 线路运距/时效/费率；各站点车型数量与日/周期固定车队费 |
| | `inventory_policies`, `demand_orders`, `events` | `(scenario_pk, ...)` | `(s, S)` 策略、订单/周期需求分布、风险扰动事件 |
| **运行与契约** | `simulation_runs` | `run_id` | `scenario_pk`、`backend`（`L1_FAST`/`ALX_SIM`/`ALX_LMO`）、`seed`、`iter_no`、`status`、`converged` |
| | `plant_production_orders` | `(run_id, wo_id)` | 契约表 1：下发工单及关联 `trace_id` |
| | `shopfloor_wo_feedback` | `(run_id, wo_id)` | 契约表 2A：实际开工/完工、等待、阻塞根因代码 |
| | `shopfloor_capacity_feedback` | `(run_id, factory_id, period_id, line_id)` | 契约表 2B：名义产能、换型/停机损耗、有效产能折减系数 |
| | `interplant_and_dc_flows` | `(run_id, flow_id)` | 契约表 3：厂际/干线发运、FTL/LTL 装载率与在途时间 |
| | `lastmile_schedule_and_constraints` | `(run_id, route_id, stop_seq)` | 契约表 4：VRP 路径序号、ETA、客户时间窗、月台等待分钟 |
| | `orders_trace` | `(run_id, trace_id)` | 全链路四段式溯源总表（客户订单→配送→发运→工单→根因） |
| **汇总与时序** | `run_kpis` | `(run_id, metric_key)` | PnL 各项、产线统计、OTIF、Bullwhip、CO₂ 与总耗时 |
| | `run_timeseries` | `(run_id, metric_name, object_id, day_no)` | 服务水平、可用库存、产线负荷、牛鞭指数日级序列 |

### 2.3 与声明式案例包的双向同步契约
- `sync_case_to_sqlite(case_dir, db_url, scenarios=None) -> ProjectSummary`：加载 `cases/<case_id>/` 及所有指定 Scenario Overlay，幂等写入规范库；
- `export_sqlite_to_case_bundle(db_url, project_id, scenario_id) -> CaseBundle`：从数据库反构标准 `CaseBundle`（内存零文件落地亦可直接喂给导出器与求解器），确保文件系统与数据库两条入口完全等价。

---

## 3. ALX 3.4.3 双通道导出增强与解析器修复

### 3.1 补齐原生 LMO 与月台/时间窗支持（同时覆盖 Excel 与 SQLite）
在 `engine/scenario_loader.py` 与导出器中新增以下向后兼容能力（旧案例若无新 CSV 仍可正常加载）：

1. **车队主数据（可选 `base/fleets.csv`，缺省自动派生）**：
   - 字段：`facility_id, vehicle_type, quantity, fixed_cost_cny, cost_time_unit`。
   - 自动派生规则（当案例未显式提供 `fleets.csv` 时）：针对 `transport_lanes` 中起讫涉及 `CUSTOMER` 的末端配送 DC，按周需求折算日峰值与车辆 `capacity_pallets` 自动分配合理车辆数（下限 2 辆/车型）；针对工厂→DC 干线按需派生对应干线车队或保留默认。
2. **装卸月台映射（`Loading and Unloading Gates`）**：
   - 从 `sites.csv` 读取 `dock_gates_count`（`> 0`）：
     - `FACTORY` / `DC`：`Type = MultifunctionalGate`（或按入出库拆分），`Number of Gates = dock_gates_count`，`Units = pcs`（或按托盘/单车处理时间设定，参照 ALX 规范配置 `Processing Time` 均值为单车/托盘标准作业时长，`Vehicle Types` 绑定该站点出入所涉及的全部车型，写入 `Loading and Unloading Gates` 及子表）。
     - `CUSTOMER`：`Type = UnloadingGate`，绑定末端配送车型，避免因未填 `Vehicle Types` 触发 ALX 校验拒发。
3. **营业时间窗映射（`Time Windows`）**：
   - 解析 `sites.csv` 中的 `open_hours_json` 键映射为 ALX 核验枚举 `TimeWindowType`：
     - `"production"` → `PRODUCTION`
     - `"loading"` / `"shipping"` → `LOADING_AND_DISPATCHING`
     - `"receiving"` → `RECEIVING_AND_UNLOADING`
     - 若含多键且起止不重叠按各自操作写入；若起止时段跨过同一作业类型避免重叠（遵守 ALX `ValidationTimeWindow` 无重叠规则）。
4. **LMO 实验窗口与路径配置**：
   - `CaseManifest` 增加可选字段 `lmo_window_days: int = 7`、`lmo_expand_customer_paths: bool = True`。
   - `Experiments` 中 `Last mile optimization` 的 `stopDate` 从原先固定 `+1 day` 改为 `horizon_start + timedelta(days=lmo_window_days)`（并受 `horizon_end` 截断），确保覆盖客户周期订单窗口。
   - 若 `lmo_expand_customer_paths = True`，在保留通用费率路径的同时，为每组同一上游 DC 服务圈内的 `DC ↔ Customer` 与 `Customer ↔ Customer` 显式补充对应末端车型的 `Paths` 记录，满足 `last-mile-optimization-running.html` 对闭环返仓路径的要求。

### 3.2 `alx_sqlite.py` 交换库导出器设计（`engine/exporters/alx_sqlite.py`）
严格以只读模板 `data/alx_export_template/shock_disruption.db` 的 74 张原生 DDL 为基准：
- **零猜测建表**：运行时读取只读样本 `shock_disruption.db` 的 `sqlite_master` `CREATE TABLE` 语句创建目标库 74 张空表（确保列名、引号、数值精度与 ALX `3.4.3` JDBC 驱动完全一致）。
- **多场景单库批导**：签名 `export_bundles_to_alx_sqlite(bundles: list[CaseBundle], out_db: Path, template_db: Path)`。每个 `CaseBundle` 按其 `scenario_id` 作为首列 `"Scenario"` 插入同一数据库，一次导入即可在 ALX 中同时勾选多个变体。
- **EAV 参数与日期规范**：
  - 将 `Demand`（`PeriodicDemand` / `Order interval, days` / `Quantity`）、`Events`（`Changes state to` / `Object`）、`Inventory`（`Initial stock` 等）、`Production`、`Shipping`、`Paths` 动态参数按实测格式写入 `export_sim_custom_parameters_entries`；
  - 将关联明细拆写入 `export_sim_bom_components`、`export_sim_sourcing_sources`、`export_sim_shipping_destinations`、`export_sim_production_lines_changeovers`、`export_sim_factories_ppp`、`export_sim_loading_and_unloading_gates_vt`、`export_sim_time_windows_days_of_week`；
  - 所有日期统一格式化为 `M/d/yy HH:mm:ss`（无前导零，如 `1/4/27 00:00:00`）。

### 3.3 `alx_results.py` 修复与多指标扩展
1. **修复表头识别**：将 `_extract_sheet_meta_and_df` 首列识别集合扩展为 `{"Statistics", "Statistics name", "ID", "Date", "Product", "Factory", "Object", "Current product", "Replication", "Time"}`。
2. **修复换型时长误算**：将产线换型解析从 `"Changeover Time" in stat_tag` 改为仅当 `stat_tag == "[Changeover Time]"`（或过滤 `df["Statistics"] == "Changeover Time"`）时累计换型时长；同时在发现 `Production Line Busy Time` / `Production Line Utilization` 时单独提取各产线负荷率存入 `line_stats`。
3. **补充时序与事件解析**：完整解析 `ELT Service Level by Products`、`Service Level by Orders`、`Available Inventory`、`Bullwhip Effect by Product`（含 Best/Mean/Worst）、`Events Table` 与 `Recovery Time`，并可回写至 `project.sqlite`。

---

## 4. L1 Python 车间离散事件引擎（`engine/adapters/python_shopfloor.py`）

实现 `ShopfloorAdapter` 协议（`level = "L1_PYTHON"`）：

- **仿真内核选型**：采用纯 Python 标准库 `heapq` 事件调度器（不引入新第三方依赖，配合 `random.Random(seed)` 实现跨机器确定性复现）。
- **核心车间机制**：
  1. **班次日历**：解析工厂 `open_hours_json["production"]`（如 `06:00-22:00`，支持单/双班或 24h），非生产时段自动顺延开工与冻结加工进度。
  2. **顺序相关换型（SDS）**：维护每条产线上一完工产品族/SKU 状态，切换新产品族时按 `changeover_matrix` 注入真实换型时长与换型成本（并累加 `changeover_loss_hours`）。
  3. **多产线路由与排队**：按产线 `supported_families`、当前队列最早期完成时间（Earliest Available Time）自动选线；同一时段内按订单交期/优先级（EDD/FIFO）排队。
  4. **有限 WIP 缓冲阻塞（`WIP_BLOCK`）**：每条产线配置可参数化队列上限（如 `max_wip_orders` 或在制缓冲工时上限）；当上游下发工单撞上满缓冲时记录真实阻塞延迟并标记 `delay_reason_code = "WIP_BLOCK"`。
  5. **故障与停机（`BREAKDOWN` & `MATERIAL_SHORT`）**：
     - 确定性事件：从 `CaseBundle.events` 读取作用于本厂的 `FacilityStateChange`（`Temporarily closed` → `Open`）阻塞产线窗口；
     - 随机故障：支持基于 `line` 参数化 `mtbf_hours` / `mttr_hours` 触发微停/故障停机（记录 `downtime_loss_hours`）；
     - 缺料校验：对照上游工厂原材料库存/到货时间窗，未齐套工单推迟释放并标记 `MATERIAL_SHORT`。
- **标准输出**：返回与 `engine/contracts.py` 完全一致的 `(shopfloor_wo_feedback_df, shopfloor_capacity_feedback_df)`。

---

## 5. 厂际快循环代理、末端 OR-Tools VRP 与信息延迟（`engine/solvers/`）

### 5.1 厂际多周期快循环代理（`engine/solvers/interplant_fast.py`）
- **模型构建**：基于 `ortools.linear_solver.pywraplp`（CBC/GLOP MIP/LP）建立多周期（周级 `W01..WN`）产销存协同优化代理模型：
  - **决策变量**：周度工厂产线生产量 $P_{f,l,p,t}$、原材料采购量 $R_{s,f,m,t}$、厂际/DC 调拨量 $X_{i,j,p,t}$、各站点期末库存 $I_{i,p,t}$、缺货量 $B_{c,p,t}$ 与加班/调拨松弛量。
  - **核心约束**：从 L1 车间回流的按周**有效产能上限**（`nominal_cap_hours * effective_cap_ratio`）、BOM 物料平衡、供应商/路径 `Events` 停产窗口系数、`(s, S)` 安全库存软罚项、客户需求平衡。
- **信息传递延迟与牛鞭效应**：在快循环时间轴步进器中引入可配置 `info_delay_weeks`（预测与订单批量审查滞后）和指数平滑预测，按周期计算各级订单方差与终端需求方差比值（牛鞭指数）。

### 5.2 末端 OR-Tools VRP 与月台排队（`engine/solvers/lastmile_vrp.py`）
- **CVRPTW 路径求解**：基于 `ortools.constraint_solver.pywrapcp`（`RoutingIndexManager` + `RoutingModel`）分 DC 分派送波次（天/波次）求解带容量与时间窗的车辆路径问题（Milk Run）：
  - **维度约束**：车辆载重/托盘容量（`capacity_pallets`）、客户与 DC `open_hours_json` 硬/软时间窗、单车最大行驶与作业总时长、返仓校验。
  - **多点拼车输出**：将同一辆车串联访问的客户展开为按 `stop_seq` 排序的真实多点送货序列，输出成本、里程、装载率与估算 CO₂。
- **月台装卸口排队仿真**：在发运前对每个站点按其 `dock_gates_count` 维护并行服务台最早空闲时刻表（多服务台 `heapq`），单车占用时长 = 固定对接时间 + 按装卸托盘数折算的作业时长，真实输出 `dock_wait_minutes`；若排队+行驶超时触发 `missed_cutoff = True` 与时间窗违约。
- **反推闭环**：当末端因时间窗截单或月台排队压缩 DC 出库可用窗口时，向下一轮快循环传递“DC 目标发运提前期增量”或“优先提前备产需求信号”。

---

## 6. 快慢双循环编排器与蒙特卡洛实验（`engine/orchestrator.py`）

```mermaid
flowchart TB
  DB[("project.sqlite\n/ CaseBundle")] --> FAST
  subgraph FAST["内层快循环 (L1 Python + OR-Tools, max_iters=5)"]
    S1["1. interplant_fast\n生成周度计划 & 车间工单"] --> S2["2. python_shopfloor (L1)\n离散事件执行 + 换型/故障/WIP"]
    S2 --> S3["3. effective_cap_ratio 回写\n(若与上轮变化 >= 2% 继续迭代)"]
    S3 -->|"更新产能约束"| S1
    S1 --> S4["4. lastmile_vrp + 月台排队\n生成四段式 trace & 倒逼提前期"]
  end
  FAST -->|"收敛后导出"| SLOW["外层慢校验通道\nALX 3.4.3 Excel / SQLite\n(SIM + LMO + Risk 实跑对账)"]
  FAST -->|"多随机种子 loop (N=30)"| MC["蒙特卡洛分布统计\nP10 / P50 / P90 / P95 + 置信区间"]
```

- **收敛判据**：每轮计算全产线周期有效产能最大绝对变化 $\max |\Delta \text{effective\_cap\_ratio}| < 0.02$ 且服务水平变化 $|\Delta \text{SL}| < 0.005$（上限 `max_iters = 5`，未收敛时显式标注振荡告警与瓶颈产线）。
- **自动契约门禁**：每轮收敛后自动执行 `engine/contracts.py` 全部 6 项交叉校验，确认零 `monotonic_violations` 与总量守恒后才写入 `project.sqlite`。
- **蒙特卡洛批量模式**：支持指定 `n_replications`（默认 30）与基准 `base_seed`，驱动车间随机故障、需求/交期扰动批跑并计算各 KPI 的均值、标准差、P50、P90、P95。

---

## 7. 分批开发里程碑与验收门禁

为降低集成风险，阶段 2 拆为 3 个独立可验收批次顺序推进：

| 批次 | 开发范围 | 核心交付物 | 验收门禁 |
| :--- | :--- | :--- | :--- |
| **M2.1 数据底座与 ALX 双通道/LMO 就绪** | `engine/storage/` + `alx_results.py` 修复 + `alx_excel.py` LMO 增强 + `alx_sqlite.py` | 1. `project.sqlite` ORM 与 `cases/` 双向同步；<br>2. 导出含 `Fleets`/`Gates`/`Time Windows`/7 天 LMO 窗口与全量 `Paths` 的 Excel 及多场景 `.db`；<br>3. 修复 `runs/{base,shock}` 解析，准确读出 `115.11 h` 换型与 `Service Level` 曲线。 | 1. 现有 12 个单测与 新增 `storage`/`alx_sqlite`/`alx_results` 单测全通过；<br>2. 在本地 ALX 3.4.3 导入导出的 `shock_disruption.db` 与 LMO 增强版 `.xlsx`，确认 Preview Orders 非空且可跑通 LMO 实验。 |
| **M2.2 三层求解引擎与 L1 车间引擎** | `python_shopfloor.py` + `interplant_fast.py` + `lastmile_vrp.py` | 1. 纯 Python L1 车间引擎（SDS/WIP/故障/班次）；<br>2. OR-Tools 厂际代理 + 牛鞭指数计算；<br>3. OR-Tools CVRPTW 多点拼车 + 月台排队模型。 | 1. L1 单测验证在固定种子下可复现且完整触发 `CHANGEOVER`/`WIP_BLOCK`/`BREAKDOWN`/`MATERIAL_SHORT`；<br>2. OR-Tools VRP 生成含多停靠点 Milk Run 与真实 `dock_wait_minutes`，输出通过 `contracts.py` 6 项全量校验。 |
| **M2.3 快慢双循环与蒙特卡洛回归** | `engine/orchestrator.py` + CLI 脚本 + 异构回归测试 | 1. 2+ 轮跨层闭环收敛编排；<br>2. 快循环 vs ALX 3.4.3 慢校验偏差对比器；<br>3. 30 次蒙特卡洛批跑 CLI。 | 1. 在 `sandbox_24w` 与至少 1 个异构虚构案例上跑通 >= 2 轮收敛且全部契约校验通过；<br>2. 同案例快循环与 `runs/{base,shock}` 实跑结果自动对齐输出差异归因；<br>3. `test_engine_decoupling.py` 静态零硬编码扫描与全量 `pytest`/`ruff` 通过。 |
