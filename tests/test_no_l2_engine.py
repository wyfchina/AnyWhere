"""NO-First Phase 2 / 2.3：NO-L2（战略选址与分期开闭）的独立验收。

覆盖范围（对应 2.3 独立验收必覆盖项）：

- 站点 ``Include / Consider / Exclude`` 三态与跨期状态转移；
- ``Initial Cost`` / ``Closing Cost`` 只在状态切换当期计提一次、``Other Cost`` 关仓当期停计；
- ``assets_constraints`` 资产数量上下限（含期间范围）；
- ``facility_capacity_tiers`` 离散仓容分档：互斥选择、一次性 CapEx、按期维护费与档位切换；
- Top-K 候选解池：次优解严格单调劣化、编号 ``iteration = 1..K``；
- 关闭站点零流量 / 零库存 / 零生产 / 零采购守恒，以及自动紧界 Big-M 的落盘披露；
- 开源 HiGHS / CBC / SCIP 与 Gurobi 的后端兼容性（同一输入目标值一致）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any

import pandas as pd
import pytest

import engine.no.kernel as kernel_module
import engine.no.solution_pool as solution_pool_module
from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.compiler_l2 import attach_no_l2
from engine.no.contracts import NoRunConfig
from engine.no.kernel import default_l0_modules, default_l1_modules, run_no_plan
from engine.no.modules import AssetsConstraintsModule, FacilityOpenCloseModule
from engine.sop.solver_backend import probe_available_solvers

TOLERANCE = 1e-6
START = date(2027, 1, 1)
UNIT_WEIGHT_KG = 10.0
UNITS_PER_PALLET = 20.0
UNIT_VALUE = 100.0
HOLDING_RATE = 0.2
#: 单期持货 = 年费率 × 货值 × 计划期天数 ÷ 365
HOLDING_PER_UNIT_PERIOD = HOLDING_RATE * UNIT_VALUE * 30 / 365


# ---------------------------------------------------------------- 案例构造


def _lane(lane_id: str, origin: str, dest: str, **overrides: Any) -> dict[str, Any]:
    row = {
        "lane_id": lane_id,
        "origin_site_id": origin,
        "dest_site_id": dest,
        "transport_mode": "FTL",
        "rate_type": "PER_KG_WITH_MIN",
        "distance_km": 100.0,
        "capacity_weight_kg": 5000.0,
        "min_charge_cny": 0.0,
        "fixed_trip_cost_cny": 0.0,
        "rate_per_km_cny": 0.0,
        "rate_per_kg_cny": 0.0,
    }
    row.update(overrides)
    return row


def _order(trace_id: str, qty: float, due: str, sku: str = "SKU_A") -> dict[str, Any]:
    return {
        "trace_id": trace_id,
        "customer_id": "CUST_1",
        "sku_id": sku,
        "order_qty": qty,
        "order_created_at": "2027-01-01",
        "customer_due_at": due,
    }


def _product(sku_id: str = "SKU_A", **overrides: Any) -> dict[str, Any]:
    row = {
        "sku_id": sku_id,
        "sku_name": sku_id,
        "base_unit": "pcs",
        "unit_weight_kg": UNIT_WEIGHT_KG,
        "unit_volume_m3": 0.1,
        "units_per_pallet": UNITS_PER_PALLET,
        "unit_value": UNIT_VALUE,
    }
    row.update(overrides)
    return row


def _policy(site: str, sku: str = "SKU_A", initial: float = 0.0) -> dict[str, Any]:
    return {
        "facility_id": site,
        "sku_id": sku,
        "initial_on_hand": initial,
        "safety_stock_s": 0.0,
        "target_max_S": 0.0,
        "annual_holding_rate": HOLDING_RATE,
        "stockout_penalty_cny_per_unit": 0.0,
    }


def _facility(
    site_id: str,
    *,
    inclusion_type: str = "CONSIDER",
    initially_open: bool = False,
    initial_cost: float = 0.0,
    closing_cost: float = 0.0,
    other_cost_per_day: float = 0.0,
) -> dict[str, Any]:
    return {
        "site_id": site_id,
        "inclusion_type": inclusion_type,
        "initially_open": initially_open,
        "initial_cost": initial_cost,
        "closing_cost": closing_cost,
        "other_cost_per_day": other_cost_per_day,
    }


def _dc_network(
    *,
    dc_ids: tuple[str, ...] = ("DC_A", "DC_B"),
    demand: list[dict[str, Any]] | None = None,
    inventory: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """供应商 → 若干 DC → 客户的两层网络；入向 2 元/件、出向 1 元/件。"""
    sites = [{"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"}]
    sites += [{"site_id": dc, "site_name": dc, "site_type": "DC"} for dc in dc_ids]
    sites.append({"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"})
    lanes: list[dict[str, Any]] = []
    for dc in dc_ids:
        lanes.append(_lane(f"L_IN_{dc}", "SUP_1", dc, rate_per_kg_cny=0.2))
        lanes.append(
            _lane(f"L_OUT_{dc}", dc, "CUST_1", rate_type="FIXED_PER_TRIP", fixed_trip_cost_cny=500.0)
        )
    return {
        "sites": pd.DataFrame(sites),
        "products": pd.DataFrame([_product()]),
        "transport_lanes": pd.DataFrame(lanes),
        "demand_orders": pd.DataFrame(
            demand or [_order("D1", 50.0, "2027-01-15"), _order("D2", 40.0, "2027-02-10")]
        ),
        "inventory_policies": pd.DataFrame(inventory) if inventory else pd.DataFrame(),
    }


def _run(
    bundle: dict[str, Any],
    *,
    config: NoRunConfig | None = None,
    modules: tuple[Any, ...] | None = None,
) -> tuple[Any, Any]:
    config = config or NoRunConfig(period_days=30, num_periods=2, start_date=START)
    model_input = attach_no_l2(compile_no_model_input(bundle, config), bundle)
    if modules is None:
        modules = (*default_l0_modules(), FacilityOpenCloseModule(), AssetsConstraintsModule())
    return model_input, run_no_plan(model_input, config, modules)


def _flow(result: Any, lane_id: str, period: str, sku: str = "SKU_A") -> float:
    frame = result.tables["flows"]
    row = frame[
        (frame["lane_id"] == lane_id) & (frame["period"] == period) & (frame["sku_id"] == sku)
    ]
    return float(row["qty"].iloc[0])


def _inventory(result: Any, site: str, period: str, sku: str = "SKU_A") -> float:
    frame = result.tables["inventory"]
    row = frame[(frame["site_id"] == site) & (frame["period"] == period) & (frame["sku_id"] == sku)]
    return float(row["ending_qty"].iloc[0])


def _state(result: Any, site: str, period: str) -> pd.Series:
    frame = result.tables["site_state"]
    return frame[(frame["site_id"] == site) & (frame["period"] == period)].iloc[0]


def _open_sites(result: Any, period: str) -> set[str]:
    frame = result.tables["site_state"]
    rows = frame[(frame["period"] == period) & (frame["new_state"] == "Open")]
    return set(rows["site_id"])


# ---------------------------------------------------------------- 三态与开闭费用


def test_l2_three_state_inclusion_and_initial_cost_once() -> None:
    """三态选址：两个 Consider 候选中选开办费 + 运营费更低者，Initial Cost 只在开仓当期计一次。"""
    bundle = _dc_network()
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("DC_A", initial_cost=1000.0, other_cost_per_day=10.0),
            _facility("DC_B", initial_cost=2000.0, other_cost_per_day=0.0),
        ]
    )

    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    assert _open_sites(result, "P1") == {"DC_A"}
    assert _open_sites(result, "P2") == {"DC_A"}

    first = _state(result, "DC_A", "P1")
    assert (first["initial_state"], first["new_state"]) == ("Closed", "Open")
    assert first["initial_cost_cny"] == pytest.approx(1000.0, abs=TOLERANCE)
    assert first["closing_cost_cny"] == pytest.approx(0.0, abs=TOLERANCE)

    second = _state(result, "DC_A", "P2")
    assert (second["initial_state"], second["new_state"]) == ("Open", "Open")
    assert second["initial_cost_cny"] == pytest.approx(0.0, abs=TOLERANCE)

    # Other Cost = 按日单价 × 当期天数（30 天），仅在运站点计提
    other = result.tables["other_costs"]
    assert set(zip(other["site_id"], other["period"], strict=True)) == {("DC_A", "P1"), ("DC_A", "P2")}
    assert other["other_cost_per_period_cny"].tolist() == pytest.approx([300.0, 300.0], abs=TOLERANCE)

    operating = result.tables["operating_sites"]
    assert len(operating) == 4  # 2 站点 × 2 期间
    assert operating[operating["status"] == "Closed"]["total_cost_cny"].sum() == pytest.approx(0.0)

    assert result.cost_breakdown["站点开办费"] == pytest.approx(1000.0, abs=TOLERANCE)
    assert result.cost_breakdown["站点关闭费"] == pytest.approx(0.0, abs=TOLERANCE)
    assert result.cost_breakdown["站点固定运营费"] == pytest.approx(600.0, abs=TOLERANCE)
    # 运输 = 90 件 ×（入 2 元 + 出 1 元）= 270 元
    assert result.objective_total == pytest.approx(270.0 + 1000.0 + 600.0, abs=1e-6)
    assert _flow(result, "L_IN_DC_B", "P1") == pytest.approx(0.0, abs=TOLERANCE)
    assert _flow(result, "L_OUT_DC_B", "P2") == pytest.approx(0.0, abs=TOLERANCE)


def test_l2_closing_cost_once_and_other_cost_stops_after_closing() -> None:
    """跨期关仓：Closing Cost 只在关仓当期计一次，Other Cost 在关仓当期停止计提。

    用 P1 的资产数量约束把 DC_A 钉在首期在运，从而确定性地得到「P1 开 DC_A、P2 关 DC_A 开 DC_B」。
    """
    bundle = _dc_network()
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("DC_A", initially_open=True, closing_cost=100.0, other_cost_per_day=30.0),
            _facility("DC_B", initially_open=False, initial_cost=50.0, other_cost_per_day=1.0),
        ]
    )
    bundle["assets_constraints"] = pd.DataFrame(
        [
            {
                "constraint_id": "AC_P1",
                "group_name": "首期必开",
                "site_ids": "DC_A",
                "min_open": 1,
                "max_open": 1,
                "period_from": "P1",
                "period_to": "P1",
            }
        ]
    )

    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    assert _open_sites(result, "P1") == {"DC_A"}
    assert _open_sites(result, "P2") == {"DC_B"}

    closing = _state(result, "DC_A", "P2")
    assert (closing["initial_state"], closing["new_state"]) == ("Open", "Closed")
    assert closing["closing_cost_cny"] == pytest.approx(100.0, abs=TOLERANCE)
    assert closing["initial_cost_cny"] == pytest.approx(0.0, abs=TOLERANCE)

    opening = _state(result, "DC_B", "P2")
    assert (opening["initial_state"], opening["new_state"]) == ("Closed", "Open")
    assert opening["initial_cost_cny"] == pytest.approx(50.0, abs=TOLERANCE)

    other = result.tables["other_costs"]
    assert set(zip(other["site_id"], other["period"], strict=True)) == {("DC_A", "P1"), ("DC_B", "P2")}
    assert other.set_index(["site_id", "period"]).loc[("DC_A", "P1"), "other_cost_per_period_cny"] == (
        pytest.approx(900.0, abs=TOLERANCE)
    )
    assert other.set_index(["site_id", "period"]).loc[("DC_B", "P2"), "other_cost_per_period_cny"] == (
        pytest.approx(30.0, abs=TOLERANCE)
    )

    # 关闭站点：零流入、零流出、零期末库存
    assert _flow(result, "L_IN_DC_A", "P2") == pytest.approx(0.0, abs=TOLERANCE)
    assert _flow(result, "L_OUT_DC_A", "P2") == pytest.approx(0.0, abs=TOLERANCE)
    assert _inventory(result, "DC_A", "P2") == pytest.approx(0.0, abs=TOLERANCE)
    assert _flow(result, "L_IN_DC_B", "P2") == pytest.approx(40.0, abs=TOLERANCE)

    assert result.cost_breakdown["站点关闭费"] == pytest.approx(100.0, abs=TOLERANCE)
    assert result.cost_breakdown["站点开办费"] == pytest.approx(50.0, abs=TOLERANCE)
    assert result.cost_breakdown["站点固定运营费"] == pytest.approx(930.0, abs=TOLERANCE)
    # 运输 270 + DC_A P1 运营 900 + 关仓 100 + DC_B 开仓 50 + DC_B P2 运营 30
    assert result.objective_total == pytest.approx(270.0 + 900.0 + 100.0 + 50.0 + 30.0, abs=1e-6)


def test_l2_closing_in_first_period_stops_other_cost_immediately() -> None:
    """首期即关仓：Closing Cost 只计一次，Other Cost 从关仓当期起完全不再计提。

    手算：DC_A 初始在运、运营费 30 元/天（900 元/期），DC_B 开办费 50、运营费 1 元/天。
    - 首期关 DC_A 并开 DC_B：关仓 100 + 开办 50 + 两期运营 60 = 210；
    - 保留 DC_A 一期后再关：900 + 100 + 50 + 30 = 1080。
    因此最优解是首期即关仓，``other_costs`` 中不出现 DC_A 的任何行。
    """
    bundle = _dc_network()
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("DC_A", initially_open=True, closing_cost=100.0, other_cost_per_day=30.0),
            _facility("DC_B", initially_open=False, initial_cost=50.0, other_cost_per_day=1.0),
        ]
    )

    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    assert _open_sites(result, "P1") == {"DC_B"}
    assert _open_sites(result, "P2") == {"DC_B"}

    first = _state(result, "DC_A", "P1")
    assert (first["initial_state"], first["new_state"]) == ("Open", "Closed")
    assert first["closing_cost_cny"] == pytest.approx(100.0, abs=TOLERANCE)
    second = _state(result, "DC_A", "P2")
    assert (second["initial_state"], second["new_state"]) == ("Closed", "Closed")
    assert second["closing_cost_cny"] == pytest.approx(0.0, abs=TOLERANCE)

    other = result.tables["other_costs"]
    assert "DC_A" not in set(other["site_id"])
    assert set(zip(other["site_id"], other["period"], strict=True)) == {("DC_B", "P1"), ("DC_B", "P2")}

    for period in ("P1", "P2"):
        assert _flow(result, "L_IN_DC_A", period) == pytest.approx(0.0, abs=TOLERANCE)
        assert _flow(result, "L_OUT_DC_A", period) == pytest.approx(0.0, abs=TOLERANCE)
        assert _inventory(result, "DC_A", period) == pytest.approx(0.0, abs=TOLERANCE)

    assert result.cost_breakdown["站点关闭费"] == pytest.approx(100.0, abs=TOLERANCE)
    assert result.cost_breakdown["站点开办费"] == pytest.approx(50.0, abs=TOLERANCE)
    assert result.cost_breakdown["站点固定运营费"] == pytest.approx(60.0, abs=TOLERANCE)
    assert result.objective_total == pytest.approx(270.0 + 210.0, abs=1e-6)


def test_l2_include_and_exclude_are_hard_constraints() -> None:
    """Include 强制开启、Exclude 强制关闭，且 Exclude 站点不得承载任何流量。"""
    bundle = _dc_network()
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("DC_A", inclusion_type="INCLUDE", initially_open=True, other_cost_per_day=1.0),
            _facility("DC_B", inclusion_type="EXCLUDE", initially_open=True, initial_cost=1.0),
        ]
    )

    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    assert _open_sites(result, "P1") == {"DC_A"}
    assert _open_sites(result, "P2") == {"DC_A"}
    for period in ("P1", "P2"):
        assert _flow(result, "L_IN_DC_B", period) == pytest.approx(0.0, abs=TOLERANCE)
        assert _flow(result, "L_OUT_DC_B", period) == pytest.approx(0.0, abs=TOLERANCE)
        assert _state(result, "DC_B", period)["new_state"] == "Closed"
    # Include 站点即使成本更高也必须开启
    assert result.cost_breakdown["站点固定运营费"] == pytest.approx(60.0, abs=TOLERANCE)
    assert result.cost_breakdown["站点开办费"] == pytest.approx(0.0, abs=TOLERANCE)


def test_l2_all_candidates_excluded_is_infeasible_with_diagnostics() -> None:
    """全部候选被 Exclude 时模型不可行，并给出中文诊断而不是静默缺货。"""
    bundle = _dc_network()
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("DC_A", inclusion_type="EXCLUDE"),
            _facility("DC_B", inclusion_type="EXCLUDE"),
        ]
    )

    _, result = _run(bundle)

    assert result.status not in ("OPTIMAL", "FEASIBLE")
    assert result.tables == {}
    assert result.diagnostics
    assert result.kpi_publishable is False


# ---------------------------------------------------------------- 资产数量约束


def test_l2_assets_constraints_bound_open_count() -> None:
    """资产数量约束：站点组开启总数必须落在 [min_open, max_open] 内。"""
    bundle = _dc_network(dc_ids=("DC_A", "DC_B", "DC_C"))
    bundle["site_facility_options"] = pd.DataFrame(
        [_facility(site, initial_cost=10.0) for site in ("DC_A", "DC_B", "DC_C")]
    )
    bundle["assets_constraints"] = pd.DataFrame(
        [
            {
                "constraint_id": "AC_1",
                "group_name": "全部候选",
                "site_ids": "DC_A,DC_B,DC_C",
                "min_open": 1,
                "max_open": 1,
            }
        ]
    )

    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    table = result.tables["assets_constraints"]
    assert table["open_count"].tolist() == pytest.approx([1.0, 1.0], abs=TOLERANCE)
    assert table["satisfied"].all()
    assert table["site_count"].tolist() == [3, 3]
    assert len(_open_sites(result, "P1")) == 1
    assert len(_open_sites(result, "P2")) == 1
    # 只开一座：开办费 10 + 运输 270
    assert result.objective_total == pytest.approx(280.0, abs=1e-6)


def test_l2_assets_constraints_period_scope_and_json_site_ids() -> None:
    """资产数量约束的期间范围生效；``site_ids`` 支持 JSON 数组写法。"""
    bundle = _dc_network(dc_ids=("DC_A", "DC_B", "DC_C"))
    bundle["site_facility_options"] = pd.DataFrame(
        [_facility(site, initial_cost=10.0) for site in ("DC_A", "DC_B", "DC_C")]
    )
    bundle["assets_constraints"] = pd.DataFrame(
        [
            {
                "constraint_id": "AC_P2",
                "group_name": "末期至少两座",
                "site_ids": '["DC_A", "DC_B", "DC_C"]',
                "min_open": 2,
                "max_open": 2,
                "period_from": "P2",
                "period_to": "P2",
            }
        ]
    )

    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    table = result.tables["assets_constraints"]
    assert table["period"].tolist() == ["P2"]
    assert table["open_count"].iloc[0] == pytest.approx(2.0, abs=TOLERANCE)
    assert bool(table["satisfied"].iloc[0]) is True
    assert len(_open_sites(result, "P2")) == 2
    # 两座各计一次开办费 20 + 运输 270
    assert result.objective_total == pytest.approx(290.0, abs=1e-6)


# ---------------------------------------------------------------- 离散仓容分档


def test_l2_capacity_tier_switch_charges_capex_once() -> None:
    """仓容分档：期末库存超小档时必须启用大档；CapEx 只在首次启用当期计一次，可切回小档。"""
    bundle = _dc_network(
        dc_ids=("DC_A",),
        demand=[_order("D1", 50.0, "2027-01-15"), _order("D2", 40.0, "2027-02-10")],
        inventory=[_policy("DC_A", initial=100.0)],
    )
    bundle["site_facility_options"] = pd.DataFrame(
        [_facility("DC_A", inclusion_type="INCLUDE", initially_open=True)]
    )
    bundle["facility_capacity_tiers"] = pd.DataFrame(
        [
            {
                "site_id": "DC_A",
                "tier_name": "S",
                "capacity_pallets": 1.0,
                "capex": 0.0,
                "maintenance_per_period": 0.0,
            },
            {
                "site_id": "DC_A",
                "tier_name": "L",
                "capacity_pallets": 100.0,
                "capex": 1000.0,
                "maintenance_per_period": 50.0,
            },
        ]
    )

    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    # 期初 100 件、P1 需求 50 件 → P1 期末 50 件（2.5 托）> 小档 1 托；P2 期末 10 件（0.5 托）
    assert _inventory(result, "DC_A", "P1") == pytest.approx(50.0, abs=TOLERANCE)
    assert _inventory(result, "DC_A", "P2") == pytest.approx(10.0, abs=TOLERANCE)

    tiers = result.tables["capacity_tiers"]
    selected = {
        (row.period, row.tier_name): int(row.selected) for row in tiers.itertuples(index=False)
    }
    assert selected[("P1", "L")] == 1
    assert selected[("P1", "S")] == 0
    assert selected[("P2", "S")] == 1
    assert selected[("P2", "L")] == 0

    assert result.cost_breakdown["仓容分档投资"] == pytest.approx(1000.0, abs=TOLERANCE)
    assert result.cost_breakdown["仓容分档维护费"] == pytest.approx(50.0, abs=TOLERANCE)

    holding = (50.0 + 10.0) * HOLDING_PER_UNIT_PERIOD
    transport = 90.0 * 1.0  # 仅出库车道：期初库存已在 DC_A
    assert result.objective_total == pytest.approx(
        transport + holding + 1000.0 + 50.0, abs=1e-6
    )


def test_l2_capacity_tier_capacity_is_binding() -> None:
    """档位容量不足时模型不可行（不得用自有库容兜底，也不得突破档位上限）。"""
    bundle = _dc_network(
        dc_ids=("DC_A",),
        inventory=[_policy("DC_A", initial=100.0)],
    )
    bundle["site_facility_options"] = pd.DataFrame(
        [_facility("DC_A", inclusion_type="INCLUDE", initially_open=True)]
    )
    bundle["facility_capacity_tiers"] = pd.DataFrame(
        [
            {
                "site_id": "DC_A",
                "tier_name": "S",
                "capacity_pallets": 1.0,
                "capex": 0.0,
                "maintenance_per_period": 0.0,
            }
        ]
    )

    _, result = _run(bundle)

    assert result.status not in ("OPTIMAL", "FEASIBLE")
    assert result.diagnostics


# ---------------------------------------------------------------- Top-K 解池


def test_l2_top_k_pool_objectives_strictly_worsen() -> None:
    """Top-K 解池：候选解按 iteration = 1..K 编号，目标值严格单调劣化且网络互不相同。"""
    bundle = _dc_network(dc_ids=("DC_A", "DC_B", "DC_C"))
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("DC_A", initial_cost=10.0),
            _facility("DC_B", initial_cost=20.0),
            _facility("DC_C", initial_cost=30.0),
        ]
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, solution_pool_size=3)

    _, result = _run(bundle, config=config)

    assert result.status == "OPTIMAL"
    pool = result.solution_pool
    assert [candidate.iteration for candidate in pool] == [1, 2, 3]
    objectives = [candidate.objective_total for candidate in pool]
    assert objectives[0] == pytest.approx(result.objective_total, abs=TOLERANCE)
    assert objectives[0] < objectives[1] < objectives[2]
    assert objectives[0] == pytest.approx(280.0, abs=1e-6)  # 只开 DC_A：10 + 270
    assert objectives[1] == pytest.approx(290.0, abs=1e-6)  # 只开 DC_B：20 + 270
    assert objectives[2] == pytest.approx(300.0, abs=1e-6)  # 30 + 270（两座或 DC_C）

    open_sets = []
    for candidate in pool:
        state = candidate.tables["site_state"]
        rows = state[(state["period"] == "P1") & (state["new_state"] == "Open")]
        open_sets.append(frozenset(rows["site_id"]))
    assert len(set(open_sets)) == 3
    assert result.binary_assignment


def test_l2_top_k_pool_reports_shortfall_when_no_more_solutions() -> None:
    """解池请求数超过可行备选数时提前结束，并在 warnings 中如实披露实际套数。"""
    # 只有一座候选仓且两期都有需求：唯一可行组合是「两期都开」，因此第 2 轮必然无解
    bundle = _dc_network(dc_ids=("DC_A",))
    bundle["site_facility_options"] = pd.DataFrame([_facility("DC_A", initial_cost=10.0)])
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, solution_pool_size=3)

    _, result = _run(bundle, config=config)

    assert result.status == "OPTIMAL"
    assert len(result.solution_pool) == 1
    assert result.solution_pool[0].objective_total == pytest.approx(280.0, abs=1e-6)
    assert any("Top-K 解池" in line for line in result.warnings)


def test_l2_top_k_pool_rounds_force_zero_mip_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """解池每一轮都必须证明最优：沿用默认 0.005 的 Gap 会漏掉间隙内更优的备选网络。"""
    captured: list[float] = []
    real_model = kernel_module.MipModel

    def spy_model(backend: Any, is_mip: bool, options: Any) -> Any:
        captured.append(float(options.mip_gap))
        return real_model(backend, is_mip, options)

    monkeypatch.setattr(kernel_module, "MipModel", spy_model)

    bundle = _dc_network(dc_ids=("DC_A", "DC_B"))
    bundle["site_facility_options"] = pd.DataFrame(
        [_facility("DC_A", initial_cost=10.0), _facility("DC_B", initial_cost=20.0)]
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, solution_pool_size=2)

    _, result = _run(bundle, config=config)

    assert len(result.solution_pool) == 2
    assert captured == [0.0, 0.0]
    # 单轮（非解池）调用仍沿用 SolverOptions 默认 Gap，不改变既有行为
    captured.clear()
    _run(bundle, config=NoRunConfig(period_days=30, num_periods=2, start_date=START))
    assert captured == [0.005]


def test_l2_top_k_pool_tolerates_mip_gap_float_noise(monkeypatch: pytest.MonkeyPatch) -> None:
    """求解器在 Gap=0 下仍返回 ~1e-15 的浮点噪声时，不得把已证明最优的候选误报为未证明。"""
    real_run_single = solution_pool_module._run_single
    gap = [3.7e-15]

    def noisy_run_single(*args: Any, **kwargs: Any) -> Any:
        return replace(real_run_single(*args, **kwargs), mip_gap=gap[0])

    monkeypatch.setattr(solution_pool_module, "_run_single", noisy_run_single)

    bundle = _dc_network(dc_ids=("DC_A", "DC_B"))
    bundle["site_facility_options"] = pd.DataFrame(
        [_facility("DC_A", initial_cost=10.0), _facility("DC_B", initial_cost=20.0)]
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, solution_pool_size=2)

    _, result = _run(bundle, config=config)

    assert len(result.solution_pool) == 2
    assert all(candidate.status == "OPTIMAL" for candidate in result.solution_pool)
    assert not any("未证明最优" in line for line in result.warnings)

    # 容差不是无差别静默：Gap 明显超出容差（真实未证明最优）时仍须告警
    gap[0] = 1e-6
    _, unproven = _run(bundle, config=config)
    assert any("未证明最优" in line for line in unproven.warnings)


# ---------------------------------------------------------------- 关闭站点零业务量（L1 + L2）


def _factory_bundle() -> dict[str, Any]:
    """两座工厂的最小 L1 案例：FG_1 需 2 件 RM_1，工厂各自一条产线与一条供应边。"""
    products = [
        _product("RM_1", unit_weight_kg=5.0, units_per_pallet=50.0, unit_value=10.0),
        _product("FG_1"),
    ]
    return {
        "sites": pd.DataFrame(
            [
                {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"},
                {"site_id": "FAC_1", "site_name": "工厂一", "site_type": "FACTORY"},
                {"site_id": "FAC_2", "site_name": "工厂二", "site_type": "FACTORY"},
                {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"},
            ]
        ),
        "products": pd.DataFrame(products),
        "transport_lanes": pd.DataFrame(
            [
                _lane("L_F1_CUST", "FAC_1", "CUST_1", rate_per_kg_cny=0.1),
                _lane("L_F2_CUST", "FAC_2", "CUST_1", rate_per_kg_cny=0.1),
            ]
        ),
        "demand_orders": pd.DataFrame(
            [_order("D1", 100.0, "2027-01-15", "FG_1"), _order("D2", 80.0, "2027-02-10", "FG_1")]
        ),
        "inventory_policies": pd.DataFrame(
            [
                _policy("FAC_1", "FG_1"),
                _policy("FAC_1", "RM_1"),
                _policy("FAC_2", "FG_1"),
                _policy("FAC_2", "RM_1"),
            ]
        ),
        "bom": pd.DataFrame(
            [{"finished_sku_id": "FG_1", "component_sku_id": "RM_1", "component_qty": 2.0}]
        ),
        "manufacturing_edges": pd.DataFrame(
            [
                {
                    "factory_id": "FAC_1",
                    "line_id": "LINE_1",
                    "sku_id": "FG_1",
                    "rate_units_per_hour": 10.0,
                    "processing_cost_cny_per_unit": 5.0,
                    "yield_rate": 1.0,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                },
                {
                    "factory_id": "FAC_2",
                    "line_id": "LINE_2",
                    "sku_id": "FG_1",
                    "rate_units_per_hour": 10.0,
                    "processing_cost_cny_per_unit": 6.0,
                    "yield_rate": 1.0,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                },
            ]
        ),
        "supply_edges": pd.DataFrame(
            [
                {
                    "supplier_id": "SUP_1",
                    "factory_id": "FAC_1",
                    "raw_sku_id": "RM_1",
                    "unit_cost_cny": 3.0,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                },
                {
                    "supplier_id": "SUP_1",
                    "factory_id": "FAC_2",
                    "raw_sku_id": "RM_1",
                    "unit_cost_cny": 3.0,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                },
            ]
        ),
        "production_lines": pd.DataFrame(
            [
                {"line_id": "LINE_1", "factory_id": "FAC_1"},
                {"line_id": "LINE_2", "factory_id": "FAC_2"},
            ]
        ),
        "production_shift_tiers": pd.DataFrame(
            [
                {
                    "line_id": line_id,
                    "period_id": "DEFAULT",
                    "base_shifts": 1,
                    "max_shifts": 1,
                    "hours_per_shift_month": 160.0,
                    "calibrated_effective_cap_ratio": 1.0,
                    "extra_shift_fixed_cost_cny_per_month": 0.0,
                    "max_overtime_hours_per_month": 0.0,
                    "overtime_cost_cny_per_hour": 0.0,
                    "subcontract_allowed": False,
                    "subcontract_max_units_per_month": 0.0,
                    "subcontract_premium_cny_per_unit": 0.0,
                }
                for line_id in ("LINE_1", "LINE_2")
            ]
        ),
        "warehouse_capacities": pd.DataFrame(
            [
                {
                    "site_id": site,
                    "effective_from_period": "M01",
                    "max_storage_pallets": 1000.0,
                    "intra_month_peak_factor": 1.0,
                    "max_monthly_inbound_pallets": 1000.0,
                    "max_monthly_outbound_pallets": 1000.0,
                    "inbound_handling_cost_cny_per_pallet": 0.0,
                    "outbound_handling_cost_cny_per_pallet": 0.0,
                    "overflow_rental_max_pallets": 0.0,
                    "overflow_rental_cost_cny_per_pallet_month": 0.0,
                }
                for site in ("FAC_1", "FAC_2")
            ]
        ),
    }


def test_l2_closed_factory_has_zero_production_purchase_and_inventory() -> None:
    """关闭的工厂：自产、采购、委外与期末持货全部为 0，且紧界 Big-M 落盘披露。"""
    bundle = _factory_bundle()
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("FAC_1", initial_cost=1_000_000.0),
            _facility("FAC_2", inclusion_type="INCLUDE", initially_open=True),
        ]
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    model_input = attach_no_l2(attach_no_l1(compile_no_model_input(bundle, config), bundle), bundle)
    modules = (*default_l1_modules(config), FacilityOpenCloseModule(), AssetsConstraintsModule())

    result = run_no_plan(model_input, config, modules)

    assert result.status == "OPTIMAL"
    assert _open_sites(result, "P1") == {"FAC_2"}
    assert _open_sites(result, "P2") == {"FAC_2"}

    production = result.tables["production"]
    assert production[production["factory_id"] == "FAC_1"]["qty"].abs().max() == pytest.approx(
        0.0, abs=TOLERANCE
    )
    assert production[production["factory_id"] == "FAC_2"]["qty"].sum() == pytest.approx(
        180.0, abs=TOLERANCE
    )

    purchase = result.tables["purchase"]
    assert purchase[purchase["factory_id"] == "FAC_1"]["qty"].abs().max() == pytest.approx(
        0.0, abs=TOLERANCE
    )
    assert purchase[purchase["factory_id"] == "FAC_2"]["qty"].sum() == pytest.approx(
        360.0, abs=TOLERANCE
    )

    assert _inventory(result, "FAC_1", "P1", "FG_1") == pytest.approx(0.0, abs=TOLERANCE)
    assert _inventory(result, "FAC_1", "P2", "RM_1") == pytest.approx(0.0, abs=TOLERANCE)

    bounds = result.tables["tight_bounds"]
    kinds = set(bounds[bounds["site_id"] == "FAC_1"]["kind"])
    assert {"production", "purchase", "inventory"} <= kinds
    assert (bounds["big_m"] > 0).all()
    assert (bounds["big_m"] < 1e9).all()
    assert set(bounds["source"]) <= {"需求上界", "物理上限"}


# ---------------------------------------------------------------- 后端兼容性


def _available_mip_backends() -> list[str]:
    return [
        item["id"]
        for item in probe_available_solvers()
        if item["available"] and item["supports_mip"]
    ]


@pytest.mark.parametrize("backend", _available_mip_backends())
def test_l2_open_close_gives_same_objective_on_every_mip_backend(backend: str) -> None:
    """开源 HiGHS / CBC / SCIP 与 Gurobi 在同一 L2 输入下给出同一目标值与同一选址结果。"""
    bundle = _dc_network(dc_ids=("DC_A", "DC_B", "DC_C"))
    bundle["site_facility_options"] = pd.DataFrame(
        [
            _facility("DC_A", initial_cost=1000.0, other_cost_per_day=10.0),
            _facility("DC_B", initial_cost=900.0, other_cost_per_day=12.0),
            _facility("DC_C", initial_cost=950.0, other_cost_per_day=11.0),
        ]
    )
    config = NoRunConfig(
        period_days=30, num_periods=2, start_date=START, solver_preference=backend
    )

    _, result = _run(bundle, config=config)

    assert result.status == "OPTIMAL"
    assert result.solver == backend
    # DC_B：900 + 12 × 30 × 2 = 1620；DC_A：1000 + 600 = 1600 → 选 DC_A
    assert _open_sites(result, "P1") == {"DC_A"}
    assert result.objective_total == pytest.approx(270.0 + 1000.0 + 600.0, abs=1e-6)
