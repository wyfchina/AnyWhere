# ALX 3.4.3 工作簿表与字段盘点

## 目的与证据边界

本盘点用于 P3 输入界面重新设计。它记录本地模板和案例输入 Excel 中实际观察到的工作表名与表头，帮助识别业务对象、参数及其关联。工作表名和字段名是本地文件的实测证据。界面分类和字段背后的业务关系是基于名称、条件字段及样例行结构形成的产品设计推断，仍应由业务负责人确认。

本轮只读解析了 10 份 data/alx_export_template/ 模板和 15 份 output/alx/ 下的 ALX 输入工作簿，共观察到 91 种工作表、553 个表-字段组合和 204 个不同表头文字。Col 1 等通用列名在不同类型行中含义不同，不能作为独立业务字段展示。工作簿没有显式 Excel 数据验证列表，枚举与条件参数主要需按行类型、策略类型和配套对象关系解释。文件中的案例值没有复制到本清单。

以上统计是本地样本覆盖，不代表 ALX 所有版本/实验类型的完整 schema，也不代表 Anylo 已实现同等功能。Server 3.4.6 参考资料不用于证明桌面 3.4.3 的表格行为。

## 界面业务分类建议

分类目标是让用户按业务任务找入口。Excel 表不直接等于界面页面，一个页面可以汇集多张关联表。

| 界面领域 | 业务任务 | ALX 工作表 |
| --- | --- | --- |
| 站点与空间 | 定义设施、客户/供应商角色、地理位置与分组。 | Locations、Location Groups、Location Groups Locations、Customers、Distribution Centers、Factories、Suppliers、Suppliers Products、Groups、Groups Customers、Groups Groups、Groups Sites、Groups Suppliers |
| 产品与计量 | 维护物料、产品组、单位及换算。 | Products、Product Groups、Product Groups Products、Units、Unit Conversions、Project Units、Project Unit Conversions |
| 需求与履约 | 表达客户需求计划、历史/预测需求、批量与补货订货限制。 | Demand、Demand Forecast、Historic Demand、Sale Batch、Ordering Rules |
| 寻源与补货 | 定义供货来源优先级，以及站点-产品的库存策略。 | Sourcing、Sourcing Sources、Inventory |
| 生产与物料 | 维护 BOM、产能、生产线与产品切换。 | BOM、BOM By-Products、BOM Components、Factories PPP、Production、Production Batch、Production Changeovers、Production Lines、Production Lines Changeovers |
| 运输与发运 | 维护路径、车辆/车队、运输策略、发运时间和多站配送。 | Paths、Vehicle Types、Fleets、Vehicle Selection Mode、Shipping、Shipping Days of Week、Shipping Destinations、Milk Runs、Milk Runs Destination |
| 日历与作业 | 维护周期、时间窗、装卸月台及作业时间。 | Periods、Period Groups、Period Groups Periods、Time Windows、Time Windows Days of Week、Loading and Unloading Gates、Loading and Unloading Gates VT、Processing Time |
| 财务与排放 | 维护费用、支付、运输/设施/加工成本和排放。 | CO2 from Facilities、CO2 from Processing、Cash Accounts、Cash Accounts Facilities、Facility Expenses、Payment Terms、Processing Cost、Tariffs |
| 情景与风险 | 维护情景属性、扰动事件、站点状态变化和方案变体。 | Scenario settings、Events、Site States Changes、Variations |
| 优化模型 | 维护目标、约束、变量、表达式及流量/存储限制。 | Assets Constraints、Custom Constraints、Indicator Constraints、Limiter Expressions、Linear Expression Variables、Linear Expressions、Linear Ranges、Linear Ranges Expressions、Objective Members、Objective Members Expressions、Piecewise Functions、Product Flows、Product Flows Vehicle Types、Product Storages、Step Functions |
| 实验与范围 | 配置实验、指标/仪表板、以及 LMO 纳入/排除范围。 | Experiments、Experiment Dashboards、Experiment Metrics、Experiment Processors、Experiment Statistics Settings、LMO Products Excluded、LMO Sites Excluded、LMO Vehicle Types Excluded |
| 交换辅助 | 描述工作簿目录与图标等辅助对象。 | Agenda、Icons |

