"""Phase 4 / 4.2-2：NO → DES 显式桥接（纯计划构建，零 DB 访问、零求解）。

把 NO 已解方案的**设施开闭决策**（NO 结果表 ``operating_sites`` / ``site_state`` +
输入 ``site_facility_options``）翻译成显式 DES overlay，并在 DES 编译前按 overlay
过滤站点与关联映射；任何口径缺口一律显式 ``fail-closed``，绝不静默放行：

* **未开 / EXCLUDE 站点一律剔除**（不像 ``compile_case_to_des_network`` 那样全量纳入站点），
  每个站点的取舍决定（``OPEN`` / ``CLOSED`` + 原因码 + 逐期状态证据）都在 overlay 中留痕；
* **跨期开闭不一**（同一站点某些期 ``Open``、某些期 ``Closed``）→ ``NO_SITE_STATE_MIXED``：
  DES 为单期仿真，无法表达跨期开闭，拒绝静默按任一口径编译；
* **与 ``site_facility_options.inclusion_type`` 冲突**（``EXCLUDE`` 却在 NO 解里开启 /
  ``INCLUDE`` 却在 NO 解里关闭）→ ``NO_SITE_STATE_CONFLICT``；
* **绝不自动生成车道或臆造运价**：过滤后仍被引用的「分发边 / 采购边 / 寻源规则 / 分销目录」
  若缺已登记 ``transport_lanes`` 行 → ``DES_LANE_MISSING``（附待补站点对清单）；
* **不连通 / 不可达需求** → ``DES_DEMAND_UNREACHABLE``（BOM 感知的寻源可达性）或
  ``DES_NETWORK_DISCONNECTED``（剔除后变成孤岛的站点）。

本模块不读写工程库、不触发路由或求解；调用方（headless worker / 路由）自行装载 bundle。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

#: overlay 结构版本（写入 ``des_overlay.json`` 与结果摘要，便于审计对齐）
DES_OVERLAY_VERSION = "4.2-2.1"

#: NO 开闭状态规范化取值
STATE_OPEN = "Open"
STATE_CLOSED = "Closed"

#: 站点取舍决定
DECISION_OPEN = "OPEN"
DECISION_CLOSED = "CLOSED"

#: 站点取舍原因码
REASON_NO_STATE_ALL_OPEN = "NO_STATE_ALL_OPEN"
REASON_NO_STATE_ALL_CLOSED = "NO_STATE_ALL_CLOSED"
REASON_NO_STATE_ABSENT = "NO_STATE_ABSENT_ALWAYS_OPEN"
REASON_EXCLUDE_OPTION = "EXCLUDE_INCLUSION_TYPE"

#: fail-closed 错误码
ERR_NO_RESULT_TABLES_MISSING = "NO_RESULT_TABLES_MISSING"
ERR_NO_SITE_STATE_INVALID = "NO_SITE_STATE_INVALID"
ERR_NO_SITE_STATE_MIXED = "NO_SITE_STATE_MIXED"
ERR_NO_SITE_STATE_CONFLICT = "NO_SITE_STATE_CONFLICT"
ERR_DES_OVERLAY_EMPTY = "DES_OVERLAY_NO_SITE_LEFT"
ERR_DES_COMPILE_FAILED = "DES_NETWORK_COMPILE_FAILED"
ERR_DES_LANE_MISSING = "DES_LANE_MISSING"
ERR_DES_DEMAND_UNREACHABLE = "DES_DEMAND_UNREACHABLE"
ERR_DES_NETWORK_DISCONNECTED = "DES_NETWORK_DISCONNECTED"

#: NO 结果表里可提供逐期开闭状态的表 → 状态列（按优先级取第一张非空表）
_NO_STATE_SOURCES: tuple[tuple[str, str], ...] = (
    ("operating_sites", "status"),
    ("site_state", "new_state"),
)

#: DES 编译器会读取、且以站点为主键 / 外键的表 → 用于过滤的站点列
#: （``sourcing_rules`` / ``events`` 需解析来源令牌，单独处理，不在此表）
DES_SITE_SCOPED_TABLES: dict[str, tuple[str, ...]] = {
    "sites": ("site_id",),
    "transport_lanes": ("origin_site_id", "dest_site_id"),
    "distribution_edges": ("origin_site_id", "dest_site_id"),
    "supply_edges": ("supplier_id", "factory_id"),
    "supplier_catalog": ("supplier_id",),
    "manufacturing_edges": ("factory_id",),
    "production_lines": ("factory_id",),
    "inventory_policies": ("facility_id",),
    "facility_expenses": ("facility_id",),
}

#: 行标识候选列（留痕用；缺省回退 ``row#<位置>``）
_ROW_ID_COLUMNS: tuple[str, ...] = ("lane_id", "edge_id", "rule_id", "line_id", "event_id", "site_id")

#: 纯分销场景下 ``supplier_catalog`` 由「供应商 × 工厂」全组合合成寻源，需逐一校验车道
_SUPPLIER_CATALOG_TABLE = "supplier_catalog"


class DesBridgeError(ValueError):
    """NO → DES 桥接的显式 fail-closed 错误（带稳定错误码与结构化明细）。"""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(f"ERROR[{error_code}]：{message}")
        self.error_code = error_code
        self.message = message
        self.detail = dict(detail or {})

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.error_code, "message": self.message, "detail": self.detail}


# ---------------------------------------------------------------------------
# 1. NO 结果表装载（只读 job 产物，零 DB）
# ---------------------------------------------------------------------------


def pool_iteration_dirname(iteration: int) -> str:
    """解池候选 iteration 的结果表子目录名（iter 1 复用 ``tables/`` 主目录）。"""
    return f"pool_iter_{int(iteration):02d}"


def load_no_result_tables(job_dir: str | Path, *, iteration: int | None = None) -> dict[str, pd.DataFrame]:
    """装载已解 NO job 的结果明细表（``iteration=None/1`` 取主结果，>1 取解池候选目录）。"""
    root = Path(job_dir)
    it = None if iteration is None else int(iteration)
    if it is None or it == 1:
        tables_dir = root / "tables"
    else:
        tables_dir = root / "tables" / pool_iteration_dirname(it)
    if not tables_dir.is_dir():
        raise DesBridgeError(
            ERR_NO_RESULT_TABLES_MISSING,
            f"NO 结果明细表目录不存在：{tables_dir}（iteration={iteration}）",
            detail={"job_dir": str(root), "iteration": iteration},
        )
    frames: dict[str, pd.DataFrame] = {}
    for csv_path in sorted(tables_dir.glob("*.csv")):
        try:
            frames[csv_path.stem] = pd.read_csv(csv_path, keep_default_na=True)
        except Exception as exc:  # noqa: BLE001 - 结果表损坏一律 fail-closed
            raise DesBridgeError(
                ERR_NO_RESULT_TABLES_MISSING,
                f"NO 结果明细表读取失败：{csv_path}（{exc}）",
                detail={"job_dir": str(root), "iteration": iteration},
            ) from exc
    if not frames:
        raise DesBridgeError(
            ERR_NO_RESULT_TABLES_MISSING,
            f"NO 结果明细表目录为空：{tables_dir}（任务可能未产出明细或未落盘解池候选表）",
            detail={"job_dir": str(root), "iteration": iteration},
        )
    return frames


# ---------------------------------------------------------------------------
# 2. Overlay 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DesOverlayDecision:
    """单个站点在 DES overlay 里的取舍决定（含证据）。"""

    site_id: str
    site_type: str
    decision: str
    reason_code: str
    reason_zh: str
    states: tuple[tuple[str, str], ...] = ()
    inclusion_type: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "site_id": self.site_id,
            "site_type": self.site_type,
            "decision": self.decision,
            "reason_code": self.reason_code,
            "reason_zh": self.reason_zh,
            "states": {str(period): str(state) for period, state in self.states},
            "inclusion_type": self.inclusion_type,
        }


@dataclass(frozen=True)
class DesOverlay:
    """显式 DES overlay：站点开闭决定 + 证据来源 + 口径说明。"""

    iteration: int | None
    state_source: str
    decisions: tuple[DesOverlayDecision, ...]
    notes: tuple[str, ...] = ()

    @property
    def included_site_ids(self) -> tuple[str, ...]:
        return tuple(d.site_id for d in self.decisions if d.decision == DECISION_OPEN)

    @property
    def excluded_site_ids(self) -> tuple[str, ...]:
        return tuple(d.site_id for d in self.decisions if d.decision == DECISION_CLOSED)

    def decision_map(self) -> dict[str, DesOverlayDecision]:
        return {d.site_id: d for d in self.decisions}

    def as_dict(self) -> dict[str, Any]:
        return {
            "overlay_version": DES_OVERLAY_VERSION,
            "iteration": self.iteration,
            "state_source": self.state_source,
            "included_site_ids": list(self.included_site_ids),
            "excluded_site_ids": list(self.excluded_site_ids),
            "decisions": [d.as_dict() for d in self.decisions],
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# 3. Overlay 构建（NO 开闭决策 + site_facility_options → 站点取舍）
# ---------------------------------------------------------------------------


def _normalize_state(raw: Any) -> str | None:
    text = str(raw).strip().lower()
    if text in {"open", "opened"}:
        return STATE_OPEN
    if text in {"closed", "close"}:
        return STATE_CLOSED
    return None


def _options_inclusion_map(site_facility_options: pd.DataFrame | None) -> dict[str, str]:
    if not isinstance(site_facility_options, pd.DataFrame) or site_facility_options.empty:
        return {}
    if "site_id" not in site_facility_options.columns:
        return {}
    if "inclusion_type" not in site_facility_options.columns:
        return {str(sid): "" for sid in site_facility_options["site_id"].astype(str)}
    return {
        str(row["site_id"]): str(row.get("inclusion_type") or "").strip().upper()
        for _, row in site_facility_options.iterrows()
    }


def _states_from_no_tables(
    no_result_tables: Mapping[str, pd.DataFrame] | None,
) -> tuple[str, dict[str, dict[str, str]]]:
    """抽取逐期开闭状态：返回 ``(state_source, {site_id: {period: state}})``。"""
    if not no_result_tables:
        return "none", {}
    for table_name, column in _NO_STATE_SOURCES:
        frame = no_result_tables.get(table_name)
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        if "site_id" not in frame.columns or column not in frame.columns:
            continue
        period_col = "period" if "period" in frame.columns else None
        states: dict[str, dict[str, str]] = {}
        for idx, row in frame.iterrows():
            site_id = str(row["site_id"])
            raw = row[column]
            normalized = _normalize_state(raw)
            if normalized is None:
                raise DesBridgeError(
                    ERR_NO_SITE_STATE_INVALID,
                    f"NO 结果表 {table_name}.{column} 出现无法识别的开闭状态：{raw!r}（site_id={site_id}）",
                    detail={
                        "table": table_name,
                        "column": column,
                        "site_id": site_id,
                        "value": str(raw),
                        "row_index": int(idx) if isinstance(idx, (int,)) else str(idx),
                    },
                )
            period = str(row[period_col]) if period_col is not None else f"p{len(states.get(site_id, {}))}"
            bucket = states.setdefault(site_id, {})
            if period in bucket and bucket[period] != normalized:
                raise DesBridgeError(
                    ERR_NO_SITE_STATE_INVALID,
                    f"NO 结果表 {table_name} 中站点 {site_id} 在期次 {period} 出现互相矛盾的开闭状态",
                    detail={"table": table_name, "site_id": site_id, "period": period},
                )
            bucket[period] = normalized
        if states:
            return table_name, states
    return "none", {}


def build_des_overlay(
    sites: pd.DataFrame,
    *,
    site_facility_options: pd.DataFrame | None = None,
    no_result_tables: Mapping[str, pd.DataFrame] | None = None,
    iteration: int | None = None,
) -> DesOverlay:
    """把 NO 开闭决策翻译成显式 DES overlay（确定性、纯函数）。

    判定规则（逐站点，按序命中）：

    1. ``site_facility_options.inclusion_type == EXCLUDE`` → ``CLOSED``（若 NO 解表却标 Open → 冲突 fail-closed）；
    2. NO 结果表无该站点逐期状态（无 L2/L3 开闭模块或站点未登记选址属性）→ 视为常开
       （``NO_STATE_ABSENT_ALWAYS_OPEN``；``INCLUDE`` 同样常开）；
    3. 全期 ``Open`` → ``OPEN``；全期 ``Closed`` → ``CLOSED``（``INCLUDE`` 却 Closed → 冲突 fail-closed）；
    4. 跨期开闭不一 → ``NO_SITE_STATE_MIXED``（DES 单期仿真无法表达，解释权交回用户，不静默择一）。
    """
    if not isinstance(sites, pd.DataFrame) or "site_id" not in sites.columns:
        raise DesBridgeError(ERR_DES_OVERLAY_EMPTY, "输入缺少 sites 表或 site_id 列，无法构建 DES overlay")
    state_source, states_by_site = _states_from_no_tables(no_result_tables)
    options = _options_inclusion_map(site_facility_options)

    decisions: list[DesOverlayDecision] = []
    for _, row in sites.iterrows():
        site_id = str(row["site_id"])
        site_type = str(row.get("site_type") or "")
        inclusion = options.get(site_id, "")
        states_map = states_by_site.get(site_id) or {}
        states = tuple(sorted(states_map.items(), key=lambda item: item[0]))
        values = set(states_map.values())

        if inclusion == "EXCLUDE":
            if STATE_OPEN in values:
                raise DesBridgeError(
                    ERR_NO_SITE_STATE_CONFLICT,
                    f"站点 {site_id} 在 site_facility_options 标为 EXCLUDE，但 NO 解表标记为 Open，口径冲突",
                    detail={"site_id": site_id, "inclusion_type": inclusion, "states": dict(states)},
                )
            decisions.append(
                DesOverlayDecision(
                    site_id=site_id,
                    site_type=site_type,
                    decision=DECISION_CLOSED,
                    reason_code=REASON_EXCLUDE_OPTION,
                    reason_zh="site_facility_options 三态为 EXCLUDE：一律剔除，不进入 DES 网络",
                    states=states,
                    inclusion_type=inclusion,
                )
            )
            continue

        if not values:
            decisions.append(
                DesOverlayDecision(
                    site_id=site_id,
                    site_type=site_type,
                    decision=DECISION_OPEN,
                    reason_code=REASON_NO_STATE_ABSENT,
                    reason_zh="NO 解未对该站点建立开闭变量（无 facility_open_close 模块或未登记选址属性），按常开纳入",
                    states=states,
                    inclusion_type=inclusion,
                )
            )
            continue

        if values == {STATE_OPEN}:
            decisions.append(
                DesOverlayDecision(
                    site_id=site_id,
                    site_type=site_type,
                    decision=DECISION_OPEN,
                    reason_code=REASON_NO_STATE_ALL_OPEN,
                    reason_zh="NO 解全期 Open：纳入 DES 网络",
                    states=states,
                    inclusion_type=inclusion,
                )
            )
            continue

        if values == {STATE_CLOSED}:
            if inclusion == "INCLUDE":
                raise DesBridgeError(
                    ERR_NO_SITE_STATE_CONFLICT,
                    f"站点 {site_id} 在 site_facility_options 标为 INCLUDE，但 NO 解表全期 Closed，口径冲突",
                    detail={"site_id": site_id, "inclusion_type": inclusion, "states": dict(states)},
                )
            decisions.append(
                DesOverlayDecision(
                    site_id=site_id,
                    site_type=site_type,
                    decision=DECISION_CLOSED,
                    reason_code=REASON_NO_STATE_ALL_CLOSED,
                    reason_zh="NO 解全期 Closed：剔除，不进入 DES 网络",
                    states=states,
                    inclusion_type=inclusion,
                )
            )
            continue

        raise DesBridgeError(
            ERR_NO_SITE_STATE_MIXED,
            (
                f"站点 {site_id} 在 NO 解中跨期开闭不一（{dict(states)}）：DES 为单期仿真，无法表达跨期开闭，"
                "拒绝静默择一；请对齐口径（如调整选址属性 / 期数）后重试"
            ),
            detail={"site_id": site_id, "states": dict(states), "iteration": iteration},
        )

    notes: list[str] = []
    if state_source == "none":
        notes.append(
            "NO 结果未提供 operating_sites / site_state 明细（L0/L1 无开闭模块）："
            "overlay 仅按 site_facility_options.inclusion_type 剔除 EXCLUDE 站点，其余站点按常开纳入"
        )
    else:
        notes.append(f"站点开闭决策来源：NO 结果表 {state_source}")
    excluded = [d.site_id for d in decisions if d.decision == DECISION_CLOSED]
    if excluded:
        notes.append(f"按 NO 开闭决策 / EXCLUDE 剔除站点 {len(excluded)} 个：{excluded}")
    return DesOverlay(
        iteration=None if iteration is None else int(iteration),
        state_source=state_source,
        decisions=tuple(decisions),
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# 4. 过滤视图（覆盖视图：不改动底层 bundle，只替换站点相关帧）
# ---------------------------------------------------------------------------


class OverlayBundleView:
    """只读覆盖视图：``overrides`` 里的帧优先，其余属性透传底层 bundle / 视图。"""

    def __init__(self, base: Any, overrides: Mapping[str, Any]) -> None:
        object.__setattr__(self, "_base", base)
        object.__setattr__(self, "_overrides", dict(overrides))

    def __getattr__(self, name: str) -> Any:
        overrides = object.__getattribute__(self, "_overrides")
        if name in overrides:
            return overrides[name]
        return getattr(object.__getattribute__(self, "_base"), name)


def _row_labels(frame: pd.DataFrame, table: str) -> list[str]:
    if table in DES_SITE_SCOPED_TABLES and len(DES_SITE_SCOPED_TABLES[table]) > 1:
        cols = list(DES_SITE_SCOPED_TABLES[table])
        if all(col in frame.columns for col in cols):
            return ["|".join(str(row[col]) for col in cols) for _, row in frame.iterrows()]
    for col in _ROW_ID_COLUMNS:
        if col in frame.columns:
            return [str(value) for value in frame[col].tolist()]
    return [f"row#{idx}" for idx in frame.index]


def _split_tokens(raw: Any) -> list[str]:
    return [token.strip() for token in str(raw).split(";") if token.strip()]


def apply_des_overlay(view: Any, overlay: DesOverlay) -> tuple[OverlayBundleView, dict[str, Any]]:
    """按 overlay 过滤 DES 输入视图：剔除非 OPEN 站点及其车道 / 边 / 产线 / 规则映射。

    返回 ``(过滤后的只读视图, 留痕)``；留痕记录每张表被剔除的行标识与计数。
    需求明细（``demand_orders``）**不剔除**——客户站点被剔除时由后续可达性校验显式 fail-closed。
    """
    excluded = set(overlay.excluded_site_ids)
    trace: dict[str, Any] = {
        "excluded_site_ids": sorted(excluded),
        "dropped": {},
        "dropped_counts": {},
        "trimmed": {},
    }
    if not excluded:
        return OverlayBundleView(view, {}), trace

    filtered: dict[str, Any] = {}
    for table, columns in DES_SITE_SCOPED_TABLES.items():
        frame = getattr(view, table, None)
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        present = [col for col in columns if col in frame.columns]
        if not present:
            continue
        mask = pd.Series(False, index=frame.index)
        for col in present:
            mask = mask | frame[col].astype(str).isin(excluded)
        if not bool(mask.any()):
            continue
        dropped = frame[mask]
        trace["dropped"][table] = _row_labels(dropped, table)
        trace["dropped_counts"][table] = int(mask.sum())
        filtered[table] = frame[~mask].reset_index(drop=True)

    # 寻源规则：目标站点被剔除整行剔除；来源令牌剔除被关闭站点，删空则整行剔除
    rules = getattr(view, "sourcing_rules", None)
    if (
        isinstance(rules, pd.DataFrame)
        and not rules.empty
        and {"destination_id", "source_ids"}.issubset(rules.columns)
    ):
        kept_rows: list[pd.Series] = []
        dropped_rules: list[str] = []
        trimmed_rules: list[str] = []
        for idx, row in rules.iterrows():
            dest = str(row["destination_id"])
            tokens = _split_tokens(row["source_ids"])
            label = str(row["rule_id"]) if "rule_id" in rules.columns else f"row#{idx}"
            if dest in excluded:
                dropped_rules.append(f"{label}|{dest}")
                continue
            kept_tokens = [token for token in tokens if token not in excluded]
            if len(kept_tokens) != len(tokens):
                if not kept_tokens:
                    dropped_rules.append(f"{label}|{dest}")
                    continue
                row = row.copy()
                row["source_ids"] = ";".join(kept_tokens)
                trimmed_rules.append(f"{label}|{dest}")
            kept_rows.append(row)
        if dropped_rules or trimmed_rules:
            if kept_rows:
                filtered["sourcing_rules"] = pd.DataFrame(kept_rows, columns=rules.columns).reset_index(
                    drop=True
                )
            else:
                filtered["sourcing_rules"] = rules.iloc[0:0].copy()
            if dropped_rules:
                trace["dropped"]["sourcing_rules"] = dropped_rules
                trace["dropped_counts"]["sourcing_rules"] = len(dropped_rules)
            if trimmed_rules:
                trace["trimmed"]["sourcing_rules"] = trimmed_rules

    # 事件：目标对象为被剔除站点或已剔除车道 → 整行剔除
    events = getattr(view, "events", None)
    dropped_lanes = set(trace["dropped"].get("transport_lanes") or ())
    if (
        isinstance(events, pd.DataFrame)
        and not events.empty
        and "target_object" in events.columns
        and (excluded or dropped_lanes)
    ):
        targets = excluded | dropped_lanes
        mask = events["target_object"].astype(str).isin(targets)
        if bool(mask.any()):
            trace["dropped"]["events"] = _row_labels(events[mask], "events")
            trace["dropped_counts"]["events"] = int(mask.sum())
            filtered["events"] = events[~mask].reset_index(drop=True)

    return OverlayBundleView(view, filtered), trace


# ---------------------------------------------------------------------------
# 5. 编译前校验（车道 / 需求可达 / 连通性），全部 fail-closed
# ---------------------------------------------------------------------------


def _lane_pairs(view: Any) -> set[tuple[str, str]]:
    lanes = getattr(view, "transport_lanes", None)
    if not isinstance(lanes, pd.DataFrame) or lanes.empty:
        return set()
    if "origin_site_id" not in lanes.columns or "dest_site_id" not in lanes.columns:
        return set()
    return {
        (str(origin), str(dest))
        for origin, dest in zip(lanes["origin_site_id"], lanes["dest_site_id"])
    }


def _referenced_pairs(view: Any, network: Any) -> list[tuple[str, str, str]]:
    """列出过滤后仍被引用、必须登记车道的有序站点对：``(来源表, origin, dest)``。"""
    refs: list[tuple[str, str, str]] = []
    dist = getattr(view, "distribution_edges", None)
    if isinstance(dist, pd.DataFrame) and not dist.empty and {"origin_site_id", "dest_site_id"}.issubset(dist.columns):
        for _, row in dist.iterrows():
            refs.append(("distribution_edges", str(row["origin_site_id"]), str(row["dest_site_id"])))
    supply = getattr(view, "supply_edges", None)
    has_supply = isinstance(supply, pd.DataFrame) and not supply.empty
    if has_supply and {"supplier_id", "factory_id"}.issubset(supply.columns):
        for _, row in supply.iterrows():
            refs.append(("supply_edges", str(row["supplier_id"]), str(row["factory_id"])))
    if not has_supply:
        catalog = getattr(view, _SUPPLIER_CATALOG_TABLE, None)
        if isinstance(catalog, pd.DataFrame) and not catalog.empty and "supplier_id" in catalog.columns:
            factories = [
                str(site_id)
                for site_id, site_type in zip(network.site_ids, network.site_types)
                if str(site_type) == "FACTORY"
            ]
            for supplier_id in catalog["supplier_id"].astype(str).tolist():
                for factory_id in factories:
                    refs.append((_SUPPLIER_CATALOG_TABLE, supplier_id, factory_id))
    rules = getattr(view, "sourcing_rules", None)
    if (
        isinstance(rules, pd.DataFrame)
        and not rules.empty
        and {"destination_id", "source_ids"}.issubset(rules.columns)
    ):
        for _, row in rules.iterrows():
            dest = str(row["destination_id"])
            for token in _split_tokens(row["source_ids"]):
                refs.append(("sourcing_rules", token, dest))
    return refs


def _missing_lane_refs(view: Any, network: Any) -> list[dict[str, Any]]:
    declared = _lane_pairs(view)
    missing: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for table, origin, dest in _referenced_pairs(view, network):
        if (origin, dest) in declared or (origin, dest) in seen:
            continue
        seen.add((origin, dest))
        missing.append({"origin_site_id": origin, "dest_site_id": dest, "referenced_by": table})
    return missing


def _unreachable_demands(view: Any, network: Any) -> list[dict[str, Any]]:
    """BOM 感知的需求可达性校验：返回不可达需求清单（空 = 全部可达）。"""
    orders = getattr(view, "demand_orders", None)
    if not isinstance(orders, pd.DataFrame) or orders.empty:
        return []
    n_skus = int(network.n_skus)
    memo: dict[tuple[int, int], bool] = {}

    def can_supply(site: int, sku: int, visiting: frozenset[tuple[int, int]]) -> bool:
        key = (site, sku)
        if key in memo:
            return memo[key]
        if key in visiting:
            return False
        nxt = visiting | {key}
        ok = False
        for option in network.sourcing_table[site * n_skus + sku]:
            if can_supply(int(option.origin_idx), sku, nxt):
                ok = True
                break
        if not ok and site in network.mfg_allowed_skus and network.mfg_allowed_skus[site][sku]:
            lines = network.factory_lines[site]
            if any(network.lines[line_idx].supported_skus[sku] for line_idx in lines):
                components = network.bom_by_sku[sku]
                ok = all(can_supply(site, comp_idx, nxt) for comp_idx, _qty in components)
        if not ok and site in network.supplier_indices:
            ok = True
        memo[key] = ok
        return ok

    unreachable: list[dict[str, Any]] = []
    for idx, row in orders.iterrows():
        qty_raw = row.get("order_qty", 1.0)
        try:
            qty = float(qty_raw)
        except (TypeError, ValueError):
            qty = 1.0
        if qty <= 0:
            continue  # 编译器本就跳过非正需求行
        customer = str(row.get("customer_id"))
        sku = str(row.get("sku_id"))
        trace_id = str(row["trace_id"]) if "trace_id" in orders.columns else f"row#{idx}"
        ci = network.site_to_idx.get(customer)
        ki = network.sku_to_idx.get(sku)
        if ci is None:
            unreachable.append(
                {"trace_id": trace_id, "customer_id": customer, "sku_id": sku,
                 "reason": "CUSTOMER_SITE_NOT_IN_NETWORK"}
            )
            continue
        if ki is None:
            unreachable.append(
                {"trace_id": trace_id, "customer_id": customer, "sku_id": sku,
                 "reason": "SKU_NOT_IN_NETWORK"}
            )
            continue
        if not can_supply(int(ci), int(ki), frozenset()):
            unreachable.append(
                {"trace_id": trace_id, "customer_id": customer, "sku_id": sku,
                 "reason": "NO_SOURCING_PATH"}
            )
    return unreachable


def _site_degrees(view: Any) -> Counter[str]:
    """站点关联度（车道 / 分发边 / 采购边 / 产线 / 制造边 / 寻源规则），用于识别剔除后孤岛。"""
    degree: Counter[str] = Counter()
    for table, columns in DES_SITE_SCOPED_TABLES.items():
        if table == "sites":
            continue
        frame = getattr(view, table, None)
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        for col in columns:
            if col in frame.columns:
                for value in frame[col].astype(str).tolist():
                    degree[value] += 1
    rules = getattr(view, "sourcing_rules", None)
    if isinstance(rules, pd.DataFrame) and not rules.empty and {"destination_id", "source_ids"}.issubset(rules.columns):
        for _, row in rules.iterrows():
            degree[str(row["destination_id"])] += 1
            for token in _split_tokens(row["source_ids"]):
                degree[token] += 1
    return degree


@dataclass(frozen=True)
class DesOverlayPrepared:
    """桥接结果：过滤后的视图 + 预编译 DES 网络 + overlay / 过滤留痕 / 校验摘要。"""

    overlay: DesOverlay
    view: Any
    network: Any
    filter_trace: dict[str, Any]
    validation: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "overlay_version": DES_OVERLAY_VERSION,
            "overlay": self.overlay.as_dict(),
            "filter": self.filter_trace,
            "validation": self.validation,
        }


def prepare_des_with_overlay(view: Any, overlay: DesOverlay) -> DesOverlayPrepared:
    """按 overlay 过滤并编译 DES 网络，编译前完成车道 / 可达性 / 连通性 fail-closed 校验。

    ``view`` 为**未过滤**的输入视图（已叠加变体 overlay）；本函数不修改它。
    """
    from engine.des.compiler import compile_case_to_des_network  # 局部导入：避免与 des 包启动互相牵连

    filtered_view, trace = apply_des_overlay(view, overlay)
    sites = getattr(filtered_view, "sites", None)
    if not isinstance(sites, pd.DataFrame) or sites.empty:
        raise DesBridgeError(
            ERR_DES_OVERLAY_EMPTY,
            "按 NO 开闭决策过滤后没有任何站点可进入 DES 网络",
            detail={"excluded_site_ids": list(overlay.excluded_site_ids)},
        )
    try:
        network = compile_case_to_des_network(filtered_view)
    except Exception as exc:  # noqa: BLE001 - 编译失败一律 fail-closed
        raise DesBridgeError(
            ERR_DES_COMPILE_FAILED,
            f"按 overlay 过滤后的输入无法编译 DES 网络：{exc}",
            detail={"excluded_site_ids": list(overlay.excluded_site_ids)},
        ) from exc

    missing = _missing_lane_refs(filtered_view, network)
    if missing:
        pairs = [f"{item['origin_site_id']}→{item['dest_site_id']}（{item['referenced_by']}）" for item in missing]
        raise DesBridgeError(
            ERR_DES_LANE_MISSING,
            (
                f"过滤关闭站点后仍有 {len(missing)} 对站点缺少已登记车道；本入口绝不自动生成车道或臆造运价，"
                f"请先登记 transport_lanes：{pairs}"
            ),
            detail={"missing_lanes": missing},
        )

    unreachable = _unreachable_demands(filtered_view, network)
    if unreachable:
        sample = [f"{item['trace_id']}:{item['customer_id']}/{item['sku_id']}({item['reason']})" for item in unreachable[:10]]
        raise DesBridgeError(
            ERR_DES_DEMAND_UNREACHABLE,
            (
                f"按 overlay 过滤后存在 {len(unreachable)} 行不可达需求（剔除关闭站点导致寻源中断或客户站点已关闭）；"
                f"示例：{sample}"
            ),
            detail={"unreachable_demands": unreachable},
        )

    degree_before = _site_degrees(view)
    degree_after = _site_degrees(filtered_view)
    kept_ids = [str(site_id) for site_id in sites["site_id"].astype(str).tolist()]
    isolated = [
        site_id
        for site_id in kept_ids
        if degree_before.get(site_id, 0) > 0 and degree_after.get(site_id, 0) == 0
    ]
    if isolated:
        raise DesBridgeError(
            ERR_DES_NETWORK_DISCONNECTED,
            f"剔除关闭站点后以下站点失去全部关联（车道 / 边 / 产线），DES 网络不连通：{isolated}",
            detail={"disconnected_sites": isolated},
        )

    orders = getattr(filtered_view, "demand_orders", None)
    order_count = int(len(orders)) if isinstance(orders, pd.DataFrame) else 0
    validation = {
        "sites_total": len(kept_ids) + len(overlay.excluded_site_ids),
        "sites_kept": kept_ids,
        "sites_excluded": list(overlay.excluded_site_ids),
        "demand_orders": order_count,
        "lanes_declared": int(len(_lane_pairs(filtered_view))),
        "lanes_in_network": int(len(network.lanes)),
        "missing_lanes": 0,
        "unreachable_demands": 0,
        "isolated_by_overlay": [],
        "checks": {"lane_registered": True, "demand_reachable": True, "site_connectivity": True},
        "preexisting_isolated_sites": [
            site_id for site_id in kept_ids if degree_before.get(site_id, 0) == 0
        ],
    }
    return DesOverlayPrepared(
        overlay=overlay,
        view=filtered_view,
        network=network,
        filter_trace=trace,
        validation=validation,
    )


__all__ = [
    "DECISION_CLOSED",
    "DECISION_OPEN",
    "DES_OVERLAY_VERSION",
    "DES_SITE_SCOPED_TABLES",
    "ERR_DES_DEMAND_UNREACHABLE",
    "ERR_DES_LANE_MISSING",
    "ERR_DES_NETWORK_DISCONNECTED",
    "ERR_DES_OVERLAY_EMPTY",
    "ERR_NO_RESULT_TABLES_MISSING",
    "ERR_NO_SITE_STATE_CONFLICT",
    "ERR_NO_SITE_STATE_MIXED",
    "DesBridgeError",
    "DesOverlay",
    "DesOverlayDecision",
    "DesOverlayPrepared",
    "OverlayBundleView",
    "apply_des_overlay",
    "build_des_overlay",
    "load_no_result_tables",
    "pool_iteration_dirname",
    "prepare_des_with_overlay",
]
