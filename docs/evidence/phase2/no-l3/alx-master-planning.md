# ALX `NO_Master_Planning` 12 期预生产、库存结转与开闭选址对账

- 常量：{"selling_price": 30.0, "production_cost_per_unit": 11.0, "max_throughput_per_period": 3200.0, "volume_m3_per_unit": 0.007, "carrying_rate_usd_per_day_m3": {"Laval": 1.0, "DCs": 0.2, "Warehouses": 0.7}, "other_rate_usd_per_day": {"DCs": 100.0, "Warehouses": 100.0}, "path_rate_usd_per_m3_km": {"Laval->DCs": 0.02, "DCs->Warehouses": 0.05, "Warehouses->Customers": 0.09}, "initial_stock": {"Site 5": 64.0, "Site 4": 59.0, "Site 1": 131.0}, "assets_constraint": {"group": "DCs", "min": 1.0, "max": 2.0}}

## 迭代 1
- Objective `443256.0290732037`，成员求和差 `0.0`
- 选址：{"state_change_periods": ["Month 01"], "closed_by_period": {"Month 01": ["DC Auxerre", "DC Limoges"]}, "open_dc_count_by_period": {"Month 01": 1, "Month 02": 1, "Month 03": 1, "Month 04": 1, "Month 05": 1, "Month 06": 1, "Month 07": 1, "Month 08": 1, "Month 09": 1, "Month 10": 1, "Month 11": 1, "Month 12": 1}, "assets_constraint_satisfied": true, "closed_sites": ["DC Auxerre", "DC Limoges"], "warehouses_all_open": true}
- 收入：{"recomputed": 1112220.0, "member": 1112220.0, "satisfied_units": 37074.0, "demand_max_units": 37074.0, "fill_rate": 1.0}
- 生产：{"produced_units": 36820.0, "recomputed_cost": 405020.0, "member": -405020.0, "throughput_within_max": true, "material_balance_closing_stock": 0.0}
- 库存与持货：{"balance_max_abs_diff": 0.0, "balance_rule": "Storage = Initial + In Flow + 当期产量 − Out Flow（工厂行含产量）", "rollover_max_abs_diff": 0.0, "carrying_max_abs_diff": 7.105427357601002e-15, "carrying_recomputed": 452.5717, "carrying_member": -452.5717000000002, "initial_stock_matches_input": true}
- 其他成本：{"recomputed": 255500.0, "member": -255500.0, "row_max_abs_diff": 0.0, "sites_charged": ["DC Orleans", "Site 1", "Site 2", "Site 3", "Site 4", "Site 5", "Site 6"]}
- 运输：{"recomputed": 7991.399226796308, "member": -7991.399226796312, "arc_max_abs_diff": 2.842170943040401e-14, "arcs_without_rate": 0}
- 零值成员：{"Initial Cost": 0.0, "Closing Cost": 0.0, "Supply Cost": 0.0, "Tariffs": 0.0, "Customer Tariffs": 0.0, "Penalties": 0.0, "Inbound Processing Cost": 0.0, "Outbound Processing Cost": 0.0, "CO2 Emission": 0.0}

## 迭代 2
- Objective `442462.1494097512`，成员求和差 `-5.820766091346741e-11`
- 选址：{"state_change_periods": ["Month 01"], "closed_by_period": {"Month 01": ["DC Limoges", "DC Orleans"]}, "open_dc_count_by_period": {"Month 01": 1, "Month 02": 1, "Month 03": 1, "Month 04": 1, "Month 05": 1, "Month 06": 1, "Month 07": 1, "Month 08": 1, "Month 09": 1, "Month 10": 1, "Month 11": 1, "Month 12": 1}, "assets_constraint_satisfied": true, "closed_sites": ["DC Limoges", "DC Orleans"], "warehouses_all_open": true}
- 收入：{"recomputed": 1112220.0, "member": 1112220.0, "satisfied_units": 37074.0, "demand_max_units": 37074.0, "fill_rate": 1.0}
- 生产：{"produced_units": 36820.0, "recomputed_cost": 405020.0, "member": -405020.0, "throughput_within_max": true, "material_balance_closing_stock": 0.0}
- 库存与持货：{"balance_max_abs_diff": 0.0, "balance_rule": "Storage = Initial + In Flow + 当期产量 − Out Flow（工厂行含产量）", "rollover_max_abs_diff": 0.0, "carrying_max_abs_diff": 7.105427357601002e-15, "carrying_recomputed": 452.5717, "carrying_member": -452.5717000000002, "initial_stock_matches_input": true}
- 其他成本：{"recomputed": 255500.0, "member": -255500.0, "row_max_abs_diff": 0.0, "sites_charged": ["DC Auxerre", "Site 1", "Site 2", "Site 3", "Site 4", "Site 5", "Site 6"]}
- 运输：{"recomputed": 8785.27889024885, "member": -8785.278890248866, "arc_max_abs_diff": 5.684341886080802e-14, "arcs_without_rate": 0}
- 零值成员：{"Initial Cost": 0.0, "Closing Cost": 0.0, "Supply Cost": 0.0, "Tariffs": 0.0, "Customer Tariffs": 0.0, "Penalties": 0.0, "Inbound Processing Cost": 0.0, "Outbound Processing Cost": 0.0, "CO2 Emission": 0.0}

## 迭代 3
- Objective `441051.81183984573`，成员求和差 `-5.820766091346741e-11`
- 选址：{"state_change_periods": ["Month 01"], "closed_by_period": {"Month 01": ["DC Auxerre", "DC Orleans"]}, "open_dc_count_by_period": {"Month 01": 1, "Month 02": 1, "Month 03": 1, "Month 04": 1, "Month 05": 1, "Month 06": 1, "Month 07": 1, "Month 08": 1, "Month 09": 1, "Month 10": 1, "Month 11": 1, "Month 12": 1}, "assets_constraint_satisfied": true, "closed_sites": ["DC Auxerre", "DC Orleans"], "warehouses_all_open": true}
- 收入：{"recomputed": 1112220.0, "member": 1112220.0, "satisfied_units": 37074.0, "demand_max_units": 37074.0, "fill_rate": 1.0}
- 生产：{"produced_units": 36820.0, "recomputed_cost": 405020.0, "member": -405020.0, "throughput_within_max": true, "material_balance_closing_stock": 0.0}
- 库存与持货：{"balance_max_abs_diff": 0.0, "balance_rule": "Storage = Initial + In Flow + 当期产量 − Out Flow（工厂行含产量）", "rollover_max_abs_diff": 0.0, "carrying_max_abs_diff": 7.105427357601002e-15, "carrying_recomputed": 452.5717, "carrying_member": -452.5717000000002, "initial_stock_matches_input": true}
- 其他成本：{"recomputed": 255500.0, "member": -255500.0, "row_max_abs_diff": 0.0, "sites_charged": ["DC Limoges", "Site 1", "Site 2", "Site 3", "Site 4", "Site 5", "Site 6"]}
- 运输：{"recomputed": 10195.616460154304, "member": -10195.616460154326, "arc_max_abs_diff": 2.842170943040401e-14, "arcs_without_rate": 0}
- 零值成员：{"Initial Cost": 0.0, "Closing Cost": 0.0, "Supply Cost": 0.0, "Tariffs": 0.0, "Customer Tariffs": 0.0, "Penalties": 0.0, "Inbound Processing Cost": 0.0, "Outbound Processing Cost": 0.0, "CO2 Emission": 0.0}

- §8.1 基准 Objective `443256.03`，迭代 1 差 `-0.0009267963469028473`
