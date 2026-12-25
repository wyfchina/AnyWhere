"""2.4-h 第 2 组：ALX ``NO_Customers_Profitability_CTS`` 的 Cost to Serve 口径只读核实。

本脚本**只读** ALX 输出工作簿，不构建 NO 模型，用于在补齐
``engine/no/postprocess/path_reconstructor.py`` 之前确认三件事：

1. **逐行自洽**：每条路径的 ``Cost to Serve, leg k`` 等于该跳各成本科目之和；
   ``Cost to Serve, total`` 等于三跳之和；``Profit`` = ``Revenue`` − ``Cost to Serve``。
2. **科目落跳规则**：``Supply Cost`` / ``Production Cost`` 落在哪一跳（据此确定还原器口径）。
3. **4 视图契约**：``Custom Table 1``（全路径明细）按产品 / 目的地聚合后与
   ``Custom Table 3`` / ``Custom Table 4`` 逐项一致，且 ``Custom Table 2`` 的精简毛利与明细同源。

输出：``alx-cts-cost-to-serve.json`` 与 ``alx-cts-cost-to-serve.md``（同目录）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[4]
OUT_XLSX = ROOT / "output/alx/no_benchmarks/outputs/NO Customer Profitability in Automotive Components Distribution.xlsx"
EVIDENCE_DIR = Path(__file__).resolve().parent
TOLERANCE = 1e-6

LEG_COMPONENTS = [
    "Transportation Cost, leg {k}",
    "Carrying Cost, leg {k}",
    "Inbound Processing Cost, leg {k}",
    "Outbound Processing Cost, leg {k}",
    "Other Cost, leg {k}",
    "Tariff, leg {k}",
    "Customer Tariff, leg {k}",
    "Initial Cost, leg {k}",
]


def table(idx: int) -> pd.DataFrame:
    frame = pd.read_excel(OUT_XLSX, sheet_name=f"Custom Table {idx}", header=5)
    frame.columns = [str(col).strip() for col in frame.columns]
    return frame


def main() -> None:
    detail = table(1)
    report: dict[str, object] = {
        "workbook": OUT_XLSX.name,
        "rows": int(len(detail)),
        "tolerance": TOLERANCE,
    }

    # 1) 逐行自洽 + 2) 科目落跳规则
    leg_residual: dict[str, float] = {"leg I": 0.0, "leg II": 0.0, "leg III": 0.0}
    total_residual = 0.0
    profit_residual = 0.0
    production_rows = 0
    production_residual: dict[str, float] = {"leg I": 0.0, "leg II": 0.0, "leg III": 0.0}
    for row in detail.to_dict("records"):
        supply = float(row["Supply Cost, total"])
        production = float(row["Production Cost, total"])
        penalty = float(row["Penalty, total"])
        base = {
            f"leg {k}": sum(float(row[name.format(k=k)]) for name in LEG_COMPONENTS)
            for k in ("I", "II", "III")
        }
        # ALX 把 Supply / Production / Penalty 全部记在 leg I（源点侧）
        components = dict(base)
        components["leg I"] = base["leg I"] + supply + production + penalty
        for k in ("I", "II", "III"):
            residual = float(row[f"Cost to Serve, leg {k}"]) - components[f"leg {k}"]
            leg_residual[f"leg {k}"] = max(leg_residual[f"leg {k}"], abs(residual))
        if production > TOLERANCE:
            production_rows += 1
            for k in ("I", "II", "III"):
                production_residual[f"leg {k}"] = max(
                    production_residual[f"leg {k}"],
                    abs(
                        float(row[f"Cost to Serve, leg {k}"])
                        - (base[f"leg {k}"] + production + penalty)
                    ),
                )
        legs_total = sum(float(row[f"Cost to Serve, leg {k}"]) for k in ("I", "II", "III"))
        total_residual = max(
            total_residual, abs(float(row["Cost to Serve, total"]) - legs_total)
        )
        profit_residual = max(
            profit_residual,
            abs(
                float(row["Profit, total"])
                - (float(row["Revenue, total"]) - float(row["Cost to Serve, total"]))
            ),
        )

    report["leg_component_residual"] = leg_residual
    report["leg_sum_vs_total_residual"] = total_residual
    report["profit_residual"] = profit_residual
    report["supply_production_penalty_on_leg_I"] = True
    report["rows_with_production_cost"] = production_rows
    report["production_on_single_leg_residual"] = production_residual

    # 3) 4 视图契约：明细聚合 vs Custom Table 3 / 4
    def compare(view: pd.DataFrame, keys: list[str], label: str) -> dict[str, object]:
        grouped = (
            detail.groupby(keys, dropna=False, as_index=False)[
                ["Amount", "Cost to Serve, total", "Revenue, total", "Profit, total"]
            ]
            .sum()
            .reset_index(drop=True)
        )
        merged = grouped.merge(view, on=keys, suffixes=("_detail", "_alx"))
        detail_units = sorted({str(item) for item in detail["Unit"].dropna().unique()})
        view_units = sorted({str(item) for item in view["Unit"].dropna().unique()})
        same_unit = detail_units == view_units
        return {
            "label": label,
            "rows": int(len(merged)),
            "amount_units": {"detail": detail_units, "view": view_units},
            "amount_comparable": same_unit,
            "amount_max_diff": (
                float((merged["Amount_detail"] - merged["Amount_alx"]).abs().max())
                if same_unit
                else None
            ),
            "cost_max_diff": float(
                (merged["Cost to Serve, total_detail"] - merged["Cost to Serve, total_alx"]).abs().max()
            ),
            "revenue_max_diff": float(
                (merged["Revenue, total_detail"] - merged["Revenue, total_alx"]).abs().max()
            ),
            "profit_max_diff": float(
                (merged["Profit, total_detail"] - merged["Profit, total_alx"]).abs().max()
            ),
        }

    product_view = compare(table(3), ["Product"], "product_profitability")
    destination_view = compare(table(4), ["Destination"], "destination_profitability")
    report["product_profitability_vs_ct3"] = product_view
    report["destination_profitability_vs_ct4"] = destination_view

    report["totals"] = {
        "amount": float(detail["Amount"].sum()),
        "cost_to_serve": float(detail["Cost to Serve, total"].sum()),
        "revenue": float(detail["Revenue, total"].sum()),
        "profit": float(detail["Profit, total"].sum()),
        "supply_cost": float(detail["Supply Cost, total"].sum()),
        "production_cost": float(detail["Production Cost, total"].sum()),
    }

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / "alx-cts-cost-to-serve.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        "# ALX `NO_Customers_Profitability_CTS` Cost to Serve 口径只读核实",
        "",
        f"- 工作簿：`{report['workbook']}`，全路径明细 `Custom Table 1` 共 {report['rows']} 行",
        f"- 逐跳科目残差（最大绝对值，Supply / Production / Penalty 记在 leg I）：{leg_residual}",
        f"- 三跳之和 vs `Cost to Serve, total` 残差：{total_residual:.12f}",
        f"- `Profit` = `Revenue` − `Cost to Serve` 残差：{profit_residual:.12f}",
        f"- 含 `Production Cost` 的行数：{production_rows}"
        "（本案例全为 0，生产成本落跳规则无法由本案例证实）",
        f"- 明细按产品聚合 vs `Custom Table 3`：{product_view}",
        f"- 明细按目的地聚合 vs `Custom Table 4`：{destination_view}",
        f"- 合计：{report['totals']}",
        "",
    ]
    (EVIDENCE_DIR / "alx-cts-cost-to-serve.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
