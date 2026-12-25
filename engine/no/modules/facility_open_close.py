"""NO-L2 站点开闭与离散仓容分档模块（``requires_mip=True``）。

口径（对齐 ``docs/no-first-architecture-v2.md`` §3.2–3.3 与 §8.3 实测）：

* **三态纳入**：``INCLUDE`` 强制开启、``EXCLUDE`` 强制关闭、``CONSIDER`` 由模型决定；
  未在 ``ir.facilities`` 登记的站点视为常开，不建变量、不参与开闭决策。
* **跨期状态转移**：``open[s,t] − open[s,t−1] = opened[s,t] − closed[s,t]``（首期用 ``initially_open``），
  且 ``opened + closed ≤ 1``，保证同一期间不同时开仓与关仓。
* **费用计提**：``Initial Cost`` / ``Closing Cost`` 只在状态切换当期计提一次；
  ``Other Cost`` 按当期天数在 ``Status = Open`` 时计提，关仓当期停止。
* **关闭站点禁止业务量**：流入、流出、期末持货、自产、采购与委外全部与 ``open[s,t]`` 联动，
  Big-M 由 :mod:`engine.no.tightener` 按需求上界与物理上限自动推导（禁止全局 ``1e9``），
  每条紧界的取值与依据写入 ``tight_bounds`` 明细表。
* **离散仓容分档**：``Σ 档位 ≤ open``，选中档位即生效该档容量上限（按月内峰值系数折算托盘）；
  一次性 CapEx 在档位首次生效当期计提，按期维护固定费在生效期间计提。
  有档位的站点不再叠加 ``warehouse_capacity`` 的自有库容上限（由该模块跳过）。

边界行为：若站点在关仓当期仍有结转库存且无法在当期清空，模型会判为不可行；
这是「关闭站点零库存」硬约束的直接结果，诊断信息会指向对应联动约束。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import (
    CONSIDER_FACILITY,
    FACILITY_INCLUSION_TYPES,
    INCLUDE_FACILITY,
    NoCapacityTier,
    NoFacility,
)
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.no.tightener import NoTightener, TightBound, period_days
from engine.sop.solver_backend import MipVar

SITE_STATE_COLUMNS = [
    "period",
    "site_id",
    "initial_state",
    "new_state",
    "initial_cost_cny",
    "closing_cost_cny",
]
OTHER_COST_COLUMNS = [
    "period",
    "site_id",
    "other_cost_per_day_cny",
    "other_cost_per_period_cny",
]
OPERATING_SITE_COLUMNS = [
    "period",
    "site_id",
    "status",
    "initial_cost_cny",
    "closing_cost_cny",
    "other_cost_per_period_cny",
    "total_cost_cny",
]
CAPACITY_TIER_COLUMNS = [
    "period",
    "site_id",
    "tier_name",
    "selected",
    "capacity_pallets",
    "capex_cny",
    "maintenance_cny",
]
TIGHT_BOUND_COLUMNS = ["kind", "site_id", "period", "big_m", "source", "basis"]
TIGHTENER_NOTE_COLUMNS = ["note"]

STATE_OPEN = "Open"
STATE_CLOSED = "Closed"

_KIND_LABELS = {
    "inbound": "流入",
    "outbound": "流出",
    "inventory": "期末持货",
    "production": "自产",
    "purchase": "采购",
    "subcontract": "委外",
    "supply": "源点供给",
}


class FacilityOpenCloseModule:
    """NO-L2 站点开闭、状态转移费用与离散仓容分档。"""

    name = "facility_open_close"
    requires_mip = True

    def __init__(self) -> None:
        self._facilities: dict[str, NoFacility] = {}
        self._tiers: dict[str, tuple[NoCapacityTier, ...]] = {}
        self._tightener: NoTightener | None = None
        self._bounds: list[dict[str, object]] = []
        self._days: dict[int, int] = {}
        self._peak: dict[str, float] = {}
        self._upp: dict[str, float] = {}

    # ---- 准备 ----

    def _prepare(self, ctx: NoBuildContext) -> None:
        self._facilities = {item.site_id: item for item in ctx.ir.facilities}
        for facility in self._facilities.values():
            if facility.inclusion_type not in FACILITY_INCLUSION_TYPES:
                raise ValueError(
                    f"站点 {facility.site_id} 的 inclusion_type 非法：{facility.inclusion_type}"
                )
        grouped: dict[str, list[NoCapacityTier]] = {}
        for tier in ctx.ir.capacity_tiers:
            grouped.setdefault(tier.site_id, []).append(tier)
        self._tiers = {
            site: tuple(sorted(items, key=lambda item: item.tier_name))
            for site, items in grouped.items()
        }
        unknown = sorted(set(self._tiers) - set(self._facilities))
        if unknown:
            raise ValueError(f"facility_capacity_tiers 引用了未登记选址属性的站点：{', '.join(unknown)}")
        self._tightener = NoTightener(ctx.ir, ctx.config)
        self._days = {period.index: period_days(ctx.ir, period.index) for period in ctx.ir.periods}
        self._upp = {spec.sku_id: float(spec.units_per_pallet) for spec in ctx.ir.sku_specs}
        self._peak = {wh.site_id: float(wh.intra_month_peak_factor) for wh in ctx.ir.warehouses}

    @staticmethod
    def _holding_skus(ctx: NoBuildContext, site_id: str) -> tuple[str, ...]:
        return tuple(sorted(sku for (holder, sku) in ctx.holding_pairs() if holder == site_id))

    # ---- 变量 ----

    def register_variables(self, ctx: NoBuildContext) -> None:
        if not ctx.ir.facilities:
            return
        self._prepare(ctx)
        for site in sorted(self._facilities):
            for period in ctx.periods:
                label = ctx.period_label(period)
                ctx.variable(
                    "OPEN",
                    (site, label),
                    category="FACILITY_STATE",
                    description_zh=f"站点 {site} 在 {label} 是否在运（1=开启，0=关闭）",
                    lb=0.0,
                    ub=1.0,
                    integer=True,
                )
                ctx.variable(
                    "OPENED",
                    (site, label),
                    category="FACILITY_STATE",
                    description_zh=f"站点 {site} 在 {label} 是否由关闭切换为开启",
                    lb=0.0,
                    ub=1.0,
                    integer=True,
                )
                ctx.variable(
                    "CLOSED",
                    (site, label),
                    category="FACILITY_STATE",
                    description_zh=f"站点 {site} 在 {label} 是否由开启切换为关闭",
                    lb=0.0,
                    ub=1.0,
                    integer=True,
                )
                for tier in self._tiers.get(site, ()):
                    ctx.variable(
                        "TIER",
                        (site, tier.tier_name, label),
                        category="FACILITY_TIER",
                        description_zh=f"站点 {site} 在 {label} 是否启用仓容分档 {tier.tier_name}",
                        lb=0.0,
                        ub=1.0,
                        integer=True,
                    )
                    ctx.variable(
                        "TIERCAPEX",
                        (site, tier.tier_name, label),
                        category="FACILITY_TIER_CAPEX",
                        description_zh=(
                            f"站点 {site} 在 {label} 是否首次启用仓容分档 {tier.tier_name}（计提一次性投资）"
                        ),
                        lb=0.0,
                        ub=1.0,
                    )

    # ---- 约束 ----

    def register_constraints(self, ctx: NoBuildContext) -> None:
        if not self._facilities:
            return
        for site, facility in sorted(self._facilities.items()):
            for period in ctx.periods:
                label = ctx.period_label(period)
                open_var = ctx.peek("OPEN", site, label)
                opened_var = ctx.peek("OPENED", site, label)
                closed_var = ctx.peek("CLOSED", site, label)
                if open_var is None or opened_var is None or closed_var is None:
                    raise RuntimeError(f"站点 {site} 的开闭变量缺失（register_variables 未执行）")
                self._add_state_rows(ctx, site, facility, period, open_var, opened_var, closed_var)
                self._add_inclusion_rows(ctx, site, facility, period, open_var)
                self._add_zero_when_closed_rows(ctx, site, period, open_var)
                self._add_tier_rows(ctx, site, period, open_var)

    def _add_state_rows(
        self,
        ctx: NoBuildContext,
        site: str,
        facility: NoFacility,
        period: int,
        open_var: MipVar,
        opened_var: MipVar,
        closed_var: MipVar,
    ) -> None:
        label = ctx.period_label(period)
        terms: list[tuple[MipVar, float]] = [
            (open_var, 1.0),
            (opened_var, -1.0),
            (closed_var, 1.0),
        ]
        if period == 0:
            rhs = 1.0 if facility.initially_open else 0.0
            basis = f"首期以 initially_open={facility.initially_open} 为起点"
        else:
            previous = ctx.peek("OPEN", site, ctx.period_label(period - 1))
            if previous is None:
                raise RuntimeError(f"站点 {site} 缺少上一期开闭变量")
            terms.append((previous, -1.0))
            rhs = 0.0
            basis = "跨期状态转移"
        ctx.add_constraint(
            f"STATE|{site}|{label}",
            lb=rhs,
            ub=rhs,
            terms=terms,
            category="FACILITY_STATE",
            period_id=label,
            entity_id=site,
            description_zh=f"{label} 期站点 {site} 开闭状态转移（{basis}）",
            suggested_action_zh="核对站点初始开闭状态与跨期开闭计划是否冲突",
        )
        ctx.add_constraint(
            f"SWITCH|{site}|{label}",
            lb=None,
            ub=1.0,
            terms=[(opened_var, 1.0), (closed_var, 1.0)],
            category="FACILITY_STATE",
            period_id=label,
            entity_id=site,
            description_zh=f"{label} 期站点 {site} 不得同时开仓与关仓",
            suggested_action_zh="把开仓与关仓拆分到不同期间",
        )

    def _add_inclusion_rows(
        self,
        ctx: NoBuildContext,
        site: str,
        facility: NoFacility,
        period: int,
        open_var: MipVar,
    ) -> None:
        if facility.inclusion_type == CONSIDER_FACILITY:
            return
        label = ctx.period_label(period)
        forced = 1.0 if facility.inclusion_type == INCLUDE_FACILITY else 0.0
        ctx.add_constraint(
            f"INCL|{site}|{label}",
            lb=forced,
            ub=forced,
            terms=[(open_var, 1.0)],
            category="FACILITY_INCLUSION",
            period_id=label,
            entity_id=site,
            description_zh=(
                f"{label} 期站点 {site} 的纳入类型为 {facility.inclusion_type}，"
                f"强制 {'开启' if forced else '关闭'}"
            ),
            suggested_action_zh="如需由模型决定开闭，请把 inclusion_type 改为 CONSIDER",
        )

    def _add_zero_when_closed_rows(
        self, ctx: NoBuildContext, site: str, period: int, open_var: MipVar
    ) -> None:
        assert self._tightener is not None
        label = ctx.period_label(period)
        tightener = self._tightener

        inbound = [
            (var, 1.0)
            for arc in ctx.inbound_arcs(site)
            for sku in ctx.skus
            if (var := ctx.peek("F", arc.lane_id, sku, label)) is not None
        ]
        self._link(ctx, site, label, "inbound", inbound, tightener.site_inbound_bound(site, period), open_var)

        outbound = [
            (var, 1.0)
            for arc in ctx.outbound_arcs(site)
            for sku in ctx.skus
            if (var := ctx.peek("F", arc.lane_id, sku, label)) is not None
        ]
        self._link(ctx, site, label, "outbound", outbound, tightener.site_outbound_bound(site, period), open_var)

        inventory = [
            (var, 1.0)
            for key in ctx.variable_keys("I")
            if key[0] == site and key[2] == label and (var := ctx.peek("I", *key)) is not None
        ]
        self._link(ctx, site, label, "inventory", inventory, tightener.site_inventory_bound(site, period), open_var)

        production = [
            (var, 1.0)
            for line in ctx.ir.lines
            if line.factory_id == site
            for edge in ctx.ir.manufacturing_edges
            if edge.line_id == line.line_id
            and (var := ctx.peek("P", line.line_id, edge.sku_id, label)) is not None
        ]
        self._link(ctx, site, label, "production", production, tightener.site_production_bound(site, period), open_var)

        purchase = [
            (var, 1.0)
            for edge in ctx.ir.supply_edges
            if edge.factory_id == site and (var := ctx.peek("BUY", edge.edge_id, label)) is not None
        ]
        self._link(ctx, site, label, "purchase", purchase, tightener.site_purchase_bound(site, period), open_var)

        subcontract = [
            (var, 1.0)
            for key in ctx.variable_keys("SUB")
            if key[0] == site and key[2] == label and (var := ctx.peek("SUB", *key)) is not None
        ]
        bound = tightener.units_bound_all(period) if subcontract else None
        if bound is not None:
            self._link(ctx, site, label, "subcontract", subcontract, bound, open_var)

        supply = [
            (var, 1.0)
            for key in ctx.variable_keys("S")
            if key[0] == site and key[2] == label and (var := ctx.peek("S", *key)) is not None
        ]
        if supply:
            self._link(ctx, site, label, "supply", supply, tightener.site_outbound_bound(site, period), open_var)

    def _link(
        self,
        ctx: NoBuildContext,
        site: str,
        label: str,
        kind: str,
        terms: list[tuple[MipVar, float]],
        bound: TightBound,
        open_var: MipVar,
    ) -> None:
        if not terms:
            return
        ctx.add_constraint(
            f"CLOSE|{kind}|{site}|{label}",
            lb=None,
            ub=0.0,
            terms=[*terms, (open_var, -bound.value)],
            category="FACILITY_CLOSED_ZERO",
            period_id=label,
            entity_id=site,
            description_zh=(
                f"{label} 期站点 {site} 关闭时禁止{_KIND_LABELS[kind]}"
                f"（Big-M = {bound.value:,.0f} 件；{bound.basis}）"
            ),
            suggested_action_zh="如需保留该站点的业务量，请把纳入类型改为 CONSIDER/INCLUDE 或延后关仓",
        )
        self._bounds.append(
            {
                "kind": kind,
                "site_id": site,
                "period": label,
                "big_m": bound.value,
                "source": bound.source,
                "basis": bound.basis,
            }
        )

    def _add_tier_rows(self, ctx: NoBuildContext, site: str, period: int, open_var: MipVar) -> None:
        tiers = self._tiers.get(site, ())
        if not tiers:
            return
        label = ctx.period_label(period)
        tier_vars: list[tuple[NoCapacityTier, MipVar]] = []
        for tier in tiers:
            var = ctx.peek("TIER", site, tier.tier_name, label)
            if var is None:
                raise RuntimeError(f"站点 {site} 的仓容分档变量缺失（{tier.tier_name}）")
            tier_vars.append((tier, var))

        ctx.add_constraint(
            f"TIERSEL|{site}|{label}",
            lb=None,
            ub=0.0,
            terms=[*[(var, 1.0) for _, var in tier_vars], (open_var, -1.0)],
            category="FACILITY_TIER",
            period_id=label,
            entity_id=site,
            description_zh=f"{label} 期站点 {site} 最多启用一个仓容分档，且关闭时不得启用",
            suggested_action_zh="核对分档互斥口径，或把分档选择限定在开启的站点上",
        )

        peak = self._peak.get(site, 1.0)
        storage_terms: list[tuple[MipVar, float]] = []
        for sku in self._holding_skus(ctx, site):
            var = ctx.peek("I", site, sku, label)
            upp = self._upp.get(sku)
            if var is None:
                continue
            if upp is None or upp <= 0:
                raise ValueError(
                    f"仓容分档需要 {sku} 的 units_per_pallet（products 表）才能把期末库存折算为托盘；"
                    "请补齐 products.units_per_pallet 或先执行 attach_no_l1 / attach_no_l2 补全 sku_specs"
                )
            storage_terms.append((var, peak / upp))
        if storage_terms:
            ctx.add_constraint(
                f"TIERCAP|{site}|{label}",
                lb=None,
                ub=0.0,
                terms=[
                    *storage_terms,
                    *((var, -float(tier.capacity_pallets)) for tier, var in tier_vars),
                ],
                category="FACILITY_TIER_CAPACITY",
                period_id=label,
                entity_id=site,
                description_zh=(
                    f"{label} 期站点 {site} 的期末库存按月内峰值系数 {peak:g} 折算托盘后，"
                    "不得超过所选仓容分档的容量上限"
                ),
                suggested_action_zh="启用更大档位、提前发运降低期末库存，或把纳入类型改为 CONSIDER 以便关仓",
            )

        for tier, var in tier_vars:
            capex_var = ctx.peek("TIERCAPEX", site, tier.tier_name, label)
            if capex_var is None:
                raise RuntimeError(f"站点 {site} 的分档投资变量缺失（{tier.tier_name}）")
            terms: list[tuple[MipVar, float]] = [(capex_var, 1.0), (var, -1.0)]
            if period > 0:
                previous = ctx.peek("TIER", site, tier.tier_name, ctx.period_label(period - 1))
                if previous is not None:
                    terms.append((previous, 1.0))
            ctx.add_constraint(
                f"TIERCAPEX|{site}|{tier.tier_name}|{label}",
                lb=0.0,
                ub=None,
                terms=terms,
                category="FACILITY_TIER_CAPEX",
                period_id=label,
                entity_id=site,
                description_zh=(
                    f"{label} 期站点 {site} 首次启用仓容分档 {tier.tier_name} 时计提一次性投资"
                ),
                suggested_action_zh="核对分档投资是否应按首次启用计费",
            )

    # ---- 目标 ----

    def register_objective(self, ctx: NoBuildContext) -> None:
        if not self._facilities:
            return
        for site, facility in sorted(self._facilities.items()):
            for period in ctx.periods:
                label = ctx.period_label(period)
                days = self._days[period]
                for family, coefficient in (
                    ("OPENED", float(facility.initial_cost_cny)),
                    ("CLOSED", float(facility.closing_cost_cny)),
                    ("OPEN", float(facility.other_cost_cny_per_day) * days),
                ):
                    var = ctx.peek(family, site, label)
                    if var is not None:
                        ctx.add_objective(var, coefficient)
                for tier in self._tiers.get(site, ()):
                    tier_var = ctx.peek("TIER", site, tier.tier_name, label)
                    capex_var = ctx.peek("TIERCAPEX", site, tier.tier_name, label)
                    if tier_var is not None:
                        # 档位维护费为期间型费用，按当期 capacity_scale 折算；等长网格恒为 1.0
                        ctx.add_objective(
                            tier_var,
                            float(tier.maintenance_cny_per_period) * ctx.period_scale(period),
                        )
                    if capex_var is not None:
                        ctx.add_objective(capex_var, float(tier.capex_cny))

    # ---- 提取 ----

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        state_rows: list[dict[str, object]] = []
        other_rows: list[dict[str, object]] = []
        operating_rows: list[dict[str, object]] = []
        tier_rows: list[dict[str, object]] = []
        initial_total = 0.0
        closing_total = 0.0
        other_total = 0.0
        capex_total = 0.0
        maintenance_total = 0.0

        for site, facility in sorted(self._facilities.items()):
            for period in ctx.periods:
                label = ctx.period_label(period)
                open_value = self._value(ctx, "OPEN", site, label)
                opened_value = self._value(ctx, "OPENED", site, label)
                closed_value = self._value(ctx, "CLOSED", site, label)
                if period == 0:
                    initial_state = STATE_OPEN if facility.initially_open else STATE_CLOSED
                else:
                    previous = self._value(ctx, "OPEN", site, ctx.period_label(period - 1))
                    initial_state = STATE_OPEN if previous > 0.5 else STATE_CLOSED
                new_state = STATE_OPEN if open_value > 0.5 else STATE_CLOSED

                initial_cost = float(facility.initial_cost_cny) * opened_value
                closing_cost = float(facility.closing_cost_cny) * closed_value
                other_cost = (
                    float(facility.other_cost_cny_per_day) * self._days[period] * open_value
                )
                initial_total += initial_cost
                closing_total += closing_cost
                other_total += other_cost

                state_rows.append(
                    {
                        "period": label,
                        "site_id": site,
                        "initial_state": initial_state,
                        "new_state": new_state,
                        "initial_cost_cny": initial_cost,
                        "closing_cost_cny": closing_cost,
                    }
                )
                if open_value > 0.5:
                    other_rows.append(
                        {
                            "period": label,
                            "site_id": site,
                            "other_cost_per_day_cny": float(facility.other_cost_cny_per_day),
                            "other_cost_per_period_cny": other_cost,
                        }
                    )
                operating_rows.append(
                    {
                        "period": label,
                        "site_id": site,
                        "status": new_state,
                        "initial_cost_cny": initial_cost,
                        "closing_cost_cny": closing_cost,
                        "other_cost_per_period_cny": other_cost,
                        "total_cost_cny": initial_cost + closing_cost + other_cost,
                    }
                )
                for tier in self._tiers.get(site, ()):
                    selected = self._value(ctx, "TIER", site, tier.tier_name, label)
                    capex = float(tier.capex_cny) * self._value(
                        ctx, "TIERCAPEX", site, tier.tier_name, label
                    )
                    maintenance = (
                        float(tier.maintenance_cny_per_period)
                        * ctx.period_scale(period)
                        * selected
                    )
                    capex_total += capex
                    maintenance_total += maintenance
                    tier_rows.append(
                        {
                            "period": label,
                            "site_id": site,
                            "tier_name": tier.tier_name,
                            "selected": int(round(selected)),
                            "capacity_pallets": float(tier.capacity_pallets),
                            "capex_cny": capex,
                            "maintenance_cny": maintenance,
                        }
                    )

        notes = tuple(self._tightener.notes) if self._tightener is not None else ()
        return NoModuleResult(
            tables={
                "site_state": pd.DataFrame(state_rows, columns=SITE_STATE_COLUMNS),
                "other_costs": pd.DataFrame(other_rows, columns=OTHER_COST_COLUMNS),
                "operating_sites": pd.DataFrame(operating_rows, columns=OPERATING_SITE_COLUMNS),
                "capacity_tiers": pd.DataFrame(tier_rows, columns=CAPACITY_TIER_COLUMNS),
                "tight_bounds": pd.DataFrame(self._bounds, columns=TIGHT_BOUND_COLUMNS),
                "tightener_notes": pd.DataFrame(
                    [{"note": note} for note in notes], columns=TIGHTENER_NOTE_COLUMNS
                ),
            },
            costs={
                "站点开办费": initial_total,
                "站点关闭费": closing_total,
                "站点固定运营费": other_total,
                "仓容分档投资": capex_total,
                "仓容分档维护费": maintenance_total,
            },
        )

    @staticmethod
    def _value(ctx: NoBuildContext, family: str, *key: str) -> float:
        var = ctx.peek(family, *key)
        return 0.0 if var is None else float(var.solution_value())
