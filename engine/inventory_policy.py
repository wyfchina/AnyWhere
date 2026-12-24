"""库存策略继承解析（P3.2 Slice C3-2）。

把「独立配置 / 站点默认 / 全局默认 / 情景运行级兜底 / 运行请求全局设置 / 既有 16 表基础行」
按优先级解析为每个（站点, 产品）组合最终生效的策略参数、取值级别与来源标记。

设计约束（差异方案 ``docs/p3-inventory-policy-diff-plan.md`` v4）：

- **纯计算模块**：不访问数据库、不依赖 DES 编译结果，便于单测、试算与运行快照复用；
- **优先级**（Q16 / INV-01）：独立配置 > 站点默认 > 全局默认 > 情景运行级兜底；运行请求里的
  全局设置（工作台下拉）只在「情景未存兜底」时作为最后一级生效，**永不覆盖独立项**（Q1）；
- **新增默认值默认关闭**（Q2）：未显式启用的全局 / 站点默认不参与解析，旧案例结果不变；
- 再订货点 / 目标上限为空表示沿用既有 16 表基础行的 ``safety_stock_s`` / ``target_max_S``；
  本模块不读取基础行数值（由引擎绑定阶段补齐），因此用 ``None`` + 级别 ``base_row`` 表达；
- 独立批量为空表示推导值（来源 ``derived``），且**仅 (R,Q) 适用**（Q3）；
- 情景运行级兜底**不会**为「没有基础行的组合」凭空创建补货策略（保持旧行为）；
  显式启用的全局 / 站点默认才会激活无基础行组合（Q2 的「没有显式设置默认时，无行组合仍然不主动补货」）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from engine import schema_registry as registry

#: 取值级别（优先级从高到低）
LEVEL_INDEPENDENT = "independent"
LEVEL_SITE_DEFAULT = "site_default"
LEVEL_GLOBAL_DEFAULT = "global_default"
LEVEL_RUN_FALLBACK = "run_fallback"
LEVEL_RUN_CONFIG = "run_config"
LEVEL_BASE_ROW = "base_row"

POLICY_LEVELS: tuple[str, ...] = (
    LEVEL_INDEPENDENT,
    LEVEL_SITE_DEFAULT,
    LEVEL_GLOBAL_DEFAULT,
    LEVEL_RUN_FALLBACK,
    LEVEL_RUN_CONFIG,
    LEVEL_BASE_ROW,
)

#: 参与继承解析的字段（与 4 张配置表的列名一致）
RESOLVED_FIELDS: tuple[str, ...] = (
    "policy_type",
    "review_mode",
    "review_period_days",
    "reorder_point",
    "order_up_to_S",
    "order_qty",
    "dos_target_days",
    "dos_rop_days",
    "safety_stock",
    "min_stock_floor",
)

#: 扩展行按字段提供的来源标记列（其余字段回落到行级 ``source`` / ``user_entered``）
_EXTENSION_SOURCE_COLUMNS: dict[str, str] = {
    "policy_type": "policy_source",
    "reorder_point": "reorder_point_source",
    "safety_stock": "safety_stock_source",
    "order_qty": "order_qty_source",
}

TEMPLATE_SOURCE = "template"
RUN_CONFIG_SOURCE = registry.INHERITED_POLICY_SOURCE
USER_ENTERED_SOURCE = "user_entered"

_MAX_NOTES = 50


def _is_missing(value: Any) -> bool:
    """空值判定：None / NaN / 空串一律视为未填写。"""
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _as_records(rows: Any) -> list[dict[str, Any]]:
    """把 DataFrame / 映射序列统一成 ``list[dict]``（不引入 pandas 依赖）。"""
    if rows is None:
        return []
    if isinstance(rows, Mapping):
        return [dict(rows)]
    to_dict = getattr(rows, "to_dict", None)
    if callable(to_dict) and not isinstance(rows, (list, tuple)):
        try:
            return [dict(r) for r in to_dict("records")]
        except TypeError:  # pragma: no cover - 非 DataFrame 形态
            pass
    return [dict(r) for r in rows]


def _to_float(value: Any) -> float | None:
    if _is_missing(value):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(out) or math.isinf(out):
        return None
    return out


def _to_int(value: Any) -> int | None:
    num = _to_float(value)
    if num is None:
        return None
    return int(round(num))


def _to_str(value: Any) -> str | None:
    if _is_missing(value):
        return None
    return str(value).strip()


@dataclass(frozen=True)
class RunLevelDefaults:
    """运行请求里的全局设置（工作台策略下拉 / 盘点周期 / DOS 天数），作为最后一级兜底。"""

    policy_type: str = "ss"
    review_mode: str = "continuous"
    review_period_days: int = 0
    dos_target_days: float = 14.0
    dos_rop_days: float = 7.0

    @classmethod
    def from_des_config(cls, config: Any) -> RunLevelDefaults:
        """从 ``DesConfig`` 读取运行级设置（不 import DES 契约，保持本模块零依赖）。"""
        period = _to_int(getattr(config, "review_period_days", 0)) or 0
        return cls(
            policy_type=str(getattr(config, "replenishment_policy", "ss") or "ss"),
            review_mode="periodic" if period > 0 else "continuous",
            review_period_days=max(0, period),
            dos_target_days=_to_float(getattr(config, "dos_target_days", 14.0)) or 14.0,
            dos_rop_days=_to_float(getattr(config, "dos_rop_days", 7.0)) or 7.0,
        )


@dataclass(frozen=True)
class PairPolicy:
    """单个（站点, 产品）组合最终生效的策略参数与来源。"""

    facility_id: str
    sku_id: str
    policy_type: str
    review_mode: str
    review_period_days: int
    reorder_point: float | None
    order_up_to_S: float | None
    order_qty: float | None
    dos_target_days: float
    dos_rop_days: float
    safety_stock: float
    active: bool
    has_base_row: bool
    activated_by_default: bool
    explicit_review: bool
    configured: bool
    #: 显式最低库存保底（仅在「缺少需求依据」即 DOS 零需求时生效；0 表示未配置）
    min_stock_floor: float = 0.0
    field_levels: dict[str, str] = field(default_factory=dict)
    value_sources: dict[str, str] = field(default_factory=dict)
    template_code: str = ""
    template_version: int | None = None
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """运行快照用的可 JSON 序列化视图。"""
        return {
            "facility_id": self.facility_id,
            "sku_id": self.sku_id,
            "policy_type": self.policy_type,
            "review_mode": self.review_mode,
            "review_period_days": self.review_period_days,
            "reorder_point": self.reorder_point,
            "order_up_to_S": self.order_up_to_S,
            "order_qty": self.order_qty,
            "dos_target_days": self.dos_target_days,
            "dos_rop_days": self.dos_rop_days,
            "safety_stock": self.safety_stock,
            "min_stock_floor": self.min_stock_floor,
            "active": self.active,
            "has_base_row": self.has_base_row,
            "activated_by_default": self.activated_by_default,
            "explicit_review": self.explicit_review,
            "configured": self.configured,
            "field_levels": dict(self.field_levels),
            "value_sources": dict(self.value_sources),
            "template_code": self.template_code,
            "template_version": self.template_version,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class PolicyPlan:
    """一次运行（或一次试算）解析完成的库存策略计划。"""

    pairs: dict[tuple[str, str], PairPolicy]
    counts: dict[str, int]
    template_versions: dict[str, int]
    defaults_enabled: dict[str, Any]
    run_fallback_enabled: bool
    notes: tuple[str, ...] = ()

    def to_snapshot(self) -> dict[str, Any]:
        """写入 ``run_policy_snapshots`` 的快照（只含生效或有配置的组合，避免快照膨胀）。"""
        return {
            "schema": "p3c3-policy-plan/1",
            "counts": dict(self.counts),
            "template_versions": dict(self.template_versions),
            "defaults_enabled": self.defaults_enabled,
            "run_fallback_enabled": self.run_fallback_enabled,
            "notes": list(self.notes),
            "pairs": [
                p.to_dict()
                for p in sorted(self.pairs.values(), key=lambda x: (x.facility_id, x.sku_id))
                if p.active or p.configured
            ],
        }


class PolicyResolver:
    """按优先级解析库存策略继承关系（无状态查询，可重复调用）。"""

    def __init__(
        self,
        *,
        extensions: Any = None,
        assignments: Any = None,
        templates: Any = None,
        floors: Any = None,
        run_defaults: RunLevelDefaults | None = None,
    ) -> None:
        self._run_defaults = run_defaults or RunLevelDefaults()
        self._extensions: dict[tuple[str, str], dict[str, Any]] = {}
        for row in _as_records(extensions):
            key = (_to_str(row.get("facility_id")) or "", _to_str(row.get("sku_id")) or "")
            if key[0] and key[1]:
                self._extensions[key] = row

        self._assignments: dict[tuple[str, str], dict[str, Any]] = {}
        for row in _as_records(assignments):
            scope = _to_str(row.get("scope")) or ""
            if scope not in registry.INVENTORY_ASSIGNMENT_SCOPES:
                continue
            if not bool(row.get("enabled")):
                continue
            self._assignments[(scope, _to_str(row.get("facility_id")) or "")] = row

        self._templates: dict[tuple[str, int], dict[str, Any]] = {}
        self._template_current: dict[str, int] = {}
        for row in _as_records(templates):
            code = _to_str(row.get("template_code")) or ""
            version = _to_int(row.get("version"))
            if not code or version is None:
                continue
            self._templates[(code, version)] = row
            if bool(row.get("is_current")):
                self._template_current[code] = version

        self._floors: dict[tuple[str, str], dict[str, Any]] = {}
        for row in _as_records(floors):
            key = (_to_str(row.get("facility_id")) or "", _to_str(row.get("sku_id")) or "")
            if key[0] and key[1]:
                self._floors[key] = row

        self._used_templates: set[tuple[str, int]] = set()
        self._notes: list[str] = []

    # ------------------------------------------------------------------ 内部
    def _note(self, text: str) -> None:
        if text not in self._notes and len(self._notes) < _MAX_NOTES:
            self._notes.append(text)

    def _template_for(self, code: str, version: Any) -> dict[str, Any] | None:
        ver = _to_int(version)
        if ver is None:
            ver = self._template_current.get(code)
        if ver is None:
            self._note(f"模板 {code} 未找到可用版本，已忽略该模板引用")
            return None
        tpl = self._templates.get((code, ver))
        if tpl is None:
            self._note(f"模板 {code}@{ver} 不存在，已忽略该模板引用")
            return None
        self._used_templates.add((code, ver))
        return tpl

    def _level_values(
        self,
        row: Mapping[str, Any],
        level: str,
        *,
        is_extension: bool,
    ) -> dict[str, tuple[Any, str, str]]:
        """返回该级提供的 ``field -> (值, 级别, 来源)``（模板值在下、行内值覆盖模板）。"""
        out: dict[str, tuple[Any, str, str]] = {}
        code = _to_str(row.get("template_code")) or ""
        if code:
            tpl = self._template_for(code, row.get("template_version"))
            if tpl is not None:
                for fname in RESOLVED_FIELDS:
                    val = tpl.get(fname)
                    if not _is_missing(val):
                        out[fname] = (val, level, TEMPLATE_SOURCE)
        row_source = _to_str(row.get("source")) or USER_ENTERED_SOURCE
        for fname in RESOLVED_FIELDS:
            val = row.get(fname)
            if _is_missing(val):
                continue
            if is_extension:
                src_col = _EXTENSION_SOURCE_COLUMNS.get(fname)
                src = (_to_str(row.get(src_col)) if src_col else None) or USER_ENTERED_SOURCE
            else:
                src = row_source
            out[fname] = (val, level, src)
        return out

    # ------------------------------------------------------------------ 对外
    @property
    def notes(self) -> tuple[str, ...]:
        return tuple(self._notes)

    @property
    def used_templates(self) -> set[tuple[str, int]]:
        return set(self._used_templates)

    @property
    def run_fallback_enabled(self) -> bool:
        """情景是否存有启用状态的运行级兜底（Q1「存进情景」）。"""
        return (LEVEL_RUN_FALLBACK, "") in self._assignments

    def defaults_enabled(self) -> dict[str, Any]:
        """当前启用的默认值作用域（供界面与快照如实展示）。"""
        return {
            "global_default": ("global_default", "") in self._assignments,
            "site_default": sorted(
                fac for (scope, fac) in self._assignments if scope == LEVEL_SITE_DEFAULT
            ),
            "run_fallback": ("run_fallback", "") in self._assignments,
        }

    def resolve_pair(self, facility_id: str, sku_id: str, *, has_base_row: bool) -> PairPolicy:
        """解析单个组合的最终生效参数（不读取基础行数值，R/S 为空表示沿用基础行）。"""
        key = (facility_id, sku_id)
        ext = self._extensions.get(key)
        levels: list[tuple[str, Mapping[str, Any], bool]] = []
        if ext is not None:
            levels.append((LEVEL_INDEPENDENT, ext, True))
        site_row = self._assignments.get((LEVEL_SITE_DEFAULT, facility_id))
        if site_row is not None:
            levels.append((LEVEL_SITE_DEFAULT, site_row, False))
        global_row = self._assignments.get((LEVEL_GLOBAL_DEFAULT, ""))
        if global_row is not None:
            levels.append((LEVEL_GLOBAL_DEFAULT, global_row, False))
        fallback_row = self._assignments.get((LEVEL_RUN_FALLBACK, ""))
        if fallback_row is not None:
            levels.append((LEVEL_RUN_FALLBACK, fallback_row, False))

        resolved: dict[str, tuple[Any, str, str]] = {}
        for level, row, is_ext in levels:
            for fname, triple in self._level_values(row, level, is_extension=is_ext).items():
                resolved.setdefault(fname, triple)

        rd = self._run_defaults
        for fname, val in (
            ("policy_type", rd.policy_type),
            ("review_mode", rd.review_mode),
            ("review_period_days", rd.review_period_days),
            ("dos_target_days", rd.dos_target_days),
            ("dos_rop_days", rd.dos_rop_days),
        ):
            resolved.setdefault(fname, (val, LEVEL_RUN_CONFIG, RUN_CONFIG_SOURCE))

        resolved.setdefault(
            "reorder_point", (None, LEVEL_BASE_ROW, registry.MIGRATED_REORDER_POINT_SOURCE)
        )
        resolved.setdefault(
            "order_up_to_S", (None, LEVEL_BASE_ROW, registry.MIGRATED_REORDER_POINT_SOURCE)
        )
        resolved.setdefault("order_qty", (None, LEVEL_BASE_ROW, registry.DERIVED_ORDER_QTY_SOURCE))
        resolved.setdefault(
            "safety_stock",
            (
                0.0,
                LEVEL_BASE_ROW,
                registry.MIGRATED_SAFETY_STOCK_SOURCE
                if has_base_row
                else registry.DERIVED_ORDER_QTY_SOURCE,
            ),
        )

        # 显式最低库存保底（③）：只能由用户显式录入，按（站点, 产品）独立配置；
        # 不参与「站点默认 / 全局默认 / 运行级兜底」继承，也**不会激活**无基础行组合（Q2 红线）。
        floor_row = self._floors.get(key)
        if floor_row is not None:
            floor_val = _to_float(floor_row.get("min_stock_floor"))
            if floor_val is not None:
                floor_src = _to_str(floor_row.get("source")) or USER_ENTERED_SOURCE
                resolved["min_stock_floor"] = (floor_val, LEVEL_INDEPENDENT, floor_src)
        resolved.setdefault("min_stock_floor", (0.0, LEVEL_BASE_ROW, registry.NO_FLOOR_SOURCE))

        field_levels = {f: resolved[f][1] for f in RESOLVED_FIELDS}
        value_sources = {f: resolved[f][2] for f in RESOLVED_FIELDS}
        pair_notes: list[str] = []

        policy_type = _to_str(resolved["policy_type"][0]) or rd.policy_type
        if policy_type not in registry.INVENTORY_POLICY_TYPES:
            pair_notes.append(f"未知策略类型 {policy_type}，已回退到运行级 {rd.policy_type}")
            policy_type = rd.policy_type
            field_levels["policy_type"] = LEVEL_RUN_CONFIG
            value_sources["policy_type"] = RUN_CONFIG_SOURCE

        review_mode = _to_str(resolved["review_mode"][0]) or "continuous"
        if review_mode not in registry.INVENTORY_REVIEW_MODES:
            pair_notes.append(f"未知检查方式 {review_mode}，已回退为连续检查")
            review_mode = "continuous"
        period = _to_int(resolved["review_period_days"][0]) or 0
        if review_mode == "continuous":
            if period > 0:
                pair_notes.append("检查方式为连续检查，已忽略所填盘点周期")
            period = 0
        elif period <= 0:
            pair_notes.append("周期检查缺少有效盘点周期，已降级为连续检查")
            review_mode = "continuous"
            period = 0

        reorder_point = _to_float(resolved["reorder_point"][0])
        if reorder_point is not None and reorder_point < 0.0:
            pair_notes.append("再订货点为负，已按 0 处理")
            reorder_point = 0.0
        order_up_to_S = _to_float(resolved["order_up_to_S"][0])
        if order_up_to_S is not None and order_up_to_S < 0.0:
            pair_notes.append("目标上限为负，已按 0 处理")
            order_up_to_S = 0.0
        order_qty = _to_float(resolved["order_qty"][0])
        if order_qty is not None and order_qty <= 0.0:
            pair_notes.append("独立批量非正，已按推导值处理")
            order_qty = None
            field_levels["order_qty"] = LEVEL_BASE_ROW
            value_sources["order_qty"] = registry.DERIVED_ORDER_QTY_SOURCE

        safety_stock = _to_float(resolved["safety_stock"][0]) or 0.0
        if safety_stock < 0.0:
            pair_notes.append("安全库存为负，已按 0 处理")
            safety_stock = 0.0

        min_stock_floor = _to_float(resolved["min_stock_floor"][0]) or 0.0
        if min_stock_floor < 0.0:
            pair_notes.append("最低库存保底为负，已按 0 处理")
            min_stock_floor = 0.0
            field_levels["min_stock_floor"] = LEVEL_BASE_ROW
            value_sources["min_stock_floor"] = registry.NO_FLOOR_SOURCE

        dos_target = _to_float(resolved["dos_target_days"][0]) or rd.dos_target_days
        dos_rop = _to_float(resolved["dos_rop_days"][0]) or rd.dos_rop_days

        has_explicit_independent = ext is not None and any(
            not _is_missing(ext.get(f))
            for f in ("policy_type", "review_mode", "review_period_days", "reorder_point", "order_qty")
        )
        if ext is not None and not has_explicit_independent:
            has_explicit_independent = (_to_float(ext.get("safety_stock")) or 0.0) > 0.0

        defaults_cover = global_row is not None or site_row is not None
        active = bool(has_base_row or has_explicit_independent or defaults_cover)
        activated_by_default = bool(active and not has_base_row and not has_explicit_independent)

        explicit_review = field_levels["review_mode"] != LEVEL_RUN_CONFIG
        configured = any(
            field_levels[f] in (LEVEL_INDEPENDENT, LEVEL_SITE_DEFAULT, LEVEL_GLOBAL_DEFAULT, LEVEL_RUN_FALLBACK)
            for f in RESOLVED_FIELDS
        )

        tpl_code = ""
        tpl_version: int | None = None
        for row in (ext, site_row, global_row, fallback_row):
            if row is None:
                continue
            code = _to_str(row.get("template_code")) or ""
            if code:
                tpl_code = code
                ver = _to_int(row.get("template_version"))
                tpl_version = ver if ver is not None else self._template_current.get(code)
                break

        return PairPolicy(
            facility_id=facility_id,
            sku_id=sku_id,
            policy_type=policy_type,
            review_mode=review_mode,
            review_period_days=period,
            reorder_point=reorder_point,
            order_up_to_S=order_up_to_S,
            order_qty=order_qty,
            dos_target_days=dos_target,
            dos_rop_days=dos_rop,
            safety_stock=safety_stock,
            min_stock_floor=min_stock_floor,
            active=active,
            has_base_row=bool(has_base_row),
            activated_by_default=activated_by_default,
            explicit_review=explicit_review,
            configured=configured,
            field_levels=field_levels,
            value_sources=value_sources,
            template_code=tpl_code,
            template_version=tpl_version,
            notes=tuple(pair_notes),
        )


def build_policy_plan(
    resolver: PolicyResolver,
    pairs: Iterable[tuple[str, str, bool]],
) -> PolicyPlan:
    """对给定组合集合（站点, 产品, 是否有基础行）生成完整策略计划与统计。

    统计口径（Q1 要求界面显示「N 个组合使用运行级兜底、M 个使用独立配置」）：
    ``counts`` 按**生效策略类型的取值级别**统计**生效组合**数量。
    """
    resolved: dict[tuple[str, str], PairPolicy] = {}
    counts: dict[str, int] = {lvl: 0 for lvl in POLICY_LEVELS}
    active_pairs = 0
    inactive_pairs = 0
    safety_stock_pairs = 0
    activated_by_default = 0
    independent_field_pairs = 0
    floor_pairs = 0

    for facility_id, sku_id, has_base_row in pairs:
        pol = resolver.resolve_pair(facility_id, sku_id, has_base_row=has_base_row)
        resolved[(facility_id, sku_id)] = pol
        if pol.min_stock_floor > 0.0:
            floor_pairs += 1
        if pol.active:
            active_pairs += 1
            counts[pol.field_levels.get("policy_type", LEVEL_BASE_ROW)] += 1
            if pol.safety_stock > 0.0:
                safety_stock_pairs += 1
            if pol.activated_by_default:
                activated_by_default += 1
            if any(v == LEVEL_INDEPENDENT for v in pol.field_levels.values()):
                independent_field_pairs += 1
        else:
            inactive_pairs += 1

    used = resolver.used_templates
    by_code: dict[str, set[int]] = {}
    for code, ver in used:
        by_code.setdefault(code, set()).add(ver)
    template_versions: dict[str, int] = {}
    for code, versions in by_code.items():
        if len(versions) == 1:
            template_versions[code] = next(iter(versions))
        else:
            for ver in sorted(versions):
                template_versions[f"{code}@{ver}"] = ver

    counts.update(
        {
            "active_pairs": active_pairs,
            "inactive_pairs": inactive_pairs,
            "safety_stock_pairs": safety_stock_pairs,
            "activated_by_default_pairs": activated_by_default,
            "independent_field_pairs": independent_field_pairs,
            "floor_pairs": floor_pairs,
        }
    )

    notes: list[str] = list(resolver.notes)
    for pol in resolved.values():
        for note in pol.notes:
            tag = f"{pol.facility_id}/{pol.sku_id}: {note}"
            if tag not in notes and len(notes) < _MAX_NOTES:
                notes.append(tag)

    return PolicyPlan(
        pairs=resolved,
        counts=counts,
        template_versions=template_versions,
        defaults_enabled=resolver.defaults_enabled(),
        run_fallback_enabled=resolver.run_fallback_enabled,
        notes=tuple(notes),
    )
