# Anylo 数据字典与跨层边界契约（v0.4）

> **对应方案**：`docs/solution-design.md`（v0.1）、`docs/engine-design.md`（v0.2）
> **生成与校验**：生成 `python scripts/generate_sandbox_data.py`（种子 `202701`）；导出任意案例 `python scripts/build_alx_scenario.py --case cases/sandbox_24w --all`；校验 `python scripts/validate_contracts.py`（6 大项全量通过）。
> **通用口径**：内部 `raw`/`canonical`/`cases/*/base/` 统一时间基准为 **ISO-8601 `Asia/Shanghai`（`+08:00`）时间戳**（精确到分钟），重量为 `kg`、体积为 `m3`、托盘为 `pallet`、内部货币为 `CNY`；导出至 anyLogistix 3.4.3 原生工作簿时，财务单位统一按案例 `cny_per_usd`（基线 `7.2`）换算为 **`USD`**。

---

## 1. 数据分层与声明式案例包总览

项目数据采用“**声明式案例包（`cases/`）+ 公共样本库（`data/`）**”组织；当前阶段 1 示例案例（**20 供应商 × 2 工厂 × 3 DC × 5 客户 × 6 成品 SKU + 10 原材料 × 24 周**，`2027-01-04` 至 `2027-06-20`，360 笔订单）已同步落地于 `cases/sandbox_24w/` 与 `data/`：

| 层级 | 目录 / 载体 | 文件清单与行数（不含表头） | 用途与校验要求 |
| :--- | :--- | :--- | :--- |
| **声明式案例包** | `cases/sandbox_24w/` | `case.yaml`、`base/`（11 份 CSV：`sites`、`products`、`bom`、`supplier_catalog`、`production_lines`、`changeover_matrix`、`transport_lanes_and_rates`、`inventory_policies`、`sourcing_rules`、`facility_expenses`、`customer_demand_orders`）、`scenarios/`（`baseline.yaml`、`shock_disruption.yaml`、`mitigation_buffer.yaml`） | 通用引擎输入入口；新项目仅需复制该结构替换数据与 YAML |
| **Raw 原始层** | `data/raw/` | `sandbox_config.json`、`production_lines.csv`（4）、`changeover_matrix.csv`（36）、`transport_lanes_and_rates.csv`（51）、`inventory_policies.csv`（38）、`bom.csv`（18）、`supplier_catalog.csv`（20）、`customer_demand_orders.csv`（360） | 原始沙盘输入；**只读**，脚本默认禁止覆盖 |
| **Canonical 统一契约层** | `data/canonical/` | `sites.csv`（30）、`products.csv`（16）、`orders_trace.csv`（360）、`plant_production_orders.csv`（360）、`shopfloor_wo_feedback.csv`（360）、`shopfloor_capacity_feedback.csv`（96）、`interplant_and_dc_flows.csv`（360）、`lastmile_schedule_and_constraints.csv`（360） | 强 Schema（Pydantic）与跨层守恒校验后的主数据与 **4 张核心边界契约表** |
| **原生模板基准** | `data/alx_export_template/` | `带产线切换的太阳能板生产.xlsx`（74 Sheets，3.4.3 SIM 基线）、`带产线切换的太阳能板生产 pARA.xlsx`（30 Sheets）、`酸奶厂（流体库）.xlsx`（74 Sheets） | **只读**：anyLogistix 3.4.3 导出的原生格式基准 |
| **Exchange 交换层** | `data/alx_exchange/`、`output/scenarios/` | `anylo_sandbox_baseline.xlsx`（74 个原生 Sheet）及各类派生场景 `.xlsx`、ALX 实跑导出结果表 | 用于与 anyLogistix 3.4.3 导入、运行与结果回流解析 |

---

## 2. 公共主数据与全链路溯源表

