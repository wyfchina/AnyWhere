"""Phase 1 解耦单测：KPI 发布门禁（engine/no/postprocess/kpi_gate.py）。

覆盖三项判据（振荡 / 未收敛 / 无供给信息原料）与汇总判定的中文原因拼接。
门禁规则自 engine/orchestrator.py 抽出，Phase 2 的 NO 后处理复用同一套判据。

2.5c-S4：工单帧改由案例制造资质边构造，不再依赖旧快循环 ``solve_interplant_fast``。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd

from engine.no.postprocess.kpi_gate import (
    KpiGateDecision,
    detect_oscillation,
    evaluate_kpi_gate,
    materials_without_supply_info,
)
from engine.scenario_loader import CaseBundle, load_case_scenario

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def _orders(bundle: CaseBundle) -> pd.DataFrame:
    """由案例自身的制造资质边构造最小工单帧（``factory_id`` / ``sku_id``）。

    2.5c-S4 解耦：门禁判据 ``materials_without_supply_info`` 只读工单帧的
    ``factory_id`` 与 ``sku_id`` 两列，因此不再调用旧快循环
    ``engine.sop.interplant.solve_interplant_fast``（该链路按 O1 暂留，但不再作为
    本测试的前置依赖）。用制造资质边覆盖「工厂 × 可产成品」全集，比旧链单轮工单
    更完整；sandbox_24w 基线与缺料场景的判定结果与解耦前一致（已实测）。
    """
    edges = bundle.manufacturing_edges
    if edges is None or edges.empty:
        return pd.DataFrame(columns=["factory_id", "sku_id"])
    return (
        edges[["factory_id", "sku_id"]]
        .astype(str)
        .drop_duplicates()
        .reset_index(drop=True)
    )


def _cap_frame(value: float, line_id: str = "LINE_SZ_1") -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "factory_id": "PLT_SZ",
                "period_id": "W15",
                "line_or_family_id": line_id,
                "effective_cap_ratio": value,
            }
        ]
    )


# --------------------------------------------------------------------------- 振荡检测


def test_detect_oscillation_flags_ping_pong_only() -> None:
    """最近两轮变化量都超容差且符号相反才判振荡；单调、持平、不足三轮均不判。"""
    osc, keys, swing = detect_oscillation([_cap_frame(0.70), _cap_frame(0.92), _cap_frame(0.70)], tol=0.02)
    assert osc is True
    assert keys == ["PLT_SZ|W15|LINE_SZ_1"]
    assert swing > 0.2

    osc_mono, keys_mono, _ = detect_oscillation(
        [_cap_frame(0.70), _cap_frame(0.80), _cap_frame(0.90)], tol=0.02
    )
    assert osc_mono is False
    assert keys_mono == []

    osc_flat, _, _ = detect_oscillation([_cap_frame(0.80), _cap_frame(0.81), _cap_frame(0.80)], tol=0.02)
    assert osc_flat is False, "变化量低于容差不算振荡"

    osc_short, _, _ = detect_oscillation([_cap_frame(0.70), _cap_frame(0.92)], tol=0.02)
    assert osc_short is False, "不足三轮无法判定振荡"


def test_detect_oscillation_ignores_unusable_frames() -> None:
    """空帧与缺列帧直接跳过，不参与判定。"""
    empty = pd.DataFrame()
    bad_cols = pd.DataFrame([{"factory_id": "PLT_SZ", "effective_cap_ratio": 0.8}])
    osc, keys, swing = detect_oscillation([_cap_frame(0.70), empty, bad_cols, _cap_frame(0.92)], tol=0.02)
    assert osc is False
    assert keys == []
    assert swing == 0.0


def test_detect_oscillation_sorts_by_swing_and_truncates_keys() -> None:
    """多条产线同时振荡时按摆幅从大到小返回，并受 max_keys 截断。"""
    history = [
        pd.concat([_cap_frame(0.70, "LINE_A"), _cap_frame(0.70, "LINE_B")], ignore_index=True),
        pd.concat([_cap_frame(0.95, "LINE_A"), _cap_frame(0.80, "LINE_B")], ignore_index=True),
        pd.concat([_cap_frame(0.70, "LINE_A"), _cap_frame(0.72, "LINE_B")], ignore_index=True),
    ]
    osc, keys, swing = detect_oscillation(history, tol=0.02)
    assert osc is True
    assert keys == ["PLT_SZ|W15|LINE_A", "PLT_SZ|W15|LINE_B"]
    assert swing == 0.25

    _osc1, keys1, _swing1 = detect_oscillation(history, tol=0.02, max_keys=1)
    assert keys1 == ["PLT_SZ|W15|LINE_A"]


# --------------------------------------------------------------------------- 无供给信息原料


def test_materials_without_supply_info_baseline_is_clean() -> None:
    """基线案例每个原料要么有初始库存、要么有供应商供货渠道，不应命中门禁。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle)
    assert materials_without_supply_info(bundle, orders) == []


