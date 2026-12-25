"""NO-L2 输入编译：在既有 NO IR 上追加站点选址属性、资产数量约束与离散仓容分档。

设计约束：

* **不改动 L0/L1 编译器**：只用 ``dataclasses.replace`` 在既有不可变 IR 上追加 L2 三段；
  三段都为空时原样返回，L0/L1 输入指纹与行为完全不变。
* **fail-closed**：缺列、引用不存在的站点/选址属性、期间无法映射、枚举非法时显式失败。
* **单一真相源**：列名与枚举取自 ``engine/schema_registry.py`` 登记的
  ``site_facility_options`` / ``assets_constraints`` / ``facility_capacity_tiers``。
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any

import pandas as pd

from engine.no.compiler_l1 import _float_or_none, _frame, _read_sku_specs, _require_columns
from engine.no.ir import (
    FACILITY_INCLUSION_TYPES,
    INCLUDE_FACILITY,
    TRANSIT_ROLE,
    NoAssetsConstraint,
    NoCapacityTier,
    NoFacility,
    NoModelInput,
    NoNode,
)

_TRUE_TOKENS = {"true", "1", "yes", "y", "t"}
_FALSE_TOKENS = {"false", "0", "no", "n", "f"}


def attach_no_l2(
    model_input: NoModelInput,
    bundle: Any,
    *,
    period_id_map: dict[str, str] | None = None,
) -> NoModelInput:
    """把 NO-L2 要素附加到既有模型输入上，返回新的不可变 IR。"""
    site_types = _read_site_types(bundle)
    facilities = _read_facilities(_frame(bundle, "site_facility_options"), site_types)
    constraints = _read_assets_constraints(
        _frame(bundle, "assets_constraints"), facilities, model_input, period_id_map
    )
    tiers = _read_capacity_tiers(_frame(bundle, "facility_capacity_tiers"), facilities)
    if not facilities and not constraints and not tiers:
        return model_input

    known_nodes = {node.site_id for node in model_input.nodes}
    extra_nodes = tuple(
        NoNode(site_id=item.site_id, site_type=site_types[item.site_id], role=TRANSIT_ROLE)
        for item in facilities
        if item.site_id not in known_nodes
    )
    warnings = list(model_input.warnings)
    if extra_nodes:
        warnings.append(
            "以下选址站点在 NO 模型输入中没有可达车道或期初库存，"
            f"已作为无流量节点登记（开闭变量照常生效）：{', '.join(node.site_id for node in extra_nodes)}"
        )

    # 仓容分档与物理紧界需要 units_per_pallet；未挂 L1 时在此补齐（已有 sku_specs 时不覆盖）。
    sku_specs = model_input.sku_specs
    if not sku_specs:
        products = _frame(bundle, "products")
        if not products.empty and "units_per_pallet" in products.columns:
            sku_specs = tuple(_read_sku_specs(products)[0])

    assumptions = list(model_input.assumptions)
    assumptions.append(
        "选址：站点按 site_facility_options 登记 Include/Consider/Exclude 三态与初始开闭状态；"
        "未登记的站点视为常开，不参与开闭决策。"
    )
    assumptions.append(
        "开闭费用：Initial Cost / Closing Cost 只在状态切换当期计提一次；"
        "Other Cost 按当期天数在 Status = Open 时计提，关仓当期停止。"
    )
    assumptions.append(
        "关闭站点：禁止流入、流出、期末持货、自产、采购与委外；"
        "联动 Big-M 由 tightener 按需求上界与物理上限自动推导，不使用全局 1e9。"
    )
    assumptions.append(
        "仓容分档：选中档位即生效该档容量上限（按月内峰值系数折算托盘），"
        "一次性 CapEx 在档位首次生效当期计提，按期维护固定费在生效期间计提；"
        "有档位的站点不再叠加自有库容上限。"
    )
    assumptions.append("资产数量约束：按站点组与期间范围约束开启设施总数落在 [min_open, max_open]。")

    return replace(
        model_input,
        nodes=tuple(sorted(model_input.nodes + extra_nodes, key=lambda node: node.site_id)),
        sku_specs=sku_specs,
        facilities=tuple(facilities),
        assets_constraints=tuple(constraints),
        capacity_tiers=tuple(tiers),
        assumptions=tuple(assumptions),
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------- 输入读取


def _read_site_types(bundle: Any) -> dict[str, str]:
    frame = _frame(bundle, "sites")
    if frame.empty or "site_id" not in frame.columns:
        return {}
    return {
        str(row.site_id): str(getattr(row, "site_type", "UNKNOWN") or "UNKNOWN")
        for row in frame.itertuples(index=False)
    }


def _read_facilities(frame: pd.DataFrame, site_types: dict[str, str]) -> list[NoFacility]:
    if frame.empty:
        return []
    _require_columns(frame, "site_facility_options", ["site_id"])
    facilities: list[NoFacility] = []
    seen: set[str] = set()
    for row in frame.itertuples(index=False):
        site_id = str(row.site_id)
        if site_id in seen:
            raise ValueError(f"site_facility_options 存在重复 site_id：{site_id}")
        seen.add(site_id)
        if site_id not in site_types:
            raise ValueError(f"site_facility_options 引用了案例 sites 表中不存在的站点：{site_id}")
        inclusion = str(getattr(row, "inclusion_type", INCLUDE_FACILITY) or INCLUDE_FACILITY)
        inclusion = inclusion.strip().upper()
        if inclusion not in FACILITY_INCLUSION_TYPES:
            raise ValueError(
                f"site_facility_options 的 inclusion_type 非法（{site_id}）：{inclusion}"
            )
        facilities.append(
            NoFacility(
                site_id=site_id,
                inclusion_type=inclusion,
                initially_open=_to_bool(
                    getattr(row, "initially_open", True), default=True, field="initially_open"
                ),
                initial_cost_cny=_to_cost(getattr(row, "initial_cost", 0.0), "initial_cost"),
                closing_cost_cny=_to_cost(getattr(row, "closing_cost", 0.0), "closing_cost"),
                other_cost_cny_per_day=_to_cost(
                    getattr(row, "other_cost_per_day", 0.0), "other_cost_per_day"
                ),
            )
        )
    return facilities


def _read_assets_constraints(
    frame: pd.DataFrame,
    facilities: list[NoFacility],
    model_input: NoModelInput,
    period_id_map: dict[str, str] | None,
) -> list[NoAssetsConstraint]:
    if frame.empty:
        return []
    _require_columns(frame, "assets_constraints", ["constraint_id", "group_name", "site_ids"])
    labels = {period.label for period in model_input.periods}
    known = {item.site_id for item in facilities}
    constraints: list[NoAssetsConstraint] = []
    seen: set[str] = set()
    for row in frame.itertuples(index=False):
        constraint_id = str(row.constraint_id)
        if constraint_id in seen:
            raise ValueError(f"assets_constraints 存在重复 constraint_id：{constraint_id}")
        seen.add(constraint_id)
        site_ids = _parse_site_ids(row.site_ids, constraint_id)
        if not site_ids:
            raise ValueError(f"资产数量约束 {constraint_id} 未登记任何站点")
        missing = sorted(set(site_ids) - known)
        if missing:
            raise ValueError(
                f"资产数量约束 {constraint_id} 引用了未登记选址属性的站点：{', '.join(missing)}"
            )
        min_open = int(_to_cost(getattr(row, "min_open", 0) or 0, "min_open"))
        max_raw = getattr(row, "max_open", None)
        max_open = None if _is_blank(max_raw) else int(_to_cost(max_raw, "max_open"))
        if max_open is not None and max_open < min_open:
            raise ValueError(f"资产数量约束 {constraint_id} 的 max_open 小于 min_open")
        constraints.append(
            NoAssetsConstraint(
                constraint_id=constraint_id,
                group_name=str(row.group_name),
                site_ids=site_ids,
                min_open=min_open,
                max_open=max_open,
                period_from=_period_label(
                    getattr(row, "period_from", None), labels, period_id_map, constraint_id
                ),
                period_to=_period_label(
                    getattr(row, "period_to", None), labels, period_id_map, constraint_id
                ),
            )
        )
    return constraints


def _read_capacity_tiers(frame: pd.DataFrame, facilities: list[NoFacility]) -> list[NoCapacityTier]:
    if frame.empty:
        return []
    _require_columns(frame, "facility_capacity_tiers", ["site_id", "tier_name", "capacity_pallets"])
    known = {item.site_id for item in facilities}
    tiers: list[NoCapacityTier] = []
    seen: set[tuple[str, str]] = set()
    for row in frame.itertuples(index=False):
        site_id = str(row.site_id)
        tier_name = str(row.tier_name)
        if site_id not in known:
            raise ValueError(
                f"facility_capacity_tiers 引用了未登记选址属性的站点：{site_id}"
            )
        key = (site_id, tier_name)
        if key in seen:
            raise ValueError(f"facility_capacity_tiers 存在重复的站点×档位：{site_id} × {tier_name}")
        seen.add(key)
        capacity = float(row.capacity_pallets)
        if capacity <= 0:
            raise ValueError(
                f"facility_capacity_tiers.capacity_pallets 必须为正数（{site_id} × {tier_name}）"
            )
        tiers.append(
            NoCapacityTier(
                site_id=site_id,
                tier_name=tier_name,
                capacity_pallets=capacity,
                capex_cny=_to_cost(getattr(row, "capex", 0.0), "capex"),
                maintenance_cny_per_period=_to_cost(
                    getattr(row, "maintenance_per_period", 0.0), "maintenance_per_period"
                ),
            )
        )
    return tiers


# ---------------------------------------------------------------- 取值解析


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip() == ""


def _to_bool(value: Any, *, default: bool, field: str) -> bool:
    if _is_blank(value):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUE_TOKENS:
        return True
    if text in _FALSE_TOKENS:
        return False
    raise ValueError(f"{field} 无法解析为布尔值：{value!r}")


def _to_cost(value: Any, field: str) -> float:
    number = _float_or_none(value)
    if number is None:
        return 0.0
    if number < 0:
        raise ValueError(f"{field} 不能为负数：{value!r}")
    return number


def _parse_site_ids(raw: Any, constraint_id: str) -> tuple[str, ...]:
    if _is_blank(raw):
        return ()
    if isinstance(raw, list | tuple):
        items = [str(item).strip() for item in raw]
    else:
        text = str(raw).strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"资产数量约束 {constraint_id} 的 site_ids 不是合法 JSON 数组：{text}"
                ) from exc
            if not isinstance(parsed, list):
                raise ValueError(
                    f"资产数量约束 {constraint_id} 的 site_ids 必须是数组：{text}"
                )
            items = [str(item).strip() for item in parsed]
        else:
            items = [part.strip() for part in re.split(r"[,;、\s]+", text)]
    return tuple(item for item in items if item)


def _period_label(
    raw: Any,
    labels: set[str],
    period_id_map: dict[str, str] | None,
    constraint_id: str,
) -> str | None:
    if _is_blank(raw):
        return None
    text = str(raw).strip()
    if text in labels:
        return text
    if period_id_map and text in period_id_map:
        mapped = period_id_map[text]
        if mapped in labels:
            return mapped
    raise ValueError(
        f"资产数量约束 {constraint_id} 的期间 {text} 无法映射到 NO 期间标签，请传入 period_id_map"
    )