### 2.1 `sites`（节点主数据）
| 字段 | 类型 | 必填 | 主键 / 约束 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `site_id` | string | 是 | PK | 节点唯一编码（如 `PLT_SH`、`DC_BJ`、`CUST_001`） |
| `site_name` | string | 是 | 非空 | 直观业务名称 |
| `site_type` | enum | 是 | `SUPPLIER\|FACTORY\|DC\|CROSS_DOCK\|CUSTOMER` | 节点角色 |
| `latitude` / `longitude` | float | 是 | `[-90,90]` / `[-180,180]` | 地理坐标（GIS 与 LMO 必需） |
| `timezone` | string | 是 | IANA 时区 | 如 `Asia/Shanghai`，避免跨区时间窗错位 |
| `open_hours_json` | string(JSON) | 否 | 合法 JSON | 分作业类型营业时间窗（映射 ALX 操作营业时段） |
| `dock_gates_count` | int | 否 | `>= 0` | 装卸月台门数量（用于 LMO 月台约束） |

### 2.2 `products`（物料与单位换算主数据）
| 字段 | 类型 | 必填 | 主键 / 约束 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `sku_id` | string | 是 | PK | 产品/物料唯一编码 |
| `sku_name` | string | 是 | 非空 | 业务名称 |
| `product_family` | string | 是 | 非空 | 产品族 / 换型家族（用于换型矩阵分组与聚合） |
| `base_unit` | enum | 是 | `pcs\|kg\|m3\|pallet` | 基准计量单位 |
| `unit_weight_kg` | float | 是 | `> 0` | 单件毛重（用于 FTL 载重折算与吨公里计费） |
| `unit_volume_m3` | float | 是 | `> 0` | 单件体积（用于车厢容积约束） |
| `units_per_pallet` | float | 是 | `> 0` | 托盘换算系数（`Best Practices` 强制校验项） |
| `unit_value` | float | 否 | `>= 0` | 标准成本/货值（用于库存占用与缺货损失核算） |

### 2.3 `orders_trace`（全链路订单与批次溯源索引表）
| 字段 | 类型 | 必填 | 主键 / 约束 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `trace_id` | string | 是 | PK | 全链路唯一溯源 ID，贯通需求、车间工单、调拨与末端配送 |
| `customer_id` | string | 是 | FK → `sites.site_id` | 最终客户节点 |
| `sku_id` | string | 是 | FK → `products.sku_id` | 需求物料 |
| `order_qty` | float | 是 | `> 0` | 原始需求数量（`base_unit`） |
| `order_created_at` | datetime | 是 | ISO-8601 | 需求产生时刻 |
| `customer_due_at` | datetime | 是 | `>= order_created_at` | 客户期望/要求交付截止时间 |
| `scenario_id` | string | 是 | 非空 | 所属仿真/实验方案编号 |

---

## 3. 4 张核心跨层边界契约表（Shopfloor ↔ Inter-plant ↔ Last-Mile）

### 3.1 `plant_production_orders`（厂际/末端 → 车间下发）
> 承载来自厂际计划（`ALX NO` / `SIM`）的各厂分期生产任务，以及由末端（`ALX LMO`）截单时间倒推的车间最晚下线时间窗。

| 字段 | 类型 | 必填 | 校验规则 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `run_id` | string | 是 | PK 联合键 | 跨层编排运行批次 ID |
| `wo_id` | string | 是 | PK 联合键 | 车间生产工单号 |
| `trace_id` | string | 是 | FK → `orders_trace.trace_id` | 关联下游订单/调拨批次（合并批产可对应主溯源组） |
| `factory_id` | string | 是 | FK → `sites.site_id` | 目标生产工厂 |
| `sku_id` | string | 是 | FK → `products.sku_id` | 生产 SKU |
| `planned_qty` | float | 是 | `> 0` | 计划生产数量（`base_unit`） |
| `earliest_start_at` | datetime | 是 | ISO-8601 | 考虑上游物料/来料齐套后的最早可开工时间 |
| `shopfloor_due_at` | datetime | 是 | `>= earliest_start_at` | **最晚成品下线时间窗**（由 LMO `cut_off_time` 扣除干线与分拣耗时倒推） |
| `priority` | int | 是 | `1–100` | 排产优先级（数值越小越优先，体现末端时间窗紧迫度） |
| `iteration_round` | int | 是 | `>= 0` | 所属闭环迭代轮次 |

### 3.2 `shopfloor_execution_feedback`（车间 → 厂际回传）
> 由 `ShopfloorAdapter`（L0 / L1 / L2）在运行后回填，同时支持**工单级实际执行事件**（供闭环二注入 `ALX SIM` 与闭环三检验错班次）和**时段级有效产能折减汇总**（供闭环一反馈给 `ALX NO`）。

