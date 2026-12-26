"""GFA 候选点一键落库的计划构建（4.2-1；纯计算，不写库、不生成车道）。

复用 :mod:`engine.no.gfa_bridge` 的转换与合并逻辑（不重造），本模块只补齐三件事：

* 只取 GFA **新增候选**设施（``is_existing=False``）：现状仓及其选址属性一律不动；
* 候选站点 ``timezone``（规范必填字段）的显式指定 / 继承来源登记，缺失即 fail-closed；
* 「候选仓 → 客户」待补车道清单（GFA 分配隐含的站点对 − 既有 ``transport_lanes``），
  **只输出清单与路网实测参考值，绝不生成车道**（避免臆造距离与费率）。

落库本身由 ``web.api.routers.headless`` 调用既有仓储写入函数完成（先 ``sites``、
后 ``site_facility_options``），本模块不做任何数据库访问。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from engine.no.gfa_bridge import (
    FACILITY_OPTION_COLUMNS,
    GfaNoL2Inputs,
    apply_gfa_inputs_to_bundle,
    gfa_result_to_no_l2_inputs,
)
from engine.no.ir import CONSIDER_FACILITY

#: 落库表顺序（``sites`` 先写：``site_facility_options.site_id`` 外键依赖 ``sites``）
GFA_APPLY_TABLES: tuple[str, ...] = ("sites", "site_facility_options")

#: 待补车道须由人工登记的字段（费率与车型一律不推导、不填默认值）
LANE_FIELDS_TO_REGISTER: tuple[str, ...] = (
    "lane_id",
    "transport_mode",
    "vehicle_type",
    "rate_type",
    "capacity_weight_kg",
    "capacity_volume_m3",
    "capacity_pallets",
    "min_charge_cny",
    "fixed_trip_cost_cny",
    "rate_per_km_cny",
    "rate_per_kg_cny",
    "cutoff_time_hhmm",
)

TIMEZONE_SOURCE_EXPLICIT = "EXPLICIT"
TIMEZONE_SOURCE_INHERITED = "INHERITED_FROM_CUSTOMERS"
TIMEZONE_SOURCE_MISSING = "MISSING"

_LANE_NOTE = "距离/时长为路网实测参考值，未写入 transport_lanes；费率、车型与截单时刻须人工登记"


def _facility_rows(gfa_result: Any) -> list[Mapping[str, Any]]:
    raw = gfa_result.get("facilities") if isinstance(gfa_result, Mapping) else getattr(gfa_result, "facilities", None)
    if raw is None:
        raise ValueError("GFA 结果缺少 facilities 列表")
    rows: list[Mapping[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError(f"GFA facilities 元素必须是映射结构，实际为 {type(item).__name__}")
        rows.append(item)
    return rows


def _assignment_rows(gfa_result: Any) -> list[Mapping[str, Any]]:
    raw = (
        gfa_result.get("assignments")
        if isinstance(gfa_result, Mapping)
        else getattr(gfa_result, "assignments", None)
    )
    if raw is None:
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _rows_from_frame(df: pd.DataFrame | None) -> list[dict[str, Any]]:
    """DataFrame → 可提交行（NaN 归一为 ``None``，避免把缺失值写成字符串）。"""
    if df is None or df.empty:
        return []
    return df.astype(object).where(pd.notna(df), None).to_dict("records")


@dataclass(frozen=True)
class GfaApplyPlan:
    """一次 GFA → NO 落库计划的完整内容（只读；不含任何车道行）。"""

    new_sites: pd.DataFrame
    new_facility_options: pd.DataFrame
    sites_rows: tuple[dict[str, Any], ...]
    facility_option_rows: tuple[dict[str, Any], ...]
    skipped_site_ids: tuple[str, ...]
    skipped_facility_option_site_ids: tuple[str, ...]
    missing_lanes: tuple[dict[str, Any], ...]
    timezone_sources: Mapping[str, str]
    notes: tuple[str, ...]

    @property
    def new_site_ids(self) -> tuple[str, ...]:
        if self.new_sites.empty:
            return ()
        return tuple(str(v) for v in self.new_sites["site_id"].tolist())

    @property
    def lanes_complete(self) -> bool:
        return not self.missing_lanes

    @property
    def timezone_missing_site_ids(self) -> tuple[str, ...]:
        return tuple(
            site_id
            for site_id, source in self.timezone_sources.items()
            if source == TIMEZONE_SOURCE_MISSING
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "new_site_count": int(len(self.new_sites)),
            "new_facility_option_count": int(len(self.new_facility_options)),
            "new_sites": _rows_from_frame(self.new_sites),
            "new_facility_options": _rows_from_frame(self.new_facility_options),
            "skipped_site_ids": list(self.skipped_site_ids),
            "skipped_facility_option_site_ids": list(self.skipped_facility_option_site_ids),
            "timezone_sources": dict(self.timezone_sources),
            "timezone_missing_site_ids": list(self.timezone_missing_site_ids),
            "notes": list(self.notes),
        }


def _resolve_timezones(
    new_site_ids: Sequence[str],
    *,
    sites_df: pd.DataFrame | None,
    assignments: Sequence[Mapping[str, Any]],
    site_timezone: str | None,
    site_timezones: Mapping[str, str] | None,
) -> tuple[dict[str, str | None], dict[str, str]]:
    """为每个候选站点解析 timezone 及其来源（显式 > 继承所服务客户 > 缺失）。"""
    tz_by_site: dict[str, str] = {}
    if sites_df is not None and not sites_df.empty and "timezone" in sites_df.columns:
        for _, row in sites_df.iterrows():
            value = row.get("timezone")
            if value is not None and str(value).strip():
                tz_by_site[str(row["site_id"])] = str(value).strip()

    customers_by_facility: dict[str, list[str]] = {}
    for item in assignments:
        facility_id = str(item.get("facility_id") or "").strip()
        customer_id = str(item.get("customer_id") or "").strip()
        if facility_id and customer_id:
            customers_by_facility.setdefault(facility_id, []).append(customer_id)

    values: dict[str, str | None] = {}
    sources: dict[str, str] = {}
    explicit_map = {str(k): str(v).strip() for k, v in (site_timezones or {}).items() if str(v).strip()}
    default_tz = str(site_timezone).strip() if site_timezone and str(site_timezone).strip() else None

    for site_id in new_site_ids:
        explicit = explicit_map.get(site_id) or default_tz
        if explicit:
            values[site_id] = explicit
            sources[site_id] = TIMEZONE_SOURCE_EXPLICIT
            continue
        inherited = [
            tz_by_site[customer_id]
            for customer_id in customers_by_facility.get(site_id, [])
            if customer_id in tz_by_site
        ]
        if inherited:
            values[site_id] = Counter(inherited).most_common(1)[0][0]
            sources[site_id] = TIMEZONE_SOURCE_INHERITED
        else:
            values[site_id] = None
            sources[site_id] = TIMEZONE_SOURCE_MISSING
    return values, sources


def _missing_lanes(
    new_site_ids: Sequence[str],
    *,
    assignments: Sequence[Mapping[str, Any]],
    lanes_df: pd.DataFrame | None,
) -> tuple[dict[str, Any], ...]:
    """GFA 分配隐含的「候选仓 → 客户」站点对与既有车道的差集（只报告，不生成）。"""
    existing_pairs: set[tuple[str, str]] = set()
    if lanes_df is not None and not lanes_df.empty:
        for _, row in lanes_df.iterrows():
            origin = str(row.get("origin_site_id") or "").strip()
            dest = str(row.get("dest_site_id") or "").strip()
            if origin and dest:
                existing_pairs.add((origin, dest))

    target = set(new_site_ids)
    missing: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in assignments:
        origin = str(item.get("facility_id") or "").strip()
        dest = str(item.get("customer_id") or "").strip()
        if not origin or not dest or origin not in target:
            continue
        pair = (origin, dest)
        if pair in existing_pairs or pair in seen:
            continue
        seen.add(pair)
        missing.append(
            {
                "origin_site_id": origin,
                "dest_site_id": dest,
                "reference_distance_km": item.get("distance_km"),
                "reference_transit_hours": item.get("transit_hours"),
                "annual_tons": item.get("annual_tons"),
                "fields_to_register": list(LANE_FIELDS_TO_REGISTER),
                "note": _LANE_NOTE,
            }
        )
    missing.sort(key=lambda row: (row["origin_site_id"], row["dest_site_id"]))
    return tuple(missing)


def build_gfa_apply_plan(
    bundle_tables: Mapping[str, pd.DataFrame],
    gfa_result: Any,
    *,
    site_timezone: str | None = None,
    site_timezones: Mapping[str, str] | None = None,
    initial_cost: float = 0.0,
    closing_cost: float = 0.0,
    other_cost_per_day: float = 0.0,
) -> GfaApplyPlan:
    """把 GFA 结果转换为「候选站点 + 选址属性」落库计划（不写库、不生成车道）。

    ``bundle_tables`` 需提供 ``sites`` / ``site_facility_options`` / ``transport_lanes``
    三张表的当前内容（缺表按空表处理）；返回的计划中 ``sites_rows`` 与
    ``facility_option_rows`` 为**合并后的整表行**（既有行原样保留，只追加新行）。
    """
    sites_df = bundle_tables.get("sites")
    options_df = bundle_tables.get("site_facility_options")
    lanes_df = bundle_tables.get("transport_lanes")

    facilities = _facility_rows(gfa_result)
    new_facilities = [item for item in facilities if not bool(item.get("is_existing", False))]
    assignments = _assignment_rows(gfa_result)

    inputs: GfaNoL2Inputs = gfa_result_to_no_l2_inputs(
        {"facilities": new_facilities},
        new_inclusion_type=CONSIDER_FACILITY,
        initial_cost=initial_cost,
        closing_cost=closing_cost,
        other_cost_per_day=other_cost_per_day,
    )

    new_sites = inputs.sites.copy()
    tz_values, tz_sources = _resolve_timezones(
        [str(v) for v in new_sites["site_id"].tolist()] if not new_sites.empty else [],
        sites_df=sites_df,
        assignments=assignments,
        site_timezone=site_timezone,
        site_timezones=site_timezones,
    )
    if not new_sites.empty:
        new_sites["timezone"] = [tz_values.get(str(site_id)) for site_id in new_sites["site_id"]]

    known_site_ids: set[str] = set()
    if sites_df is not None and not sites_df.empty and "site_id" in sites_df.columns:
        known_site_ids = {str(v) for v in sites_df["site_id"].tolist()}
    known_option_ids: set[str] = set()
    if options_df is not None and not options_df.empty and "site_id" in options_df.columns:
        known_option_ids = {str(v) for v in options_df["site_id"].tolist()}

    new_site_ids = [str(v) for v in new_sites["site_id"].tolist()] if not new_sites.empty else []
    new_option_ids = (
        [str(v) for v in inputs.facility_options["site_id"].tolist()]
        if not inputs.facility_options.empty
        else []
    )
    skipped_sites = tuple(sorted(site_id for site_id in new_site_ids if site_id in known_site_ids))
    skipped_options = tuple(sorted(site_id for site_id in new_option_ids if site_id in known_option_ids))

    merged = apply_gfa_inputs_to_bundle(
        {
            "sites": sites_df if sites_df is not None else pd.DataFrame(),
            "site_facility_options": options_df if options_df is not None else pd.DataFrame(),
        },
        GfaNoL2Inputs(
            sites=new_sites,
            facility_options=inputs.facility_options,
            notes=inputs.notes,
        ),
    )

    notes: list[str] = list(inputs.notes)
    notes.append("本计划只写候选站点与 site_facility_options（CONSIDER / initially_open=False），现状仓与既有行一律不改写。")
    if skipped_sites or skipped_options:
        notes.append(
            f"已登记行不覆盖：sites 跳过 {len(skipped_sites)} 个、site_facility_options 跳过 {len(skipped_options)} 个。"
        )
    missing_lanes = _missing_lanes(new_site_ids, assignments=assignments, lanes_df=lanes_df)
    if missing_lanes:
        notes.append(
            f"待补车道 {len(missing_lanes)} 条：候选仓在补齐车道前不可用于 NO 运行（清单见 lane_gap.missing_lanes）。"
        )
    else:
        notes.append("GFA 分配隐含的「候选仓 → 客户」车道均已登记。")
    notes.append("上游（供应商 / 工厂 → 候选仓）车道不在 GFA 分配口径内，需人工另行确认。")

    return GfaApplyPlan(
        new_sites=new_sites,
        new_facility_options=inputs.facility_options,
        sites_rows=tuple(_rows_from_frame(merged.get("sites"))),
        facility_option_rows=tuple(_rows_from_frame(merged.get("site_facility_options"))),
        skipped_site_ids=skipped_sites,
        skipped_facility_option_site_ids=skipped_options,
        missing_lanes=missing_lanes,
        timezone_sources=tz_sources,
        notes=tuple(notes),
    )


__all__ = [
    "FACILITY_OPTION_COLUMNS",
    "GFA_APPLY_TABLES",
    "LANE_FIELDS_TO_REGISTER",
    "TIMEZONE_SOURCE_EXPLICIT",
    "TIMEZONE_SOURCE_INHERITED",
    "TIMEZONE_SOURCE_MISSING",
    "GfaApplyPlan",
    "build_gfa_apply_plan",
]
