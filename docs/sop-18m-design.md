# Anylo 18 个月月度 S&OP 产-仓-运匹配架构规格书（v0.2）

## 修订记录

| 版本 | 日期 | 作者 | 变更摘要 |
| :--- | :--- | :--- | :--- |
| **v0.1** | 2026-12-12 | Anylo Team | 确立“每月 S&OP 会议评估未来 18 个月物流、仓储、生产匹配能力”的产品主线定位；固化双粒度滚动时间轴、4 张 S&OP 增量契约表、18 个月产-仓-运联合 MIP 模型、Simio L2 / ALX LMO 代表周标定闭环及 S&OP 会议热力图工作台规范（`ADR-SOP-01`–`ADR-SOP-05`），明确阶段 `M-S1`~`M-S3` 验收门禁。 |
| **v0.2** | 2026-12-12 | Anylo Team | 基于实测导出的 7 份 ALX 3.4.3 原生模板（4 份 NO + 3 份 GFA），确认“**模式 A（ALX NO 60 表 CPLEX 权威求解 + GFA 33 表选址扩展）+ 模式 B（OR-Tools MIP 会中现场秒算）**”双模同源架构；补充 `ADR-SOP-06`（NO 60 表与 GFA 33 表精确映射规范），将 `M-S1` 调整为“模式 B 秒算内核 + 模式 A NO/GFA 导出器”，`M-S2` 基于实跑 NO 结果样本补全 `alx_no_results.py` 与 A/B 对账。 |

---

## 1. 业务目标与架构定位重整

### 1.1 核心业务场景
服务企业**每月一次 S&OP（销售与运营计划）产销协同会议**，围绕未来 **18 个月滚动视界（`M01`–`M18`）** 定量回答三类资源匹配问题：
1. **生产侧能不能造出来**：不同需求情景（共识预测 / 乐观上冲 / 悲观回落）下，各工厂产线按单班、双班、三班或月度加班能否覆盖，是否需要提前备货（Pre-build）、跨厂转产或委外加工？
2. **仓储侧能不能装得下、吞吐跟不跟得上**：淡季提前备货与季节性备库时，各仓库最大托盘库容（含月内波峰系数）与月度出入库吞吐是否触顶，应在何时启用、租用多少托盘外租仓？
3. **物流侧能不能运得动**：厂际干线与区域末端配送的长协固定运力池是否足以承接旺季发运，超出部分需追加多少高价现货外协运力，或提前将库存下沉至前置 DC？

### 1.2 与现有阶段 0–6 工程底座的继承与重定位
本次主线演进**不推倒重来**，现有工程底座直接承接并按月度 S&OP 目标重新划分职责边界：

| 已有模块 / 工具 | 原定位（阶段 0–6） | S&OP 新定位（`M-S1`–`M-S3`） |
| :--- | :--- | :--- |
| **OR-Tools 多周期规划与 ALX NO/SIM** | 24 周快循环网络规划 + 桌面版高保真验证 | **升级为 S&OP 主决策底座**：承接 18 个月产-仓-运平衡 MIP 优化，并与 ALX NO/SIM 做最终季度/年度方案高保真复核。 |
| **L1 Python / L2 Simio 车间模型** | 全量 24 周全部工单的分钟级离散排程 | **重定位为「车间物理参数标定器」**：仅对典型代表周与旺季混线负荷抽样仿真，标定 `effective_cap_ratio` 与换型折损率喂给 18 个月主模型，避免用粗糙 18 个月预测跑全量分钟级排程。 |
| **ALX LMO / OR-Tools CVRPTW** | 全视界逐日波次派车与分钟级月台排队 | **重定位为「物流能力与费率标定器」**：仅对旺季代表周运行，标定区域单车月均配送能力、月台吞吐上限与单位末端配送成本系数。 |
| **阶段 3 ETL / 聚类 / 校准** | 脏数据清洗、SKU/客户降维、历史误差校准 | **直接复用**：S&OP 月度实绩回顾对比（上月计划 vs 本月实绩偏差诊断与历史基准校验）。 |
| **阶段 6 数字孪生（2–8 周）** | 短期突发事件与 2–8 周滚动救火 | **保留并延伸**：扩展支持月末快照注入 18 个月 S&OP 滚动重算（盘点期初库存、未结在途、锁定期在制与最新预测版本）。 |

