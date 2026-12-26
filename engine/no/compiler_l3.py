"""NO-L3 输入编译：在 NO-L0 之上串联 L1 / L2 编译，并装配全部 NO-L3 要素。

设计约束：

* **不改动既有编译器语义**：L0（``compile_no_model_input``）、L1（``attach_no_l1``）、
  L2（``attach_no_l2``）的行为与证据保持不变，本模块只做「装配 + 作用域展开 + 计划桶」。
* **唯一规则来源**：11 张 NO-L2/L3 表的字段、必填与枚举一律由 ``engine/schema_registry.py``
  与 P3.3 门禁负责；本模块只做**结构性** fail-closed（缺列、JSON 非法、期间无法映射、
  作用域无法展开），不重复定义业务规则。
* **作用域展开在编译期完成**：``no_tariffs`` 的 ``from_scope`` / ``to_scope``、
  ``no_piecewise_rates`` 的 ``scope_type=SITE``、``no_business_rules`` 的 ``site_ids``
  支持站点编码、``assets_constraints.group_name`` 站点组、``sites.city / region / country``
  位置编码与 ``*``；展开后模块只接收站点编码（与 ``scope_utils.resolve_scope`` 口径一致）。
* **不等长计划桶**：``no_planning_buckets`` 非空时，期间完全由桶决定（周/月混合），
  每期带真实天数 ``days``，由各模块按 ``capacity_scale`` 折算期间型能力与费用。
* **数据库接线**：可传入 ``no_tables``（门禁与仓储层已装载的 11 张表），
  或传 ``db_url_or_path`` + ``project_id`` + ``scenario_id`` 由本模块惰性装载
  （惰性导入，避免 ``engine/no`` 在模块级耦合存储层）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from engine.no.assumptions import refresh_unmodeled_assumptions
from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.compiler_l2 import attach_no_l2
from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    NoBusinessRule,
    NoCarbonFactor,
    NoModelInput,
    NoOutageWindow,
    NoPeriod,
    NoPiecewiseRate,
    NoPlanningBucket,
    NoRevenueRate,
    NoSafetyStockTarget,
    NoTariff,
)

#: 本模块负责装配的 8 张 NO-L3 规范表（顺序稳定）
L3_TABLE_NAMES: tuple[str, ...] = (
    "no_business_rules",
    "no_tariffs",
    "no_piecewise_rates",
    "no_revenue_rates",
    "no_safety_stock_targets",
    "no_outage_windows",
    "no_planning_buckets",
    "no_carbon_factors",
)

#: 站点位置作用域可用的 ``sites`` 列
_LOCATION_COLUMNS: tuple[str, ...] = ("city", "region", "country")


class _BundleView:
    """把基础案例包与 11 张 NO-L2/L3 规范表合并成一个 bundle-like 视图。

    既有编译器按「属性名 → 输入表」读取（``getattr(bundle, name, None)``），
    因此这里只需把 NO 规范表挂到同名属性上，缺失时回落到基础案例包。
    """

    def __init__(self, base: Any, extra: Mapping[str, Any]) -> None:
        self._base = base
        self._extra = dict(extra)

    def __getattr__(self, name: str) -> Any:
        if name in self._extra:
            return self._extra[name]
        base = self._base
        if isinstance(base, Mapping):
            return base.get(name)
        return getattr(base, name, None)


def compile_no_l3_model_input(
    bundle: Any,
    config: NoRunConfig,
    *,
    no_tables: Mapping[str, pd.DataFrame] | None = None,
    db_url_or_path: str | Path | None = None,
    project_id: str | None = None,
    scenario_id: str | None = None,
    period_id_map: dict[str, str] | None = None,
) -> NoModelInput:
    """编译装配完整 ``NoModelInput``（L0 + L1 + L2 + L3）。

    ``no_tables`` 与 ``db_url_or_path`` 只能二选一（同时给出显式失败）；
    两者都为空时按「11 张表全空」编译（等价于纯 L0/L1/L2 输入）。
    """
    tables = _resolve_tables(no_tables, db_url_or_path, project_id, scenario_id)
    view = _BundleView(bundle, tables)

    bucket_periods = _bucket_periods(tables.get("no_planning_buckets"), config)
    model_input = compile_no_model_input(view, config, periods=bucket_periods)
    model_input = attach_no_l1(model_input, view, period_id_map=period_id_map)
    model_input = attach_no_l2(model_input, view, period_id_map=period_id_map)

    labels = {period.label for period in model_input.periods}
    groups = _site_groups(tables.get("assets_constraints"))
    locations = _site_locations(view)
    node_ids = {node.site_id for node in model_input.nodes}

    def scope_sites(token: Any, owner: str) -> tuple[str, ...]:
        return _expand_scope(token, node_ids, groups, locations, owner)

    business_rules = _read_business_rules(
        tables.get("no_business_rules"), labels, period_id_map, scope_sites
    )
    tariffs = _read_tariffs(tables.get("no_tariffs"), labels, period_id_map, scope_sites)
    piecewise_rates = _read_piecewise_rates(
        tables.get("no_piecewise_rates"), labels, period_id_map, scope_sites
    )
    revenue_rates = _read_revenue_rates(tables.get("no_revenue_rates"), labels, period_id_map)
    safety_stock_targets = _read_safety_stock_targets(
        tables.get("no_safety_stock_targets"), labels, period_id_map
    )
    outage_windows = _read_outage_windows(tables.get("no_outage_windows"), labels, period_id_map)
    planning_buckets = _read_planning_buckets(tables.get("no_planning_buckets"))
    carbon_factors = _read_carbon_factors(tables.get("no_carbon_factors"))

    assumptions = list(model_input.assumptions)
    assumptions.append(
        "L3 编译：关税/分段费率/业务规则的站点作用域已在编译期展开为站点编码"
        "（来源：站点编码、assets_constraints.group_name 站点组、sites.city/region/country 与 *）。"
    )
    if planning_buckets:
        assumptions.append(
            f"计划桶：{len(planning_buckets)} 个不等长计划桶（"
            + "、".join(sorted({bucket.bucket_type for bucket in planning_buckets}))
            + f"），期间型能力与费用按 capacity_scale = 当期天数 / 基准期 {config.period_days} 天折算；"
            "库容与溢流仓容量等水平量不随期长缩放。"
        )
    if any(float(edge.min_throughput_qty) > 0 for edge in model_input.manufacturing_edges):
        assumptions.append(
            "最小产量下限：登记了 min_throughput_qty 的制造边每期产量只能是 0 或不小于下限"
            "（0-1 变量联动，联动上界 M = 全期毛需求 + 期初库存 + 下限）。"
        )

    assembled = replace(
        model_input,
        business_rules=tuple(business_rules),
        tariffs=tuple(tariffs),
        piecewise_rates=tuple(piecewise_rates),
        revenue_rates=tuple(revenue_rates),
        safety_stock_targets=tuple(safety_stock_targets),
        outage_windows=tuple(outage_windows),
        planning_buckets=tuple(planning_buckets),
        carbon_factors=tuple(carbon_factors),
        assumptions=tuple(assumptions),
    )
    # 3.0-2：按实际已登记的 L3 能力改写「未建模能力」假设行（未登记时逐字不动）
    return refresh_unmodeled_assumptions(assembled)


# ---------------------------------------------------------------- 表装载


def _resolve_tables(
    no_tables: Mapping[str, pd.DataFrame] | None,
    db_url_or_path: str | Path | None,
    project_id: str | None,
    scenario_id: str | None,
) -> dict[str, pd.DataFrame]:
    if no_tables is not None and db_url_or_path is not None:
        raise ValueError("no_tables 与 db_url_or_path 只能二选一（不能同时给出）")
    if db_url_or_path is not None:
        if not project_id or not scenario_id:
            raise ValueError("从数据库装载 11 张 NO 规范表时必须同时提供 project_id 与 scenario_id")
        from engine.storage.repository import (  # 惰性导入：避免 engine/no 在模块级耦合存储层
            NO_SCENARIO_TABLE_NAMES,
            load_no_scenario_tables,
        )

        loaded = load_no_scenario_tables(db_url_or_path, project_id, scenario_id)
        return {name: loaded[name] for name in NO_SCENARIO_TABLE_NAMES}
    source: Mapping[str, Any] = no_tables or {}
    resolved: dict[str, pd.DataFrame] = {}
    for name in (*L3_TABLE_NAMES, "site_facility_options", "assets_constraints", "facility_capacity_tiers"):
        raw = source.get(name)
        if raw is None:
            resolved[name] = pd.DataFrame()
        elif isinstance(raw, pd.DataFrame):
            resolved[name] = raw.copy()
        elif isinstance(raw, list):
            resolved[name] = pd.DataFrame(raw)
        else:
            raise ValueError(
                f"NO 规范表 {name} 必须是 DataFrame 或记录列表，实际为 {type(raw).__name__}"
            )
    return resolved


# ---------------------------------------------------------------- 通用解析


def _require_columns(frame: pd.DataFrame, table: str, columns: list[str]) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"NO 规范表 {table} 缺少必需列：{', '.join(missing)}")


def _records(frame: pd.DataFrame | None) -> list[dict[str, Any]]:
    if frame is None or frame.empty:
        return []
    return frame.to_dict(orient="records")


def _blank(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _text(value: Any) -> str:
    return "" if _blank(value) else str(value).strip()


def _optional_text(value: Any) -> str | None:
    text = _text(value)
    return text or None


def _float_or_none(value: Any, field: str) -> float | None:
    if _blank(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 不是数值：{value!r}") from exc


def _bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    text = _text(value).lower()
    if text in ("true", "1", "yes", "y", "t"):
        return True
    if text in ("false", "0", "no", "n", "f"):
        return False
    raise ValueError(f"{field} 不是布尔值：{value!r}")


def _json_list(value: Any, field: str) -> tuple[str, ...]:
    """解析 JSON 数组字段（注册表 ``dtype=json``，按 JSON 文本提交）。"""
    if _blank(value):
        return ()
    if isinstance(value, list | tuple):
        items = list(value)
    else:
        text = str(value).strip()
        if not text:
            return ()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field} 不是合法 JSON 数组：{text!r}") from exc
        if not isinstance(parsed, list):
            raise ValueError(f"{field} 必须是 JSON 数组：{text!r}")
        items = parsed
    return tuple(str(item).strip() for item in items if not _blank(item) and str(item).strip())


def _period_label(
    raw: Any, labels: set[str], period_id_map: dict[str, str] | None, owner: str
) -> str | None:
    text = _text(raw)
    if not text:
        return None
    if text in labels:
        return text
    if period_id_map and text in period_id_map:
        mapped = str(period_id_map[text])
        if mapped not in labels:
            raise ValueError(f"{owner} 的期间 {text} 映射到的标签 {mapped} 不在 NO 期间标签中")
        return mapped
    raise ValueError(f"{owner} 的期间 {text} 无法映射到 NO 期间标签（请传入 period_id_map）")


def _to_date(value: Any, field: str) -> date:
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 不是有效日期时间：{value!r}") from exc
    if pd.isna(stamp):
        raise ValueError(f"{field} 为空")
    return stamp.date()


# ---------------------------------------------------------------- 作用域展开


def _site_groups(frame: pd.DataFrame | None) -> dict[str, tuple[str, ...]]:
    """``assets_constraints`` 登记的站点组：``group_name → site_ids``。"""
    groups: dict[str, tuple[str, ...]] = {}
    for row in _records(frame):
        name = _text(row.get("group_name"))
        if not name:
            continue
        site_ids = _json_list(row.get("site_ids"), f"assets_constraints[{name}].site_ids")
        if name in groups and groups[name] != site_ids:
            raise ValueError(f"assets_constraints 存在同名但成员不同的站点组：{name}")
        groups[name] = site_ids
    return groups


def _site_locations(view: Any) -> dict[str, tuple[str, ...]]:
    """``sites`` 的位置编码索引：``city / region / country → site_ids``。"""
    raw = getattr(view, "sites", None)
    if raw is None:
        return {}
    frame = raw.copy() if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
    if frame.empty or "site_id" not in frame.columns:
        return {}
    locations: dict[str, set[str]] = {}
    for row in frame.to_dict(orient="records"):
        site_id = _text(row.get("site_id"))
        if not site_id:
            continue
        for column in _LOCATION_COLUMNS:
            if column not in frame.columns:
                continue
            token = _text(row.get(column))
            if token:
                locations.setdefault(token, set()).add(site_id)
    return {token: tuple(sorted(sites)) for token, sites in locations.items()}


def _expand_scope(
    token: Any,
    node_ids: set[str],
    groups: Mapping[str, tuple[str, ...]],
    locations: Mapping[str, tuple[str, ...]],
    owner: str,
) -> tuple[str, ...]:
    """把作用域解析为站点编码元组；``*`` 原样保留（由模块解析为全部站点）。"""
    text = _text(token)
    if not text:
        raise ValueError(f"{owner} 的作用域为空")
    if text == "*":
        return ("*",)
    if text in node_ids:
        return (text,)
    if text in groups:
        sites = tuple(site for site in groups[text] if site in node_ids)
        if not sites:
            raise ValueError(
                f"{owner} 的站点组 {text} 展开后没有任何站点在网络节点中"
                f"（组成员：{', '.join(groups[text]) or '无'}）"
            )
        return sites
    if text in locations:
        sites = tuple(site for site in locations[text] if site in node_ids)
        if not sites:
            raise ValueError(f"{owner} 的位置编码 {text} 展开后没有任何站点在网络节点中")
        return sites
    raise ValueError(
        f"{owner} 的作用域 {text} 无法解析为站点编码"
        "（支持站点编码、assets_constraints.group_name 站点组、sites.city/region/country 与 *）"
    )


# ---------------------------------------------------------------- 计划桶


def _bucket_rows(frame: pd.DataFrame | None) -> list[dict[str, Any]]:
    rows = _records(frame)
    if not rows:
        return []
    _require_columns(
        frame if frame is not None else pd.DataFrame(),
        "no_planning_buckets",
        ["bucket_id", "bucket_type", "start_date", "end_date", "sequence"],
    )
    return sorted(rows, key=lambda row: int(row["sequence"]))


def _read_planning_buckets(frame: pd.DataFrame | None) -> list[NoPlanningBucket]:
    buckets: list[NoPlanningBucket] = []
    for row in _bucket_rows(frame):
        bucket_id = _text(row.get("bucket_id"))
        start = _to_date(row.get("start_date"), f"no_planning_buckets[{bucket_id}].start_date")
        end = _to_date(row.get("end_date"), f"no_planning_buckets[{bucket_id}].end_date")
        buckets.append(
            NoPlanningBucket(
                bucket_id=bucket_id,
                bucket_type=_text(row.get("bucket_type")).upper(),
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                sequence=int(row["sequence"]),
                parent_bucket_id=_optional_text(row.get("parent_bucket_id")),
            )
        )
    return buckets


def _bucket_periods(frame: pd.DataFrame | None, config: NoRunConfig) -> tuple[NoPeriod, ...] | None:
    """把计划桶转成 IR 期间（``days`` 按真实天数，``capacity_scale`` 由模块按天数推导）。"""
    buckets = _read_planning_buckets(frame)
    if not buckets:
        return None
    periods: list[NoPeriod] = []
    for index, bucket in enumerate(buckets):
        start = date.fromisoformat(bucket.start_date)
        end = date.fromisoformat(bucket.end_date)
        days = (end - start).days + 1
        if days <= 0:
            raise ValueError(f"计划桶 {bucket.bucket_id} 的结束日期早于开始日期")
        periods.append(
            NoPeriod(
                index=index,
                label=bucket.bucket_id,
                start_date=bucket.start_date,
                end_date=bucket.end_date,
                days=days,
                bucket_type=bucket.bucket_type,
            )
        )
    if config.period_days <= 0:
        raise ValueError(f"NoRunConfig.period_days 必须为正数（实际 {config.period_days}）")
    return tuple(periods)


# ---------------------------------------------------------------- L3 各表


def _read_business_rules(
    frame: pd.DataFrame | None,
    labels: set[str],
    period_id_map: dict[str, str] | None,
    scope_sites: Any,
) -> list[NoBusinessRule]:
    rules: list[NoBusinessRule] = []
    for row in _records(frame):
        rule_id = _text(row.get("rule_id"))
        owner = f"no_business_rules[{rule_id}]"
        site_ids: list[str] = []
        for token in _json_list(row.get("site_ids"), f"{owner}.site_ids"):
            site_ids.extend(scope_sites(token, f"{owner}.site_ids"))
        rules.append(
            NoBusinessRule(
                rule_id=rule_id,
                rule_type=_text(row.get("rule_type")).upper(),
                enabled=_bool(row.get("enabled"), f"{owner}.enabled"),
                period_from=_period_label(row.get("period_from"), labels, period_id_map, owner),
                period_to=_period_label(row.get("period_to"), labels, period_id_map, owner),
                site_ids=tuple(dict.fromkeys(site_ids)),
                sku_ids=_json_list(row.get("sku_ids"), f"{owner}.sku_ids"),
                customer_ids=_json_list(row.get("customer_ids"), f"{owner}.customer_ids"),
                pool_id=_optional_text(row.get("pool_id")),
                min_qty=_float_or_none(row.get("min_qty"), f"{owner}.min_qty"),
                max_qty=_float_or_none(row.get("max_qty"), f"{owner}.max_qty"),
                min_share=_float_or_none(row.get("min_share"), f"{owner}.min_share"),
                max_share=_float_or_none(row.get("max_share"), f"{owner}.max_share"),
                max_value=_float_or_none(row.get("max_value"), f"{owner}.max_value"),
                cap_unit=_optional_text(row.get("cap_unit")),
                description=_text(row.get("description")),
            )
        )
    return rules


def _read_tariffs(
    frame: pd.DataFrame | None,
    labels: set[str],
    period_id_map: dict[str, str] | None,
    scope_sites: Any,
) -> list[NoTariff]:
    tariffs: list[NoTariff] = []
    for row in _records(frame):
        tariff_id = _text(row.get("tariff_id"))
        owner = f"no_tariffs[{tariff_id}]"
        base = NoTariff(
            tariff_id=tariff_id,
            from_scope=_text(row.get("from_scope")),
            to_scope=_text(row.get("to_scope")),
            sku_id=_optional_text(row.get("sku_id")),
            tariff_type=_text(row.get("tariff_type")).upper() or "COMPOUND",
            ad_valorem=float(_float_or_none(row.get("ad_valorem"), f"{owner}.ad_valorem") or 0.0),
            fixed_per_unit=float(
                _float_or_none(row.get("fixed_per_unit"), f"{owner}.fixed_per_unit") or 0.0
            ),
            tax_base=_text(row.get("tax_base")).upper() or "AUTO",
            period_from=_period_label(row.get("period_from"), labels, period_id_map, owner),
            period_to=_period_label(row.get("period_to"), labels, period_id_map, owner),
            description=_text(row.get("description")),
        )
        origins = scope_sites(base.from_scope, f"{owner}.from_scope")
        dests = scope_sites(base.to_scope, f"{owner}.to_scope")
        for origin in origins:
            for dest in dests:
                tariffs.append(replace(base, from_scope=origin, to_scope=dest))
    return tariffs


def _read_piecewise_rates(
    frame: pd.DataFrame | None,
    labels: set[str],
    period_id_map: dict[str, str] | None,
    scope_sites: Any,
) -> list[NoPiecewiseRate]:
    rates: list[NoPiecewiseRate] = []
    for row in _records(frame):
        rate_id = _text(row.get("rate_id"))
        owner = f"no_piecewise_rates[{rate_id}]"
        scope_type = _text(row.get("scope_type")).upper()
        scope_id = _text(row.get("scope_id"))
        base = NoPiecewiseRate(
            rate_id=rate_id,
            rate_kind=_text(row.get("rate_kind")).upper(),
            scope_type=scope_type,
            scope_id=scope_id,
            sku_id=_optional_text(row.get("sku_id")),
            period_from=_period_label(row.get("period_from"), labels, period_id_map, owner),
            period_to=_period_label(row.get("period_to"), labels, period_id_map, owner),
            tier_from=float(_float_or_none(row.get("tier_from"), f"{owner}.tier_from") or 0.0),
            tier_to=_float_or_none(row.get("tier_to"), f"{owner}.tier_to"),
            unit_rate=_float_or_none(row.get("unit_rate"), f"{owner}.unit_rate"),
            discount_rate=_float_or_none(row.get("discount_rate"), f"{owner}.discount_rate"),
            fixed_fee=float(_float_or_none(row.get("fixed_fee"), f"{owner}.fixed_fee") or 0.0),
            description=_text(row.get("description")),
        )
        if scope_type == "SITE":
            for site in scope_sites(scope_id, f"{owner}.scope_id"):
                rates.append(replace(base, scope_id=site))
        else:
            rates.append(base)
    return rates


def _read_revenue_rates(
    frame: pd.DataFrame | None, labels: set[str], period_id_map: dict[str, str] | None
) -> list[NoRevenueRate]:
    rates: list[NoRevenueRate] = []
    for row in _records(frame):
        rate_id = _text(row.get("rate_id"))
        owner = f"no_revenue_rates[{rate_id}]"
        price = _float_or_none(row.get("selling_price"), f"{owner}.selling_price")
        if price is None:
            raise ValueError(f"{owner}.selling_price 缺失")
        rates.append(
            NoRevenueRate(
                rate_id=rate_id,
                sku_id=_text(row.get("sku_id")),
                selling_price=price,
                customer_id=_optional_text(row.get("customer_id")),
                period_from=_period_label(row.get("period_from"), labels, period_id_map, owner),
                period_to=_period_label(row.get("period_to"), labels, period_id_map, owner),
                description=_text(row.get("description")),
            )
        )
    return rates


def _read_safety_stock_targets(
    frame: pd.DataFrame | None, labels: set[str], period_id_map: dict[str, str] | None
) -> list[NoSafetyStockTarget]:
    targets: list[NoSafetyStockTarget] = []
    for row in _records(frame):
        target_id = _text(row.get("target_id"))
        owner = f"no_safety_stock_targets[{target_id}]"
        min_qty = _float_or_none(row.get("min_qty"), f"{owner}.min_qty")
        if min_qty is None:
            raise ValueError(f"{owner}.min_qty 缺失")
        targets.append(
            NoSafetyStockTarget(
                target_id=target_id,
                site_id=_text(row.get("site_id")),
                sku_id=_text(row.get("sku_id")),
                min_qty=min_qty,
                penalty_per_unit=float(
                    _float_or_none(row.get("penalty_per_unit"), f"{owner}.penalty_per_unit") or 0.0
                ),
                period=_period_label(row.get("period"), labels, period_id_map, owner),
                description=_text(row.get("description")),
            )
        )
    return targets


def _read_outage_windows(
    frame: pd.DataFrame | None, labels: set[str], period_id_map: dict[str, str] | None
) -> list[NoOutageWindow]:
    windows: list[NoOutageWindow] = []
    for row in _records(frame):
        event_id = _text(row.get("event_id"))
        owner = f"no_outage_windows[{event_id}]"
        period_from = _period_label(row.get("period_from"), labels, period_id_map, owner)
        period_to = _period_label(row.get("period_to"), labels, period_id_map, owner)
        if period_from is None or period_to is None:
            raise ValueError(f"{owner} 的 period_from / period_to 为必填")
        windows.append(
            NoOutageWindow(
                event_id=event_id,
                target_type=_text(row.get("target_type")).upper(),
                target_id=_text(row.get("target_id")),
                period_from=period_from,
                period_to=period_to,
                capacity_factor=float(
                    _float_or_none(row.get("capacity_factor"), f"{owner}.capacity_factor") or 0.0
                ),
                reason=_text(row.get("reason")),
            )
        )
    return windows


def _read_carbon_factors(frame: pd.DataFrame | None) -> list[NoCarbonFactor]:
    factors: list[NoCarbonFactor] = []
    for row in _records(frame):
        factor_id = _text(row.get("factor_id"))
        owner = f"no_carbon_factors[{factor_id}]"
        factors.append(
            NoCarbonFactor(
                factor_id=factor_id,
                lane_id=_text(row.get("lane_id")),
                sku_id=_optional_text(row.get("sku_id")),
                kg_co2e_per_unit=float(
                    _float_or_none(row.get("kg_co2e_per_unit"), f"{owner}.kg_co2e_per_unit") or 0.0
                ),
                kg_co2e_per_unit_km=float(
                    _float_or_none(
                        row.get("kg_co2e_per_unit_km"), f"{owner}.kg_co2e_per_unit_km"
                    )
                    or 0.0
                ),
                distance_km=_float_or_none(row.get("distance_km"), f"{owner}.distance_km"),
                description=_text(row.get("description")),
            )
        )
    return factors
