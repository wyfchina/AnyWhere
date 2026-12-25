"""NO-L2 自动紧界：为站点开闭 0-1 变量推导 Big-M，禁止拍脑袋写全局 ``1e9``。

紧界口径（按「需求上界 + 物理上限」取小）：

* **需求上界**：某期间可流经/生产/持有的任意 SKU 数量，不超过「自该期起的累计需求 + 期初库存」
  乘以该 SKU 的 BOM 展开系数 ``need(sku) = 1 + Σ 父项单耗 × need(父项)``。
  站点级上界（流入/流出/期末持货）按「全部 SKU 的单 SKU 上界之和」取值，
  采购上界按「该站点供应边所涉原料 SKU 的单 SKU 上界之和」取值——**不得**用不含 BOM 系数的
  站点总需求直接当上界，否则会切掉「原料按 BOM 放大」的真实可行解。
  隐含假设：超出需求的生产/采购/持货不会被采纳（成本非负且无收益），
  因此该上界只会切掉无经济意义的冗余解，不改变最优目标值。
* **物理上限**（存在时进一步收紧）：
  库容与出入库吞吐（``warehouse_capacities``，按最大每托件数折算为件）、
  产线可用工时 × 最快速率（``production_lines`` + ``production_shift_tiers``）、
  供应边期间采购上限（``supply_edges.max_period_capacity_qty``）、
  离散仓容分档的最大档容量（``facility_capacity_tiers``）。
* **需求站点入向车道**：需求站点不持货，入向流量恒等于当期送达量，直接用该站当期需求作上界。
* **采购起订量按边紧界**（2.5c）：``supply_edges_bound`` / ``supply_edge_bound`` 逐边取
  「该原料 SKU 的需求上界（含 BOM 展开系数）」与「``supply_edges.max_period_capacity_qty``」
  的较小值后求和，供按供应边施加的采购 MOQ 联动约束取 Big-M。

本模块只做算术推导，不建变量、不建约束；``facility_open_close`` 用它给开闭联动约束取 Big-M，
并把每条紧界的取值与依据写入 ``tight_bounds`` 明细表，供证据核对。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    SINK_ROLE,
    NoArc,
    NoLine,
    NoModelInput,
    NoNode,
    NoSupplyEdge,
    period_capacity_scale,
    period_days_of,
)
from engine.no.modules.capacity_damping import line_week_capacity_hours

DEMAND_BASIS = "需求上界"
PHYSICAL_BASIS = "物理上限"


@dataclass(frozen=True)
class TightBound:
    """单条紧界：取值与推导依据（依据文本随明细表落盘）。"""

    value: float
    basis: str
    source: str


class NoTightener:
    """按 IR 与运行配置推导站点级流量/库存/产量 Big-M。"""

    def __init__(self, ir: NoModelInput, config: NoRunConfig) -> None:
        self._ir = ir
        self._config = config
        self._periods = tuple(period.index for period in ir.periods)
        self._nodes: dict[str, NoNode] = {node.site_id: node for node in ir.nodes}
        self._initial_on_hand = sum(float(inv.initial_on_hand) for inv in ir.inventories)

        demand_by_period = dict.fromkeys(self._periods, 0.0)
        for demand in ir.demands:
            if demand.period in demand_by_period:
                demand_by_period[demand.period] += float(demand.qty)
        self._demand_by_period = demand_by_period
        self._demand_from: dict[int, float] = {}
        running = 0.0
        for period in sorted(self._periods, reverse=True):
            running += demand_by_period[period]
            self._demand_from[period] = running

        self._demand_at: dict[tuple[str, str, int], float] = {
            (d.customer_id, d.sku_id, d.period): float(d.qty) for d in ir.demands
        }
        self._upp = {spec.sku_id: float(spec.units_per_pallet) for spec in ir.sku_specs}
        # 缺少 sku_specs 时无法把托盘上限折算为件数：宁可不收紧（只用需求上界），也不臆造每托 1 件。
        self._max_upp: float | None = max(self._upp.values()) if self._upp else None
        self._warehouses = {wh.site_id: wh for wh in ir.warehouses}
        self._lines_by_site: dict[str, list[NoLine]] = {}
        for line in ir.lines:
            self._lines_by_site.setdefault(line.factory_id, []).append(line)
        self._lines_by_id: dict[str, NoLine] = {line.line_id: line for line in ir.lines}
        self._edges_by_line: dict[str, list[str]] = {}
        for edge in ir.manufacturing_edges:
            self._edges_by_line.setdefault(edge.line_id, []).append(edge.sku_id)
        self._edge_rate: dict[tuple[str, str], float] = {
            (edge.line_id, edge.sku_id): float(edge.rate_units_per_hour)
            for edge in ir.manufacturing_edges
        }
        self._supply_by_site: dict[str, list[NoSupplyEdge]] = {}
        for edge in ir.supply_edges:
            self._supply_by_site.setdefault(edge.factory_id, []).append(edge)
        self._tiers_by_site: dict[str, list[float]] = {}
        for tier in ir.capacity_tiers:
            self._tiers_by_site.setdefault(tier.site_id, []).append(float(tier.capacity_pallets))

        self.notes: list[str] = []
        self._sku_need = self._bom_explosion()
        if self._max_upp is None and (self._warehouses or self._tiers_by_site):
            self.notes.append(
                "缺少 sku_specs.units_per_pallet：库容/吞吐/分档物理上限无法折算为件数，"
                "本轮紧界只使用需求上界（不按物理上限收紧）。"
            )

    # ---- 需求上界 ----

    def _bom_explosion(self) -> dict[str, float]:
        parents: dict[str, list[tuple[str, float]]] = {}
        for link in self._ir.bom_links:
            parents.setdefault(link.component_sku, []).append((link.parent_sku, float(link.qty_per_parent)))
        cache: dict[str, float] = {}
        for sku in self._ir.skus:
            self._need_of(sku, parents, cache, set())
        return cache

    def _need_of(
        self,
        sku: str,
        parents: dict[str, list[tuple[str, float]]],
        cache: dict[str, float],
        stack: set[str],
    ) -> float:
        if sku in cache:
            return cache[sku]
        if sku in stack:
            fallback = 1.0 + sum(qty for items in parents.values() for _, qty in items)
            self.notes.append(
                f"BOM 存在环（涉及 {sku}），展开系数退化为「全部单耗之和 + 1」= {fallback:g} 的保守上界。"
            )
            return fallback
        stack.add(sku)
        total = 1.0
        for parent, qty in parents.get(sku, ()):
            total += qty * self._need_of(parent, parents, cache, stack)
        stack.discard(sku)
        cache[sku] = total
        return total

    def period_label(self, period: int) -> str:
        return f"P{period + 1}"

    def _demand_bound(self, period: int) -> tuple[float, str]:
        demand = self._demand_from.get(period, 0.0)
        value = demand + self._initial_on_hand
        label = self.period_label(period)
        return value, (
            f"需求上界：自 {label} 起累计需求 {demand:,.0f} 件 + 期初库存 {self._initial_on_hand:,.0f} 件"
        )

    def units_bound(self, sku_id: str, period: int) -> TightBound:
        """单 SKU 在某期间可流经/生产/持有的件数上界（需求上界 × BOM 展开系数）。"""
        base, basis = self._demand_bound(period)
        need = self._sku_need.get(sku_id, 1.0)
        return TightBound(
            value=base * need,
            basis=f"{basis} × BOM 展开系数 {need:g}",
            source=DEMAND_BASIS,
        )

    def units_bound_all(self, period: int) -> TightBound:
        """全部 SKU 合计的件数上界（用于委外等按站点汇总的变量族）。"""
        total = sum(self.units_bound(sku, period).value for sku in self._ir.skus)
        _, basis = self._demand_bound(period)
        return TightBound(
            value=total,
            basis=f"{basis} × 各 SKU 的 BOM 展开系数之和（{len(self._ir.skus)} 个 SKU）",
            source=DEMAND_BASIS,
        )

    def arc_bound(self, arc: NoArc, sku_id: str, period: int) -> TightBound:
        """单条车道单 SKU 的流量上界；终点为需求站点时直接用该站当期需求。"""
        node = self._nodes.get(arc.dest)
        if node is not None and node.role == SINK_ROLE:
            demand = self._demand_at.get((arc.dest, sku_id, period), 0.0)
            label = self.period_label(period)
            return TightBound(
                value=demand,
                basis=(
                    f"需求站点当期需求：{arc.dest} 在 {label} 的 {sku_id} 需求 {demand:,.0f} 件"
                    "（需求站点不持货，入向流量恒等于当期送达量）"
                ),
                source=DEMAND_BASIS,
            )
        return self.units_bound(sku_id, period)

    # ---- 站点级上界（需求上界与物理上限取小）----

    def site_inbound_bound(self, site_id: str, period: int) -> TightBound:
        best = self.units_bound_all(period)
        warehouse = self._warehouses.get(site_id)
        if warehouse is not None and self._max_upp is not None:
            cap = float(warehouse.max_inbound_pallets) * self._max_upp
            if cap < best.value:
                best = TightBound(
                    value=cap,
                    basis=(
                        f"物理上限：入库吞吐 {warehouse.max_inbound_pallets:,.0f} 托"
                        f" × 最大每托件数 {self._max_upp:g}"
                    ),
                    source=PHYSICAL_BASIS,
                )
        return best

    def site_outbound_bound(self, site_id: str, period: int) -> TightBound:
        best = self.units_bound_all(period)
        warehouse = self._warehouses.get(site_id)
        if warehouse is not None and self._max_upp is not None:
            cap = float(warehouse.max_outbound_pallets) * self._max_upp
            if cap < best.value:
                best = TightBound(
                    value=cap,
                    basis=(
                        f"物理上限：出库吞吐 {warehouse.max_outbound_pallets:,.0f} 托"
                        f" × 最大每托件数 {self._max_upp:g}"
                    ),
                    source=PHYSICAL_BASIS,
                )
        return best

    def site_inventory_bound(self, site_id: str, period: int) -> TightBound:
        best = self.units_bound_all(period)
        warehouse = self._warehouses.get(site_id)
        peak = float(warehouse.intra_month_peak_factor) if warehouse is not None else 1.0
        if self._max_upp is None:
            return best
        tiers = self._tiers_by_site.get(site_id)
        if tiers:
            pallets = max(tiers)
            cap = pallets / peak * self._max_upp
            if cap < best.value:
                best = TightBound(
                    value=cap,
                    basis=(
                        f"物理上限：最大仓容分档 {pallets:,.0f} 托 ÷ 月内峰值系数 {peak:g}"
                        f" × 最大每托件数 {self._max_upp:g}"
                    ),
                    source=PHYSICAL_BASIS,
                )
        elif warehouse is not None:
            pallets = float(warehouse.max_storage_pallets)
            cap = pallets / peak * self._max_upp
            if cap < best.value:
                best = TightBound(
                    value=cap,
                    basis=(
                        f"物理上限：自有库容 {pallets:,.0f} 托 ÷ 月内峰值系数 {peak:g}"
                        f" × 最大每托件数 {self._max_upp:g}"
                    ),
                    source=PHYSICAL_BASIS,
                )
        return best

    def site_production_bound(self, site_id: str, period: int) -> TightBound:
        """站点单期自产量上界：可生产 SKU 的需求上界之和与产线物理上限取小。"""
        lines = self._lines_by_site.get(site_id, ())
        producible = sorted({sku for line in lines for sku in self._edges_by_line.get(line.line_id, ())})
        demand_value = sum(self.units_bound(sku, period).value for sku in producible)
        best = TightBound(
            value=demand_value,
            basis=(
                f"需求上界：{site_id} 可生产 SKU（{len(producible)} 个）自 "
                f"{self.period_label(period)} 起的累计需求上界之和"
            ),
            source=DEMAND_BASIS,
        )
        if not lines:
            return best
        line_cap = sum(self._line_max_units(line, period) for line in lines)
        if line_cap < best.value:
            best = TightBound(
                value=line_cap,
                basis=(
                    f"物理上限：{site_id} 全部产线可用工时 × 最快速率合计 {line_cap:,.0f} 件"
                ),
                source=PHYSICAL_BASIS,
            )
        return best

    def line_production_bound(self, line_id: str, period: int) -> TightBound:
        """单条产线单期产量上界（可用工时 × 最快速率）；供停线事件窗口折减能力用。"""
        line = self._lines_by_id.get(line_id)
        if line is None:
            raise KeyError(f"IR 中不存在产线 {line_id}")
        value = self._line_max_units(line, period)
        return TightBound(
            value=value,
            basis=(
                f"物理上限：产线 {line_id} 在 {self.period_label(period)} 的可用工时 × 最快速率 "
                f"{value:,.0f} 件"
            ),
            source=PHYSICAL_BASIS,
        )

    def site_purchase_bound(self, site_id: str, period: int) -> TightBound:
        """站点单期采购量上界：按采购原料 SKU 的 BOM 展开需求上界之和与供应边期间上限取小。"""
        edges = self._supply_by_site.get(site_id, ())
        raw_skus = sorted({str(edge.raw_sku_id) for edge in edges})
        if raw_skus:
            value = sum(self.units_bound(sku, period).value for sku in raw_skus)
            best = TightBound(
                value=value,
                basis=(
                    f"需求上界：{site_id} 采购原料 SKU（{len(raw_skus)} 个）自 "
                    f"{self.period_label(period)} 起的累计需求上界之和（已含 BOM 展开系数）"
                ),
                source=DEMAND_BASIS,
            )
        else:
            best = self.units_bound_all(period)
        caps = [edge.max_period_capacity_qty for edge in edges]
        if caps and all(cap is not None for cap in caps):
            total = sum(float(cap) for cap in caps if cap is not None)
            if total < best.value:
                best = TightBound(
                    value=total,
                    basis=f"物理上限：{site_id} 全部供应边期间采购上限合计 {total:,.0f} 件",
                    source=PHYSICAL_BASIS,
                )
        return best

    def supply_edges_bound(self, edges: Sequence[NoSupplyEdge], period: int) -> TightBound:
        """若干供应边合计的单期采购量上界。

        逐边取「该原料 SKU 的需求上界（已含 BOM 展开系数）」与「供应边期间采购上限」的较小值，
        再按边求和；供采购起订量（MOQ）联动约束取 Big-M。
        """
        if not edges:
            raise KeyError("供应边列表为空，无法推导采购紧界")
        total = 0.0
        parts: list[str] = []
        physical_only = True
        for edge in edges:
            best = self.units_bound(str(edge.raw_sku_id), period)
            cap = edge.max_period_capacity_qty
            if cap is not None and float(cap) < best.value:
                best = TightBound(
                    value=float(cap),
                    basis=f"物理上限：供应边 {edge.edge_id} 期间采购上限 {float(cap):,.0f} 件",
                    source=PHYSICAL_BASIS,
                )
            if best.source != PHYSICAL_BASIS:
                physical_only = False
            total += best.value
            parts.append(f"{edge.edge_id}｜{edge.raw_sku_id}｜{best.value:,.0f} 件（{best.basis}）")
        return TightBound(
            value=total,
            basis="；".join(parts),
            source=PHYSICAL_BASIS if physical_only else DEMAND_BASIS,
        )

    def supply_edge_bound(self, edge: NoSupplyEdge, period: int) -> TightBound:
        """单条供应边单期采购量上界（按边施加采购起订量时取 Big-M）。"""
        return self.supply_edges_bound((edge,), period)

    # ---- 产线可用工时（与 shift_capacity 同口径）----

    def _period_scale(self, period: int) -> float:
        """当期相对基准期天数的折算系数；等长网格恒为 1.0（既有上界不变）。"""
        for item in self._ir.periods:
            if item.index == period:
                return period_capacity_scale(item, float(self._config.period_days))
        return 1.0

    def _hours_per_shift(self, line: NoLine, period: int | None = None) -> float:
        scale = self._period_scale(period) if period is not None else 1.0
        if line.hours_per_shift_month is not None:
            return float(line.hours_per_shift_month) * scale
        weekly = line_week_capacity_hours(
            float(line.daily_shift_hours or 8.0),
            line.workdays_per_week,
            effective_cap_ratio=1.0,
            availability=1.0,
        )
        return weekly * (self._config.period_days * scale / 7.0)

    def _effective_ratio(self, line: NoLine, period: int) -> float:
        label = self.period_label(period)
        return float(dict(line.period_effective_cap_ratio).get(label, line.effective_cap_ratio))

    def _line_max_units(self, line: NoLine, period: int) -> float:
        scale = self._period_scale(period)
        hours_per_shift = self._hours_per_shift(line, period)
        ratio = self._effective_ratio(line, period)
        hours = int(line.base_shifts) * hours_per_shift * ratio
        if self._config.allow_extra_shifts:
            hours += max(0, int(line.max_shifts) - int(line.base_shifts)) * hours_per_shift * ratio
        if self._config.allow_overtime:
            hours += float(line.max_overtime_hours) * scale
        rates = [
            max(1.0, self._edge_rate[(line.line_id, sku)])
            for sku in self._edges_by_line.get(line.line_id, ())
        ]
        return hours * max(rates, default=0.0)


def period_days(ir: NoModelInput, period: int) -> int:
    """当期真实天数（含首尾）：显式 ``days`` 优先，否则按 IR 期间起止日期推导。"""
    for item in ir.periods:
        if item.index == period:
            return period_days_of(item)
    raise KeyError(f"IR 中不存在期间 {period}")