---

## 2. 核心架构决策（ADR）

### ADR-SOP-01：双粒度滚动时间轴与月内峰值防护
- **痛点**：纯按月汇总会掩盖“月均负荷 80%，但下旬集中交货/换型导致爆仓或爆线”的风险；纯按周/日跑 18 个月（540 天）又会导致数据噪声大且求解变量膨胀。
- **决策**：规划引擎支持两种时间桶（Time Bucket）配置：
  1. **`monthly_18`**（默认会议态）：`M01`–`M18` 共 18 个月桶，单次优化秒级完成，用于多版本需求与方案快速推演。
  2. **`hybrid_12w_15m`**（近精远粗态）：近 3 个月拆为 12–13 个周桶（承接真实期初库存、在途 ETA、在制交货与硬性订单），第 4–18 个月为 15 个月桶（聚焦 Pre-build 与资源增配）；前端统一提供 `M01`–`M18` 月度汇总热力图，同时保留近 3 个月周级峰值下钻。
- **峰值防护系数**：在月度约束中显式引入 `effective_cap_ratio`（来自 Simio/L1 标定）与 `intra_month_peak_factor`（典型 1.05–1.30），保证月度平衡可行解能扛住月内自然波动。

### ADR-SOP-02：向后兼容的 4 张 S&OP 增量边界契约表（零案例硬编码）
所有增量表均置于 `cases/<case_id>/base/`（可被 `scenarios/*.yaml` 覆写），且**严格可空/可选**：未提供时退化为由现有主数据推导的默认容量，不破坏任何既有阶段 0–6 用例。严禁出现任何特定工程或站点硬编码。

1. **`warehouse_capacities.csv`（仓储库容、吞吐与外租弹性契约）**

| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `site_id` | `str` | 仓库/工厂库房节点 ID（关联 `sites.site_id`） |
| `effective_from_period` | `str` | 生效起始周期（如 `M01`，支持按阶段扩仓） |
| `max_storage_pallets` | `float` | 自有静态最大库容（托盘位，`>= 0`） |
| `intra_month_peak_factor` | `float` | 月内库容峰值放大系数（如 `1.15`，约束峰值不爆仓） |
| `max_monthly_inbound_pallets` | `float` | 月度最大入库卸货/上架吞吐能力（托盘/月） |
| `max_monthly_outbound_pallets` | `float` | 月度最大出库拣选/发运吞吐能力（托盘/月） |
| `inbound_handling_cost_cny_per_pallet` | `float` | 入库装卸作业费（元/托盘） |
| `outbound_handling_cost_cny_per_pallet` | `float` | 出库分拣装车费（元/托盘） |
| `overflow_rental_max_pallets` | `float` | 可签约外租溢流仓上限（托盘位，`0` 表示不可外租） |
| `overflow_rental_cost_cny_per_pallet_month` | `float` | 外租仓租金（元/托盘·月，含二次短驳溢价） |

2. **`production_shift_tiers.csv`（生产班次阶梯、加班与外协契约）**

| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `line_id` | `str` | 产线 ID（关联 `production_lines.line_id`） |
| `base_shifts` | `int` | 基准班次数（`1` / `2` / `3`） |
| `max_shifts` | `int` | 允许最高开班数（`1` / `2` / `3`） |
| `hours_per_shift_month` | `float` | 单班每月名义可用工时（如 `22 天 × 8h = 176h`） |
| `calibrated_effective_cap_ratio` | `float` | 经 Simio L2 / L1 典型周标定后的有效产能系数（如 `0.92`） |
| `extra_shift_fixed_cost_cny_per_month` | `float` | 增开每班固定人工与管理开销（元/月·班） |
| `max_overtime_hours_per_month` | `float` | 允许月度加班工时上限（小时/月） |
| `overtime_cost_cny_per_hour` | `float` | 加班小时附加费率（元/小时） |
| `subcontract_allowed` | `bool` | 是否允许委外代工溢流 |
| `subcontract_max_units_per_month` | `float` | 月度委外产能上限（件/月） |
| `subcontract_premium_cny_per_unit` | `float` | 委外相比自制的单位溢价（元/件） |