#### A. 工单级执行明细（`shopfloor_wo_feedback`）
| 字段 | 类型 | 必填 | 校验规则 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `run_id` | string | 是 | PK 联合键 | 运行批次 ID |
| `wo_id` | string | 是 | PK 联合键 | 对应 `plant_production_orders.wo_id` |
| `trace_id` | string | 是 | 非空 | 继承自下发工单，严禁丢失 |
| `adapter_level` | enum | 是 | `L0_ALX\|L1_PYTHON\|L2_EXTERNAL` | 产生该结果的车间引擎层级 |
| `actual_start_at` | datetime | 是 | ISO-8601 | 实际开工时刻 |
| `actual_finish_at` | datetime | 是 | `>= actual_start_at` | 实际成品下线时刻 |
| `completed_qty` | float | 是 | `>= 0` | 实际合格产出量 |
| `changeover_minutes` | float | 是 | `>= 0` | 本工单触发的换型耗时（分钟） |
| `queue_wait_minutes` | float | 是 | `>= 0` | 车间排队/阻塞等待耗时（分钟） |
| `delay_minutes` | float | 是 | 可正可负 | 相对于 `shopfloor_due_at` 的偏差（`>0` 表示逾期） |
| `delay_reason_code` | enum | 否 | `NONE\|CHANGEOVER\|BREAKDOWN\|WIP_BLOCK\|MATERIAL_SHORT` | 延误归因编码 |

#### B. 时段级有效产能汇总（`shopfloor_capacity_feedback`）
| 字段 | 类型 | 必填 | 校验规则 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `run_id` | string | 是 | PK 联合键 | 运行批次 ID |
| `factory_id` | string | 是 | PK 联合键 | 工厂编码 |
| `period_id` | string | 是 | PK 联合键 | 对齐 `ALX NO` 的 `Periods` 编码 |
| `line_or_family_id` | string | 是 | PK 联合键 | 产线或产品族标识 |
| `nominal_cap_hours` | float | 是 | `> 0` | 名义可用工时 |
| `changeover_loss_hours` | float | 是 | `>= 0` | 仿真统计的换型损失工时 |
| `downtime_loss_hours` | float | 是 | `>= 0` | 故障/维保/阻塞损失工时 |
| `effective_cap_ratio` | float | 是 | `(0, 1]` | 有效产能折减系数，用于反馈更新 `ALX NO` 产能上限 |

### 3.3 `interplant_and_dc_flows`（厂际 ↔ 末端衔接）
> 记录经 `ALX NO/SIM` 计算后的厂际调拨、DC 接收入库、等待发运以及库存快照，是连接闭环二与闭环三的中间台账。

| 字段 | 类型 | 必填 | 校验规则 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `run_id` | string | 是 | PK 联合键 | 运行批次 ID |
| `flow_id` | string | 是 | PK 联合键 | 调拨/发运流转记录 ID |
| `trace_id` | string | 是 | 非空 | 关联溯源 ID |
| `origin_site_id` | string | 是 | FK → `sites.site_id` | 起点（工厂或上游 DC） |
| `dest_site_id` | string | 是 | FK → `sites.site_id` | 终点（下游 DC 或越库点） |
| `sku_id` | string | 是 | FK → `products.sku_id` | 物料编码 |
| `shipped_qty` | float | 是 | `> 0` | 发运数量 |
| `transport_mode` | enum | 是 | `FTL\|LTL\|PARCEL\|RAIL` | 运输模式（计费与容量校验用） |
| `depart_at` | datetime | 是 | ISO-8601 | 实际发车时刻 |
| `arrive_at` | datetime | 是 | `>= depart_at` | 到达终点时刻 |
| `dc_ready_at` | datetime | 是 | `>= arrive_at` | 下游 DC 收货分拣完成、可交付末端装车的时刻 |
| `stockout_flag` | bool | 是 | `true\|false` | 是否发生缺货等待 |

### 3.4 `lastmile_schedule_and_constraints`（末端 → 厂际/车间反推）
> 承载 `ALX LMO`（或外部 VRP 求解器）产出的末端排班结果与反向约束（截单时间、月台排队与错班次迟交明细）。