def test_materials_without_supply_info_flags_component_without_stock_or_supply() -> None:
    """同时删掉某原料的初始库存与供应商边后，该原料进入"到货时间无法估计"名单。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle)

    comp = str(bundle.bom["component_sku_id"].iloc[0])
    inv = bundle.inventory_policies
    inv2 = inv[inv["sku_id"].astype(str) != comp].reset_index(drop=True)
    se = bundle.supply_edges
    se2 = se[se["raw_sku_id"].astype(str) != comp].reset_index(drop=True)
    broken = replace(bundle, inventory_policies=inv2, supply_edges=se2)

    assert materials_without_supply_info(broken, orders) == [comp]


def test_materials_without_supply_info_ignores_empty_or_malformed_orders() -> None:
    """空工单或缺 factory_id/sku_id 列的工单直接返回空名单，不误报。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    assert materials_without_supply_info(bundle, pd.DataFrame()) == []
    assert materials_without_supply_info(bundle, pd.DataFrame([{"sku_id": "SKU_01"}])) == []


# --------------------------------------------------------------------------- 汇总门禁


def test_evaluate_kpi_gate_publishable_when_all_clear() -> None:
    """无振荡、已收敛、原料供给信息齐备时 KPI 可发布且原因为空串。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle)
    decision = evaluate_kpi_gate(
        cap_history=[_cap_frame(0.80), _cap_frame(0.81), _cap_frame(0.80)],
        cap_tol=0.02,
        converged=True,
        iterations_count=2,
        sl_tol=0.01,
        bundle=bundle,
        plant_orders_df=orders,
    )
    assert isinstance(decision, KpiGateDecision)
    assert decision.publishable is True
    assert decision.reason == ""
    assert decision.oscillation_detected is False
    assert decision.unknown_materials == []


def test_evaluate_kpi_gate_blocks_on_oscillation_and_non_convergence() -> None:
    """振荡与未收敛各自给出中文原因，并按顺序用分号拼接。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle)
    decision = evaluate_kpi_gate(
        cap_history=[_cap_frame(0.70), _cap_frame(0.92), _cap_frame(0.70)],
        cap_tol=0.02,
        converged=False,
        iterations_count=4,
        sl_tol=0.01,
        bundle=bundle,
        plant_orders_df=orders,
    )
    assert decision.publishable is False
    assert decision.oscillation_detected is True
    assert decision.oscillating_keys == ["PLT_SZ|W15|LINE_SZ_1"]
    assert "振荡" in decision.reason
    assert "未满足收敛判据" in decision.reason
    assert decision.reason.count("；") == 1


def test_evaluate_kpi_gate_blocks_on_unknown_material_supply() -> None:
    """无供给信息原料不硬阻断工单，但本轮 KPI 不可发布并点名该原料。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle)

    comp = str(bundle.bom["component_sku_id"].iloc[0])
    inv = bundle.inventory_policies
    inv2 = inv[inv["sku_id"].astype(str) != comp].reset_index(drop=True)
    se = bundle.supply_edges
    se2 = se[se["raw_sku_id"].astype(str) != comp].reset_index(drop=True)
    broken = replace(bundle, inventory_policies=inv2, supply_edges=se2)

    decision = evaluate_kpi_gate(
        cap_history=[],
        cap_tol=0.02,
        converged=True,
        iterations_count=1,
        sl_tol=0.01,
        bundle=broken,
        plant_orders_df=orders,
    )
    assert decision.publishable is False
    assert decision.oscillation_detected is False
    assert decision.unknown_materials == [comp]
    assert comp in decision.reason
    assert "本轮 KPI 不可发布" in decision.reason