## 工作表与字段目录

字段按同名工作表在全部样本中的表头取并集。表头顺序及文件间差异没有在此展开。动态列的真实语义必须同时读取类型列和同行的动态列值。字段清单不等同于 Anylo canonical schema。

| 业务领域 | ALX 工作表 | 样本文件覆盖 | 观察到的字段 |
| --- | --- | ---: | --- |
| 站点与空间 | Locations | 25/25 | ID、Code、Name、City、Region、Country、Address、Latitude、Longitude、Autofill Coordinates |
| 站点与空间 | Location Groups | 24/25 | ID、Name |
| 站点与空间 | Location Groups Locations | 24/25 | Location Groups ID、Contents |
| 站点与空间 | Customers | 25/25 | ID、Name、Type、Location、Inclusion Type、Icon |
| 站点与空间 | Distribution Centers | 24/25 | ID、Name、Type、Location、Inclusion Type、Icon、Initially Open、Capacity、Capacity Unit、Priority、Aggregate Orders by Location |
| 站点与空间 | Factories | 25/25 | ID、Name、Type、Location、Inclusion Type、Icon、Initially Open、Production Orders Priority、Priority Exceptions、Capacity、Capacity Unit、Priority、Aggregate Orders by Location |
| 站点与空间 | Suppliers | 25/25 | ID、Name、Type、Location、Inclusion Type、Icon、Initially Open |
| 站点与空间 | Suppliers Products | 4/25 | Suppliers ID、Contents |
| 站点与空间 | Groups | 24/25 | ID、Name、Description |
| 站点与空间 | Groups Customers | 24/25 | Groups ID、Contents |
| 站点与空间 | Groups Groups | 24/25 | Groups ID、Contents |
| 站点与空间 | Groups Sites | 24/25 | Groups ID、Contents |
| 站点与空间 | Groups Suppliers | 24/25 | Groups ID、Contents |
| 产品与计量 | Products | 25/25 | ID、Name、Unit、Selling Price、Cost、Currency |
| 产品与计量 | Product Groups | 24/25 | ID、Name |
| 产品与计量 | Product Groups Products | 24/25 | Product Groups ID、Contents |
| 产品与计量 | Units | 24/25 | ID、Name |
| 产品与计量 | Unit Conversions | 24/25 | ID、Product、Amount from、Amount to、Unit to |
| 产品与计量 | Project Units | 25/25 | Enabled Units、Unit Type |
| 产品与计量 | Project Unit Conversions | 25/25 | description、inclusionType、unitFrom、unitTo、coefficientFrom、coefficientTo |
| 需求与履约 | Demand | 25/25 | ID、Customer、Product、Demand Type、Col 1、Col 2、Col 3、Col 4、Col 5、Col 6、Col 7、Col 8、Col 9、Col 10、Time Period、Inclusion Type、Revenue、Down Penalty、Up Penalty、Currency、Col 11、Col 12、Col 13、Expected Lead Time、Time Unit、Minimum Split Ratio、Backorder Policy |
| 需求与履约 | Demand Forecast | 15/25 | ID、Facility、Product、Type、Time Period |
| 需求与履约 | Historic Demand | 2/25 | ID、Date、Quantity |
| 需求与履约 | Sale Batch | 20/25 | ID、Source、Product、Price (per unit)、Currency、Type、Batch Size、Step Size、Time Period |
| 需求与履约 | Ordering Rules | 15/25 | ID、Destination、Product、Rule、Limit, units |
| 寻源与补货 | Sourcing | 20/25 | ID、Delivery Destination、Product、Source、Time Period、Inclusion Type、Type |
| 寻源与补货 | Sourcing Sources | 16/25 | Sourcing ID、Contents |
| 寻源与补货 | Inventory | 16/25 | ID、Facility、Product、Policy Type、Col 1、Col 2、Col 3、Col 4、Col 5、Col 6、Initial Stock, units、Periodic Check、Period、First Periodic Check、Policy Basis、Stock Calculation Window、Time Unit、Minimum Split Ratio、Time Period、Inclusion Type |
| 生产与物料 | BOM | 21/25 | ID、Name、End Product、Quantity |
| 生产与物料 | BOM By-Products | 20/25 | BOM ID、Product、Quantity |
| 生产与物料 | BOM Components | 21/25 | BOM ID、Product、Quantity |
| 生产与物料 | Factories PPP | 16/25 | Factories ID、Product、Priority |
| 生产与物料 | Production | 21/25 | ID、Label、Site、Product、BOM、Production Cost、Currency、Min Throughput、Max Throughput、Fixed、Fixed Value、Down Penalty、Up Penalty、CO2 per product、Time Period、Inclusion Type、Type、Col 1、Col 2、Col 3、Col 4、Col 5、Col 6、Production Line、Line Allocation |
| 生产与物料 | Production Batch | 15/25 | ID、Source、Product、Type、Batch Size、Step Size、Round Up to Batch、Production Cost (per unit)、Currency、Production Time (per unit)、Time Unit、Time Period |
| 生产与物料 | Production Changeovers | 16/25 | ID、Name、Current Product、New Product、Time、Col 1、Col 2、Col 3、Col 4、Time Unit、Cost、Currency、Inclusion Type |
| 生产与物料 | Production Lines | 16/25 | ID、Name、Factory、Quantity、Inclusion Type |
| 生产与物料 | Production Lines Changeovers | 16/25 | Production Lines ID、Contents |
| 运输与发运 | Paths | 21/25 | ID、From、To、Cost Calculation、Col 1、Col 2、Col 3、Col 4、Col 5、Col 6、Currency、Distance、Distance Unit、Transportation Time、Col 7、Col 8、Time unit、Straight、Vehicle Type、Transportation Policy、Min Load, ratio、Time Period、Inclusion Type、Col 9、Col 10、Col 11、Col 12、Time Unit、Name |
| 运输与发运 | Vehicle Types | 21/25 | ID、Name、Capacity、Capacity Unit、Speed、Col 1、Col 2、Speed Unit |
| 运输与发运 | Fleets | 15/25 | ID、Facility、Vehicle Type、Quantity、Cost、Currency、Time Unit |
| 运输与发运 | Vehicle Selection Mode | 15/25 | ID、From、To、Type |
| 运输与发运 | Shipping | 16/25 | ID、Sources、Product、Vehicle Type、Type、Col 1、Col 2、Priority、Start Time、End Time、Time Period、Inclusion Type |
| 运输与发运 | Shipping Days of Week | 15/25 | Shipping ID、Name |
| 运输与发运 | Shipping Destinations | 16/25 | Shipping ID、Contents |
| 运输与发运 | Milk Runs | 15/25 | ID、Source、Vehicle Type |
| 运输与发运 | Milk Runs Destination | 15/25 | Milk Runs ID、Contents |
| 日历与作业 | Periods | 25/25 | ID、Name、Start、End、Demand Coefficient |
| 日历与作业 | Period Groups | 24/25 | ID、Name |
| 日历与作业 | Period Groups Periods | 24/25 | Period Groups ID、Contents |
| 日历与作业 | Time Windows | 15/25 | ID、Facility、Operation、Start Time、End Time、Time Period |
| 日历与作业 | Time Windows Days of Week | 15/25 | Time Windows ID、Name |
| 日历与作业 | Loading and Unloading Gates | 15/25 | ID、Name、Facility、Type、Number of Gates、Units、Processing Time、Time Unit、Col 1、Col 2 |
| 日历与作业 | Loading and Unloading Gates VT | 15/25 | Loading and Unloading Gates ID、Contents |
| 日历与作业 | Processing Time | 15/25 | ID、Facility、Product、Type、Units、Time、Time Unit |
| 财务与排放 | CO2 from Facilities | 20/25 | ID、Facility、CO2 Emissions、CO2 Produced、Time Unit、Product Unit、Time Period |
| 财务与排放 | CO2 from Processing | 20/25 | ID、Facility、Product、Processing Type、Units、CO2 Produced、Time Period |
| 财务与排放 | Cash Accounts | 15/25 | ID、Name、Initial Cash、Currency、Interest |
| 财务与排放 | Cash Accounts Facilities | 15/25 | Cash Accounts ID、Contents |
| 财务与排放 | Facility Expenses | 20/25 | ID、Facility、Expense Type、Value、Currency、Time Unit、Product Unit、Time Period |
| 财务与排放 | Payment Terms | 15/25 | ID、Seller、Buyer、Product、Deferment Period、Time Unit、Down Payment Ratio、Time Period |
| 财务与排放 | Processing Cost | 20/25 | ID、Facility、Product、Type、Units、Cost、Currency、Time Period |
| 财务与排放 | Tariffs | 20/25 | ID、From、To、Product、Tariff Type、Ad Valorem、Fixed、Product Unit、Currency、Time Period、Inclusion Type |
| 情景与风险 | Scenario settings | 25/25 | Property、Value |
| 情景与风险 | Events | 15/25 | ID、Name、Event Type、Occurrence Type、Occurrence Time、Trigger、Probability、Col 1、Col 2、Col 3、Col 4、Col 5、Col 6 |
| 情景与风险 | Site States Changes | 20/25 | ID、Site、Time Period、New Site State |
| 情景与风险 | Variations | 15/25 | Experiment、Variation ID、Property、Parameter、Value |
| 优化模型 | Assets Constraints | 5/25 | ID、Group、Min、Max、Time Period、Inclusion Type |
| 优化模型 | Custom Constraints | 5/25 | Left-Hand Side、Type、Right-Hand Side、Inclusion Type |
| 优化模型 | Indicator Constraints | 5/25 | ID、If、Then、Inclusion Type |
| 优化模型 | Limiter Expressions | 5/25 | Limiter ID、Type、Object ID |
| 优化模型 | Linear Expression Variables | 5/25 | Name、Type、Lower Bound、Upper Bound、Inclusion Type |
| 优化模型 | Linear Expressions | 5/25 | id、Type、Coefficient、Variable |
| 优化模型 | Linear Ranges | 5/25 | ID、Name、Lower Bound、Expression、Upper Bound |
| 优化模型 | Linear Ranges Expressions | 5/25 | id、Type、Coefficient、Variable |
| 优化模型 | Objective Members | 5/25 | ID、Name、Expression、Add to Objective、Inclusion Type |
| 优化模型 | Objective Members Expressions | 5/25 | id、Type、Coefficient、Variable |
| 优化模型 | Piecewise Functions | 5/25 | id、Expression、Quantity、Value |
| 优化模型 | Product Flows | 5/25 | ID、Label、Source、Expand Sources、Destination、Expand Destinations、Product、Expand Products、Min Throughput、Max Throughput、Fixed、Fixed Value、Product Unit、Down Penalty、Up Penalty、Currency、Distance Limit、Distance Unit、Time Limit、Time Unit、Time Period、Expand Periods、Inclusion Type |
| 优化模型 | Product Flows Vehicle Types | 5/25 | Product Flows ID、Contents |
| 优化模型 | Product Storages | 5/25 | ID、Label、Facility、Expand Facilities、Product、Expand Products、Initial Stock, units、Min Stock、Safety Stock、Max Stock、Fixed、Fixed Value、Understock Penalty、Safety Stock Penalty、Overstock Penalty、Currency、Product Unit、Time Period、Expand Periods、Inclusion Type |
| 优化模型 | Step Functions | 5/25 | id、Expression、Quantity、Value |
| 实验与范围 | Experiments | 25/25 | Experiment、Property、Value、Value 1 |
| 实验与范围 | Experiment Dashboards | 25/25 | Experiment、Page Name、Chart Name、Chart ID、Property、Value、Value 1 |
| 实验与范围 | Experiment Metrics | 25/25 | Experiment、Metric Index、Property、Value |
| 实验与范围 | Experiment Processors | 24/25 | Experiment、Processor Type、Property、Value |
| 实验与范围 | Experiment Statistics Settings | 25/25 | Experiment、Statistics Name、Property、Value、Value 1 |
| 实验与范围 | LMO Products Excluded | 15/25 | name |
| 实验与范围 | LMO Sites Excluded | 15/25 | name |
| 实验与范围 | LMO Vehicle Types Excluded | 15/25 | name |
| 交换辅助 | Agenda | 25/25 | Table Name、Sheet Name |
| 交换辅助 | Icons | 25/25 | id、Facility Type、Red、Green、Blue |

