"""NO-First Phase 2 / 2.2：内核扩展加固的独立验收。

覆盖 2.2 拍板的两项内核扩展（先于 L1 模块落地）：

1. ``NoBuildContext.add_objective`` 在上下文内按变量累加系数，由 ``kernel.py`` 统一写入求解器目标函数，
   杜绝多模块对同一变量设系数时互相覆写；
2. ``NoBuildContext`` 提供统一节点平衡项登记机制，L1 模块可向 ``(site, sku, period)`` 守恒方程注入线性项，
   生产逻辑不写进 ``flow_balance.py``。

同时验证：注入结果与模块顺序无关、守恒行重复声明显式失败。
原 20 项 L0 单测（``tests/test_no_l0_engine.py``）在本轮加固后保持全绿。
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
import pytest

from engine.no.compiler import compile_no_model_input
from engine.no.contracts import NoRunConfig
from engine.no.kernel import default_l0_modules, run_no_plan
from engine.no.module_base import NoBuildContext, NoModuleResult

TOLERANCE = 1e-6
START = date(2027, 1, 1)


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


def _order(trace_id: str, customer: str, qty: float, due: str) -> dict[str, Any]:
    return {
        "trace_id": trace_id,
        "customer_id": customer,
        "sku_id": "SKU_A",
        "order_qty": qty,
        "order_created_at": "2027-01-01",
        "customer_due_at": due,
    }


def _bundle(
    *,
    sites: list[dict[str, Any]],
    lanes: list[dict[str, Any]],
    demand: list[dict[str, Any]],
    inventory: list[dict[str, Any]] | None = None,
) -> dict[str, pd.DataFrame]:
    lane_columns = list(_lane("L", "O", "D").keys())
    return {
        "sites": pd.DataFrame(sites),
        "products": pd.DataFrame(
            [
                {
                    "sku_id": "SKU_A",
                    "sku_name": "A",
                    "base_unit": "pcs",
                    "unit_weight_kg": 10.0,
                    "unit_volume_m3": 0.1,
                    "units_per_pallet": 20.0,
                    "unit_value": 100.0,
                }
            ]
        ),
        "transport_lanes": pd.DataFrame(lanes, columns=lane_columns),
        "demand_orders": pd.DataFrame(demand),
        "inventory_policies": pd.DataFrame(inventory) if inventory else pd.DataFrame(),
    }


def _baseline_bundle() -> dict[str, pd.DataFrame]:
    """与 L0 手算基线同源：SUP_1 → DC_1 → CUST_1，DC_1 期初 60 件，P1 50 件、P2 40 件。

    目标 = 运输 150 + 持货 16.4383561644 = 166.4383561644 元。
    """
    return _bundle(
        sites=[
            {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"},
            {"site_id": "DC_1", "site_name": "总仓", "site_type": "DC"},
            {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"},
        ],
        lanes=[
            _lane("L_SUP_DC", "SUP_1", "DC_1", rate_per_kg_cny=0.2),
            _lane("L_DC_CUST", "DC_1", "CUST_1", rate_type="FIXED_PER_TRIP", fixed_trip_cost_cny=500.0),
            _lane("L_SUP_CUST", "SUP_1", "CUST_1", rate_per_kg_cny=0.4),
        ],
        demand=[_order("D1", "CUST_1", 50.0, "2027-01-15"), _order("D2", "CUST_1", 40.0, "2027-02-10")],
        inventory=[
            {
                "facility_id": "DC_1",
                "sku_id": "SKU_A",
                "initial_on_hand": 60.0,
                "safety_stock_s": 0.0,
                "target_max_S": 0.0,
                "annual_holding_rate": 0.2,
                "stockout_penalty_cny_per_unit": 0.0,
            }
        ],
    )


def _production_bundle() -> dict[str, pd.DataFrame]:
    """SUP_1 → DC_1 → CUST_1，无期初库存，P1 需求 100 件。

    入库 2.0 元/件、出库 1.0 元/件；纯 L0 只能从 SUP_1 采购，目标 = 100 × 3.0 = 300 元。
    """
    return _bundle(
        sites=[
            {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"},
            {"site_id": "DC_1", "site_name": "总仓", "site_type": "DC"},
            {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"},
        ],
        lanes=[
            _lane("L_SUP_DC", "SUP_1", "DC_1", rate_per_kg_cny=0.2),
            _lane("L_DC_CUST", "DC_1", "CUST_1", rate_type="FIXED_PER_TRIP", fixed_trip_cost_cny=500.0),
        ],
        demand=[_order("D1", "CUST_1", 100.0, "2027-01-15")],
    )


class _FlowSurchargeStub:
    """测试用模块：对指定车道的流量变量追加目标系数（模拟多模块写同一变量）。"""

    name = "flow_surcharge_stub"
    requires_mip = False

    def __init__(self, lane_id: str, coefficient: float, label: str) -> None:
        self._lane_id = lane_id
        self._coefficient = coefficient
        self._label = label

    def register_variables(self, ctx: NoBuildContext) -> None:
        return None

    def register_constraints(self, ctx: NoBuildContext) -> None:
        return None

    def register_objective(self, ctx: NoBuildContext) -> None:
        for sku in ctx.skus:
            for period in ctx.periods:
                ctx.add_objective(ctx.flow(self._lane_id, sku, period), self._coefficient)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        qty = sum(
            ctx.flow(self._lane_id, sku, period).solution_value()
            for sku in ctx.skus
            for period in ctx.periods
        )
        return NoModuleResult(cost=self._coefficient * qty, cost_label=self._label)


class _ProductionStub:
    """测试用注入模块：在中转节点就地生产，向守恒方程注入产出项并计入目标。"""

    name = "production_stub"
    requires_mip = False

    def __init__(self, site_id: str, sku_id: str, unit_cost: float) -> None:
        self._site_id = site_id
        self._sku_id = sku_id
        self._unit_cost = unit_cost

    def _production(self, ctx: NoBuildContext, period: int) -> Any:
        label = ctx.period_label(period)
        return ctx.variable(
            "PROD",
            (self._site_id, self._sku_id, label),
            category="PRODUCTION",
            description_zh=f"{self._site_id} 在 {label} 生产 {self._sku_id} 的数量（件）",
        )

    def register_variables(self, ctx: NoBuildContext) -> None:
        for period in ctx.periods:
            self._production(ctx, period)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for period in ctx.periods:
            ctx.add_balance_term(
                self._site_id, self._sku_id, period, self._production(ctx, period), 1.0
            )

    def register_objective(self, ctx: NoBuildContext) -> None:
        for period in ctx.periods:
            ctx.add_objective(self._production(ctx, period), self._unit_cost)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows = [
            {
                "site_id": self._site_id,
                "sku_id": self._sku_id,
                "period": ctx.period_label(period),
                "qty": self._production(ctx, period).solution_value(),
            }
            for period in ctx.periods
        ]
        total = sum(row["qty"] for row in rows) * self._unit_cost
        return NoModuleResult(
            tables={"production": pd.DataFrame(rows, columns=["site_id", "sku_id", "period", "qty"])},
            cost=total,
            cost_label="生产成本",
        )


class _DuplicateRowStub:
    """测试用模块：对已被 flow_balance 声明的守恒行重复声明。"""

    name = "duplicate_row_stub"
    requires_mip = False

    def register_variables(self, ctx: NoBuildContext) -> None:
        return None

    def register_constraints(self, ctx: NoBuildContext) -> None:
        ctx.declare_balance_row(
            "DC_1",
            "SKU_A",
            0,
            name="BAL|DUP",
            lb=0.0,
            ub=0.0,
            category="FLOW_BALANCE",
            description_zh="重复声明的守恒行",
        )

    def register_objective(self, ctx: NoBuildContext) -> None:
        return None

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        return NoModuleResult()


# ------------------------------------------------------------------ 目标系数累加


def test_objective_coefficients_accumulate_across_modules() -> None:
    """两个模块对同一流量变量设系数时必须相加，且不得覆盖 flow_balance 自身的运输系数。"""
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    model_input = compile_no_model_input(_baseline_bundle(), config)
    baseline = run_no_plan(model_input, config)
    assert baseline.objective_total == pytest.approx(
        150.0 + 10.0 * 0.2 * 100.0 * 30.0 / 365.0, abs=TOLERANCE
    )

    modules = (
        *default_l0_modules(),
        _FlowSurchargeStub("L_DC_CUST", 0.25, "附加费"),
        _FlowSurchargeStub("L_DC_CUST", -0.10, "返利"),
    )
    result = run_no_plan(model_input, config, modules=modules)

    assert result.status == "OPTIMAL"
    # 90 件经 L_DC_CUST：+0.25 − 0.10 = +0.15 元/件
    assert result.cost_breakdown["附加费"] == pytest.approx(22.5, abs=TOLERANCE)
    assert result.cost_breakdown["返利"] == pytest.approx(-9.0, abs=TOLERANCE)
    assert result.cost_breakdown["运输成本"] == pytest.approx(150.0, abs=TOLERANCE)
    assert result.objective_total == pytest.approx(baseline.objective_total + 13.5, abs=TOLERANCE)
    assert result.objective_check_delta < TOLERANCE
    assert all("目标分解" not in warning for warning in result.warnings)

    flows = result.flows.set_index(["lane_id", "period"])["qty"]
    assert flows[("L_DC_CUST", "P1")] == pytest.approx(50.0, abs=TOLERANCE)
    assert flows[("L_DC_CUST", "P2")] == pytest.approx(40.0, abs=TOLERANCE)


# ------------------------------------------------------------------ 节点平衡项登记


def test_l1_module_injects_balance_terms_into_node_conservation() -> None:
    """注入项进入 (site, sku, period) 守恒方程：就地生产 0.5 + 出库 1.0 优于采购入库 2.0 + 出库 1.0。"""
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    model_input = compile_no_model_input(_production_bundle(), config)

    without_injection = run_no_plan(model_input, config)
    assert without_injection.objective_total == pytest.approx(300.0, abs=TOLERANCE)

    modules = (*default_l0_modules(), _ProductionStub("DC_1", "SKU_A", 0.5))
    result = run_no_plan(model_input, config, modules=modules)

    assert result.status == "OPTIMAL"
    flows = result.flows.set_index(["lane_id", "period"])["qty"]
    assert flows[("L_SUP_DC", "P1")] == pytest.approx(0.0, abs=TOLERANCE)
    assert flows[("L_DC_CUST", "P1")] == pytest.approx(100.0, abs=TOLERANCE)

    production = result.tables["production"].set_index(["site_id", "sku_id", "period"])["qty"]
    assert production[("DC_1", "SKU_A", "P1")] == pytest.approx(100.0, abs=TOLERANCE)

    inventory = result.inventory.set_index(["site_id", "sku_id", "period"])
    assert inventory.loc[("DC_1", "SKU_A", "P1"), "ending_qty"] == pytest.approx(0.0, abs=TOLERANCE)

    assert result.cost_breakdown["生产成本"] == pytest.approx(50.0, abs=TOLERANCE)
    assert result.cost_breakdown["运输成本"] == pytest.approx(100.0, abs=TOLERANCE)
    assert result.objective_total == pytest.approx(150.0, abs=TOLERANCE)
    assert result.objective_check_delta < TOLERANCE

    # 逐点守恒复核（期初 + 流入 + 注入产出 − 流出 = 期末）
    row = result.inventory.set_index(["site_id", "sku_id", "period"]).loc[("DC_1", "SKU_A", "P1")]
    inflow = flows[("L_SUP_DC", "P1")]
    outflow = flows[("L_DC_CUST", "P1")]
    assert row.beginning_qty + inflow + 100.0 - outflow == pytest.approx(row.ending_qty, abs=TOLERANCE)


def test_balance_term_injection_is_module_order_independent() -> None:
    """注入模块无论排在 L0 模块之前还是之后，结果与指纹都必须一致。"""
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    model_input = compile_no_model_input(_production_bundle(), config)
    stub = _ProductionStub("DC_1", "SKU_A", 0.5)

    forward = run_no_plan(model_input, config, modules=(*default_l0_modules(), stub))
    backward = run_no_plan(model_input, config, modules=(stub, *default_l0_modules()))

    assert forward.status == backward.status == "OPTIMAL"
    assert forward.objective_total == pytest.approx(backward.objective_total, abs=TOLERANCE)
    assert forward.output_fingerprint == backward.output_fingerprint


def test_duplicate_balance_row_declaration_fails_loudly() -> None:
    """同一 (site, sku, period) 守恒行被两个模块声明时必须显式失败，禁止静默覆盖。"""
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    model_input = compile_no_model_input(_production_bundle(), config)

    with pytest.raises(RuntimeError, match="节点守恒行重复声明"):
        run_no_plan(model_input, config, modules=(*default_l0_modules(), _DuplicateRowStub()))
