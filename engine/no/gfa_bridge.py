"""GFA 选址结果 → NO-L2 候选站点输入（纯引擎层辅助，不改前端）。

把 ``engine.routing.gfa`` 的选址结果一键转换为 NO-L2 的两张输入表：

* ``sites``：GFA 新增的候选站点（现状仓已在案例数据包中，不重复输出）；
* ``site_facility_options``：全部 GFA 设施的选址属性——现状仓 ``initially_open=True``，
  新增候选 ``initially_open=False``，纳入类型默认 ``CONSIDER``，由 NO-L2 决定最终开闭。

列名与枚举取自 ``engine/schema_registry.py`` 登记的 ``site_facility_options``。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pandas as pd

from engine.no.ir import CONSIDER_FACILITY, FACILITY_INCLUSION_TYPES

SITE_COLUMNS = ["site_id", "site_name", "site_type", "latitude", "longitude"]
FACILITY_OPTION_COLUMNS = [
    "site_id",
    "inclusion_type",
    "initially_open",
    "initial_cost",
    "closing_cost",
    "other_cost_per_day",
]


@dataclass(frozen=True)
class GfaNoL2Inputs:
    """可直接并入案例数据包的两张表与转换说明。"""

    sites: pd.DataFrame
    facility_options: pd.DataFrame
    notes: tuple[str, ...] = ()

    def as_bundle_tables(self) -> dict[str, pd.DataFrame]:
        return {
            "sites": self.sites.copy(),
            "site_facility_options": self.facility_options.copy(),
        }


def _facility_rows(gfa_result: Any) -> list[Mapping[str, Any]]:
    if isinstance(gfa_result, Mapping):
        raw = gfa_result.get("facilities")
    else:
        raw = getattr(gfa_result, "facilities", None)
    if raw is None:
        raise ValueError("GFA 结果缺少 facilities 列表")
    rows: list[Mapping[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError(f"GFA facilities 元素必须是映射结构，实际为 {type(item).__name__}")
        rows.append(item)
    return rows


def gfa_result_to_no_l2_inputs(
    gfa_result: Any,
    *,
    existing_inclusion_type: str = CONSIDER_FACILITY,
    new_inclusion_type: str = CONSIDER_FACILITY,
    initial_cost: float = 0.0,
    closing_cost: float = 0.0,
    other_cost_per_day: float = 0.0,
) -> GfaNoL2Inputs:
    """把 GFA 选址结果转换为 NO-L2 的候选站点与选址属性输入。"""
    for name, value in (
        ("existing_inclusion_type", existing_inclusion_type),
        ("new_inclusion_type", new_inclusion_type),
    ):
        if value not in FACILITY_INCLUSION_TYPES:
            raise ValueError(f"{name} 非法：{value}")
    for name, value in (
        ("initial_cost", initial_cost),
        ("closing_cost", closing_cost),
        ("other_cost_per_day", other_cost_per_day),
    ):
        if float(value) < 0:
            raise ValueError(f"{name} 不能为负数")

    site_rows: list[dict[str, object]] = []
    option_rows: list[dict[str, object]] = []
    seen: set[str] = set()
    new_count = 0
    existing_count = 0
    for item in _facility_rows(gfa_result):
        site_id = str(item.get("facility_id") or "").strip()
        if not site_id:
            raise ValueError("GFA facilities 存在缺少 facility_id 的记录")
        if site_id in seen:
            continue
        seen.add(site_id)
        is_existing = bool(item.get("is_existing", False))
        if is_existing:
            existing_count += 1
        else:
            new_count += 1
            site_rows.append(
                {
                    "site_id": site_id,
                    "site_name": str(item.get("label_zh") or site_id),
                    "site_type": "DC",
                    "latitude": float(item["latitude"]),
                    "longitude": float(item["longitude"]),
                }
            )
        option_rows.append(
            {
                "site_id": site_id,
                "inclusion_type": existing_inclusion_type if is_existing else new_inclusion_type,
                "initially_open": is_existing,
                "initial_cost": float(initial_cost),
                "closing_cost": float(closing_cost),
                "other_cost_per_day": float(other_cost_per_day),
            }
        )

    notes = (
        f"GFA → NO-L2：现状仓 {existing_count} 个按 initially_open=True 登记，"
        f"新增候选站点 {new_count} 个按 initially_open=False 登记；"
        "全部设施的纳入类型默认为 CONSIDER，由 NO-L2 决定最终开闭。",
        "新增候选站点还需在 transport_lanes 中补齐与需求站点之间的车道，"
        "本辅助函数不生成车道（避免臆造距离与费率）。",
    )
    return GfaNoL2Inputs(
        sites=pd.DataFrame(site_rows, columns=SITE_COLUMNS),
        facility_options=pd.DataFrame(option_rows, columns=FACILITY_OPTION_COLUMNS),
        notes=notes,
    )


def apply_gfa_inputs_to_bundle(
    bundle_tables: dict[str, pd.DataFrame],
    inputs: GfaNoL2Inputs,
) -> dict[str, pd.DataFrame]:
    """把转换结果并入既有表字典：新增站点追加、选址属性按 site_id 去重合并。

    已存在的 ``site_facility_options`` 行不会被覆盖（避免静默改写用户已登记的口径）；
    如需替换，请先自行删除对应行。
    """
    merged = {name: frame.copy() for name, frame in bundle_tables.items()}

    sites = merged.get("sites")
    if sites is None:
        merged["sites"] = inputs.sites.copy()
    elif not inputs.sites.empty:
        known = set(sites["site_id"].astype(str)) if "site_id" in sites.columns else set()
        addition = inputs.sites[~inputs.sites["site_id"].astype(str).isin(known)]
        if not addition.empty:
            merged["sites"] = pd.concat([sites, addition], ignore_index=True)

    options = merged.get("site_facility_options")
    if options is None or options.empty:
        merged["site_facility_options"] = inputs.facility_options.copy()
    elif not inputs.facility_options.empty:
        known = set(options["site_id"].astype(str))
        addition = inputs.facility_options[
            ~inputs.facility_options["site_id"].astype(str).isin(known)
        ]
        if not addition.empty:
            merged["site_facility_options"] = pd.concat([options, addition], ignore_index=True)
    return merged
