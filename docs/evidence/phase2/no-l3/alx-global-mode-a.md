# ALX `NO_Global_Network_Optimization` 模式 A 固定流量复算

- 迭代 1，流量行 234，关税展开条目 1220
- 关税双科目：{"Customer Tariffs": {"recomputed": 2611672.44, "alx_arc_sum": 2611672.44, "alx_objective_member": -2611672.4400000004, "diff_vs_member": -4.656612873077393e-10}, "Tariffs": {"recomputed": 7572299.8, "alx_arc_sum": 7572299.8, "alx_objective_member": -7572299.799999999, "diff_vs_member": 9.313225746154785e-10}}
- 收入：{"recomputed": 173661280.0, "alx_table_sum": 173661280.0, "alx_objective_member": 173661280.0}
- 供应成本：{"rows": 20, "max_abs_diff_vs_unit_cost": 0.0, "alx_table_sum": 75760880.0, "alx_objective_member": -75760880.0}
- 生产成本：{"alx_table_sum": 47887320.0, "alx_objective_member": -47887320.0, "min_throughput_rows": 10}
- 运输：{"alx_table_sum": 8294846.557465676, "alx_objective_member": -10276346.55746568, "rate_per_item_per_km_by_vehicle": [{"Vehicle Type": "Airplane", "count": 14, "min": 0.0, "median": 0.0, "max": 0.0}, {"Vehicle Type": "Container", "count": 24, "min": 0.0, "median": 0.0, "max": 0.0}, {"Vehicle Type": "Lorry", "count": 153, "min": 0.0, "median": 0.008, "max": 0.04000000000000001}, {"Vehicle Type": "Truck", "count": 43, "min": 0.002, "median": 0.016, "max": 0.02}], "ftl_fixed_cost_arcs": 2, "ftl_trips_by_vehicle": [{"Vehicle Type": "Airplane", "Vehicle Trips": 195, "Cost": 487500}, {"Vehicle Type": "Container", "Vehicle Trips": 498, "Cost": 1494000}], "ftl_cost_sum": 1981500.0, "arc_plus_ftl": 10276346.557465676, "diff_vs_member": -3.725290298461914e-09}
- 其他目标成员：{"Other Cost": -605900.0, "Initial Cost": 0.0, "Closing Cost": 0.0, "Carrying Cost": 0.0, "Penalties": 0.0, "Inbound Processing Cost": 0.0, "Outbound Processing Cost": 0.0, "CO2 Emission": 0.0}
- ALX 关税有值但未匹配到税率的弧数：0
- 未展开的关税行：[]
- 模式 B 阻塞项：
  - Path 2 / 6 / 7 为 FTL 固定费（3000 / 2500 每次），ALX 按 Custom Table 11 的 Vehicle Trips 计费，当前 NO 弧成本模型只支持单件费率，无法表达按车次取整的固定费
  - Production 带 Min Throughput=10000（每工厂每成品），NO L1 制造模块只有产能上界
  - BOM 需展开为组件消耗并与供应商供给边耦合，本轮无 compiler_l3 接线
