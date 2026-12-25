# ALX `NO_Customers_Profitability_CTS` Cost to Serve 口径只读核实

- 工作簿：`NO Customer Profitability in Automotive Components Distribution.xlsx`，全路径明细 `Custom Table 1` 共 113 行
- 逐跳科目残差（最大绝对值，Supply / Production / Penalty 记在 leg I）：{'leg I': 0.0, 'leg II': 2.2737367544323206e-13, 'leg III': 4.547473508864641e-13}
- 三跳之和 vs `Cost to Serve, total` 残差：0.000000000002
- `Profit` = `Revenue` − `Cost to Serve` 残差：0.000000000000
- 含 `Production Cost` 的行数：0（本案例全为 0，生产成本落跳规则无法由本案例证实）
- 明细按产品聚合 vs `Custom Table 3`：{'label': 'product_profitability', 'rows': 5, 'amount_units': {'detail': ['pcs'], 'view': ['pcs']}, 'amount_comparable': True, 'amount_max_diff': 0.0, 'cost_max_diff': 0.0, 'revenue_max_diff': 0.0, 'profit_max_diff': 0.0}
- 明细按目的地聚合 vs `Custom Table 4`：{'label': 'destination_profitability', 'rows': 24, 'amount_units': {'detail': ['pcs'], 'view': ['Pallet']}, 'amount_comparable': False, 'amount_max_diff': None, 'cost_max_diff': 0.0, 'revenue_max_diff': 0.0, 'profit_max_diff': 0.0}
- 合计：{'amount': 47741.0, 'cost_to_serve': 438002.72703271103, 'revenue': 491493.39999999997, 'profit': 53490.67296728898, 'supply_cost': 287786.80000000005, 'production_cost': 0.0}
