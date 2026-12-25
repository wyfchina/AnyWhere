"""KPI 发布门禁（自 engine/orchestrator.py 抽出，Phase 1 轻量模块）。

门禁三判据（任一命中即 ``publishable=False``）：

1. 有效产能比在最近两轮来回摆动（振荡）；
2. 迭代到上限仍未满足收敛判据；
3. 存在"既无初始库存也无供应商供货渠道"的原料（到货时间无法估计）。

本模块只做纯判定，不含求解与编排；Phase 2 的 NO 后处理复用同一套判据。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from engine.no.ir import NoModelInput
from engine.scenario_loader import CaseBundle


@dataclass
class KpiGateDecision:
    """KPI 发布门禁判定结果。"""

    publishable: bool
    reason: str
    oscillation_detected: bool = False
    oscillating_keys: list[str] = field(default_factory=list)
    oscillation_max_swing: float = 0.0
    unknown_materials: list[str] = field(default_factory=list)


def detect_oscillation(
    history: list[pd.DataFrame],
    tol: float,
    max_keys: int = 12,
) -> tuple[bool, list[str], float]:
    """检测同一 (factory, period, line) 的有效产能比是否来回摆动。

    判据：最近两轮变化量都超过容差且符号相反（乒乓），即视为振荡。
    返回 ``(是否振荡, 振荡键列表, 最大摆幅)``。
    """
    if len(history) < 3:
        return False, [], 0.0
    key_cols = ["factory_id", "period_id", "line_or_family_id"]
    series: dict[tuple[str, str, str], list[float]] = {}
    for df in history:
        if df is None or df.empty:
            continue
        if not all(c in df.columns for c in key_cols + ["effective_cap_ratio"]):
            continue
        for _, r in df.iterrows():
            k = (str(r["factory_id"]), str(r["period_id"]), str(r["line_or_family_id"]))
            series.setdefault(k, []).append(float(r["effective_cap_ratio"]))
    flagged: list[tuple[float, str]] = []
    worst = 0.0
    for k, vals in series.items():
        if len(vals) < 3:
            continue
        d1 = vals[-2] - vals[-3]
        d2 = vals[-1] - vals[-2]
        if abs(d1) > tol and abs(d2) > tol and (d1 * d2) < 0.0:
            mag = min(abs(d1), abs(d2))
            worst = max(worst, mag)
            flagged.append((mag, f"{k[0]}|{k[1]}|{k[2]}"))
    flagged.sort(reverse=True)
    return bool(flagged), [x[1] for x in flagged[:max_keys]], round(worst, 5)


def materials_without_supply_info(bundle: CaseBundle, plant_orders_df: pd.DataFrame) -> list[str]:
    """返回"既无初始库存、也无任何供应商供货渠道"的原料组件。

    这类原料的到货时间无法估计：工单照常下发（不硬阻断），但本轮 KPI 不得发布，
    避免用无法兑现的完工时间算出乐观的 OTIF 与交期。自产半成品不在此列，
    由 L1 的缺料规则处理。
    """
    if bundle.bom.empty or plant_orders_df is None or plant_orders_df.empty:
        return []
    if not {"factory_id", "sku_id"} <= set(plant_orders_df.columns):
        return []

    bom_by_fg: dict[str, list[str]] = {}
    for _, r in bundle.bom.iterrows():
        bom_by_fg.setdefault(str(r["finished_sku_id"]), []).append(str(r["component_sku_id"]))
    manufactured = {str(x) for x in bundle.bom["finished_sku_id"].tolist()}
    if not bundle.manufacturing_edges.empty:
        manufactured |= {str(x) for x in bundle.manufacturing_edges["sku_id"].tolist()}

    inv_map: dict[tuple[str, str], float] = {}
    if not bundle.inventory_policies.empty:
        for _, r in bundle.inventory_policies.iterrows():
            inv_map[(str(r["facility_id"]), str(r["sku_id"]))] = float(r["initial_on_hand"])
    sup_pairs: set[tuple[str, str]] = set()
    if not bundle.supply_edges.empty:
        for _, r in bundle.supply_edges.iterrows():
            sup_pairs.add((str(r["factory_id"]), str(r["raw_sku_id"])))

    missing: set[str] = set()
    for _, r in plant_orders_df.iterrows():
        fid = str(r["factory_id"])
        for comp in bom_by_fg.get(str(r["sku_id"]), []):
            if comp in manufactured:
                continue
            if inv_map.get((fid, comp), 0.0) > 0.0:
                continue
            if (fid, comp) in sup_pairs:
                continue
            missing.add(comp)
    return sorted(missing)


def evaluate_kpi_gate(
    *,
    cap_history: list[pd.DataFrame],
    cap_tol: float,
    converged: bool,
    iterations_count: int,
    sl_tol: float,
    bundle: CaseBundle,
    plant_orders_df: pd.DataFrame,
    max_keys: int = 12,
) -> KpiGateDecision:
    """汇总三项门禁判据，返回可发布性与中文阻断原因。"""
    osc_detected, osc_keys, osc_worst = detect_oscillation(cap_history, cap_tol, max_keys=max_keys)
    gate_reasons: list[str] = []
    if osc_detected:
        gate_reasons.append(f"检测到有效产能比来回摆动（振荡），最大摆幅 {osc_worst}")
    if not converged:
        gate_reasons.append(f"迭代 {iterations_count} 轮仍未满足收敛判据（cap_tol={cap_tol}, sl_tol={sl_tol}）")
    unknown_materials = materials_without_supply_info(bundle, plant_orders_df)
    if unknown_materials:
        gate_reasons.append(
            "以下原料既无初始库存也无供应商供货渠道（到货时间无法估计），工单照常下发但本轮 KPI 不可发布: "
            + ", ".join(unknown_materials[:8])
        )
    return KpiGateDecision(
        publishable=not gate_reasons,
        reason="；".join(gate_reasons),
        oscillation_detected=osc_detected,
        oscillating_keys=osc_keys,
        oscillation_max_swing=osc_worst,
        unknown_materials=unknown_materials,
    )


# ------------------------------------------------------------------ NO 侧门禁（Phase 2 / NO-L1）


def no_materials_without_supply_info(ir: NoModelInput, production_df: pd.DataFrame | None) -> list[str]:
    """NO 侧等价判据：返回「既无期初库存、也无供应边、且不可自制」的 BOM 组件。

    判据与旧链一致：组件若本身是 BOM 父项或出现在制造资质边上（可自制），则不计入；
    若该工厂对该组件有正期初库存或有供应边，则不计入。
    """
    if not ir.bom_links or production_df is None or production_df.empty:
        return []
    if not {"factory_id", "sku_id"} <= set(production_df.columns):
        return []

    bom_by_parent: dict[str, list[str]] = {}
    for link in ir.bom_links:
        bom_by_parent.setdefault(link.parent_sku, []).append(link.component_sku)
    manufactured = set(bom_by_parent) | {edge.sku_id for edge in ir.manufacturing_edges}
    inventory = {(inv.site_id, inv.sku_id): float(inv.initial_on_hand) for inv in ir.inventories}
    supply_pairs = {(edge.factory_id, edge.raw_sku_id) for edge in ir.supply_edges}

    missing: set[str] = set()
    for row in production_df.itertuples(index=False):
        factory_id = str(getattr(row, "factory_id"))
        sku_id = str(getattr(row, "sku_id"))
        for component in bom_by_parent.get(sku_id, ()):
            if component in manufactured:
                continue
            if inventory.get((factory_id, component), 0.0) > 0.0:
                continue
            if (factory_id, component) in supply_pairs:
                continue
            missing.add(component)
    return sorted(missing)


def evaluate_no_kpi_gate(
    *,
    status: str,
    mip_gap: float | None,
    max_mip_gap: float,
    ir: NoModelInput,
    production_df: pd.DataFrame | None = None,
    relaxations_df: pd.DataFrame | None = None,
    relaxation_tolerance: float = 1e-6,
    cap_history: list[pd.DataFrame] | None = None,
    cap_tol: float = 0.0,
    max_keys: int = 12,
) -> KpiGateDecision:
    """NO 单次求解的 KPI 发布门禁。

    判据：求解状态非最优（未收敛）、MIP Gap 超阈值、松弛约束被触发、
    存在无供给信息的原料、有效产能比振荡（可选，传入 ``cap_history`` 时判定）。
    """
    gate_reasons: list[str] = []
    if status != "OPTIMAL":
        gate_reasons.append(f"求解未收敛到最优（状态：{status}）")
    if mip_gap is not None and float(mip_gap) > float(max_mip_gap):
        gate_reasons.append(f"MIP Gap {float(mip_gap):.4g} 超过阈值 {float(max_mip_gap):.4g}")

    osc_detected, osc_keys, osc_worst = False, [], 0.0
    if cap_history and cap_tol > 0:
        osc_detected, osc_keys, osc_worst = detect_oscillation(cap_history, cap_tol, max_keys=max_keys)
        if osc_detected:
            gate_reasons.append(f"检测到有效产能比来回摆动（振荡），最大摆幅 {osc_worst}")

    if relaxations_df is not None and not relaxations_df.empty:
        total = float(relaxations_df["qty"].sum())
        if total > float(relaxation_tolerance):
            details = [
                f"{row.kind}:{row.key}@{row.period}={float(row.qty):g}"
                for row in relaxations_df.head(8).itertuples(index=False)
            ]
            gate_reasons.append(
                f"以下松弛约束被触发（合计 {total:g}），本轮 KPI 不可发布: " + ", ".join(details)
            )

    unknown_materials = no_materials_without_supply_info(ir, production_df)
    if unknown_materials:
        gate_reasons.append(
            "以下原料既无初始库存也无供应商供货渠道（到货时间无法估计），工单照常下发但本轮 KPI 不可发布: "
            + ", ".join(unknown_materials[:8])
        )

    return KpiGateDecision(
        publishable=not gate_reasons,
        reason="；".join(gate_reasons),
        oscillation_detected=osc_detected,
        oscillating_keys=osc_keys,
        oscillation_max_swing=osc_worst,
        unknown_materials=unknown_materials,
    )