| 字段 | 类型 | 必填 | 校验规则 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `run_id` | string | 是 | PK 联合键 | 运行批次 ID |
| `shipment_id` | string | 是 | PK 联合键 | 末端配送车次/Milk Run ID |
| `trace_id` | string | 是 | PK 联合键 | 随车履约订单溯源 ID |
| `dc_site_id` | string | 是 | FK → `sites.site_id` | 始发 DC / 装车点 |
| `customer_id` | string | 是 | FK → `sites.site_id` | 收货客户 |
| `vehicle_type` | string | 是 | 非空 | 车型 |
| `cut_off_at` | datetime | 是 | ISO-8601 | **本波次装车截单时刻**（反向推导上游节拍的锚点） |
| `gate_wait_minutes` | float | 是 | `>= 0` | 月台门排队等待耗时（分钟） |
| `planned_depart_at` | datetime | 是 | `>= cut_off_at` | 计划发车时刻 |
| `actual_delivery_at` | datetime | 是 | `>= planned_depart_at` | 实际送达客户时刻 |
| `missed_cutoff_flag` | bool | 是 | `true\|false` | 是否因上游晚到错过本波次 `cut_off_at` 顺延至下班次 |
| `late_minutes` | float | 是 | `>= 0` | 相对 `orders_trace.customer_due_at` 的末端迟交分钟数 |

---

## 4. 与 anyLogistix 3.4.3 / 3.4.6 原生表的字段映射与校验红线

以下对照表基于对桌面版 `3.4.3` 导出模板（`data/alx_export_template/`）与 Server `3.4.6` 文档的核验整理：

| 本项目契约对象 / 概念 | anyLogistix 3.4.3 / 3.4.6 对应表 | 对接方向与映射要点 |
| :--- | :--- | :--- |
| `sites`（20 供应商 / 2 工厂 / 3 DC / 5 客户） | `Locations`、`Suppliers`、`Factories`、`Distribution Centers`、`Customers`、`Icons` | 统一绑定 `{site_id}_LOC` 坐标；`Icons` 补齐 `319=DC`、`320=FACTORY`、`321=CUSTOMER`、`322=SUPPLIER` |
| `products` + `bom` + `supplier_catalog` | `Products`、`BOM`、`BOM Components`、`Sourcing`、`Sourcing Sources` | 16 个物料（6 成品 + 10 原材料，统一 `pcs`），导出时货币按 `1 USD = 7.2 CNY` 折算；每类原材料配 2 家双源供应商 |
| `plant_production_orders` | `Production`、`Production Lines`、`Factories PPP`、`Periods` | 闭环一时更新 `Production`/`Periods` 能力约束；闭环三将倒推的 `shopfloor_due_at` 映射为车间排产优先级 |
| `shopfloor_execution_feedback` | `Production Changeovers`、`Production Lines Changeovers`、`Events` | 30 个非对角成品换型组合（`Triangular / Min Max Mode` 布局）关联至 4 条产线；扰动事件转为 `Events` |
| `interplant_and_dc_flows` | `Vehicle Types`、`Paths`、`Shipping`、`Shipping Destinations`、`Inventory`、`Demand` | 严格区分上游 LTL / 厂际 FTL / 末端配车；DC 与工厂原材料使用 `InventoryPolicyMinMax`，工厂成品使用 `InventoryPolicyOnDemand` |
| `lastmile_schedule_and_constraints` | `Milk Runs`、`Shipping`、`Demand`、`Loading and Unloading Gates`、`Time Windows` | 注意模板中月台门与时间窗表默认留空（保留表头），细节时间窗暂由 `canonical/sites.csv` 与 `lastmile_schedule_and_constraints.csv` 承载 |
| `facility_expenses`（可选通用表） | `Facility Expenses`（8 列） | 映射 `otherCost`（固定日营运费用）、`facilityCost`（单位面积/存储费）、`carryingCost`（库存持有费），按汇率换算为 `USD` |
| `events` / 场景补丁（可选通用表） | `Events`（13 列 `SIM_Risk_Analysis` 格式） | 支持 `FacilityStateChange`（停机+延迟恢复）、`DemandCoefficient`（需求脉冲）、`PathStateChange`（线路中断），自动对齐 `M/d/yy HH:mm:ss` |

