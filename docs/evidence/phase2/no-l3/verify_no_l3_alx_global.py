"""2.4-h 第 1 组：ALX ``NO_Global_Network_Optimization`` 模式 A 固定流量复算与关税双科目对账。

模式 A 口径：固定 ALX 第 1 轮（最优迭代）的**实测流量**（``Custom Table 1``），
按 NO-L3 声明口径复算各成本科目，并与 ``Custom Table 13``（Objective Member）逐项对比。
重点验证 §8.3 的关税双科目与收入口径：

* ``COMPOUND = ad_valorem × tax_base + fixed_per_unit``；
* ``tax_base=AUTO``：设施间调拨按 ``Products.Cost`` 计入 **Tariffs**，面向客户按
  ``Products.Selling Price`` 计入 **Customer Tariffs**。

模式 B（观测弧优选 + 自由选址）本轮**不可执行**，原因见报告 ``mode_b_blockers``：
ALX 的 FTL 固定费按车次计（``Custom Table 11`` 的 ``Vehicle Trips``）、``Production``
带 ``Min Throughput``、BOM 需展开为组件消耗，均超出当前 NO 弧成本模型表达能力。

输出：``alx-global-mode-a.json`` 与 ``alx-global-mode-a.md``（同目录）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[4]
IN_XLSX = ROOT / "output/alx/no_benchmarks/inputs/NO_Global_Network_Optimization.xlsx"
OUT_XLSX = ROOT / "output/alx/no_benchmarks/outputs/NO Global Network Optimization.xlsx"
EVIDENCE_DIR = Path(__file__).resolve().parent
TOLERANCE = 1e-6
ITERATION = 1


def sheet(path: Path, name: str, header: int = 0) -> pd.DataFrame:
    frame = pd.read_excel(path, sheet_name=name, header=header)
    frame.columns = [str(col).strip() for col in frame.columns]
    return frame


def out_table(idx: int) -> pd.DataFrame:
    return sheet(OUT_XLSX, f"Custom Table {idx}", header=5)


def build_group_resolver() -> tuple[dict[str, set[str]], dict[str, str]]:
    """返回（组名 → 站点名集合，Location ID → 站点名）。"""
    site_groups: dict[str, set[str]] = {}
    for row in sheet(IN_XLSX, "Groups Sites").to_dict("records"):
        site_groups.setdefault(str(row["Groups ID"]), set()).add(str(row["Contents"]))
    for row in sheet(IN_XLSX, "Groups Customers").to_dict("records"):
        site_groups.setdefault(str(row["Groups ID"]), set()).add(str(row["Contents"]))
    nested: dict[str, set[str]] = {}
    for row in sheet(IN_XLSX, "Groups Groups").to_dict("records"):
        nested.setdefault(str(row["Groups ID"]), set()).add(str(row["Contents"]))

    location_to_site: dict[str, str] = {}
    for name in ("Distribution Centers", "Factories", "Suppliers", "Customers"):
        for row in sheet(IN_XLSX, name).to_dict("records"):
            location_to_site[str(row["Location"])] = str(row["Name"])

    resolved: dict[str, set[str]] = {}

    def resolve(name: str, depth: int = 0) -> set[str]:
        if depth > 6:
            return set()
        if name in resolved:
            return resolved[name]
        if name in location_to_site:
            return {location_to_site[name]}
        members: set[str] = set()
        for site in site_groups.get(name, set()):
            members |= resolve(site, depth + 1) if site in site_groups or site in nested else {site}
        for child in nested.get(name, set()):
            members |= resolve(child, depth + 1)
        resolved[name] = members
        return members

    for group in {*site_groups, *nested}:
        resolve(group)
    return resolved, location_to_site


def main() -> None:
    products = {
        str(row["Name"]): (float(row["Cost"]), float(row["Selling Price"]))
        for row in sheet(IN_XLSX, "Products").to_dict("records")
    }
    customers = {str(row["Name"]) for row in sheet(IN_XLSX, "Customers").to_dict("records")}
    groups, location_to_site = build_group_resolver()

    def expand(name: str) -> set[str]:
        if name in groups:
            return groups[name]
        if name in location_to_site:
            return {location_to_site[name]}
        return {name}

    # 关税展开：(from_site, to_site, product) -> (ad_valorem, fixed)
    duty_rates: dict[tuple[str, str, str], tuple[float, float]] = {}
    unmatched_tariffs: list[str] = []
    for row in sheet(IN_XLSX, "Tariffs").to_dict("records"):
        from_sites = expand(str(row["From"]))
        to_sites = expand(str(row["To"]))
        product = str(row["Product"])
        if not from_sites or not to_sites:
            unmatched_tariffs.append(f"{row['From']} -> {row['To']} / {product}")
            continue
        for origin in from_sites:
            for dest in to_sites:
                key = (origin, dest, product)
                current = duty_rates.get(key, (0.0, 0.0))
                duty_rates[key] = (
                    current[0] + float(row["Ad Valorem"]),
                    current[1] + float(row["Fixed"]),
                )

    flows = out_table(1)
    flows = flows[flows["Iteration"] == ITERATION]
    report: dict[str, object] = {
        "workbook": OUT_XLSX.name,
        "iteration": ITERATION,
        "flow_rows": int(len(flows)),
        "tariff_entries_expanded": len(duty_rates),
        "tariff_rows_unmatched": unmatched_tariffs,
    }

    tariff_rows: list[dict[str, object]] = []
    missing_rate = 0
    for row in flows.to_dict("records"):
        product = str(row["Product"])
        origin = str(row["From"])
        dest = str(row["To"])
        qty = float(row["Flow"])
        if product not in products:
            continue
        cost, price = products[product]
        ad_valorem, fixed = duty_rates.get((origin, dest, product), (0.0, 0.0))
        if (origin, dest, product) not in duty_rates and float(row["Tariff, total"]) > TOLERANCE:
            missing_rate += 1
        to_customer = dest in customers
        base = price if to_customer else cost
        account = "Customer Tariffs" if to_customer else "Tariffs"
        recomputed = (ad_valorem * base + fixed) * qty
        tariff_rows.append(
            {
                "from": origin,
                "to": dest,
                "product": product,
                "qty": qty,
                "account": account,
                "tax_base": base,
                "ad_valorem": ad_valorem,
                "recomputed": recomputed,
                "alx": float(row["Tariff, total"]),
            }
        )
    tariff_frame = pd.DataFrame(tariff_rows)
    report["arcs_with_alx_tariff_but_no_rate"] = missing_rate

    by_account = (
        tariff_frame.groupby("account", as_index=False)[["recomputed", "alx"]].sum()
        if not tariff_frame.empty
        else pd.DataFrame(columns=["account", "recomputed", "alx"])
    )
    members = {
        str(row["Objective Member"]): float(row["Value"])
        for row in out_table(13).to_dict("records")
        if int(row["Iteration"]) == ITERATION
    }
    report["tariffs"] = {
        str(row["account"]): {
            "recomputed": float(row["recomputed"]),
            "alx_arc_sum": float(row["alx"]),
            "alx_objective_member": members.get(str(row["account"]), 0.0),
            "diff_vs_member": float(row["recomputed"]) + members.get(str(row["account"]), 0.0),
        }
        for row in by_account.to_dict("records")
    }

    # 收入：Custom Table 10 的 Revenue total 与 Products.Selling Price × Satisfied
    demand = out_table(10)
    demand = demand[demand["Iteration"] == ITERATION]
    revenue_alx = float(demand["Revenue, total"].sum())
    revenue_recomputed = 0.0
    for row in demand.to_dict("records"):
        product = str(row["Product"])
        if product not in products:
            continue
        revenue_recomputed += float(row["Satisfied"]) * products[product][1]
    report["revenue"] = {
        "recomputed": revenue_recomputed,
        "alx_table_sum": revenue_alx,
        "alx_objective_member": members.get("Revenue", 0.0),
    }

    # 供应成本：Custom Table 1 的 Supply Cost vs Flow × Products.Cost
    supply_diff = 0.0
    supply_rows = 0
    for row in flows.to_dict("records"):
        product = str(row["Product"])
        if product not in products:
            continue
        alx_supply = float(row["Supply Cost"])
        if alx_supply <= TOLERANCE:
            continue
        expected = float(row["Flow"]) * products[product][0]
        supply_diff = max(supply_diff, abs(expected - alx_supply))
        supply_rows += 1
    report["supply_cost"] = {
        "rows": supply_rows,
        "max_abs_diff_vs_unit_cost": supply_diff,
        "alx_table_sum": float(flows["Supply Cost"].sum()),
        "alx_objective_member": members.get("Supply Cost", 0.0),
    }

    # 生产成本：Custom Table 6 汇总 vs Objective Member
    production = out_table(6)
    production = production[production["Iteration"] == ITERATION]
    report["production_cost"] = {
        "alx_table_sum": float(production["Production Cost"].sum()),
        "alx_objective_member": members.get("Production Cost", 0.0),
        "min_throughput_rows": int((production["Min Throughput"] > 0).sum()),
    }

    # 运输：口径确认（每件每公里费率）与汇总一致性
    flows = flows.assign(
        rate=flows.apply(
            lambda row: float(row["Transportation Cost, per item"]) / float(row["Distance"])
            if float(row["Distance"]) > TOLERANCE
            else 0.0,
            axis=1,
        )
    )
    rate_stats = (
        flows.groupby("Vehicle Type")["rate"]
        .agg(["count", "min", "median", "max"])
        .reset_index()
        .to_dict("records")
    )
    report["transportation"] = {
        "alx_table_sum": float(flows["Transportation Cost, total"].sum()),
        "alx_objective_member": members.get("Transportation Cost", 0.0),
        "rate_per_item_per_km_by_vehicle": rate_stats,
        "ftl_fixed_cost_arcs": int((flows["Distance"] <= TOLERANCE).sum()),
    }
    trips = out_table(11)
    trips = trips[trips["Iteration"] == ITERATION]
    ftl_cost = float(trips["Cost"].sum())
    arc_sum = float(flows["Transportation Cost, total"].sum())
    report["transportation"]["ftl_trips_by_vehicle"] = (
        trips.groupby("Vehicle Type", as_index=False)[["Vehicle Trips", "Cost"]]
        .sum()
        .to_dict("records")
    )
    report["transportation"]["ftl_cost_sum"] = ftl_cost
    report["transportation"]["arc_plus_ftl"] = arc_sum + ftl_cost
    report["transportation"]["diff_vs_member"] = arc_sum + ftl_cost + members.get(
        "Transportation Cost", 0.0
    )
    report["other_members"] = {
        key: members.get(key, 0.0)
        for key in (
            "Other Cost",
            "Initial Cost",
            "Closing Cost",
            "Carrying Cost",
            "Penalties",
            "Inbound Processing Cost",
            "Outbound Processing Cost",
            "CO2 Emission",
        )
    }
    report["mode_b_blockers"] = [
        "Path 2 / 6 / 7 为 FTL 固定费（3000 / 2500 每次），ALX 按 Custom Table 11 的 Vehicle Trips 计费，"
        "当前 NO 弧成本模型只支持单件费率，无法表达按车次取整的固定费",
        "Production 带 Min Throughput=10000（每工厂每成品），NO L1 制造模块只有产能上界",
        "BOM 需展开为组件消耗并与供应商供给边耦合，本轮无 compiler_l3 接线",
    ]

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / "alx-global-mode-a.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=float), encoding="utf-8"
    )
    lines = [
        "# ALX `NO_Global_Network_Optimization` 模式 A 固定流量复算",
        "",
        f"- 迭代 {ITERATION}，流量行 {report['flow_rows']}，关税展开条目 {report['tariff_entries_expanded']}",
        f"- 关税双科目：{json.dumps(report['tariffs'], ensure_ascii=False, default=float)}",
        f"- 收入：{json.dumps(report['revenue'], ensure_ascii=False, default=float)}",
        f"- 供应成本：{json.dumps(report['supply_cost'], ensure_ascii=False, default=float)}",
        f"- 生产成本：{json.dumps(report['production_cost'], ensure_ascii=False, default=float)}",
        f"- 运输：{json.dumps(report['transportation'], ensure_ascii=False, default=float)}",
        f"- 其他目标成员：{json.dumps(report['other_members'], ensure_ascii=False, default=float)}",
        f"- ALX 关税有值但未匹配到税率的弧数：{report['arcs_with_alx_tariff_but_no_rate']}",
        f"- 未展开的关税行：{report['tariff_rows_unmatched']}",
        "- 模式 B 阻塞项：",
        *[f"  - {item}" for item in report["mode_b_blockers"]],
        "",
    ]
    (EVIDENCE_DIR / "alx-global-mode-a.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=float))


if __name__ == "__main__":
    main()