3. **`transport_capacity_pools.csv`（干线与区域配送运力池契约）**

| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `pool_id` | `str` | 运力池唯一标识 |
| `scope` | `str` | `INTERPLANT_TRUNK`（干线调拨）或 `LASTMILE_REGION`（区域城配） |
| `origin_site_id` | `str` | 起运站点（工厂或 DC） |
| `dest_site_or_region` | `str` | 目的 DC ID 或区域客户群标识（`*` 代表自该 DC 发出的全部末端） |
| `contract_capacity_pallets_per_month` | `float` | 自有车队/长协固定运力上限（托盘/月） |
| `contract_cost_cny_per_pallet` | `float` | 长协运力基准单位运费（元/托盘） |
| `spot_overflow_max_pallets_per_month` | `float` | 旺季市场现货/临时外协运力上限（托盘/月） |
| `spot_overflow_cost_cny_per_pallet` | `float` | 现货/外协溢价运费（元/托盘） |
| `avg_pallet_utilization` | `float` | 经 LMO/VRP 标定后的平均满载折算系数（如 `0.85`） |

4. **`monthly_demand_plan.csv`（18 个月多版本滚动需求计划）**

| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `demand_version` | `str` | 预测版本号（如 `CONSENSUS`、`UPSIDE`、`DOWNSIDE`、`LOCKED`） |
| `period_id` | `str` | 月度编号 `M01`–`M18`（支持由明细订单自动聚合生成） |
| `customer_or_region_id` | `str` | 客户 ID 或客户区域聚类 ID |
| `dc_id` | `str` | 归属主服务 DC（可空，由网络寻源或优化决定） |
| `sku_id` | `str` | 成品 SKU ID |
| `forecast_qty` | `float` | 月度需求量（主计量单位） |
| `locked_qty` | `float` | 近月已锁定实际订单量（`<= forecast_qty`） |
| `unit_selling_price_cny` | `float` | 含税/不含税单价（用于 18 个月 P&L 毛利测算） |

### ADR-SOP-03：18 个月产-仓-运联合 MIP 优化模型（`engine/sop/planner.py`）
基于 `OR-Tools CBC / SCIP`（含纯连续 LP 松弛开关便于百万级组合秒级初筛）求解 18 个月产销存与资源配置平衡：
- **核心决策变量**（对周期 $m \in \{M01,\dots,M18\}$）：
  - **生产与产能调整**：各产线产品族生产量 $P_{l,k,m}$、开启班次数（整数变量 $S_{l,m} \in [\text{base}, \text{max}]$，或增班启停决策）、月度加班工时 $OT_{l,m}$、委外代工量 $Sub_{f,k,m}$；
  - **仓储与外租**：月末库存 $I_{w,k,m}$（支持淡季 Pre-build 结转）、外租溢流仓租用托盘位 $Rent_{w,m}$、缺口/未满足需求量 $Short_{c,k,m}$；
  - **采购与物流**：原料采购 $Buy_{sup,f,r,m}$、厂际调拨量与末端发运量拆分为「长协运力承运量 $F^{\text{contract}}_{p,m}$」与「现货外协承运量 $F^{\text{spot}}_{p,m}$」。
