# ALX `NO_Master_Planning` 实调 `run_no_plan()` 对账

- 引擎入口：`engine/no/kernel.py::run_no_plan(model_input, config)；阶段 A solution_pool_size=3，阶段 B solution_pool_size=1（按 ALX 选址固定）`
- 阶段 A 求解状态：`OPTIMAL`，求解器 `GUROBI`，MIP Gap `3.676767557696886e-15`，耗时 `0.62s`
- 启用模块：`flow_balance, demand_fulfillment, inventory_carry, bom_production, shift_capacity, warehouse_capacity, transport_pools, rolling_stability, facility_open_close, assets_constraints, custom_constraints, tariffs_and_finance, piecewise_pricing, safety_stock, outage_windows, share_bounds`
- 输入指纹：`7550e8c22b45b22512b535beb4e3787f1282658ea99ccbc3298bdea573eac463`；配置指纹：`838f624090ed2d100324dbc8fe15190b6febe1dd9efce5f3e1a2644a585851c6`
- 目标自洽差（成本分解 − 求解器目标）：`5.821e-11`
- KPI 门禁：`True`
- 阶段 A 告警：`[]`（2.4-j 起「未证明最优」判定带 1e-9 容差，Gurobi 在 Gap=0 下的 ~1e-15 浮点噪声不再误报）

## 1. 装载规模与口径验证

- 输入规模：`{"periods": 12, "nodes": 110, "arcs": 131, "skus": 1, "demands": 1200, "inventories": 10, "facilities": 9, "assets_constraints": 1, "arcs_by_class": {"factory_to_dc": 3, "dc_to_warehouse": 18, "warehouse_to_customer": 110}, "observed_wh_to_customer_arcs": 110, "potential_wh_to_customer_arcs": 600}`
- Paths 费率：`{"Laval location -> DCs": {"rate": 0.02, "amount_unit": "m³", "straight": false, "min_load_ratio": 0.0, "vehicle_policy": "LTL"}, "DCs -> Warehouses": {"rate": 0.05, "amount_unit": "m³", "straight": false, "min_load_ratio": 0.0, "vehicle_policy": "LTL"}, "Warehouses -> Customers": {"rate": 0.09, "amount_unit": "m³", "straight": false, "min_load_ratio": 0.0, "vehicle_policy": "LTL"}}`
- CT1「Transportation Cost, per item」与「费率 × 距离 × 0.007」最大差：`5.551e-17`
- 同一弧跨迭代距离冲突：`[]`
- 产能推导：`{"alx_max_throughput": 3200.0, "alx_min_throughput": 0.0, "hours_per_shift_month": 160.0, "base_shifts": 1, "rate_units_per_hour": 20.0, "implied_cap_units_per_period": 3200.0, "processing_cost_cny_per_unit": 11.0, "product_cost": 0.0, "selling_price": 30.0}`
- 持货费率推导：`{"avg_days_per_period": 30.416666666666668, "carrying_daily": {"Laval": 1.0, "DCs": 0.2, "Warehouses": 0.7}, "engine_rate_per_unit_period": {"Laval": 0.21291666666666667, "Site 1": 0.14904166666666668, "Site 2": 0.14904166666666668, "Site 3": 0.14904166666666668, "Site 4": 0.14904166666666668, "Site 5": 0.14904166666666668, "Site 6": 0.14904166666666668, "DC Auxerre": 0.04258333333333334, "DC Limoges": 0.04258333333333334, "DC Orleans": 0.04258333333333334}}`

## 2. 需求交叉核对（输入聚合 vs CT10 迭代 1）

`{"input_vs_satisfied": {"engine_keys": 1200, "alx_keys": 1200, "common_keys": 1200, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}, "input_vs_demand_min": {"engine_keys": 1200, "alx_keys": 1200, "common_keys": 1200, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}, "input_vs_demand_max": {"engine_keys": 1200, "alx_keys": 1200, "common_keys": 1200, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}, "total_input": 37074.0, "total_ct10_satisfied": 37074.0}`

