"""NO-L1 输入编译：在 NO-L0 IR 之上追加制造/采购/仓储/运力/滚动稳定性要素。

设计约束：

* **不改动 L0 编译器**：`compile_no_model_input` 的行为与 L0 证据完全不变，
  本模块只用 ``dataclasses.replace`` 在既有不可变 IR 上追加 L1 段。
* **fail-closed**：缺列、引用不存在的站点/产线/SKU、期间无法映射时显式失败，不静默退化。
* **显式假设**：未提供的可选表（库容、运力池）与未建模能力（停线停供事件、供应商份额、MOQ）
  写入 ``assumptions``，供报告与门禁核对。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import pandas as pd

from engine.no.ir import (
    TRANSIT_ROLE,
    NoBomLink,
    NoFirmOrder,
    NoLine,
    NoManufacturingEdge,
    NoModelInput,
    NoNode,
    NoPreviousBaseline,
    NoSkuSpec,
    NoSupplyEdge,
    NoTransportPool,
    NoWarehouse,
)
from engine.no.modules.transport_pools import pool_covered_arcs

POOL_COST_BASIS = "POOL_BASED"

_L0_SUPPLY_PREFIX = "供给："
_L0_TRANSPORT_PREFIX = "运输："
_L0_CROSS_DOCK_PREFIX = "越库："


def attach_no_l1(
    model_input: NoModelInput,
    bundle: Any,
    *,
    period_id_map: dict[str, str] | None = None,
) -> NoModelInput:
    """把 L1 要素附加到既有 NO-L0 模型输入上，返回新的不可变 IR。"""
    warnings: list[str] = []
    labels = {period.label for period in model_input.periods}

    site_types = _read_site_types(_frame(bundle, "sites"))
    sku_specs, product_skus = _read_sku_specs(_frame(bundle, "products"))
    bom_links = _read_bom(_frame(bundle, "bom"), product_skus)
    lines = _read_lines(
        _frame(bundle, "production_lines"),
        _frame(bundle, "production_shift_tiers"),
        site_types,
        labels,
        period_id_map,
    )
    line_ids = {line.line_id for line in lines}
    manufacturing_edges = _read_manufacturing_edges(
        _frame(bundle, "manufacturing_edges"), site_types, line_ids, product_skus
    )
    supply_edges = _read_supply_edges(
        _frame(bundle, "supply_edges"), site_types, product_skus, bom_links, manufacturing_edges
    )
    warehouses, warehouse_assumption = _read_warehouses(
        _frame(bundle, "warehouse_capacities"), site_types
    )
    pools, pool_assumption = _read_pools(_frame(bundle, "transport_capacity_pools"), site_types)
    firm_orders = _read_firm_orders(bundle, labels, period_id_map, line_ids)
    baseline = _read_baseline(bundle, labels, period_id_map, warnings)

    nodes, downgraded, supplier_downgraded = _extend_nodes(
        model_input.nodes, site_types, lines, manufacturing_edges, supply_edges, warehouses, pools
    )
    arcs, pool_assumption_detail = _apply_pool_cost_basis(model_input, pools)

    assumptions = _supersede_l0_assumptions(
        model_input.assumptions,
        downgraded=downgraded,
        supplier_downgraded=supplier_downgraded,
        pools=pools,
        cross_dock_sites=tuple(
            sorted(site for site, kind in site_types.items() if kind.upper() == "CROSS_DOCK")
        ),
    )
    assumptions.append(
        "制造：Deny by Default，仅 manufacturing_edges 登记的产线×SKU 可生产；"
        "BOM 耗用按 component_qty / yield_rate 扣减，多级半成品在同一工厂内自产。"
    )
    assumptions.append(
        "采购：只按 supply_edges 创建采购变量并直接注入工厂原料守恒方程（不经车道）；"
        "入库装卸费由仓储模块按托盘计价，不在采购单价中叠加。"
    )
    assumptions.append(
        "委外：单件成本 = 工厂平均加工成本 + 工厂平均委外溢价 + BOM 物料成本估算"
        "（组件最低采购单价 × 单耗 + 入库装卸费），仅用于委外定价。"
    )
    assumptions.append(pool_assumption_detail)
    assumptions.append(
        "L1 持货：制造/采购登记的原料与半成品若没有库存策略，其期末库存的持货成本按 0 计价。"
    )
    assumptions.append(warehouse_assumption)
    assumptions.append(pool_assumption)
    assumptions.append(
        "未建模能力：停线/停供事件、供应商份额上下限、最小起订量、策略预设与周桶粒度"
        "（按 NO-L3 商业规则与后续阶段处理）。"
    )

    return replace(
        model_input,
        nodes=nodes,
        arcs=arcs,
        sku_specs=tuple(sku_specs),
        bom_links=tuple(bom_links),
        manufacturing_edges=tuple(manufacturing_edges),
        supply_edges=tuple(supply_edges),
        lines=tuple(lines),
        warehouses=tuple(warehouses),
        transport_pools=tuple(pools),
        firm_orders=tuple(firm_orders),
        previous_baseline=baseline,
        assumptions=tuple(assumptions),
        warnings=tuple(model_input.warnings) + tuple(warnings),
    )


# ---------------------------------------------------------------- 输入读取


def _raw(bundle: Any, name: str) -> Any:
    if isinstance(bundle, Mapping):
        return bundle.get(name)
    return getattr(bundle, name, None)


def _frame(bundle: Any, name: str) -> pd.DataFrame:
    raw = _raw(bundle, name)
    if raw is None:
        return pd.DataFrame()
    if isinstance(raw, pd.DataFrame):
        return raw.copy()
    if isinstance(raw, list):
        return pd.DataFrame(raw)
    raise ValueError(f"输入表 {name} 必须是 DataFrame 或记录列表，实际为 {type(raw).__name__}")


def _require_columns(frame: pd.DataFrame, table: str, columns: list[str]) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"输入表 {table} 缺少必需列：{', '.join(missing)}")


def _records(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, pd.DataFrame):
        return raw.to_dict(orient="records")
    if isinstance(raw, Mapping):
        return [dict(raw)]
    items = raw if isinstance(raw, list | tuple) else [raw]
    rows: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            rows.append(dict(item))
        elif hasattr(item, "model_dump"):
            rows.append(dict(item.model_dump()))
        else:
            raise ValueError(f"无法解析记录：{type(item).__name__}")
    return rows


def _mapping(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        return dict(raw)
    if hasattr(raw, "model_dump"):
        return dict(raw.model_dump())
    raise ValueError(f"无法解析映射结构：{type(raw).__name__}")


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return float(value)


def _float_or_default(value: Any, default: float) -> float:
    """数值字段回退：只有缺失（``None`` / ``NaN`` / 空串）才回退默认值。

    显式 ``0.0`` 是有效业务取值（例如「装卸费为 0」「产能系数为 0」），
    旧写法 ``float(getattr(row, "x", d) or d)`` 会把 ``0.0`` 当作假值吞掉并静默回退默认值
    （2026-12-26 拍板 B3 修复）。
    """
    if value is None:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    try:
        if pd.isna(value):
            return default
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int_or_default(value: Any, default: int) -> int:
    """整数版回退：语义同 :func:`_float_or_default`，显式 ``0`` 必须保留。"""
    return int(_float_or_default(value, float(default)))


def _period_label(raw: Any, labels: set[str], period_id_map: dict[str, str] | None) -> str | None:
    text = str(raw or "").strip()
    if text in labels:
        return text
    if period_id_map and text in period_id_map:
        return period_id_map[text]
    return None


def _read_site_types(frame: pd.DataFrame) -> dict[str, str]:
    _require_columns(frame, "sites", ["site_id", "site_type"])
    return {str(row.site_id): str(row.site_type) for row in frame.itertuples(index=False)}


def _read_sku_specs(frame: pd.DataFrame) -> tuple[list[NoSkuSpec], set[str]]:
    _require_columns(frame, "products", ["sku_id", "units_per_pallet"])
    specs: list[NoSkuSpec] = []
    skus: set[str] = set()
    for row in frame.itertuples(index=False):
        sku_id = str(row.sku_id)
        if sku_id in skus:
            raise ValueError(f"products 存在重复 sku_id：{sku_id}")
        upp = float(row.units_per_pallet)
        if upp <= 0:
            raise ValueError(f"products.units_per_pallet 必须为正数（{sku_id}）")
        unit_value = _float_or_none(getattr(row, "unit_value_cny", None))
        if unit_value is None:
            unit_value = _float_or_none(getattr(row, "unit_value", None))
        specs.append(NoSkuSpec(sku_id=sku_id, units_per_pallet=upp, unit_value_cny=unit_value))
        skus.add(sku_id)
    return specs, skus


def _read_bom(frame: pd.DataFrame, product_skus: set[str]) -> list[NoBomLink]:
    if frame.empty:
        return []
    _require_columns(frame, "bom", ["finished_sku_id", "component_sku_id", "component_qty"])
    seen: set[tuple[str, str]] = set()
    links: list[NoBomLink] = []
    for row in frame.itertuples(index=False):
        parent = str(row.finished_sku_id)
        component = str(row.component_sku_id)
        qty = float(row.component_qty)
        for sku in (parent, component):
            if sku not in product_skus:
                raise ValueError(f"bom 引用了 products 中不存在的 SKU：{sku}")
        if qty <= 0:
            raise ValueError(f"bom.component_qty 必须为正数（{parent} ← {component}）")
        key = (parent, component)
        if key in seen:
            raise ValueError(f"bom 存在重复的父子关系：{parent} ← {component}")
        seen.add(key)
        links.append(NoBomLink(parent_sku=parent, component_sku=component, qty_per_parent=qty))
    return links


def _read_lines(
    lines_frame: pd.DataFrame,
    tiers_frame: pd.DataFrame,
    site_types: dict[str, str],
    labels: set[str],
    period_id_map: dict[str, str] | None,
) -> list[NoLine]:
    if lines_frame.empty:
        return []
    _require_columns(lines_frame, "production_lines", ["line_id", "factory_id"])
    if tiers_frame.empty:
        raise ValueError("提供了 production_lines 但缺少 production_shift_tiers（班次阶梯为必需输入）")
    _require_columns(tiers_frame, "production_shift_tiers", ["line_id"])

    default_rows: dict[str, Any] = {}
    period_ratios: dict[str, list[tuple[str, float]]] = {}
    for row in tiers_frame.itertuples(index=False):
        line_id = str(row.line_id)
        period_id = str(getattr(row, "period_id", "") or "").strip()
        if period_id in ("", "DEFAULT"):
            default_rows[line_id] = row
            continue
        label = _period_label(period_id, labels, period_id_map)
        if label is None:
            raise ValueError(
                f"production_shift_tiers 的期间 {period_id} 无法映射到 NO 期间标签，请传入 period_id_map"
            )
        ratio = _float_or_default(getattr(row, "calibrated_effective_cap_ratio", None), 0.94)
        period_ratios.setdefault(line_id, []).append((label, ratio))

    lines: list[NoLine] = []
    seen: set[str] = set()
    for row in lines_frame.itertuples(index=False):
        line_id = str(row.line_id)
        factory_id = str(row.factory_id)
        if line_id in seen:
            raise ValueError(f"production_lines 存在重复 line_id：{line_id}")
        seen.add(line_id)
        if factory_id not in site_types:
            raise ValueError(f"production_lines 引用了 sites 中不存在的工厂：{factory_id}")
        tier = default_rows.get(line_id)
        if tier is None:
            raise ValueError(f"production_shift_tiers 缺少产线 {line_id} 的 DEFAULT 行")
        hours_per_shift = _float_or_none(getattr(tier, "hours_per_shift_month", None))
        lines.append(
            NoLine(
                line_id=line_id,
                factory_id=factory_id,
                base_shifts=int(getattr(tier, "base_shifts", 2)),
                max_shifts=int(getattr(tier, "max_shifts", 3)),
                hours_per_shift_month=hours_per_shift,
                effective_cap_ratio=float(getattr(tier, "calibrated_effective_cap_ratio", 0.94)),
                extra_shift_fixed_cost_cny=float(
                    getattr(tier, "extra_shift_fixed_cost_cny_per_month", 28000.0)
                ),
                max_overtime_hours=float(getattr(tier, "max_overtime_hours_per_month", 60.0)),
                overtime_cost_cny_per_hour=float(getattr(tier, "overtime_cost_cny_per_hour", 180.0)),
                subcontract_allowed=bool(getattr(tier, "subcontract_allowed", True)),
                subcontract_max_units=float(getattr(tier, "subcontract_max_units_per_month", 0.0)),
                subcontract_premium_cny_per_unit=float(
                    getattr(tier, "subcontract_premium_cny_per_unit", 30.0)
                ),
                daily_shift_hours=_float_or_none(getattr(row, "daily_shift_hours", None)),
                workdays_per_week=_float_or_none(getattr(row, "workdays_per_week", None)),
                period_effective_cap_ratio=tuple(sorted(period_ratios.get(line_id, []))),
            )
        )
    return lines


def _read_manufacturing_edges(
    frame: pd.DataFrame, site_types: dict[str, str], line_ids: set[str], product_skus: set[str]
) -> list[NoManufacturingEdge]:
    if frame.empty:
        return []
    _require_columns(
        frame,
        "manufacturing_edges",
        ["factory_id", "line_id", "sku_id", "rate_units_per_hour", "processing_cost_cny_per_unit"],
    )
    edges: list[NoManufacturingEdge] = []
    seen: set[tuple[str, str]] = set()
    for row in frame.itertuples(index=False):
        factory_id = str(row.factory_id)
        line_id = str(row.line_id)
        sku_id = str(row.sku_id)
        if factory_id not in site_types:
            raise ValueError(f"manufacturing_edges 引用了 sites 中不存在的工厂：{factory_id}")
        if line_ids and line_id not in line_ids:
            raise ValueError(f"manufacturing_edges 引用了 production_lines 中不存在的产线：{line_id}")
        if sku_id not in product_skus:
            raise ValueError(f"manufacturing_edges 引用了 products 中不存在的 SKU：{sku_id}")
        rate = float(row.rate_units_per_hour)
        if rate <= 0:
            raise ValueError(f"manufacturing_edges.rate_units_per_hour 必须为正数（{line_id} × {sku_id}）")
        min_throughput = _float_or_none(getattr(row, "min_throughput_qty", None)) or 0.0
        if min_throughput < 0:
            raise ValueError(
                f"manufacturing_edges.min_throughput_qty 不能为负数（{line_id} × {sku_id}）"
            )
        key = (line_id, sku_id)
        if key in seen:
            raise ValueError(f"manufacturing_edges 存在重复的产线×SKU 组合：{line_id} × {sku_id}")
        seen.add(key)
        edges.append(
            NoManufacturingEdge(
                factory_id=factory_id,
                line_id=line_id,
                sku_id=sku_id,
                rate_units_per_hour=rate,
                processing_cost_cny_per_unit=float(row.processing_cost_cny_per_unit),
                yield_rate=_float_or_default(getattr(row, "yield_rate", None), 1.0),
                role=str(getattr(row, "role", "PRIMARY") or "PRIMARY"),
                priority_rank=_int_or_default(getattr(row, "priority_rank", None), 1),
                min_throughput_qty=min_throughput,
            )
        )
    return edges


def _read_supply_edges(
    frame: pd.DataFrame,
    site_types: dict[str, str],
    product_skus: set[str],
    bom_links: list[NoBomLink],
    manufacturing_edges: list[NoManufacturingEdge],
) -> list[NoSupplyEdge]:
    if frame.empty:
        return []
    _require_columns(frame, "supply_edges", ["supplier_id", "factory_id", "raw_sku_id", "unit_cost_cny"])
    bom_by_parent: dict[str, set[str]] = {}
    for link in bom_links:
        bom_by_parent.setdefault(link.parent_sku, set()).add(link.component_sku)
    needed: set[tuple[str, str]] = set()
    for edge in manufacturing_edges:
        for component in bom_by_parent.get(edge.sku_id, ()):
            needed.add((edge.factory_id, component))

    edges: list[NoSupplyEdge] = []
    seen: set[str] = set()
    for row in frame.itertuples(index=False):
        factory_id = str(row.factory_id)
        raw_sku = str(row.raw_sku_id)
        supplier_id = str(row.supplier_id)
        if factory_id not in site_types:
            raise ValueError(f"supply_edges 引用了 sites 中不存在的工厂：{factory_id}")
        if raw_sku not in product_skus:
            raise ValueError(f"supply_edges 引用了 products 中不存在的原料 SKU：{raw_sku}")
        if (factory_id, raw_sku) not in needed:
            continue
        edge_id = str(getattr(row, "edge_id", "") or f"SE_{supplier_id}_{factory_id}_{raw_sku}")
        if edge_id in seen:
            raise ValueError(f"supply_edges 存在重复 edge_id：{edge_id}")
        seen.add(edge_id)
        edges.append(
            NoSupplyEdge(
                edge_id=edge_id,
                supplier_id=supplier_id,
                factory_id=factory_id,
                raw_sku_id=raw_sku,
                unit_cost_cny=float(row.unit_cost_cny),
                role=str(getattr(row, "role", "PRIMARY") or "PRIMARY"),
                priority_rank=_int_or_default(getattr(row, "priority_rank", None), 1),
                max_period_capacity_qty=_float_or_none(getattr(row, "max_monthly_capacity_qty", None)),
            )
        )
    return edges


def _read_warehouses(frame: pd.DataFrame, site_types: dict[str, str]) -> tuple[list[NoWarehouse], str]:
    if frame.empty:
        return [], "仓储：未提供 warehouse_capacities，本轮不施加库容峰值与出入库吞吐约束。"
    _require_columns(
        frame,
        "warehouse_capacities",
        ["site_id", "max_storage_pallets", "max_monthly_inbound_pallets", "max_monthly_outbound_pallets"],
    )
    warehouses: list[NoWarehouse] = []
    seen: set[str] = set()
    for row in frame.itertuples(index=False):
        site_id = str(row.site_id)
        if site_id not in site_types:
            raise ValueError(f"warehouse_capacities 引用了 sites 中不存在的站点：{site_id}")
        if site_id in seen:
            raise ValueError(f"warehouse_capacities 存在重复 site_id：{site_id}")
        seen.add(site_id)
        warehouses.append(
            NoWarehouse(
                site_id=site_id,
                max_storage_pallets=float(row.max_storage_pallets),
                intra_month_peak_factor=_float_or_default(
                    getattr(row, "intra_month_peak_factor", None), 1.15
                ),
                max_inbound_pallets=float(row.max_monthly_inbound_pallets),
                max_outbound_pallets=float(row.max_monthly_outbound_pallets),
                inbound_cost_cny_per_pallet=_float_or_default(
                    getattr(row, "inbound_handling_cost_cny_per_pallet", None), 12.0
                ),
                outbound_cost_cny_per_pallet=_float_or_default(
                    getattr(row, "outbound_handling_cost_cny_per_pallet", None), 15.0
                ),
                overflow_max_pallets=_float_or_default(
                    getattr(row, "overflow_rental_max_pallets", None), 0.0
                ),
                overflow_cost_cny_per_pallet=_float_or_default(
                    getattr(row, "overflow_rental_cost_cny_per_pallet_month", None), 45.0
                ),
            )
        )
    return warehouses, "仓储：库容按期末库存 × 月内峰值系数折算托盘，吞吐按托盘计价并计入装卸费。"


def _read_pools(frame: pd.DataFrame, site_types: dict[str, str]) -> tuple[list[NoTransportPool], str]:
    if frame.empty:
        return [], "运力：未提供 transport_capacity_pools，本轮运输按车道单件成本计价，不施加运力池约束。"
    _require_columns(
        frame,
        "transport_capacity_pools",
        [
            "pool_id",
            "scope",
            "origin_site_id",
            "dest_site_or_region",
            "contract_capacity_pallets_per_month",
            "contract_cost_cny_per_pallet",
        ],
    )
    pools: list[NoTransportPool] = []
    seen: set[str] = set()
    for row in frame.itertuples(index=False):
        pool_id = str(row.pool_id)
        origin = str(row.origin_site_id)
        if pool_id in seen:
            raise ValueError(f"transport_capacity_pools 存在重复 pool_id：{pool_id}")
        seen.add(pool_id)
        if origin not in site_types:
            raise ValueError(f"transport_capacity_pools 引用了 sites 中不存在的始发站点：{origin}")
        pools.append(
            NoTransportPool(
                pool_id=pool_id,
                scope=str(row.scope),
                origin_site_id=origin,
                dest_site_or_region=str(row.dest_site_or_region),
                contract_capacity_pallets=float(row.contract_capacity_pallets_per_month),
                contract_cost_cny_per_pallet=float(getattr(row, "contract_cost_cny_per_pallet", 0.0)),
                spot_max_pallets=_float_or_default(
                    getattr(row, "spot_overflow_max_pallets_per_month", None), 0.0
                ),
                spot_cost_cny_per_pallet=float(getattr(row, "spot_overflow_cost_cny_per_pallet", 0.0)),
                avg_pallet_utilization=_float_or_default(
                    getattr(row, "avg_pallet_utilization", None), 0.85
                ),
            )
        )
    return pools, "运力：运力池按托盘计价，长协与现货分列。"


def _read_firm_orders(
    bundle: Any, labels: set[str], period_id_map: dict[str, str] | None, line_ids: set[str]
) -> list[NoFirmOrder]:
    orders: list[NoFirmOrder] = []
    for row in _records(_raw(bundle, "firm_work_orders")):
        label = _period_label(row.get("period_id"), labels, period_id_map)
        if label is None:
            raise ValueError(f"锁定工单的期间 {row.get('period_id')} 无法映射到 NO 期间标签")
        line_id = str(row["line_id"])
        if line_ids and line_id not in line_ids:
            raise ValueError(f"锁定工单引用了 production_lines 中不存在的产线：{line_id}")
        orders.append(
            NoFirmOrder(
                line_id=line_id,
                sku_id=str(row["sku_id"]),
                period_label=label,
                qty=float(row["firm_qty"]),
                hard_lock=bool(row.get("hard_lock", True)),
            )
        )
    return orders


def _read_baseline(
    bundle: Any,
    labels: set[str],
    period_id_map: dict[str, str] | None,
    warnings: list[str],
) -> NoPreviousBaseline | None:
    raw = _mapping(_raw(bundle, "previous_plan_baseline"))
    if not raw:
        return None
    production: list[tuple[str, float]] = []
    for key, qty in dict(raw.get("production_qty") or {}).items():
        parts = str(key).split("|")
        if len(parts) != 3:
            warnings.append(f"上期基线产量键格式非法已忽略：{key}")
            continue
        label = _period_label(parts[2], labels, period_id_map)
        if label is None:
            warnings.append(f"上期基线产量键的期间无法映射已忽略：{key}")
            continue
        production.append((f"{parts[0]}|{parts[1]}|{label}", float(qty)))
    shipments: list[tuple[str, float]] = []
    for key, qty in dict(raw.get("trunk_shipment_qty") or {}).items():
        parts = str(key).split("|")
        if len(parts) != 4:
            warnings.append(f"上期基线发运键格式非法已忽略：{key}")
            continue
        label = _period_label(parts[3], labels, period_id_map)
        if label is None:
            warnings.append(f"上期基线发运键的期间无法映射已忽略：{key}")
            continue
        shipments.append((f"{parts[0]}|{parts[1]}|{parts[2]}|{label}", float(qty)))
    return NoPreviousBaseline(
        plan_id=str(raw.get("plan_id") or "prev_approved"),
        production_qty=tuple(sorted(production)),
        shipment_qty=tuple(sorted(shipments)),
    )


# ---------------------------------------------------------------- IR 调整


def _supersede_l0_assumptions(
    base: tuple[str, ...],
    *,
    downgraded: tuple[str, ...],
    supplier_downgraded: tuple[str, ...] = (),
    pools: list[NoTransportPool],
    cross_dock_sites: tuple[str, ...],
) -> list[str]:
    """剔除被 L1 语义取代的 L0 假设，并写入与实际建模一致的口径。

    L0 编译器本身不变（2.1 输入指纹与证据绑定不受影响）；只有附加了 L1 要素、
    且语义确实被取代时，才在 L1 输入上改写对应假设。
    """
    kept = [
        line
        for line in base
        if not line.startswith((_L0_SUPPLY_PREFIX, _L0_TRANSPORT_PREFIX, _L0_CROSS_DOCK_PREFIX))
    ]
    if downgraded:
        kept.append(
            "供给：制造/采购工厂（"
            + "、".join(downgraded)
            + "）已从 L0 的免费供给源降级为中转节点，其供给完全由生产、采购与期初库存决定。"
        )
    elif not supplier_downgraded:
        kept.extend(line for line in base if line.startswith(_L0_SUPPLY_PREFIX))
    if supplier_downgraded:
        kept.append(
            "供给：L1 显式供应边已启用，供应商站点（"
            + "、".join(supplier_downgraded)
            + "）不再是免费无限供给源；原料入厂只走 supply_edges 的采购变量（BUY）计价，"
            "并受最小起订量与份额硬约束约束，供应商直连工厂的车道不再承载原料流量"
            "（2026-12-26 拍板 B1）。"
        )
    if pools:
        kept.append(
            "运输：被运力池覆盖的车道单件成本置 0，只按运力池托盘单价计价；"
            "未被覆盖的车道仍按单件变动成本线性计价，最低收费与整车趟次未建模。"
        )
    else:
        kept.extend(line for line in base if line.startswith(_L0_TRANSPORT_PREFIX))
    if cross_dock_sites:
        kept.append(
            "越库：CROSS_DOCK 站点（"
            + "、".join(cross_dock_sites)
            + "）禁止跨期留存，对其登记持货的 SKU 施加期末库存 = 0 硬约束。"
        )
    else:
        kept.extend(line for line in base if line.startswith(_L0_CROSS_DOCK_PREFIX))
    return kept


def _extend_nodes(
    nodes: tuple[NoNode, ...],
    site_types: dict[str, str],
    lines: list[NoLine],
    manufacturing_edges: list[NoManufacturingEdge],
    supply_edges: list[NoSupplyEdge],
    warehouses: list[NoWarehouse],
    pools: list[NoTransportPool],
) -> tuple[tuple[NoNode, ...], tuple[str, ...], tuple[str, ...]]:
    factories = {edge.factory_id for edge in manufacturing_edges}
    factories |= {edge.factory_id for edge in supply_edges}
    # B1（2026-12-26 拍板）：一旦登记 L1 显式供应边，供应商站点不再作为 L0 免费无限供给源，
    # 原料入厂只能走 supply_edges 的采购变量（BUY）。L0（无 supply_edges）行为与指纹不变。
    suppliers: set[str] = set()
    if supply_edges:
        suppliers = {edge.supplier_id for edge in supply_edges}
        suppliers |= {
            site for site, kind in site_types.items() if str(kind).upper() == "SUPPLIER"
        }
        suppliers -= factories
    known = {node.site_id for node in nodes}
    required = {line.factory_id for line in lines}
    required |= factories
    required |= {warehouse.site_id for warehouse in warehouses}
    required |= {pool.origin_site_id for pool in pools}

    adjusted: list[NoNode] = []
    downgraded: list[str] = []
    supplier_downgraded: list[str] = []
    for node in nodes:
        if node.site_id in factories and node.role == "source":
            adjusted.append(replace(node, role=TRANSIT_ROLE))
            downgraded.append(node.site_id)
        elif node.site_id in suppliers and node.role == "source":
            adjusted.append(replace(node, role=TRANSIT_ROLE))
            supplier_downgraded.append(node.site_id)
        else:
            adjusted.append(node)
    adjusted.extend(
        NoNode(site_id=site_id, site_type=site_types.get(site_id, "UNKNOWN"), role=TRANSIT_ROLE)
        for site_id in sorted(required - known)
    )
    return tuple(adjusted), tuple(sorted(downgraded)), tuple(sorted(supplier_downgraded))


def _apply_pool_cost_basis(
    model_input: NoModelInput, pools: list[NoTransportPool]
) -> tuple[tuple[Any, ...], str]:
    if not pools:
        return (
            model_input.arcs,
            "运力池覆盖：未启用运力池，车道按单件成本计价。",
        )
    outbound: dict[str, list[Any]] = {}
    for arc in model_input.arcs:
        outbound.setdefault(arc.origin, []).append(arc)
    covered: dict[str, str] = {}
    for pool in pools:
        for arc in pool_covered_arcs(pool, tuple(outbound.get(pool.origin_site_id, ()))):
            covered[arc.lane_id] = pool.pool_id
    if not covered:
        return model_input.arcs, "运力池覆盖：运力池未覆盖任何保留车道，车道仍按单件成本计价。"
    arcs = tuple(
        replace(
            arc,
            unit_costs=tuple((sku, 0.0) for sku, _ in arc.unit_costs),
            cost_basis=POOL_COST_BASIS,
        )
        if arc.lane_id in covered
        else arc
        for arc in model_input.arcs
    )
    detail = ", ".join(f"{lane}→{pool_id}" for lane, pool_id in sorted(covered.items()))
    return arcs, (
        "运力池覆盖：以下车道的单件运输成本置 0（cost_basis=POOL_BASED），"
        f"运输成本只按运力池托盘单价计价：{detail}"
    )