- **核心匹配约束**：
  1. **生产产能平衡**：$\sum_k P_{l,k,m} \cdot h_{l,k} \le (S_{l,m} \cdot H^{\text{shift}}_l \cdot \eta^{\text{cal}}_l + OT_{l,m}) \cdot \alpha_{l,m}$，其中 $\eta^{\text{cal}}_l$ 来自 Simio/L1 代表周标定；
  2. **库容峰值守恒**：$\sum_k \frac{I_{w,k,m}}{\text{upp}_k} \cdot \gamma^{\text{peak}}_w \le Cap^{\text{own}}_w + Rent_{w,m}$，且 $Rent_{w,m} \le Cap^{\text{rent,max}}_w$；
  3. **月度出入库吞吐约束**：$\sum \text{InboundPallets}_{w,m} \le Cap^{\text{in}}_w$，$\sum \text{OutboundPallets}_{w,m} \le Cap^{\text{out}}_w$；
  4. **运力池约束**：$\text{PalletsFlow}_{p,m} / u^{\text{pal}}_p = F^{\text{contract}}_{p,m} + F^{\text{spot}}_{p,m}$，受长协与现货上限约束；
  5. **跨月物料平衡与 BOM 守恒**：原料采购-消耗结转与成品 Pre-build 库存跨月守恒，保留安全库存软缺口变量（显式暴露击穿风险而不直接 INFEASIBLE）。
- **目标函数与经营指标输出**：最小化 **18 个月全链总成本（采购 + 制造固定增班/加班 + 委外 + 仓储持有/操作/外租 + 长协/现货运费 + 缺货惩罚）**，同步输出各节点各月 **生产负荷 %、库容占用 %、出入库吞吐 %、干线/末端运力 %** 四张匹配度台账及 18 个月 P&L（毛利、营运资本、库存周转天数）。

### ADR-SOP-04：微观代表周物理标定闭环（`engine/sop/calibrator.py`）
解决“18 个月按月优化，如何不失真”的关键衔接链路：
1. **车间代表周标定（Simio L2 / L1 Python）**：
   - 从 S&OP 模型中抽取关键月份（如需求峰值月 `M_peak` 或多品种混产月）的月度生产结构，拆分为 1 个典型代表周工单包；
   - 通过 `ShopfloorAdapter`（支持 `PythonShopfloorAdapter` 与 `SimioShopfloorAdapter` 热切换）运行真实排程，回收实际换型时间、设备故障损耗、WIP 拥堵折损，自动计算各产线 `calibrated_effective_cap_ratio` 写回 S&OP 方案输入；
2. **末端代表周标定（ALX LMO / OR-Tools CVRPTW）**：
   - 抽取高负荷 DC 的 1 个典型发运周订单，运行时间窗/多车型/月台排队仿真，测算真实的单车托盘装载率 `avg_pallet_utilization`、DC 日均月台发运上限折算月吞吐 `max_monthly_outbound_pallets` 及区域单托配送费；