## 3. 阶段 A：Top-3 解池（`solution_pool_size=3`）

- ALX 目标值：`{"1": 443256.0290732037, "2": 442462.1494097512, "3": 441051.81183984573}`
- ALX 各迭代关闭的 DC：`{"1": ["DC Auxerre", "DC Limoges"], "2": ["DC Limoges", "DC Orleans"], "3": ["DC Auxerre", "DC Orleans"]}`

| 引擎候选 | 状态 | MIP Gap | 引擎利润 | 保留 DC | 配对 ALX 迭代 | ALX 目标 | 利润差 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | OPTIMAL | 3.677e-15 | 443,273.739773 | DC Orleans | 1 | 443,256.029073 | 17.710700 |
| 2 | OPTIMAL | 3.677e-15 | 443,221.733559 | DC Auxerre, DC Orleans | — | — | — |
| 3 | OPTIMAL | 3.940e-15 | 443,218.756229 | DC Auxerre, DC Orleans | — | — | — |

候选 2/3 的逐期开仓结构（与 ALX 迭代 2/3 的「单 DC」结构不同）：

- 候选 2：`{"Month 01": ["DC Orleans"], "Month 02": ["DC Orleans"], "Month 03": ["DC Orleans"], "Month 04": ["DC Orleans"], "Month 05": ["DC Orleans"], "Month 06": ["DC Orleans"], "Month 07": ["DC Orleans"], "Month 08": ["DC Orleans"], "Month 09": ["DC Orleans"], "Month 10": ["DC Orleans"], "Month 11": ["DC Auxerre"], "Month 12": ["DC Orleans"]}`
- 候选 3：`{"Month 01": ["DC Orleans"], "Month 02": ["DC Orleans"], "Month 03": ["DC Orleans"], "Month 04": ["DC Orleans"], "Month 05": ["DC Orleans"], "Month 06": ["DC Orleans"], "Month 07": ["DC Orleans"], "Month 08": ["DC Orleans"], "Month 09": ["DC Orleans"], "Month 10": ["DC Orleans"], "Month 11": ["DC Orleans"], "Month 12": ["DC Auxerre"]}`

## 4. 阶段 B：按 ALX 各迭代选址固定复算（`solution_pool_size=1`）

| ALX 迭代 | 关闭 DC | 引擎利润 | ALX 目标 | 利润差 | 未解释残差 |
| --- | --- | --- | --- | --- | --- |
| 1 | DC Auxerre, DC Limoges | 443,273.739773 | 443,256.029073 | 17.710700 | 4.229e-11 |
| 2 | DC Limoges, DC Orleans | 442,479.860110 | 442,462.149410 | 17.710700 | 2.683e-11 |
| 3 | DC Auxerre, DC Orleans | 441,069.522540 | 441,051.811840 | 17.710700 | -8.959e-11 |

### 逐迭代明细

#### ALX 迭代 1（强制开启 DC Orleans）

