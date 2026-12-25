"""L1 产线产能弹性模块：班次阶梯、5 天工作制与有效产能系数、增开班次、加班与委外。

口径：

* **基础有效工时** = ``base_shifts × 每班月工时 × 有效产能系数``；
  有效产能系数按 ``production_shift_tiers`` 取值：某期间有专属行时用专属系数，否则回退到产线默认行。
* **每班月工时**：班次阶梯行提供 ``hours_per_shift_month`` 时直接使用（与旧 ``planner.py`` 一致）；
  缺省时按 ``capacity_damping.line_week_capacity_hours`` 的 5 天工作制口径推导
  （日班次工时 × 每周工作天数 × 计划期周数）。
* **增开班次**：每增开 1 班增加 ``每班月工时 × 有效产能系数`` 工时，固定成本按班次计；
  ``integer_shifts=True`` 时为整数变量（此时整体升级为 MIP），否则为连续松弛。
* **加班**：按工时计价并直接追加到可用工时。
* **委外**：按工厂汇总「允许委外产线的月度上限」，只对该厂有制造资质的 SKU 开放；
  委外单件成本 = 工厂平均加工成本 + 工厂平均委外溢价 + BOM 物料成本估算
  （组件最低采购单价 × 单耗 + 入库装卸费）。物料估算只用于委外定价，不进入自制路径。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import NoLine, NoManufacturingEdge
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.no.modules.capacity_damping import line_week_capacity_hours
from engine.sop.solver_backend import MipVar

PRODUCTION_LOAD_COLUMNS = [
    "factory_id",
    "line_id",
    "period",
    "base_cap_hours",
    "effective_total_cap_hours",
    "used_hours",
    "extra_shifts",
    "overtime_hours",
    "utilization_ratio",
]
SUBCONTRACT_COLUMNS = ["factory_id", "sku_id", "period", "qty", "unit_cost_cny", "cost_cny"]


class ShiftCapacityModule:
    """L1 产线产能弹性：工时平衡、增开班次、加班与委外。"""

    name = "shift_capacity"

    def __init__(self, *, integer_shifts: bool = False) -> None:
        self.requires_mip = bool(integer_shifts)
        self._integer_shifts = bool(integer_shifts)
        self._lines: dict[str, NoLine] = {}
        self._edges: dict[tuple[str, str], NoManufacturingEdge] = {}
        self._factory_skus: dict[str, set[str]] = {}
        self._sub_unit_cost: dict[tuple[str, str], float] = {}
        self._hours_per_shift: dict[tuple[str, int], float] = {}
        self._eff_ratio: dict[tuple[str, int], float] = {}
        self._sub_cap: dict[tuple[str, int], float] = {}

    # ---- 派生参数 ----

    def _prepare(self, ctx: NoBuildContext) -> None:
        ir = ctx.ir
        self._lines = {line.line_id: line for line in ir.lines}
        self._edges = {(edge.line_id, edge.sku_id): edge for edge in ir.manufacturing_edges}
        self._factory_skus = {}
        for edge in ir.manufacturing_edges:
            self._factory_skus.setdefault(edge.factory_id, set()).add(edge.sku_id)

        weeks = ctx.config.period_days / 7.0
        for line_id, line in self._lines.items():
            if line.hours_per_shift_month is not None:
                base_hours = float(line.hours_per_shift_month)
            else:
                weekly = line_week_capacity_hours(
                    float(line.daily_shift_hours or 8.0),
                    line.workdays_per_week,
                    effective_cap_ratio=1.0,
                    availability=1.0,
                )
                base_hours = weekly * weeks
            period_ratio = dict(line.period_effective_cap_ratio)
            for period in ctx.periods:
                # 月度口径的每班工时按当期 capacity_scale 折算；等长网格恒为 1.0（既有行为不变）
                self._hours_per_shift[(line_id, period)] = base_hours * ctx.period_scale(period)
                label = ctx.period_label(period)
                self._eff_ratio[(line_id, period)] = float(
                    period_ratio.get(label, line.effective_cap_ratio)
                )

        self._sub_cap = {}
        for line in ir.lines:
            if line.subcontract_allowed:
                for period in ctx.periods:
                    key = (line.factory_id, period)
                    self._sub_cap[key] = self._sub_cap.get(key, 0.0) + float(
                        line.subcontract_max_units
                    ) * ctx.period_scale(period)

        bom: dict[str, dict[str, float]] = {}
        for link in ir.bom_links:
            bom.setdefault(link.parent_sku, {})[link.component_sku] = float(link.qty_per_parent)
        sku_upp = {spec.sku_id: max(1.0, float(spec.units_per_pallet)) for spec in ir.sku_specs}
        warehouses = {wh.site_id: wh for wh in ir.warehouses}
        min_supply_cost: dict[tuple[str, str], float] = {}
        for edge in ir.supply_edges:
            key = (edge.factory_id, edge.raw_sku_id)
            current = min_supply_cost.get(key)
            if current is None or float(edge.unit_cost_cny) < current:
                min_supply_cost[key] = float(edge.unit_cost_cny)

        for factory_id, skus in self._factory_skus.items():
            fac_edges = [e for e in ir.manufacturing_edges if e.factory_id == factory_id]
            fac_lines = [ln for ln in ir.lines if ln.factory_id == factory_id]
            avg_proc = (
                sum(float(e.processing_cost_cny_per_unit) for e in fac_edges) / len(fac_edges)
                if fac_edges
                else 0.0
            )
            avg_premium = (
                sum(float(ln.subcontract_premium_cny_per_unit) for ln in fac_lines) / len(fac_lines)
                if fac_lines
                else 0.0
            )
            wh = warehouses.get(factory_id)
            for sku in sorted(skus):
                material = 0.0
                for component, qty in sorted(bom.get(sku, {}).items()):
                    unit = min_supply_cost.get((factory_id, component))
                    if unit is None:
                        continue
                    handling = (
                        float(wh.inbound_cost_cny_per_pallet) / sku_upp.get(component, 20.0)
                        if wh is not None
                        else 0.0
                    )
                    material += (unit + handling) * qty
                self._sub_unit_cost[(factory_id, sku)] = avg_proc + avg_premium + material

    # ---- 模块协议 ----

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._prepare(ctx)
        config = ctx.config
        for line_id, line in sorted(self._lines.items()):
            max_add = (
                float(max(0, int(line.max_shifts) - int(line.base_shifts)))
                if config.allow_extra_shifts
                else 0.0
            )
            for period in ctx.periods:
                # 月度加班工时上限按当期 capacity_scale 折算；等长网格恒为 1.0
                ot_ub = (
                    float(line.max_overtime_hours) * ctx.period_scale(period)
                    if config.allow_overtime
                    else 0.0
                )
                ctx.extra_shifts(line_id, period, ub=max_add, integer=self._integer_shifts)
                ctx.overtime(line_id, period, ub=ot_ub)
        for factory_id, skus in sorted(self._factory_skus.items()):
            for sku in sorted(skus):
                for period in ctx.periods:
                    cap = (
                        self._sub_cap.get((factory_id, period), 0.0) if config.allow_subcontract else 0.0
                    )
                    ctx.subcontract(factory_id, sku, period, ub=cap)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for line_id, line in sorted(self._lines.items()):
            for period in ctx.periods:
                hours_per_shift = self._hours_per_shift[(line_id, period)]
                label = ctx.period_label(period)
                eff = self._eff_ratio[(line_id, period)]
                base_hours = int(line.base_shifts) * hours_per_shift * eff
                terms: list[tuple[MipVar, float]] = []
                for (edge_line, sku_id), edge in sorted(self._edges.items()):
                    if edge_line != line_id:
                        continue
                    rate = max(1.0, float(edge.rate_units_per_hour))
                    terms.append((ctx.production(line_id, sku_id, period), 1.0 / rate))
                terms.append((ctx.extra_shifts(line_id, period), -hours_per_shift * eff))
                terms.append((ctx.overtime(line_id, period), -1.0))
                ctx.add_constraint(
                    f"CAP|{line_id}|{label}",
                    lb=None,
                    ub=base_hours,
                    terms=terms,
                    category="LINE_CAPACITY",
                    period_id=label,
                    entity_id=line_id,
                    description_zh=f"{label} 期产线 {line_id} 基础有效工时上限 {base_hours:.1f} 小时",
                    suggested_action_zh="启用增开班次、加班或委外加工，或将部分排产切流至同厂/跨厂备选产线",
                )

        for factory_id, skus in sorted(self._factory_skus.items()):
            for period in ctx.periods:
                cap = self._sub_cap.get((factory_id, period), 0.0)
                if not ctx.config.allow_subcontract or cap <= 0:
                    continue
                label = ctx.period_label(period)
                terms = [(ctx.subcontract(factory_id, sku, period), 1.0) for sku in sorted(skus)]
                ctx.add_constraint(
                    f"SUBCAP|{factory_id}|{label}",
                    lb=None,
                    ub=cap,
                    terms=terms,
                    category="SUBCONTRACT_CAPACITY",
                    period_id=label,
                    entity_id=factory_id,
                    description_zh=f"{label} 期工厂 {factory_id} 委外加工总量上限 {cap:,.0f} 件",
                    suggested_action_zh="上调委外月度配额或释放自制产线班次",
                )

        for factory_id, skus in sorted(self._factory_skus.items()):
            for sku in sorted(skus):
                for period in ctx.periods:
                    ctx.add_balance_term(factory_id, sku, period, ctx.subcontract(factory_id, sku, period), 1.0)

    def register_objective(self, ctx: NoBuildContext) -> None:
        for line_id, line in sorted(self._lines.items()):
            for period in ctx.periods:
                # 增开班次的月度固定成本按当期 capacity_scale 折算；等长网格恒为 1.0
                ctx.add_objective(
                    ctx.extra_shifts(line_id, period),
                    float(line.extra_shift_fixed_cost_cny) * ctx.period_scale(period),
                )
                ctx.add_objective(ctx.overtime(line_id, period), float(line.overtime_cost_cny_per_hour))
        for (factory_id, sku), unit_cost in sorted(self._sub_unit_cost.items()):
            for period in ctx.periods:
                ctx.add_objective(ctx.subcontract(factory_id, sku, period), unit_cost)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        load_rows: list[dict[str, object]] = []
        shift_cost = 0.0
        overtime_cost = 0.0
        for line_id, line in sorted(self._lines.items()):
            for period in ctx.periods:
                hours_per_shift = self._hours_per_shift[(line_id, period)]
                label = ctx.period_label(period)
                eff = self._eff_ratio[(line_id, period)]
                base_hours = int(line.base_shifts) * hours_per_shift * eff
                extra = ctx.extra_shifts(line_id, period).solution_value()
                overtime = ctx.overtime(line_id, period).solution_value()
                used_hours = 0.0
                for (edge_line, sku_id), edge in sorted(self._edges.items()):
                    if edge_line != line_id:
                        continue
                    rate = max(1.0, float(edge.rate_units_per_hour))
                    used_hours += ctx.production(line_id, sku_id, period).solution_value() / rate
                shift_cost += (
                    extra * float(line.extra_shift_fixed_cost_cny) * ctx.period_scale(period)
                )
                overtime_cost += overtime * float(line.overtime_cost_cny_per_hour)
                load_rows.append(
                    {
                        "factory_id": line.factory_id,
                        "line_id": line_id,
                        "period": label,
                        "base_cap_hours": base_hours,
                        "effective_total_cap_hours": base_hours + extra * hours_per_shift * eff + overtime,
                        "used_hours": used_hours,
                        "extra_shifts": extra,
                        "overtime_hours": overtime,
                        "utilization_ratio": used_hours / base_hours if base_hours > 0 else 0.0,
                    }
                )

        sub_rows: list[dict[str, object]] = []
        subcontract_cost = 0.0
        for (factory_id, sku), unit_cost in sorted(self._sub_unit_cost.items()):
            for period in ctx.periods:
                qty = ctx.subcontract(factory_id, sku, period).solution_value()
                cost = qty * unit_cost
                subcontract_cost += cost
                sub_rows.append(
                    {
                        "factory_id": factory_id,
                        "sku_id": sku,
                        "period": ctx.period_label(period),
                        "qty": qty,
                        "unit_cost_cny": unit_cost,
                        "cost_cny": cost,
                    }
                )

        return NoModuleResult(
            tables={
                "production_load": pd.DataFrame(load_rows, columns=PRODUCTION_LOAD_COLUMNS),
                "subcontract": pd.DataFrame(sub_rows, columns=SUBCONTRACT_COLUMNS),
            },
            costs={
                "增开班次成本": shift_cost,
                "加班成本": overtime_cost,
                "委外加工成本": subcontract_cost,
            },
        )
