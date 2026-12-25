"""NO-L3 关税与财务模块（``requires_mip=False``）。

三块能力，全部按 ALX 3.4.3 Pro 实测口径：

* **关税（COMPOUND）**：每件税额 = ``ad_valorem × tax_base + fixed_per_unit``；
  ``tax_base=AUTO`` 时**设施间调拨**按 ``Products.Cost``（本引擎为 ``sku_specs.unit_value_cny``）
  计入 ``Tariffs`` 科目，**面向客户**按售价（``no_revenue_rates``）计入 ``Customer Tariffs`` 科目，
  两个科目在目标函数与成本分解中分列；``COST`` / ``PRICE`` 为显式覆盖。
* **收入与毛利**：收入 = 送达量 × 售价；``objective_mode=MAX_PROFIT`` 时收入以负系数进入
  「总成本 − 收入」的最小化目标（等价于利润最大化），``MIN_COST`` 时收入只出明细表、不进目标。
* **营运资金成本（WACC）**：``wacc_annual_rate > 0`` 时按期末库存货值 × 年化率 × 当期天数 /
  年化口径天数计提。

作用域口径：``from_scope`` / ``to_scope`` 支持站点编码与 ``*``；站点组名等需要外部展开的作用域
由编译器在编译期展开成站点编码，模块遇到无法解析的作用域**显式失败**，不静默跳过。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import (
    SINK_ROLE,
    TAX_BASE_AUTO,
    TAX_BASE_COST,
    TAX_BASE_PRICE,
    NoModelInput,
    NoRevenueRate,
    NoTariff,
)
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.no.modules.scope_utils import period_indices, resolve_scope
from engine.no.tightener import period_days

TARIFF_COLUMNS = [
    "tariff_id",
    "lane_id",
    "origin",
    "dest",
    "sku_id",
    "period",
    "qty",
    "account",
    "tax_base",
    "base_value_cny",
    "ad_valorem",
    "fixed_per_unit_cny",
    "duty_per_unit_cny",
    "duty_total_cny",
]

REVENUE_COLUMNS = [
    "customer_id",
    "sku_id",
    "period",
    "qty",
    "selling_price_cny",
    "unit_cost_cny",
    "revenue_cny",
    "gross_profit_cny",
    "note",
]

WORKING_CAPITAL_COLUMNS = [
    "site_id",
    "sku_id",
    "period",
    "ending_qty",
    "unit_value_cny",
    "wacc_annual_rate",
    "period_days",
    "working_capital_cost_cny",
]

ACCOUNT_TARIFFS = "关税"
ACCOUNT_CUSTOMER_TARIFFS = "客户关税"
REVENUE_LABEL = "收入"
WORKING_CAPITAL_LABEL = "营运资金成本"


class TariffsAndFinanceModule:
    """NO-L3 关税双科目、收入毛利与营运资金成本。"""

    name = "tariffs_and_finance"
    requires_mip = False

    def __init__(self) -> None:
        self._tariffs: tuple[NoTariff, ...] = ()
        self._rates: tuple[NoRevenueRate, ...] = ()
        self._unit_cost: dict[str, float] = {}
        self._tariff_rows: list[tuple[NoTariff, str, str, str, str, int, str, float, float]] = []
        self._revenue_keys: list[tuple[str, str, int, float]] = []
        self._holding_pairs: tuple[tuple[str, str], ...] = ()

    # ---- 变量与索引 ----

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._tariffs = tuple(ctx.ir.tariffs)
        self._rates = tuple(ctx.ir.revenue_rates)
        self._unit_cost = {spec.sku_id: float(spec.unit_value_cny) for spec in ctx.ir.sku_specs}
        self._tariff_rows = []
        self._revenue_keys = []
        self._holding_pairs = ()
        if self._rates:
            for demand in ctx.ir.demands:
                price = self._price(ctx.ir, demand.sku_id, demand.customer_id, demand.period)
                if price is None:
                    continue
                self._revenue_keys.append(
                    (demand.customer_id, demand.sku_id, demand.period, float(price))
                )
        if ctx.config.wacc_annual_rate > 0:
            self._holding_pairs = ctx.holding_pairs()
            missing = sorted({sku for _, sku in self._holding_pairs if sku not in self._unit_cost})
            if missing:
                raise ValueError(
                    "营运资金成本需要货值，以下 SKU 缺少 unit_value："
                    f"{', '.join(missing)}（不静默按 0 计）"
                )

    def _price(self, ir: NoModelInput, sku_id: str, customer_id: str, period: int) -> float | None:
        """按「客户精确匹配优先、其次全客户」取售价；无匹配返回 ``None``。"""
        exact: float | None = None
        wildcard: float | None = None
        for rate in self._rates:
            if rate.sku_id != sku_id:
                continue
            if rate.customer_id is not None and rate.customer_id != customer_id:
                continue
            if not self._rate_covers(rate, ir, period):
                continue
            if rate.customer_id is not None:
                exact = float(rate.selling_price)
            else:
                wildcard = float(rate.selling_price)
        return exact if exact is not None else wildcard

    @staticmethod
    def _rate_covers(rate: NoRevenueRate, ir: NoModelInput, period: int) -> bool:
        if not rate.period_from and not rate.period_to:
            return True
        indices = period_indices(ir, rate.period_from, rate.period_to, f"收入单价 {rate.rate_id}")
        return period in indices

    def _unit_cost_of(self, sku_id: str, owner: str) -> float:
        if sku_id not in self._unit_cost:
            raise ValueError(f"{owner} 需要 {sku_id} 的单位成本，但 sku_specs 未登记货值")
        return self._unit_cost[sku_id]

    # ---- 约束（无：本模块只贡献目标项与明细）----

    def register_constraints(self, ctx: NoBuildContext) -> None:
        """关税、收入与营运资金成本都是线性目标项，不新增约束。"""

    # ---- 目标 ----

    def register_objective(self, ctx: NoBuildContext) -> None:
        self._tariff_rows = []
        for tariff in self._tariffs:
            origins = resolve_scope(ctx.ir, tariff.from_scope, f"关税 {tariff.tariff_id} 的起点")
            dests = resolve_scope(ctx.ir, tariff.to_scope, f"关税 {tariff.tariff_id} 的终点")
            periods = period_indices(
                ctx.ir, tariff.period_from, tariff.period_to, f"关税 {tariff.tariff_id}"
            )
            for arc in ctx.ir.arcs:
                if arc.origin not in origins or arc.dest not in dests:
                    continue
                to_customer = ctx.node(arc.dest).role == SINK_ROLE
                for sku in (tariff.sku_id,) if tariff.sku_id else ctx.skus:
                    if sku not in ctx.skus:
                        raise ValueError(f"关税 {tariff.tariff_id} 引用了未登记的 SKU {sku}")
                    if not ctx.arc_carries(arc, sku):
                        continue
                    for period in periods:
                        base, account = self._tax_base(ctx, tariff, arc.dest, sku, period, to_customer)
                        duty = float(tariff.ad_valorem) * base + float(tariff.fixed_per_unit)
                        if duty <= 0:
                            continue
                        ctx.add_objective(ctx.flow(arc.lane_id, sku, period), duty)
                        self._tariff_rows.append(
                            (
                                tariff,
                                arc.lane_id,
                                arc.origin,
                                arc.dest,
                                sku,
                                period,
                                account,
                                base,
                                duty,
                            )
                        )
        for customer, sku, period, price in self._revenue_keys:
            if ctx.config.objective_mode == "MAX_PROFIT":
                ctx.add_objective(ctx.delivered(customer, sku, period), -price)
        if ctx.config.wacc_annual_rate > 0:
            for site, sku in self._holding_pairs:
                for period in ctx.periods:
                    unit_value = self._unit_cost[sku]
                    days = period_days(ctx.ir, period)
                    coefficient = (
                        unit_value
                        * float(ctx.config.wacc_annual_rate)
                        * days
                        / float(ctx.config.holding_day_count_basis)
                    )
                    ctx.add_objective(ctx.ending_inventory(site, sku, period), coefficient)

    def _tax_base(
        self,
        ctx: NoBuildContext,
        tariff: NoTariff,
        dest: str,
        sku: str,
        period: int,
        to_customer: bool,
    ) -> tuple[float, str]:
        base_kind = tariff.tax_base
        if base_kind == TAX_BASE_AUTO:
            base_kind = TAX_BASE_PRICE if to_customer else TAX_BASE_COST
        if base_kind == TAX_BASE_COST:
            return self._unit_cost_of(sku, f"关税 {tariff.tariff_id}"), ACCOUNT_TARIFFS
        price = self._price(ctx.ir, sku, dest, period) if to_customer else None
        if price is None:
            price = self._price(ctx.ir, sku, "", period)
        if price is None:
            raise ValueError(
                f"关税 {tariff.tariff_id} 按售价计税，但 {sku} 在 {ctx.period_label(period)} "
                f"没有匹配的收入单价（不静默按 0 计）"
            )
        return float(price), ACCOUNT_CUSTOMER_TARIFFS

    # ---- 结果 ----

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        tariff_rows: list[dict[str, object]] = []
        totals = {ACCOUNT_TARIFFS: 0.0, ACCOUNT_CUSTOMER_TARIFFS: 0.0}
        for tariff, lane_id, origin, dest, sku, period, account, base, duty in self._tariff_rows:
            qty = float(ctx.flow(lane_id, sku, period).solution_value())
            total = qty * duty
            totals[account] += total
            tariff_rows.append(
                {
                    "tariff_id": tariff.tariff_id,
                    "lane_id": lane_id,
                    "origin": origin,
                    "dest": dest,
                    "sku_id": sku,
                    "period": ctx.period_label(period),
                    "qty": qty,
                    "account": account,
                    "tax_base": tariff.tax_base,
                    "base_value_cny": base,
                    "ad_valorem": float(tariff.ad_valorem),
                    "fixed_per_unit_cny": float(tariff.fixed_per_unit),
                    "duty_per_unit_cny": duty,
                    "duty_total_cny": total,
                }
            )

        revenue_rows: list[dict[str, object]] = []
        revenue_total = 0.0
        for customer, sku, period, price in self._revenue_keys:
            qty = float(ctx.delivered(customer, sku, period).solution_value())
            revenue = qty * price
            revenue_total += revenue
            unit_cost = self._unit_cost.get(sku, 0.0)
            revenue_rows.append(
                {
                    "customer_id": customer,
                    "sku_id": sku,
                    "period": ctx.period_label(period),
                    "qty": qty,
                    "selling_price_cny": price,
                    "unit_cost_cny": unit_cost,
                    "revenue_cny": revenue,
                    "gross_profit_cny": revenue - qty * unit_cost,
                    "note": (
                        "MAX_PROFIT：收入以负系数进入目标"
                        if ctx.config.objective_mode == "MAX_PROFIT"
                        else "MIN_COST：收入只出明细，不进目标函数"
                    ),
                }
            )

        working_rows: list[dict[str, object]] = []
        working_total = 0.0
        if ctx.config.wacc_annual_rate > 0:
            for site, sku in self._holding_pairs:
                for period in ctx.periods:
                    ending = float(ctx.ending_inventory(site, sku, period).solution_value())
                    unit_value = self._unit_cost[sku]
                    days = period_days(ctx.ir, period)
                    cost = (
                        ending
                        * unit_value
                        * float(ctx.config.wacc_annual_rate)
                        * days
                        / float(ctx.config.holding_day_count_basis)
                    )
                    working_total += cost
                    working_rows.append(
                        {
                            "site_id": site,
                            "sku_id": sku,
                            "period": ctx.period_label(period),
                            "ending_qty": ending,
                            "unit_value_cny": unit_value,
                            "wacc_annual_rate": float(ctx.config.wacc_annual_rate),
                            "period_days": days,
                            "working_capital_cost_cny": cost,
                        }
                    )

        costs: dict[str, float] = {}
        if tariff_rows:
            costs[ACCOUNT_TARIFFS] = totals[ACCOUNT_TARIFFS]
            costs[ACCOUNT_CUSTOMER_TARIFFS] = totals[ACCOUNT_CUSTOMER_TARIFFS]
        if ctx.config.objective_mode == "MAX_PROFIT" and revenue_rows:
            costs[REVENUE_LABEL] = -revenue_total
        if working_rows:
            costs[WORKING_CAPITAL_LABEL] = working_total

        tables: dict[str, pd.DataFrame] = {}
        if self._tariffs:
            tables["tariffs"] = pd.DataFrame(tariff_rows, columns=TARIFF_COLUMNS)
        if self._rates:
            tables["revenue"] = pd.DataFrame(revenue_rows, columns=REVENUE_COLUMNS)
        if working_rows:
            tables["working_capital"] = pd.DataFrame(
                working_rows, columns=WORKING_CAPITAL_COLUMNS
            )
        return NoModuleResult(tables=tables, costs=costs)