- 求解：`OPTIMAL` / `GUROBI` / Gap `3.808080684757489e-15` / 耗时 `0.55s`
- 成本分项：`{"transport": {"engine": 7991.3992267963, "alx": 7991.399226796312}, "production": {"engine": 405020.0, "alx": 405020.0}, "other": {"engine": 255500.0, "alx": 255500.0}, "carrying": {"engine": 434.8610000000001, "alx": 452.5717000000002}, "revenue": {"engine": 1112220.0, "alx": 1112220.0}}`
- 利润差分解：`{"components": {"transport": -1.1823431123048067e-11, "production": 0.0, "other": 0.0, "carrying": -17.710700000000088, "revenue": 0.0}, "unexplained_residual": 4.229150363244116e-11}`
- 持货口径重算：`{"engine_single_rate": 434.8610000000001, "ending_x_alx_period_rate": 431.62280000000004, "average_x_alx_period_rate": 452.5717, "alx_reported": 452.5717000000002}`
- 期末库存 ↔ CT5 Storage：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 期初库存 ↔ CT5 Initial Storage：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 流入 ↔ CT5 In Flow：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 流出 ↔ CT5 Out Flow：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 产量 ↔ CT6 Amount：`{"engine_keys": 12, "alx_keys": 12, "common_keys": 12, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 送达量 ↔ CT10 Satisfied：`{"engine_keys": 1200, "alx_keys": 1200, "common_keys": 1200, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 车道流量 ↔ CT1 Flow：`{"engine_keys": 1284, "alx_keys": 1284, "common_keys": 1284, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 车道运输成本 ↔ CT1：`{"engine_keys": 1284, "alx_keys": 1284, "common_keys": 1284, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 2.842170943040401e-14}`
- 资产约束（DCs 开启数，按期）：`{"Month 01": 1.0, "Month 02": 1.0, "Month 03": 1.0, "Month 04": 1.0, "Month 05": 1.0, "Month 06": 1.0, "Month 07": 1.0, "Month 08": 1.0, "Month 09": 1.0, "Month 10": 1.0, "Month 11": 1.0, "Month 12": 1.0}`；全部满足：True

#### ALX 迭代 2（强制开启 DC Auxerre）

- 求解：`OPTIMAL` / `GUROBI` / Gap `3.5518155431386277e-15` / 耗时 `0.44s`
- 成本分项：`{"transport": {"engine": 8785.27889024884, "alx": 8785.278890248866}, "production": {"engine": 405020.0, "alx": 405020.0}, "other": {"engine": 255500.0, "alx": 255500.0}, "carrying": {"engine": 434.8610000000001, "alx": 452.5717000000002}, "revenue": {"engine": 1112220.0, "alx": 1112220.0}}`
- 利润差分解：`{"components": {"transport": -2.7284841053187847e-11, "production": 0.0, "other": 0.0, "carrying": -17.710700000000088, "revenue": 0.0}, "unexplained_residual": 2.6830093702301383e-11}`
- 持货口径重算：`{"engine_single_rate": 434.8610000000001, "ending_x_alx_period_rate": 431.62280000000004, "average_x_alx_period_rate": 452.5717, "alx_reported": 452.5717000000002}`
- 期末库存 ↔ CT5 Storage：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Limoges', 0)", "('DC Limoges', 1)", "('DC Limoges', 10)", "('DC Limoges', 11)", "('DC Limoges', 2)", "('DC Limoges', 3)", "('DC Limoges', 4)", "('DC Limoges', 5)", "('DC Limoges', 6)", "('DC Limoges', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 期初库存 ↔ CT5 Initial Storage：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Limoges', 0)", "('DC Limoges', 1)", "('DC Limoges', 10)", "('DC Limoges', 11)", "('DC Limoges', 2)", "('DC Limoges', 3)", "('DC Limoges', 4)", "('DC Limoges', 5)", "('DC Limoges', 6)", "('DC Limoges', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 流入 ↔ CT5 In Flow：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Limoges', 0)", "('DC Limoges', 1)", "('DC Limoges', 10)", "('DC Limoges', 11)", "('DC Limoges', 2)", "('DC Limoges', 3)", "('DC Limoges', 4)", "('DC Limoges', 5)", "('DC Limoges', 6)", "('DC Limoges', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 流出 ↔ CT5 Out Flow：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Limoges', 0)", "('DC Limoges', 1)", "('DC Limoges', 10)", "('DC Limoges', 11)", "('DC Limoges', 2)", "('DC Limoges', 3)", "('DC Limoges', 4)", "('DC Limoges', 5)", "('DC Limoges', 6)", "('DC Limoges', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 产量 ↔ CT6 Amount：`{"engine_keys": 12, "alx_keys": 12, "common_keys": 12, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 送达量 ↔ CT10 Satisfied：`{"engine_keys": 1200, "alx_keys": 1200, "common_keys": 1200, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 车道流量 ↔ CT1 Flow：`{"engine_keys": 1284, "alx_keys": 1284, "common_keys": 1284, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 车道运输成本 ↔ CT1：`{"engine_keys": 1284, "alx_keys": 1284, "common_keys": 1284, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 5.684341886080802e-14}`
- 资产约束（DCs 开启数，按期）：`{"Month 01": 1.0, "Month 02": 1.0, "Month 03": 1.0, "Month 04": 1.0, "Month 05": 1.0, "Month 06": 1.0, "Month 07": 1.0, "Month 08": 1.0, "Month 09": 1.0, "Month 10": 1.0, "Month 11": 1.0, "Month 12": 1.0}`；全部满足：True

#### ALX 迭代 3（强制开启 DC Limoges）

- 求解：`OPTIMAL` / `GUROBI` / Gap `3.959080684941839e-15` / 耗时 `0.28s`
- 成本分项：`{"transport": {"engine": 10195.616460154299, "alx": 10195.616460154326}, "production": {"engine": 405020.0, "alx": 405020.0}, "other": {"engine": 255500.0, "alx": 255500.0}, "carrying": {"engine": 434.8610000000001, "alx": 452.5717000000002}, "revenue": {"engine": 1112220.0, "alx": 1112220.0}}`
- 利润差分解：`{"components": {"transport": -2.7284841053187847e-11, "production": 0.0, "other": 0.0, "carrying": -17.710700000000088, "revenue": 0.0}, "unexplained_residual": -8.958522812463343e-11}`
- 持货口径重算：`{"engine_single_rate": 434.8610000000001, "ending_x_alx_period_rate": 431.62280000000004, "average_x_alx_period_rate": 452.5717, "alx_reported": 452.5717000000002}`
- 期末库存 ↔ CT5 Storage：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 期初库存 ↔ CT5 Initial Storage：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 流入 ↔ CT5 In Flow：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 流出 ↔ CT5 Out Flow：`{"engine_keys": 120, "alx_keys": 96, "common_keys": 96, "only_in_engine": ["('DC Auxerre', 0)", "('DC Auxerre', 1)", "('DC Auxerre', 10)", "('DC Auxerre', 11)", "('DC Auxerre', 2)", "('DC Auxerre', 3)", "('DC Auxerre', 4)", "('DC Auxerre', 5)", "('DC Auxerre', 6)", "('DC Auxerre', 7)"], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 产量 ↔ CT6 Amount：`{"engine_keys": 12, "alx_keys": 12, "common_keys": 12, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 送达量 ↔ CT10 Satisfied：`{"engine_keys": 1200, "alx_keys": 1200, "common_keys": 1200, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 车道流量 ↔ CT1 Flow：`{"engine_keys": 1284, "alx_keys": 1284, "common_keys": 1284, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 0.0}`
- 车道运输成本 ↔ CT1：`{"engine_keys": 1284, "alx_keys": 1284, "common_keys": 1284, "only_in_engine": [], "only_in_engine_max_abs": 0.0, "only_in_alx": [], "only_in_alx_max_abs": 0.0, "max_abs_diff": 2.842170943040401e-14}`
- 资产约束（DCs 开启数，按期）：`{"Month 01": 1.0, "Month 02": 1.0, "Month 03": 1.0, "Month 04": 1.0, "Month 05": 1.0, "Month 06": 1.0, "Month 07": 1.0, "Month 08": 1.0, "Month 09": 1.0, "Month 10": 1.0, "Month 11": 1.0, "Month 12": 1.0}`；全部满足：True


### 12 期逐期对账（fail-closed）

- 统一期间映射：按唯一期间 ID（12 期），同时兼容 `P1..P12` 与 `Month 01..Month 12` 标签；构造期校验重复 / 冲突，解析期对未知标签报错，各表校验缺期与重复键。
- 逐期对账阈值：`1e-06`；已校验运行数：`4`；全部通过：`True`

| 范围 | ALX 迭代 | 期数 | 全部通过 |
| --- | --- | --- | --- |
| 阶段B | 1 | 12 | 是 |
| 阶段B | 2 | 12 | 是 |
| 阶段B | 3 | 12 | 是 |
| 阶段A | 1 | 12 | 是 |

#### 阶段 B · ALX 迭代 1 逐期明细

| 期间 | 引擎产量 | ALX 产量 | 产量差 | 期末库存最大差 | 送达量最大差 |
| --- | --- | --- | --- | --- | --- |
| Month 01 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 02 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 03 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 04 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 05 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 06 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 07 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 08 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 09 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 10 | 3,096.000000 | 3,096.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 11 | 2,406.000000 | 2,406.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 12 | 2,518.000000 | 2,518.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |

#### 阶段 B · ALX 迭代 2 逐期明细

| 期间 | 引擎产量 | ALX 产量 | 产量差 | 期末库存最大差 | 送达量最大差 |
| --- | --- | --- | --- | --- | --- |
| Month 01 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 02 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 03 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 04 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 05 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 06 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 07 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 08 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 09 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 10 | 3,096.000000 | 3,096.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 11 | 2,406.000000 | 2,406.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 12 | 2,518.000000 | 2,518.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |

#### 阶段 B · ALX 迭代 3 逐期明细

| 期间 | 引擎产量 | ALX 产量 | 产量差 | 期末库存最大差 | 送达量最大差 |
| --- | --- | --- | --- | --- | --- |
| Month 01 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 02 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 03 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 04 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 05 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 06 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 07 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 08 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 09 | 3,200.000000 | 3,200.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 10 | 3,096.000000 | 3,096.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 11 | 2,406.000000 | 2,406.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |
| Month 12 | 2,518.000000 | 2,518.000000 | 0.000e+00 | 0.000e+00 | 0.000e+00 |

## 5. 引擎披露

- 阶段 A assumption：弧集合只含 ALX CT1 观测到的 131 条弧；未观测的 490 条 WH→Customer 弧因道路里程无法由经纬度复原而未建模。
- 阶段 A assumption：持货按引擎单一费率（平均天数 365/12 × 日费率 × 0.007）计价，ALX 为逐期天数费率且按平均库存计价。
- 阶段 A assumption：产能按 Max Throughput 反推为 1 班 × 160 小时/月 × 20 件/小时（等价每期 ≤ 3200 件）。

## 6. 口径差与边界（如实披露）

1. 弧集合只含 ALX 观测到的 131 条弧；未观测的 490 条 WH→Customer 弧未建模（ALX 距离为道路里程，观测值与球面距离之比 1.07–2.62，无法由经纬度复原）。
2. 持货口径：引擎按**期末库存 × 单一费率（平均天数）**；ALX 按**平均库存 × 逐期天数费率**。「持货口径重算」给出两种口径在同一库存轨迹上的金额，用于隔离口径差。
3. 引擎 `objective_total = 总成本 − 收入 = −利润`，与 ALX `Objective` 符号相反；本报告一律以「引擎利润 = −objective_total」与 ALX 目标值比较。
4. 产能按 `Max Throughput` 反推工时口径（1 班 × 160 小时/月 × 20 件/小时），ALX 未给工时参数；`Min Throughput = 0`，无增开班次/加班/委外。
5. ALX 的「迭代 1–3」在选址结构上是**三套全期单 DC 网络**（Orleans / Auxerre / Limoges），而引擎 Top-3 解池的「严格次优」解允许**跨期换仓**（候选 2 在 P11、候选 3 在 P12 改用 DC Auxerre，其余 11 期仍为 DC Orleans；每期开仓数恒为 1，资产约束上限 2 未被用满），因此阶段 A 的候选 2/3 与 ALX 迭代 2/3 结构不同；阶段 B 用固定选址复算做同结构对照。
