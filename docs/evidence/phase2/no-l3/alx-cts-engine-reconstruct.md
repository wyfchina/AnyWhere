# ALX `NO_Customers_Profitability_CTS` 实调 `reconstruct_paths()` 对账

- 引擎入口：`engine/no/postprocess/path_reconstructor.py::reconstruct_paths()`
- 输入规模：`{"periods": 1, "period_label": "Time Period", "period_days": 31, "arcs": 27, "skus": ["BIL-BP-205", "BOS-MPK-017", "BRE-DS-881", "MANN-OF-112", "VDO-AS-430"], "nodes": 28, "alx_cts_rows": 113}`

## 1. 合计（引擎 4 视图 vs ALX）

`{"engine_revenue": 491493.4, "alx_revenue": 491493.4, "engine_cost_to_serve": 438002.72703271103, "alx_cost_to_serve": 438002.72703271103, "engine_profit": 53490.67296728898, "alx_profit": 53490.67296728899, "engine_transport": 106969.50275705264, "alx_transport": 106969.50275705266, "engine_carrying": 610.0232757396744, "alx_carrying": 610.0232757396744, "engine_other": 42636.40099991868, "alx_other": 42636.400999918675, "engine_purchase": 287786.8, "alx_supply_cost": 287786.8}`

## 2. `path_detail` ↔ `Custom Table 1`

`{"engine_rows": 113, "alx_rows": 113, "missing_paths": [], "duplicate_keys": [], "hop_count_mismatch": [], "path_max_abs_diff": {"qty": 0.0, "revenue_cny": 0.0, "profit_cny": 3.637978807091713e-12, "transport_cost_cny": 1.8189894035458565e-12, "carrying_cost_cny": 7.105427357601002e-15, "other_cost_cny": 9.094947017729282e-13, "purchase_cost_cny": 9.094947017729282e-13, "cost_to_serve_cny": 3.637978807091713e-12}, "per_leg_max_abs_diff": {"transport_cost_cny": 9.094947017729282e-13, "carrying_cost_cny": 7.105427357601002e-15, "other_cost_cny": 9.094947017729282e-13, "purchase_cost_cny": 0.0, "cost_to_serve_cny": 1.8189894035458565e-12}}`

## 3. 聚合视图

- `gross_margin` ↔ CT2：`{"engine_rows": 113, "alx_rows": 113, "matched_rows": 113, "max_abs_diff": {"qty": 0.0, "cost_to_serve_cny": 3.637978807091713e-12, "revenue_cny": 0.0, "profit_cny": 3.637978807091713e-12}}`
- `product_profitability` ↔ CT3：`{"engine_rows": 5, "alx_rows": 5, "matched_rows": 5, "max_abs_diff": {"qty": 0.0, "cost_to_serve_cny": 1.4551915228366852e-11, "revenue_cny": 0.0, "profit_cny": 7.275957614183426e-12}}`
- `destination_profitability` ↔ CT4：`{"engine_rows": 24, "alx_rows": 24, "matched_rows": 24, "max_abs_diff": {"cost_to_serve_cny": 1.4551915228366852e-11, "revenue_cny": 0.0, "profit_cny": 5.9117155615240335e-12}}`

## 4. 诊断

- ALX 自身分摊公式验证（应为 0）：`{"other_pallet_outflow": 4.547473508864641e-13, "carrying_qty_outflow": 3.552713678800501e-15, "supply_unit_cost": 0.0}`
- ALX 自身未归因残差（CT5 − CT1）：`{"transportation": 1479.031981583801, "carrying": 4.8462242603255845, "supply": 4848.999999999942, "other": 143.59900008131808, "revenue": 5.820766091346741e-11, "cost_total": 6476.477205925386}`
- 引擎再分摊口径余量：`{"purchase_path_max_abs_diff": 9.094947017729282e-13, "other_path_max_abs_diff": 9.094947017729282e-13, "explanation": "2.4-j 起采购按 raw_sku_id 逐 SKU 归因（口径同 ALX「路径量 × 该 SKU 单位采购成本」），站点级 Other 按托盘出库占比分摊（口径同 ALX「路径托盘量 ÷ 站点出库托盘量」）。本节余量为逐路径再分摊与 ALX 的最大绝对差，应收敛到浮点噪声；ALX 自身的未归因残差（诊断 2）来自下游 DC 留存的 Min Stock 托盘/件数不进入任何客户路径，与引擎口径无关。"}`

## 5. 还原器留痕

- 结果包没有 tariffs 明细：关税与客户关税按 0 归因
- 结果包没有 production 明细：自产成本按 0 归因
- 结果包没有 site_state 明细：开办费与关闭费按 0 归因
- 结果包没有 warehouse_load 明细：出入库装卸费按 0 归因
- 罚金没有按路径的结果表明细，全路径视图不归因罚金
