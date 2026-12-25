"""2.4-h 补：ALX ``NO_Customers_Profitability_CTS`` **实调** ``reconstruct_paths()`` 真引擎对账。

与 ``verify_no_l3_alx_cts.py``（只做 ALX 表内算术自洽）不同，本脚本把 ALX 实测解**装入 NO 契约**
（``NoModelInput`` + 手工装配的 ``NoPlanResult`` 结果表），再直接调用
``engine/no/postprocess/path_reconstructor.py::reconstruct_paths()``，用引擎产出的 4 张视图
逐项核对 ALX：

* ``path_detail`` ↔ ``Custom Table 1``（Cost to Serve 逐跳表）
* ``gross_margin`` ↔ ``Custom Table 2``（Source → Destination × Product）
* ``product_profitability`` ↔ ``Custom Table 3``（按产品）
* ``destination_profitability`` ↔ ``Custom Table 4``（按目的地）

装载口径（全部取自 ALX 输出，不做任何再计算）：

* ``flows``：按 CT1 每行的跳序列聚合弧流量与运输成本；``unit_cost_cny`` 取该车道该 SKU 的
  流量加权每件运输成本（NO 结果表每车道每 SKU 只有一个单价）。
* ``inventory``：CT1 逐跳 ``Carrying Cost`` 按「跳的出向节点 × SKU」聚合。
* ``other_costs``：CT1 逐跳 ``Other Cost`` 按「跳的出向节点」聚合。
* ``purchase``：CT1 ``Supply Cost, total`` 按「供应商 → 工厂 × 原料 SKU」聚合，
  ``raw_sku_id`` 填产品名（引擎结果表自带该列）。
* ``sku_specs``：``units_per_pallet`` 取 ALX ``Unit Conversions`` 的 ``Amount from / Amount to``
  （即「每托件数」，与 ``pallet_per_unit = Amount to / Amount from`` 互为倒数），供还原器按
  托盘出库占比分摊站点级 Other。
* 关税 / 客户关税 / 开办 / 关闭 / 出入库 / 生产在 ALX 本案例恒为 0，对应结果表按空表装载，
  由还原器写入 ``notes`` 留痕。

同时给出三组**只读诊断**（不改动引擎）：

1. ALX 自身分摊公式验证（Other 按站点出库托盘、Carrying 按站点出库件数、采购按 SKU 单价）；
2. ALX 自身未归因残差（CT5 目标成员 − CT1 逐路径归因）；
3. 引擎再分摊口径余量（2.4-j 起采购按 ``raw_sku_id`` 归因、站点级 Other 按托盘出库分摊，
   与 ALX 口径一致，此处量化逐路径余量是否已收敛到浮点噪声）。

货币：ALX 全表为 EUR，引擎成本列名义单位为 CNY，本对账按 1:1 数值装载（不做汇率换算）。

输出：``alx-cts-engine-reconstruct.json`` 与 ``alx-cts-engine-reconstruct.md``（同目录）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.ir import (
    SINK_ROLE,
    SOURCE_ROLE,
    TRANSIT_ROLE,
    NoArc,
    NoDemand,
    NoModelInput,
    NoNode,
    NoPeriod,
    NoRevenueRate,
    NoSkuSpec,
)
from engine.no.postprocess.path_reconstructor import reconstruct_paths

ROOT = Path(__file__).resolve().parents[4]
IN_XLSX = ROOT / "output/alx/no_benchmarks/inputs/NO_Customers_Profitability_CTS.xlsx"
OUT_XLSX = (
    ROOT
    / "output/alx/no_benchmarks/outputs"
    / "NO Customer Profitability in Automotive Components Distribution.xlsx"
)
EVIDENCE_DIR = Path(__file__).resolve().parent
TOLERANCE = 1e-6
LEGS = ("I", "II", "III")
COST_FIELDS = (
    "transport_cost_cny",
    "carrying_cost_cny",
    "other_cost_cny",
    "purchase_cost_cny",
    "cost_to_serve_cny",
)


def sheet(path: Path, name: str, header: int = 0) -> pd.DataFrame:
    frame = pd.read_excel(path, sheet_name=name, header=header)
    frame.columns = [str(col).strip() for col in frame.columns]
    return frame


def out_table(idx: int) -> pd.DataFrame:
    return sheet(OUT_XLSX, f"Custom Table {idx}", header=5)


def _text(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = str(value).strip()
    return "" if text.lower() == "nan" else text


def node_sequence(row: dict[str, object]) -> list[str]:
    sequence = [_text(row["Source"]), _text(row["Point I"])]
    point_two = _text(row["Point II"])
    if point_two:
        sequence.append(point_two)
    sequence.append(_text(row["Destination"]))
    return sequence


def _max_gap(pairs: list[tuple[float, float]]) -> float:
    return max((abs(left - right) for left, right in pairs), default=0.0)


def main() -> None:
    products = sheet(IN_XLSX, "Products")
    price = {str(row["Name"]): float(row["Selling Price"]) for row in products.to_dict("records")}
    unit_cost = {str(row["Name"]): float(row["Cost"]) for row in products.to_dict("records")}
    pallet_per_unit = {
        str(row["Product"]): float(row["Amount to"]) / float(row["Amount from"])
        for row in sheet(IN_XLSX, "Unit Conversions").to_dict("records")
    }
    expenses = sheet(IN_XLSX, "Facility Expenses")
    other_rate_per_day = {
        str(row["Facility"]): float(row["Value"])
        for row in expenses.to_dict("records")
        if str(row["Expense Type"]) == "otherCost"
    }
    period_row = sheet(IN_XLSX, "Periods").iloc[0]
    period_label = str(period_row["Name"])
    period_start = str(pd.Timestamp(period_row["Start"]).date())
    period_end = str(pd.Timestamp(period_row["End"]).date())
    period_days = (pd.Timestamp(period_row["End"]) - pd.Timestamp(period_row["Start"])).days + 1

    customers = [str(row["Name"]) for row in sheet(IN_XLSX, "Customers").to_dict("records")]
    dcs = [str(row["Name"]) for row in sheet(IN_XLSX, "Distribution Centers").to_dict("records")]
    suppliers = [str(row["Name"]) for row in sheet(IN_XLSX, "Suppliers").to_dict("records")]

    cts = out_table(1)
    ct5 = out_table(5)
    ct6 = out_table(6)
    ct7 = out_table(7)

    # ---- 逐行解析 CT1 ----
    alx_rows: list[dict[str, object]] = []
    arc_qty: dict[tuple[str, str, str], float] = {}
    arc_cost: dict[tuple[str, str, str], float] = {}
    carrying: dict[tuple[str, str], float] = {}
    other: dict[str, float] = {}
    purchase: dict[tuple[str, str, str], float] = {}

    for row in cts.to_dict("records"):
        sequence = node_sequence(row)
        sku = str(row["Product"])
        amount = float(row["Amount"])
        legs: list[dict[str, object]] = []
        for index, (origin, dest) in enumerate(zip(sequence, sequence[1:], strict=False)):
            roman = LEGS[index]
            transport = float(row[f"Transportation Cost, leg {roman}"])
            carry = float(row[f"Carrying Cost, leg {roman}"])
            other_cost = float(row[f"Other Cost, leg {roman}"])
            legs.append(
                {
                    "origin": origin,
                    "dest": dest,
                    "transport": transport,
                    "carrying": carry,
                    "other": other_cost,
                    "cost_to_serve": float(row[f"Cost to Serve, leg {roman}"]),
                }
            )
            key = (origin, dest, sku)
            arc_qty[key] = arc_qty.get(key, 0.0) + amount
            arc_cost[key] = arc_cost.get(key, 0.0) + transport
            if abs(carry) > TOLERANCE:
                carrying[(origin, sku)] = carrying.get((origin, sku), 0.0) + carry
            if abs(other_cost) > TOLERANCE:
                other[origin] = other.get(origin, 0.0) + other_cost
        supply_cost = float(row["Supply Cost, total"])
        if abs(supply_cost) > TOLERANCE:
            key = (sequence[0], sequence[1], sku)
            purchase[key] = purchase.get(key, 0.0) + supply_cost
        alx_rows.append(
            {
                "source": sequence[0],
                "destination": sequence[-1],
                "sku_id": sku,
                "qty": amount,
                "hops": sequence,
                "legs": legs,
                "supply_cost": supply_cost,
                "cost_to_serve": float(row["Cost to Serve, total"]),
                "revenue": float(row["Revenue, total"]),
                "profit": float(row["Profit, total"]),
            }
        )

    # ---- 装配 NO 结果表（ALX 实测值） ----
    flows = pd.DataFrame(
        [
            {
                "lane_id": f"{origin}->{dest}",
                "origin_site_id": origin,
                "dest_site_id": dest,
                "sku_id": sku,
                "period": period_label,
                "qty": qty,
                "unit_cost_cny": arc_cost[(origin, dest, sku)] / qty if qty > TOLERANCE else 0.0,
                "cost_cny": arc_cost[(origin, dest, sku)],
            }
            for (origin, dest, sku), qty in sorted(arc_qty.items())
        ]
    )
    inventory = pd.DataFrame(
        [
            {
                "site_id": site,
                "sku_id": sku,
                "period": period_label,
                "beginning_qty": 0.0,
                "ending_qty": 0.0,
                "holding_cost_cny_per_unit": 0.0,
                "holding_cost_cny": cost,
            }
            for (site, sku), cost in sorted(carrying.items())
        ]
    )
    purchase_table = pd.DataFrame(
        [
            {
                "edge_id": f"{supplier}->{factory}-{sku}",
                "supplier_id": supplier,
                "factory_id": factory,
                "raw_sku_id": sku,
                "period": period_label,
                "qty": sum(
                    float(row["qty"])
                    for row in alx_rows
                    if row["sku_id"] == sku and row["source"] == supplier
                ),
                "unit_cost_cny": unit_cost[sku],
                "cost_cny": cost,
            }
            for (supplier, factory, sku), cost in sorted(purchase.items())
        ]
    )
    other_costs = pd.DataFrame(
        [
            {
                "period": period_label,
                "site_id": site,
                "other_cost_per_day_cny": other_rate_per_day.get(site, 0.0),
                "other_cost_per_period_cny": cost,
            }
            for site, cost in sorted(other.items())
        ]
    )
    production = pd.DataFrame(
        columns=[
            "factory_id",
            "line_id",
            "sku_id",
            "period",
            "qty",
            "hours",
            "unit_cost_cny",
            "cost_cny",
        ]
    )
    tariffs = pd.DataFrame(columns=["lane_id", "sku_id", "period", "account", "duty_per_unit_cny"])

    # ---- 装配 IR ----
    arcs = []
    for origin, dest in sorted({(origin, dest) for origin, dest, _ in arc_qty}):
        unit_costs = tuple(
            sorted(
                (sku, arc_cost[(origin, dest, sku)] / arc_qty[(origin, dest, sku)])
                for (o, d, sku) in arc_qty
                if o == origin and d == dest
            )
        )
        arcs.append(
            NoArc(
                lane_id=f"{origin}->{dest}",
                origin=origin,
                dest=dest,
                unit_costs=unit_costs,
                cost_basis="ALX CT1 逐跳实测每件运输成本（按车道×SKU 流量加权）",
            )
        )

    nodes = tuple(
        [NoNode(site_id=site, site_type="SUPPLIER", role=SOURCE_ROLE) for site in suppliers]
        + [NoNode(site_id=site, site_type="DC", role=TRANSIT_ROLE) for site in dcs]
        + [NoNode(site_id=site, site_type="CUSTOMER", role=SINK_ROLE) for site in customers]
    )
    skus = tuple(sorted(price))
    model_input = NoModelInput(
        periods=(
            NoPeriod(index=0, label=period_label, start_date=period_start, end_date=period_end),
        ),
        nodes=nodes,
        arcs=tuple(arcs),
        skus=skus,
        demands=tuple(
            NoDemand(customer_id=row["destination"], sku_id=row["sku_id"], period=0, qty=row["qty"])
            for row in alx_rows
        ),
        inventories=(),
        assumptions=("ALX CTS 实测解回放：结果表由 ALX 输出装载，未经过 NO 求解器",),
        sku_specs=tuple(
            NoSkuSpec(
                sku_id=sku,
                units_per_pallet=1.0 / pallet_per_unit[sku],
                unit_value_cny=unit_cost[sku],
            )
            for sku in skus
        ),
        revenue_rates=tuple(
            NoRevenueRate(rate_id=f"price-{sku}", sku_id=sku, selling_price=price[sku])
            for sku in skus
        ),
    )

    config = NoRunConfig(
        num_periods=1, period_days=int(period_days), objective_mode="MAX_PROFIT"
    )
    total_revenue = sum(float(row["revenue"]) for row in alx_rows)
    total_cost = sum(float(row["cost_to_serve"]) for row in alx_rows)
    result = NoPlanResult(
        status="OPTIMAL",
        solver="ALX_REPLAY",
        is_mip=False,
        elapsed_seconds=0.0,
        mip_gap=None,
        objective_total=total_cost - total_revenue,
        cost_breakdown={
            "运输成本": float(flows["cost_cny"].sum()),
            "持货成本": float(inventory["holding_cost_cny"].sum()),
            "采购成本": float(purchase_table["cost_cny"].sum()),
            "固定运营费": float(other_costs["other_cost_per_period_cny"].sum()),
            "收入": -total_revenue,
        },
        objective_check_delta=0.0,
        tables={
            "flows": flows,
            "inventory": inventory,
            "purchase": purchase_table,
            "other_costs": other_costs,
            "production": production,
            "tariffs": tariffs,
        },
        diagnostics=(),
        assumptions=("ALX CTS 实测解回放",),
        warnings=(),
        modules=(),
        config=config,
        input_fingerprint=model_input.fingerprint(),
        config_fingerprint=config.fingerprint(),
        output_fingerprint="alx-cts-replay",
    )

    recon = reconstruct_paths(model_input, result)
    detail = recon.path_detail

    # ---- 逐路径 / 逐跳对比 ----
    engine_by_key: dict[tuple[str, str], dict[str, object]] = {}
    duplicate_keys: list[str] = []
    for row in detail.to_dict("records"):
        key = (str(row["destination"]), str(row["sku_id"]))
        if key in engine_by_key:
            duplicate_keys.append(f"{key[0]} / {key[1]}")
        engine_by_key[key] = row

    path_gap = {
        "qty": 0.0,
        "revenue_cny": 0.0,
        "profit_cny": 0.0,
        **{field: 0.0 for field in COST_FIELDS},
    }
    leg_gap = {field: 0.0 for field in COST_FIELDS}
    missing_paths: list[str] = []
    hop_mismatch: list[str] = []
    for row in alx_rows:
        key = (str(row["destination"]), str(row["sku_id"]))
        engine = engine_by_key.get(key)
        if engine is None:
            missing_paths.append(f"{key[0]} / {key[1]}")
            continue
        if int(engine["hop_count"]) != len(row["legs"]):
            hop_mismatch.append(
                f"{key[0]} / {key[1]}: 引擎 {int(engine['hop_count'])} 跳 vs ALX {len(row['legs'])} 跳"
            )
        path_gap["qty"] = max(path_gap["qty"], abs(float(engine["qty"]) - float(row["qty"])))
        path_gap["revenue_cny"] = max(
            path_gap["revenue_cny"], abs(float(engine["revenue_cny"]) - float(row["revenue"]))
        )
        path_gap["profit_cny"] = max(
            path_gap["profit_cny"], abs(float(engine["profit_cny"]) - float(row["profit"]))
        )
        path_gap["cost_to_serve_cny"] = max(
            path_gap["cost_to_serve_cny"],
            abs(float(engine["cost_to_serve_cny"]) - float(row["cost_to_serve"])),
        )
        engine_legs = json.loads(str(engine["legs"]))
        for index, alx_leg in enumerate(row["legs"]):
            if index >= len(engine_legs):
                continue
            engine_leg = engine_legs[index]
            for field, alx_field in (
                ("transport_cost_cny", "transport"),
                ("carrying_cost_cny", "carrying"),
                ("other_cost_cny", "other"),
                ("cost_to_serve_cny", "cost_to_serve"),
            ):
                leg_gap[field] = max(
                    leg_gap[field],
                    abs(float(engine_leg[field]) - float(alx_leg[alx_field])),
                )
        # 采购成本在 CT1 只给 total（落 leg I），单独比
        path_gap["purchase_cost_cny"] = max(
            path_gap["purchase_cost_cny"],
            abs(float(engine["purchase_cost_cny"]) - float(row["supply_cost"])),
        )
        path_gap["transport_cost_cny"] = max(
            path_gap["transport_cost_cny"],
            abs(
                float(engine["transport_cost_cny"])
                - sum(float(leg["transport"]) for leg in row["legs"])
            ),
        )
        path_gap["carrying_cost_cny"] = max(
            path_gap["carrying_cost_cny"],
            abs(
                float(engine["carrying_cost_cny"])
                - sum(float(leg["carrying"]) for leg in row["legs"])
            ),
        )
        path_gap["other_cost_cny"] = max(
            path_gap["other_cost_cny"],
            abs(
                float(engine["other_cost_cny"]) - sum(float(leg["other"]) for leg in row["legs"])
            ),
        )

    # ---- 诊断 1：ALX 自身分摊公式验证 ----
    site_out_pallet: dict[str, float] = {}
    for row in ct6.to_dict("records"):
        origin = str(row["From"])
        site_out_pallet[origin] = site_out_pallet.get(origin, 0.0) + float(
            row["Flow"]
        ) * pallet_per_unit[str(row["Product"])]
    ct7_lookup = {
        (str(row["Facility"]), str(row["Product"])): row for row in ct7.to_dict("records")
    }
    formula_gap = {"other_pallet_outflow": 0.0, "carrying_qty_outflow": 0.0, "supply_unit_cost": 0.0}
    for row in alx_rows:
        sku = str(row["sku_id"])
        qty = float(row["qty"])
        formula_gap["supply_unit_cost"] = max(
            formula_gap["supply_unit_cost"], abs(qty * unit_cost[sku] - float(row["supply_cost"]))
        )
        for leg in row["legs"]:
            origin = str(leg["origin"])
            denominator = site_out_pallet.get(origin, 0.0)
            if denominator > TOLERANCE:
                predicted = other_rate_per_day.get(origin, 0.0) * period_days * qty * pallet_per_unit[
                    sku
                ] / denominator
                formula_gap["other_pallet_outflow"] = max(
                    formula_gap["other_pallet_outflow"], abs(predicted - float(leg["other"]))
                )
            stock = ct7_lookup.get((origin, sku))
            if stock is not None:
                outflow = float(stock["Out Flow"])
                if outflow > TOLERANCE:
                    predicted = float(stock["Total Carrying Cost"]) * qty / outflow
                    formula_gap["carrying_qty_outflow"] = max(
                        formula_gap["carrying_qty_outflow"],
                        abs(predicted - float(leg["carrying"])),
                    )

    # ---- 诊断 2：ALX 自身未归因残差（CT5 目标成员 − CT1 逐路径归因）----
    members = {str(row["Expression Name"]): float(row["Value"]) for row in ct5.to_dict("records")}
    alx_residual = {
        "transportation": members["Total Transportation Cost"]
        - float(cts["Transportation Cost, total"].sum()),
        "carrying": members["Total Carrying Cost"] - float(cts["Carrying Cost, total"].sum()),
        "supply": members["Total Supply Cost"] - float(cts["Supply Cost, total"].sum()),
        "other": members["Total Other Cost"] - float(cts["Other Cost, total"].sum()),
        "revenue": members["Total Revenue"] - float(cts["Revenue, total"].sum()),
    }
    alx_residual["cost_total"] = sum(
        value for key, value in alx_residual.items() if key != "revenue"
    )

    # ---- 诊断 3：引擎再分摊口径余量（2.4-j 起与 ALX 口径一致） ----
    engine_gap = {
        "purchase_path_max_abs_diff": path_gap["purchase_cost_cny"],
        "other_path_max_abs_diff": path_gap["other_cost_cny"],
        "explanation": (
            "2.4-j 起采购按 raw_sku_id 逐 SKU 归因（口径同 ALX「路径量 × 该 SKU 单位采购成本」），"
            "站点级 Other 按托盘出库占比分摊（口径同 ALX「路径托盘量 ÷ 站点出库托盘量」）。"
            "本节余量为逐路径再分摊与 ALX 的最大绝对差，应收敛到浮点噪声；"
            "ALX 自身的未归因残差（诊断 2）来自下游 DC 留存的 Min Stock 托盘/件数不进入任何客户路径，"
            "与引擎口径无关。"
        ),
    }

    # ---- 聚合视图对比 ----
    def compare(
        engine_frame: pd.DataFrame,
        alx_frame: pd.DataFrame,
        keys_engine: list[str],
        keys_alx: list[str],
        fields: list[tuple[str, str]],
    ) -> dict[str, object]:
        alx_index = {
            tuple(str(row[item]) for item in keys_alx): row for row in alx_frame.to_dict("records")
        }
        gaps = {engine_field: 0.0 for engine_field, _ in fields}
        matched = 0
        for row in engine_frame.to_dict("records"):
            alx_row = alx_index.get(tuple(str(row[item]) for item in keys_engine))
            if alx_row is None:
                continue
            matched += 1
            for engine_field, alx_field in fields:
                gaps[engine_field] = max(
                    gaps[engine_field], abs(float(row[engine_field]) - float(alx_row[alx_field]))
                )
        return {
            "engine_rows": int(len(engine_frame)),
            "alx_rows": int(len(alx_frame)),
            "matched_rows": matched,
            "max_abs_diff": gaps,
        }

    gross = compare(
        recon.gross_margin,
        out_table(2),
        ["source", "destination", "sku_id"],
        ["Source", "Destination", "Product"],
        [
            ("qty", "Amount"),
            ("cost_to_serve_cny", "Cost to Serve, total"),
            ("revenue_cny", "Revenue, total"),
            ("profit_cny", "Profit, total"),
        ],
    )
    product = compare(
        recon.product_profitability,
        out_table(3),
        ["sku_id"],
        ["Product"],
        [
            ("qty", "Amount"),
            ("cost_to_serve_cny", "Cost to Serve, total"),
            ("revenue_cny", "Revenue, total"),
            ("profit_cny", "Profit, total"),
        ],
    )
    destination = compare(
        recon.destination_profitability,
        out_table(4),
        ["destination"],
        ["Destination"],
        [
            ("cost_to_serve_cny", "Cost to Serve, total"),
            ("revenue_cny", "Revenue, total"),
            ("profit_cny", "Profit, total"),
        ],
    )

    report: dict[str, object] = {
        "engine_entry": "engine/no/postprocess/path_reconstructor.py::reconstruct_paths()",
        "input": {
            "periods": 1,
            "period_label": period_label,
            "period_days": int(period_days),
            "arcs": len(arcs),
            "skus": list(skus),
            "nodes": len(nodes),
            "alx_cts_rows": len(alx_rows),
        },
        "totals": {
            "engine_revenue": float(detail["revenue_cny"].sum()),
            "alx_revenue": total_revenue,
            "engine_cost_to_serve": float(detail["cost_to_serve_cny"].sum()),
            "alx_cost_to_serve": total_cost,
            "engine_profit": float(detail["profit_cny"].sum()),
            "alx_profit": total_revenue - total_cost,
            "engine_transport": float(detail["transport_cost_cny"].sum()),
            "alx_transport": float(flows["cost_cny"].sum()),
            "engine_carrying": float(detail["carrying_cost_cny"].sum()),
            "alx_carrying": float(inventory["holding_cost_cny"].sum()),
            "engine_other": float(detail["other_cost_cny"].sum()),
            "alx_other": float(other_costs["other_cost_per_period_cny"].sum()),
            "engine_purchase": float(detail["purchase_cost_cny"].sum()),
            "alx_supply_cost": float(purchase_table["cost_cny"].sum()),
        },
        "path_detail_vs_ct1": {
            "engine_rows": int(len(detail)),
            "alx_rows": len(alx_rows),
            "missing_paths": missing_paths,
            "duplicate_keys": duplicate_keys,
            "hop_count_mismatch": hop_mismatch,
            "path_max_abs_diff": path_gap,
            "per_leg_max_abs_diff": leg_gap,
        },
        "gross_margin_vs_ct2": gross,
        "product_profitability_vs_ct3": product,
        "destination_profitability_vs_ct4": destination,
        "alx_formula_verification": formula_gap,
        "alx_unattributed_residual": alx_residual,
        "engine_allocation_gap": engine_gap,
        "notes": list(recon.notes),
    }

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / "alx-cts-engine-reconstruct.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=float), encoding="utf-8"
    )
    lines = [
        "# ALX `NO_Customers_Profitability_CTS` 实调 `reconstruct_paths()` 对账",
        "",
        f"- 引擎入口：`{report['engine_entry']}`",
        f"- 输入规模：`{json.dumps(report['input'], ensure_ascii=False, default=float)}`",
        "",
        "## 1. 合计（引擎 4 视图 vs ALX）",
        "",
        f"`{json.dumps(report['totals'], ensure_ascii=False, default=float)}`",
        "",
        "## 2. `path_detail` ↔ `Custom Table 1`",
        "",
        f"`{json.dumps(report['path_detail_vs_ct1'], ensure_ascii=False, default=float)}`",
        "",
        "## 3. 聚合视图",
        "",
        f"- `gross_margin` ↔ CT2：`{json.dumps(gross, ensure_ascii=False, default=float)}`",
        f"- `product_profitability` ↔ CT3：`{json.dumps(product, ensure_ascii=False, default=float)}`",
        f"- `destination_profitability` ↔ CT4：`{json.dumps(destination, ensure_ascii=False, default=float)}`",
        "",
        "## 4. 诊断",
        "",
        f"- ALX 自身分摊公式验证（应为 0）：`{json.dumps(formula_gap, ensure_ascii=False, default=float)}`",
        f"- ALX 自身未归因残差（CT5 − CT1）：`{json.dumps(alx_residual, ensure_ascii=False, default=float)}`",
        f"- 引擎再分摊口径余量：`{json.dumps(engine_gap, ensure_ascii=False, default=float)}`",
        "",
        "## 5. 还原器留痕",
        "",
        *[f"- {item}" for item in recon.notes],
        "",
    ]
    (EVIDENCE_DIR / "alx-cts-engine-reconstruct.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=float))


if __name__ == "__main__":
    main()