3. **高保真复核通道**：对 S&OP 会议中入围终审的 1–2 套方案，继续沿用 [alx_excel.py](file:///c:/AI/Anylo/engine/exporters/alx_excel.py) / [alx_sqlite.py](file:///c:/AI/Anylo/engine/exporters/alx_sqlite.py) 导出至桌面版 anyLogistix 执行 18 个月动态 `SIM` 验证，再导回看板核对 P&L 与服务水平偏差。

### ADR-SOP-05：S&OP 会议决策工作台与 4 类平衡策略（`SopWorkbenchPage.tsx`）
在 Web UI 中以「18 个月 S&OP 匹配台」作为月度会议主界面（与现有「总览与方案对比」「财务 P&L」联动）：
1. **三资源月度匹配热力图**：横轴 `M01`–`M18`，纵轴分层分组展示「工厂产线」「仓库库容与出入库吞吐」「干线与区域运力池」，四级色阶直观标出松弛（`<75%`）、警戒（`75%–90%`）、临界（`90%–100%`）与超限/启用溢出（`>100%` 或使用外租/现货/增班）；点击任意单元格即展示该节点当月供需明细与替代资源。
2. **4 套典型平衡策略一键推演与对比**：
   - **策略 A（现状刚性边界）**：锁死当前班次、自有仓与长协运力，直接暴露哪个月份缺货/爆仓/超运力；
   - **策略 B（淡季预生产 + 弹性外租仓）**：放开淡季 Pre-build 与外租仓租用，对比“库存资金占用与外租费增加 vs 旺季保供收益”；
   - **策略 C（旺季增班加班 + 现货外协运力）**：放开班次切换、加班与现货车队，压低提前库存；
   - **策略 D（MIP 联合全局最优）**：同时放开上述杠杆，由求解器寻找 18 个月净毛利最高或总成本最低的帕累托最优组合。
3. **S&OP 财务与营运资本对比桥**：18 个月累计营收、毛利率、增班/加班/外租/外协增量费用、峰值库存占用资金及 OTIF 满足率并排比对。

### ADR-SOP-06：模式 A（ALX 3.4.3 60 表 NO + 33 表 GFA）双模同源映射规范
为同时满足**会前用 ALX NO（CPLEX）做权威精算**与**会中用 OR-Tools（模式 B）现场秒算试方案**，Anylo 对两引擎采用完全同源的 `CaseBundle + SopDataPackage` 输入契约。基于 `data/alx_export_template/` 下实测核验的 7 份原生模板（核心底板：`主规划.xlsx` 60 表 NO、`冷链（多梯队）.xlsx` 33 表 GFA），制定以下精确映射：

1. **ALX NO 60 表映射（`engine/exporters/alx_no_excel.py`）**：
   - **视界与需求**：`Periods` 写入 18 个自然月 `M01`–`M18`；`Demand` 写入 `HistoricDemand`（带 `Revenue` 与 `Down Penalty`），`Historic Demand` 写入逐月各客户×SKU 需求量；
   - **仓储库容与外租溢流**：`Unit Conversions` 注册 `pallet`/`kg`/`m³`；`Product Storages` 写入各厂与 DC 期初库存、安全库存，并以 `Expand Products = False` + `Product Unit = pallet` 写入经 `intra_month_peak_factor` 折算的自有托盘上限，将外租仓租金映射至 `Overstock Penalty`（或扩展候选 `Consider` 外租节点）；入/出库操作费写入 `Processing Cost`，出入库月吞吐写入 `Product Flows`；
   - **生产与 BOM**：`Production` 按工厂×成品写入经代表周标定后的月产能上限及加班/委外 `Up Penalty`；`BOM`/`BOM Components` 写入物料关系，`Sale Batch` 写入供应商原料采购单价；
   - **运力池拆分**：`Paths` 与 `Product Flows Vehicle Types` 为每对通道创建长协车型路径（基础运价+月度上限）与现货外协路径（溢价+外协上限），保留模板 14 项 `Objective Members`。
2. **ALX GFA 33 表选址前哨（`engine/exporters/alx_gfa_excel.py`）**：
   - 以 `冷链（多梯队）.xlsx` 为底板，按 `Locations`、`Customers`、`Suppliers`、`Products`、`Periods`、`Demand`（`PeriodicDemand`）及可选既有 `Distribution Centers` + `Sourcing` 导出；当 18 月热力图暴露某大区长期库容瓶颈时，导出至桌面版 ALX GFA 测算新增备选仓坐标并回流至 NO / 模式 B 评估开仓 ROI。

---

## 3. 分阶段落点与验收门禁（`M-S1` ~ `M-S3`）

| 里程碑 | 目标路径 | 核心开发事项 | 量化验收门禁 |
| :--- | :--- | :--- | :--- |
| **`M-S1`：S&OP 数据契约 + 模式 B 秒算 + 模式 A NO/GFA 导出** | `engine/sop/contracts.py`<br>`engine/sop/planner.py`<br>`engine/exporters/alx_no_excel.py`<br>`engine/exporters/alx_gfa_excel.py` | 1. 落地 4 张 S&OP 增量契约表 Pydantic 校验与向后兼容默认推导器。<br>2. 实现模式 B：双粒度（`monthly_18` / `hybrid_12w_15m`）18 个月产-仓-运联合 MIP 求解器，支持 4 套平衡策略比选与热力图台账输出。<br>3. 实现模式 A 前半段：60 表 ALX NO 与 33 表 ALX GFA 通用导出器（含 OOXML 补丁与零模板残留校验）。 | 1. 在无 S&OP 增量表与有完整增量表（含异构小案例）下均通过零硬编码与质量守恒校验。<br>2. 构造“旺季超单班产能且 DC 库容有限”的季节性测试案例，验证 4 策略成本与瓶颈差异，单次求解 `< 5s`。<br>3. 导出的 18 个月 NO 与 GFA `.xlsx` 通过工作表结构、`xl/sharedStrings.xml` 与零旧数据残留校验。 |
| **`M-S2`：ALX NO 结果解析 + 微观代表周标定 + 滚动承接** | `engine/parsers/alx_no_results.py`<br>`engine/sop/calibrator.py`<br>`engine/sop/rolling.py`<br>`web/api/routers/sop.py` | 1. 基于桌面版 ALX 实跑导出 NO 结果样本，精准实现 `alx_no_results.py` 解析与 A/B 双引擎偏差对账。<br>2. 实现代表周抽取交由 Simio L2 / L1 与 LMO/VRP 标定有效产能、装载率与月台吞吐并回写。<br>3. 对接月末快照与多版本需求对比，暴露 `/api/sop/*` 接口并持久化方案快照。 | 1. 真实 ALX NO 实跑结果可无损解析并与模式 B 同屏对账。<br>2. 代表周标定产生的产能/吞吐折损可定量传导引起 18 个月模型触发额外备货或增班。 |
| **`M-S3`：S&OP 会议决策看板与端到端实测** | `web/ui/src/pages/SopWorkbenchPage.tsx`<br>`tests/test_sop_18m.py` | 1. 构建 18 个月产-仓-运三资源负荷热力图（含月份下钻与预警高光）。<br>2. 支持 4 类平衡策略一键对比、A/B 模式切换、代表周标定系数预览与 18 个月 P&L/营运资本图表。<br>3. 复用导出器生成 S&OP 会议汇报 HTML/Excel 包。 | 1. `npm run build` 0 报错，`ruff` 与全量 `pytest` 全过。<br>2. 真实浏览器端到端验收：选择 18 个月案例 → 对比策略 A/B/C/D → 查看热力图爆红月份与 P&L 对比 → Console 与 HTTP 错误均为 0。 |

---

## 4. `M-S1` ~ `M-S3` 验收记录

- **代码与静态/单测验证（已在本地目标环境执行）**：
  - `ruff check engine scripts tests web`：`All checks passed!`（后端全部模块 0 告警）。
  - `pytest -v -m "not alx_live and not simio_live"`：前端构建前全量 52 项通过（1 项 `simio_live` 按标记跳过）；最终前端修复后复跑核心套 `tests/test_engine_decoupling.py` + `tests/test_m_s1_sop_18m.py` + `tests/test_m_s2_sop_alx_calibration.py` 共 11 项全部通过（含 100% 零案例硬编码扫描）。
  - `web/ui` 前端构建 `npm run build`（`tsc -b && vite build`）：0 报错生成 `web/ui/dist/` 生产产物。
- **模式 A（anyLogistix 3.4.3 桌面端实跑与跨引擎对账）**：
  - 导出工作簿 [sandbox_18m_sop_NO.xlsx](file:///c:/AI/Anylo/output/sop/sandbox_18m_sop_NO.xlsx)（60 表 NO）与 [sandbox_18m_sop_GFA.xlsx](file:///c:/AI/Anylo/output/sop/sandbox_18m_sop_GFA.xlsx)（33 表 GFA）；桌面端 ALX 3.4.3 已完成 `sandbox_18m_sop_NO` CPLEX Network Optimization 实跑并导出 14 张结果表至 [output/scenarios/NO/](file:///c:/AI/Anylo/output/scenarios/NO)。
  - [alx_no_results.py](file:///c:/AI/Anylo/engine/parsers/alx_no_results.py) 与 [SopWorkbenchPage.tsx](file:///c:/AI/Anylo/web/ui/src/pages/SopWorkbenchPage.tsx) 同屏实测对账：`Fill Rate` 差异 `0.0000`，18 个月营收偏差 `0.00%`，总成本偏差 `-0.11%`（计入 `Facility Expenses` 后与模式 B 可变成本同口径对照）。
- **Web 看板真实浏览器端到端验证（`http://127.0.0.1:8000/`）**：
  - 验证入口：[AppShell.tsx](file:///c:/AI/Anylo/web/ui/src/components/AppShell.tsx) 新增 `18月 S&OP 匹配`（`S&OP`），对接 [sop.py](file:///c:/AI/Anylo/web/api/routers/sop.py) 6 个 `/api/sop/*` 接口。
  - 全流程实测结果：40 个网络请求全部返回 `HTTP 200`，`JS Console Error = 0`，`HTTP >= 400 = 0`；覆盖默认 `CONSENSUS` 4 策略比选（策略 A `96.4%` vs 策略 D `100.0%`）、`M01`–`M18` 产-仓-运负荷热力图及单元格下钻、`UPSIDE_15` 需求版本切换、代表周物理标定传导（18 月总成本 `¥2,022.5 万 → ¥2,122.4 万`，运力溢出月数 `42 → 55 月`）、ALX NO 实跑对账与 `模式 A · ALX NO (CPLEX)` 视角切换，以及 Deep Slate 深色主题。

---

## 5. 阶段 S4（第一阶段）：ERP 只读联动、滚动防抖、冲突诊断与 Plan vs Actual 闭环

为将 S&OP 推向“与 ERP 联动的季度/月度战术级生产与运输联合规划闭环”，已完成第一阶段核心扩展：
1. **ERP 只读抽取与脏数据熔断门禁（`engine/erp/`）**：
   - `SqlErpReadOnlyConnector`（仅放行 `SELECT`/`WITH` 查询，强制拦截写操作）与 `FileErpDropConnector`（CSV/XLSX 目录抽取）。
   - `run_erp_circuit_breaker` 在求解前自动拦阻 6 类问题（外键孤儿、负值/非数、全空库存快照、锁定量大于总需求、非法单价/极值偏离、锁定工单超极限工时）。
2. **滚动时间栅栏、防抖动与不可行中文诊断（`engine/sop/planner.py`, `diagnostics.py`）**：
   - 支持 `frozen_months` 冻结锁定、`slushy_months` 协商区 L1 防抖惩罚与 `firm_work_orders` 已锁工单强制优先履约；
   - 引入高罚诊断松弛变量，遭遇硬能力/冻结冲突时不报 `INFEASIBLE` 崩溃，而是精确输出 `LINE_CAPACITY_BREACH`、`FIRM_WO_UNFULFILLED`、`FROZEN_ZONE_BROKEN`、`WAREHOUSE_HARD_OVERFLOW` 中文诊断及处置建议。
3. **Plan vs Actual 偏差归因与人工复核导出（`engine/sop/variance.py`, `engine/erp/exporter.py`）**：
   - `evaluate_plan_vs_actual` 逐月归因需求预测偏差（WAPE/Bias）、产线达产率与运费偏差，并给出下月产线有效工时折扣调整建议；
   - `export_sop_plan_for_erp_review` 输出 `erp_planned_production_orders.csv`、`erp_stock_transfer_orders.csv`、`tms_carrier_capacity_plan.csv` 与汇总 Excel 复核工作簿，支持看板 `/api/sop/{erp-check,export-erp-review,plan-vs-actual}` 与 CLI `erp-sync`/`export-erp`/`plan-vs-actual`。
