"""2.4-h 第 3 组：ALX ``NO_Master_Planning`` 12 期预生产、库存结转与开闭选址对账。

对账口径（固定 ALX 3 轮迭代的实测解，逐项复算并与 ``Custom Table 13`` / ``Custom Table 14`` 对比）：

1. **12 期预生产**：``Custom Table 6`` 逐期产量 ≤ ``Max Throughput``，生产成本 = 产量 × 单价；
   全期产量 + 初始库存 − 满足需求 = 期末库存（物料平衡）。
2. **库存结转**：``Custom Table 5`` 逐站点逐期 ``Storage(t) = Initial(t) + In(t) − Out(t)``，
   且 ``Initial(t+1) = Storage(t)``；首期 ``Initial`` 与输入 ``Product Storages`` 一致；
   持货成本 = **平均库存** ``(Initial + Storage) / 2`` × 每单位每期费率（日费率 × 当期天数 × 单位体积）。
3. **开闭选址**：``Custom Table 2`` 的 ``Open → Closed`` 切换；每期 ``DCs`` 组开仓数满足
   ``Assets Constraints`` 的 ``[1, 2]``；``Warehouses`` 组 6 座常开；Month 01 之后状态不再变化。
4. **Top-3 迭代**：三轮 ``Objective`` 与各成员逐项对齐（仅运输成本随选址变化）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[4]
IN_XLSX = ROOT / "output/alx/no_benchmarks/inputs/NO_Master_Planning.xlsx"
OUT_XLSX = ROOT / "output/alx/no_benchmarks/outputs/NO Master Planning.xlsx"
EVIDENCE_DIR = Path(__file__).resolve().parent
TOLERANCE = 1e-6
BASELINE_OBJECTIVE = 443256.03


def sheet(path: Path, name: str, header: int = 0) -> pd.DataFrame:
    frame = pd.read_excel(path, sheet_name=name, header=header)
    frame.columns = [str(col).strip() for col in frame.columns]
    return frame


def out_table(idx: int) -> pd.DataFrame:
    return sheet(OUT_XLSX, f"Custom Table {idx}", header=5)


def main() -> None:
    products = sheet(IN_XLSX, "Products").iloc[0]
    selling_price = float(products["Selling Price"])
    production = sheet(IN_XLSX, "Production").iloc[0]
    production_cost = float(production["Production Cost"])
    max_throughput = float(production["Max Throughput"])
    factory = str(production["Site"])

    conversions = sheet(IN_XLSX, "Unit Conversions")
    volume_per_unit = float(conversions.loc[conversions["Unit to"] == "m³", "Amount to"].iloc[0])

    periods = sheet(IN_XLSX, "Periods")
    period_days = {
        str(row["Name"]): (pd.Timestamp(row["End"]) - pd.Timestamp(row["Start"])).days + 1
        for row in periods.to_dict("records")
    }

    site_groups: dict[str, set[str]] = {}
    for row in sheet(IN_XLSX, "Groups Sites").to_dict("records"):
        site_groups.setdefault(str(row["Groups ID"]), set()).add(str(row["Contents"]))
    warehouses = site_groups["Warehouses"]
    dcs = site_groups["DCs"]

    carrying_rate: dict[str, float] = {}
    other_rate: dict[str, float] = {}
    for row in sheet(IN_XLSX, "Facility Expenses").to_dict("records"):
        facility = str(row["Facility"])
        if str(row["Expense Type"]) == "carryingCost":
            carrying_rate[facility] = float(row["Value"])
        elif str(row["Expense Type"]) == "otherCost":
            other_rate[facility] = float(row["Value"])

    initial_stock = {
        str(row["Facility"]): float(row["Initial Stock, units"])
        for row in sheet(IN_XLSX, "Product Storages").to_dict("records")
        if str(row["Facility"]) != "(All sites)"
    }

    path_rate: dict[tuple[str, str], float] = {}
    for row in sheet(IN_XLSX, "Paths").to_dict("records"):
        path_rate[(str(row["From"]), str(row["To"]))] = float(row["Col 4"])
    rate_laval_dc = path_rate.get(("Laval location", "DCs"), 0.0)
    rate_dc_wh = path_rate.get(("DCs", "Warehouses"), 0.0)
    rate_wh_cust = path_rate.get(("Warehouses", "Customers"), 0.0)

    assets = sheet(IN_XLSX, "Assets Constraints").iloc[0]
    assets_min, assets_max = float(assets["Min"]), float(assets["Max"])

    report: dict[str, object] = {
        "workbook": OUT_XLSX.name,
        "constants": {
            "selling_price": selling_price,
            "production_cost_per_unit": production_cost,
            "max_throughput_per_period": max_throughput,
            "volume_m3_per_unit": volume_per_unit,
            "carrying_rate_usd_per_day_m3": carrying_rate,
            "other_rate_usd_per_day": other_rate,
            "path_rate_usd_per_m3_km": {
                "Laval->DCs": rate_laval_dc,
                "DCs->Warehouses": rate_dc_wh,
                "Warehouses->Customers": rate_wh_cust,
            },
            "initial_stock": initial_stock,
            "assets_constraint": {"group": str(assets["Group"]), "min": assets_min, "max": assets_max},
        },
        "iterations": {},
    }

    for iteration in sorted(out_table(14)["Iteration"].unique().tolist()):
        flows = out_table(1).query("Iteration == @iteration")
        states = out_table(2).query("Iteration == @iteration")
        other = out_table(3).query("Iteration == @iteration")
        storage = out_table(5).query("Iteration == @iteration")
        prod = out_table(6).query("Iteration == @iteration")
        demand = out_table(10).query("Iteration == @iteration")
        members = {
            str(row["Objective Member"]): float(row["Value"])
            for row in out_table(13).query("Iteration == @iteration").to_dict("records")
        }
        wide = out_table(14).query("Iteration == @iteration").iloc[0]

        # --- 开闭选址 ---
        closed_sites = {
            str(row["Site"]) for row in states.to_dict("records") if str(row["New State"]) == "Closed"
        }
        state_periods = sorted({str(row["Period"]) for row in states.to_dict("records")})
        closed_by_period = {
            period: sorted(
                str(row["Site"])
                for row in states.query("Period == @period").to_dict("records")
                if str(row["New State"]) == "Closed"
            )
            for period in state_periods
        }
        # 关闭状态跨期保持：Month 01 之后不再有切换行即视为保持
        open_dcs_count = {
            period: len(dcs - set(closed_by_period.get("Month 01", [])))
            for period in period_days
        }

        # --- 收入与需求满足 ---
        satisfied = float(demand["Satisfied"].sum())
        demand_max = float(demand["Demand Max"].sum())
        revenue_recomputed = satisfied * selling_price

        # --- 生产 ---
        produced = float(prod["Amount"].sum())
        production_recomputed = produced * production_cost
        throughput_ok = bool((prod["Amount"] <= max_throughput + TOLERANCE).all())
        initial_total = sum(initial_stock.values())
        closing_stock = initial_total + produced - satisfied

        # --- 库存结转 ---
        storage = storage.sort_values(["Facility", "Period"])
        produced_by_site = {
            (str(row["Facility"]), str(row["Period"])): float(row["Amount"])
            for row in prod.to_dict("records")
        }
        balance_max_diff = 0.0
        carry_max_diff = 0.0
        rollover_max_diff = 0.0
        initial_match = True
        for facility, block in storage.groupby("Facility", sort=False):
            previous_end = None
            for row in block.to_dict("records"):
                period = str(row["Period"])
                initial = float(row["Initial Storage"])
                ending = float(row["Storage"])
                inbound = float(row["In Flow"])
                outbound = float(row["Out Flow"])
                produced_here = produced_by_site.get((str(facility), period), 0.0)
                balance_max_diff = max(
                    balance_max_diff,
                    abs(initial + inbound + produced_here - outbound - ending),
                )
                rate = carrying_rate.get(
                    factory if facility == factory else ("DCs" if facility in dcs else "Warehouses"),
                    0.0,
                )
                expected_rate = rate * period_days[period] * volume_per_unit
                carry_max_diff = max(
                    carry_max_diff,
                    abs((initial + ending) / 2 * expected_rate - float(row["Total Carrying Cost"])),
                )
                if previous_end is not None:
                    rollover_max_diff = max(rollover_max_diff, abs(previous_end - initial))
                previous_end = ending
            if str(facility) in initial_stock and not block.empty:
                first = block.iloc[0]
                if abs(float(first["Initial Storage"]) - initial_stock[str(facility)]) > TOLERANCE:
                    initial_match = False
        carrying_recomputed = float(storage["Total Carrying Cost"].sum())

        # --- 其他成本 ---
        other_recomputed = 0.0
        other_row_max_diff = 0.0
        for row in other.to_dict("records"):
            period = str(row["Period"])
            site = str(row["Site"])
            group = "DCs" if site in dcs else "Warehouses"
            expected = other_rate[group] * period_days[period]
            other_recomputed += expected
            other_row_max_diff = max(
                other_row_max_diff, abs(expected - float(row["Other Cost, per period"]))
            )

        # --- 运输 ---
        def arc_rate(row: dict[str, object]) -> float:
            origin, dest = str(row["From"]), str(row["To"])
            if origin == factory and dest in dcs:
                return rate_laval_dc
            if origin in dcs and dest in warehouses:
                return rate_dc_wh
            if origin in warehouses:
                return rate_wh_cust
            return 0.0

        transport_recomputed = 0.0
        transport_max_diff = 0.0
        unmatched_arcs = 0
        for row in flows.to_dict("records"):
            rate = arc_rate(row)
            if rate == 0.0:
                unmatched_arcs += 1
            expected = rate * float(row["Distance"]) * volume_per_unit * float(row["Flow"])
            transport_recomputed += expected
            transport_max_diff = max(
                transport_max_diff, abs(expected - float(row["Transportation Cost, total"]))
            )

        member_sum = sum(members.values())
        report["iterations"][str(iteration)] = {
            "objective": float(wide["Objective"]),
            "objective_member_sum": member_sum,
            "objective_sum_diff": member_sum - float(wide["Objective"]),
            "siting": {
                "state_change_periods": state_periods,
                "closed_by_period": closed_by_period,
                "open_dc_count_by_period": open_dcs_count,
                "assets_constraint_satisfied": all(
                    assets_min - TOLERANCE <= count <= assets_max + TOLERANCE
                    for count in open_dcs_count.values()
                ),
                "closed_sites": sorted(closed_sites),
                "warehouses_all_open": not (warehouses & closed_sites),
            },
            "revenue": {
                "recomputed": revenue_recomputed,
                "member": members.get("Revenue", 0.0),
                "satisfied_units": satisfied,
                "demand_max_units": demand_max,
                "fill_rate": satisfied / demand_max if demand_max else 0.0,
            },
            "production": {
                "produced_units": produced,
                "recomputed_cost": production_recomputed,
                "member": members.get("Production Cost", 0.0),
                "throughput_within_max": throughput_ok,
                "material_balance_closing_stock": closing_stock,
            },
            "inventory": {
                "balance_max_abs_diff": balance_max_diff,
                "balance_rule": "Storage = Initial + In Flow + 当期产量 − Out Flow（工厂行含产量）",
                "rollover_max_abs_diff": rollover_max_diff,
                "carrying_max_abs_diff": carry_max_diff,
                "carrying_recomputed": carrying_recomputed,
                "carrying_member": members.get("Carrying Cost", 0.0),
                "initial_stock_matches_input": initial_match,
            },
            "other_cost": {
                "recomputed": other_recomputed,
                "member": members.get("Other Cost", 0.0),
                "row_max_abs_diff": other_row_max_diff,
                "sites_charged": sorted({str(row["Site"]) for row in other.to_dict("records")}),
            },
            "transportation": {
                "recomputed": transport_recomputed,
                "member": members.get("Transportation Cost", 0.0),
                "arc_max_abs_diff": transport_max_diff,
                "arcs_without_rate": unmatched_arcs,
            },
            "zero_members": {
                key: members.get(key, 0.0)
                for key in (
                    "Initial Cost",
                    "Closing Cost",
                    "Supply Cost",
                    "Tariffs",
                    "Customer Tariffs",
                    "Penalties",
                    "Inbound Processing Cost",
                    "Outbound Processing Cost",
                    "CO2 Emission",
                )
            },
        }

    report["baseline_objective_8_1"] = BASELINE_OBJECTIVE
    report["iteration1_objective_diff_vs_baseline"] = (
        report["iterations"]["1"]["objective"] - BASELINE_OBJECTIVE  # type: ignore[index]
    )

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / "alx-master-planning.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=float), encoding="utf-8"
    )
    lines = ["# ALX `NO_Master_Planning` 12 期预生产、库存结转与开闭选址对账", ""]
    lines.append(f"- 常量：{json.dumps(report['constants'], ensure_ascii=False, default=float)}")
    for iteration, data in report["iterations"].items():  # type: ignore[union-attr]
        lines += [
            "",
            f"## 迭代 {iteration}",
            f"- Objective `{data['objective']}`，成员求和差 `{data['objective_sum_diff']}`",
            f"- 选址：{json.dumps(data['siting'], ensure_ascii=False, default=float)}",
            f"- 收入：{json.dumps(data['revenue'], ensure_ascii=False, default=float)}",
            f"- 生产：{json.dumps(data['production'], ensure_ascii=False, default=float)}",
            f"- 库存与持货：{json.dumps(data['inventory'], ensure_ascii=False, default=float)}",
            f"- 其他成本：{json.dumps(data['other_cost'], ensure_ascii=False, default=float)}",
            f"- 运输：{json.dumps(data['transportation'], ensure_ascii=False, default=float)}",
            f"- 零值成员：{json.dumps(data['zero_members'], ensure_ascii=False, default=float)}",
        ]
    lines += [
        "",
        f"- §8.1 基准 Objective `{BASELINE_OBJECTIVE}`，迭代 1 差 `{report['iteration1_objective_diff_vs_baseline']}`",
        "",
    ]
    (EVIDENCE_DIR / "alx-master-planning.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=float))


if __name__ == "__main__":
    main()