### 声明式案例包补充表与纯图边表规范（`cases/<case_id>/base/`，阶段 S5 升级）
> **核心原则（Deny by Default）**：自阶段 S5 起，系统以以下 3 张稀疏许可图边表为唯一正式拓扑输入（`strict_graph_mode: true`）。未在边表中声明的「供货资质 / 制造资质 / 流通通路」一律禁止，不再进行“默认允许”或“不兼容就兜底”推导；原 `supplier_catalog.csv` 与 `sourcing_rules.csv` 已降级为旧格式兼容只读视图。

- **`supply_edges.csv`（供应商→工厂→原料供应资格边）**：
  - 必填列：`edge_id`、`supplier_id`（FK `SUPPLIER`）、`factory_id`（FK `FACTORY`）、`raw_sku_id`（FK `products`）、`role`（`SOLE|PRIMARY|BACKUP`）、`priority_rank`（`>=1`）、`unit_cost_cny`、`lead_time_hours`、`reliability_pct`（`0~100`）
  - 可选列：`max_monthly_capacity_qty`（空代表不限月产能）、`min_share_pct` / `max_share_pct`（`0~1`，同厂同料采购份额线性上下限）、`min_order_qty`（配合 `SupplierMoqHook` 使用）
- **`manufacturing_edges.csv`（工厂→产线→成品 SKU 制造能力边）**：
  - 必填列：`edge_id`、`factory_id`、`line_id`、`sku_id`、`bom_id`（可空）、`role`（`EXCLUSIVE|PRIMARY|BACKUP`）、`priority_rank`、`rate_units_per_hour`（`>0`）、`processing_cost_cny_per_unit`、`yield_rate`（`(0, 1]`，按 `bom_qty / yield_rate` 折算原料消耗）
- **`distribution_edges.csv`（起运地→目的地→成品 SKU 流通路由边）**：
  - 必填列：`edge_id`、`origin_site_id`、`dest_site_id`、`sku_id`（具体 SKU 或 `*` 表示该通路全成品许可）、`role`（`EXCLUSIVE|PRIMARY|BACKUP`）、`priority_rank`、`sourcing_policy`（`SINGLE|PRIORITY|SPLIT_RATIO|CLOSEST`）
  - 可选列：`split_ratio`、`min_share_pct` / `max_share_pct`、`lane_id`
- **`facility_expenses.csv`**（可选）：`facility_id`、`expense_type`（`otherCost|facilityCost|carryingCost`）、`value_cny`、`time_unit`、`product_unit`。
- **`events.csv`**（可选，或由 `scenarios/*.yaml` 声明）：`event_id`、`name`、`event_type`（`FacilityStateChange|DemandCoefficient|PathStateChange`）、`target_kind`、`target_object`、`new_state`、`coefficient`、`occurrence_type`（`Date|Delay|Random`）、`occurrence_at`、`end_at`、`delay_days`、`trigger`、`probability`。

### 强制校验红线（由 `engine/contracts.py` 与测试在导入 ALX 前拦截）
1. **外键与孤儿节点检查**：所有 `origin_site_id`、`dest_site_id`、`sku_id`、`trace_id` 及 BOM / 供应商关系必须闭环存在。
2. **FTL / LTL 与单位闭合检查**：凡运输策略为 `FTL` 的流向，对应 `products` 与 `transport_lanes_and_rates` 必须具有合法非零的车辆容量与托盘换算系数；导出至 ALX 时财务单位必须为原生支持的 `USD`（无 `EUR`/`CNY` 混用）。
3. **74-Sheet 模板与 `Agenda` 完整检查**：导出 Excel 对接 ALX 时，必须保留全部 74 张表的先后顺序、原始列头与 `Agenda` 索引，未使用的表保持仅含表头的空表，且清除所有旧模板名称残留。
4. **总量守恒检查**：同一 `run_id` 下，`orders_trace`、`plant_production_orders`、`shopfloor_wo_feedback`、`interplant_and_dc_flows` 数量严格守恒；全链路延迟归因四段之和须等于客户实际交付相对下单的总历经时间。