## 动态字段与解释限制

- Demand、Inventory、Paths、Production、Shipping、Events 等表含类型/策略选择字段和 Col n 动态参数。界面应将它们显示为类型对应的命名表单字段，并保存明确的内部字段映射，避免把 Col 1 原样展示给用户。
- Scenario settings 使用 Property / Value 结构，具体属性名不是固定列。应将已知属性注册到情景设置面板，并把未知项作为可审阅的扩展属性处理。
- 工作簿中的 ID、名称、位置、产品、期间和运输对象形成跨表引用。表格设计需要引用选择器、可定位的缺失引用提示和关联对象导航。
- 大量实验统计、仪表板和处理器配置不是普通主数据录入。它们应归入实验配置或结果呈现流程，不宜塞进网络主表。
- 字段的业务单位、默认值、必填条件、允许范围、主外键约束应从本地模板、代码契约及 ALX 3.4.3 实际验证分别核实。本清单不会仅凭字段名臆造这些规则。

## 样本文件

- data/alx_export_template/gfa/冷链.xlsx
- data/alx_export_template/gfa/冷链（多梯队）.xlsx
- data/alx_export_template/lmo_gis/欧洲分销网络（GIS 路线匹配）.xlsx
- data/alx_export_template/no/DC 最低存储量（有指标约束）.xlsx
- data/alx_export_template/no/主规划.xlsx
- data/alx_export_template/no/仓库 VS 跨站优化.xlsx
- data/alx_export_template/sim/带产线切换的太阳能板生产 pARA.xlsx
- data/alx_export_template/sim/带产线切换的太阳能板生产.xlsx
- data/alx_export_template/sim/木材生产.xlsx
- data/alx_export_template/sim/酸奶厂（流体库）.xlsx
- output/alx/benchmarks/bm_t1_single_chain/input/bm_t1_single_chain_ALX_SIM.xlsx
- output/alx/benchmarks/bm_t2_multi_route_failover/input/bm_t2_multi_route_failover_ALX_SIM.xlsx
- output/alx/benchmarks/bm_t3_changeover_bottleneck/input/bm_t3_changeover_bottleneck_ALX_SIM.xlsx
- output/alx/benchmarks/bm_t4_bom_shortage/input/bm_t4_bom_shortage_ALX_SIM.xlsx
- output/alx/benchmarks/bm_t5a_lost_sales/input/bm_t5a_lost_sales_ALX_SIM.xlsx
- output/alx/benchmarks/bm_t5b_ftl_consolidation/input/bm_t5b_ftl_consolidation_ALX_SIM.xlsx
- output/alx/benchmarks/bm_t7_lmo_vrp/input/bm_t7_lmo_vrp_ALX_LMO.xlsx
- output/alx/benchmarks/bm_t8_risk_analysis/input/bm_t8_risk_analysis_ALX_RISK.xlsx
- output/alx/benchmarks/P0.1_OTIF_validation/input/P0.1_OTIF_validation_ALX_SIM.xlsx
- output/alx/benchmarks/P0.2_RISK_validation/input/P0.2_RISK_validation_ALX_RISK.xlsx
- output/alx/sandbox_24w/inputs/gfa/sandbox_18m_sop_GFA.xlsx
- output/alx/sandbox_24w/inputs/no/sandbox_18m_sop_NO.xlsx
- output/alx/sandbox_24w/inputs/sim/baseline.xlsx
- output/alx/sandbox_24w/inputs/sim/mitigation_buffer.xlsx
- output/alx/sandbox_24w/inputs/sim/shock_disruption.xlsx

