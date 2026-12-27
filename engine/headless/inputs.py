"""Phase 3 / 3.2：headless 无状态输入物化、bundle 视图与批跑变体 overlay。

本模块只做「把 API 收到的输入变成 NO 编译器能吃的形状」，不做任何求解：

* :func:`materialize_case_dir` —— 把 JSON 表字典物化成临时案例目录（``case.yaml`` +
  ``base/*.csv``），再由 :func:`engine.scenario_loader.load_case_scenario` 装载；
* :func:`extract_case_zip` —— 解压 ZIP 案例包（拒绝路径穿越），定位 ``case.yaml``，
  并收集可选的 ``no_tables/*.csv``；
* :class:`BundleView` —— 「基础案例包 + 覆盖帧」的属性透传视图：既有编译器按
  ``getattr(bundle, name, None)`` 读表，因此 DB 来源缺失的班次阶梯与 NO 规范表、
  以及批跑变体覆盖帧都只需要挂到 ``extra`` 上，**不改动 CaseBundle 本身**；
* :func:`apply_variant_overlay` —— 批跑变体（需求乘子 / 关税乘子 / 候选站点三态）
  的内存 overlay；底表缺失时 **fail-closed** 报错，不静默空转。
"""

from __future__ import annotations

import io
import json
import math
import shutil
import zipfile
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import pandas as pd
import yaml

from engine import schema_registry as reg
from engine.storage.repository import SCENARIO_TABLE_CSV_FILES

#: 案例加载器额外支持的 4 张可选表（不在 ``SCENARIO_TABLE_CSV_FILES`` 中）
EXTRA_CASE_TABLE_CSV_FILES: dict[str, str] = {
    "production_shift_tiers": "production_shift_tiers.csv",
    "warehouse_capacities": "warehouse_capacities.csv",
    "transport_capacity_pools": "transport_capacity_pools.csv",
    "monthly_demand_plan": "monthly_demand_plan.csv",
}

#: 表名 → ``base/`` 下的 CSV 文件名（16 张规范表 + 4 张扩展表）
CASE_TABLE_CSV_FILES: dict[str, str] = {**SCENARIO_TABLE_CSV_FILES, **EXTRA_CASE_TABLE_CSV_FILES}

#: ZIP 案例包中可选的 NO 规范表目录
NO_TABLES_DIRNAME = "no_tables"

#: 无状态 JSON 输入时，NO 规范表旁路文件名（案例加载器不读 NO 表）
NO_TABLES_FILENAME = "no_tables.json"

#: 变体允许的字段（未知字段 fail-closed）
VARIANT_FIELDS: tuple[str, ...] = (
    "variant_id",
    "label",
    "demand_multiplier",
    "period_demand_multipliers",
    "tariff_multiplier",
    "candidate_site_states",
    "initially_open",
    "raw_material_price_multiplier",
    "raw_material_price_multipliers",
)

#: 原料价格乘子作用的两张采购底表（表名 → 必需列）
RAW_PRICE_TABLES: dict[str, tuple[str, ...]] = {
    "supply_edges": ("raw_sku_id", "unit_cost_cny"),
    "supplier_catalog": ("raw_sku_id", "unit_cost_cny"),
}


class InputMaterializeError(ValueError):
    """无状态输入物化失败（表名未知 / ZIP 非法 / 清单缺失等）。"""


# ---------------------------------------------------------------------------
# 帧构造
# ---------------------------------------------------------------------------


def registry_columns(table_name: str) -> list[str]:
    """取规范字段模型的列名（取不到返回空列表）。"""
    try:
        rule = reg.get_table(table_name)
    except Exception:  # noqa: BLE001 - 未登记表按无列处理
        return []
    return [field.name for field in rule.fields]


def frame_from_records(table_name: str, records: Any) -> pd.DataFrame:
    """把「记录列表 / 单条记录 / DataFrame」统一成 DataFrame。"""
    if isinstance(records, pd.DataFrame):
        return records.copy()
    if records is None:
        return pd.DataFrame(columns=registry_columns(table_name))
    if isinstance(records, Mapping):
        records = [dict(records)]
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise InputMaterializeError(f"表 {table_name} 必须是记录列表，实际为 {type(records).__name__}")
    rows = [dict(row) for row in records]
    if not rows:
        return pd.DataFrame(columns=registry_columns(table_name))
    return pd.DataFrame(rows)


def frames_from_records(records: Mapping[str, Any] | None) -> dict[str, pd.DataFrame]:
    """把 ``{表名: 记录列表}`` 统一成 ``{表名: DataFrame}``。"""
    return {str(name): frame_from_records(str(name), rows) for name, rows in (records or {}).items()}


def write_no_tables(frames: Mapping[str, pd.DataFrame], path: Path) -> Path:
    """把 NO 规范表写成旁路 JSON（``{表名: 记录列表}``），供子进程读取。"""
    payload = {
        str(name): frame.to_dict(orient="records")
        for name, frame in frames.items()
        if isinstance(frame, pd.DataFrame)
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def read_no_tables(path: str | Path) -> dict[str, pd.DataFrame]:
    """读取旁路 NO 规范表：``.json`` 文件（``{表名: 记录列表}``）或 CSV 目录。"""
    target = Path(path)
    if target.is_dir():
        frames: dict[str, pd.DataFrame] = {}
        for csv_path in sorted(target.glob("*.csv")):
            frames[csv_path.stem] = pd.read_csv(csv_path, keep_default_na=True)
        return frames
    if not target.is_file():
        raise InputMaterializeError(f"NO 规范表路径不存在：{target}")
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise InputMaterializeError(f"{target} 顶层必须是 JSON 对象")
    return frames_from_records(raw)


# ---------------------------------------------------------------------------
# 案例目录物化
# ---------------------------------------------------------------------------


def _default_horizon_start(tables: Mapping[str, Any]) -> datetime:
    orders = tables.get("demand_orders")
    if isinstance(orders, Sequence) and orders and isinstance(orders[0], Mapping):
        created = [str(row.get("order_created_at") or "") for row in orders]
        stamps = [value for value in created if value]
        if stamps:
            try:
                return pd.to_datetime(min(stamps)).to_pydatetime()
            except (ValueError, TypeError):
                pass
    return datetime.now(timezone.utc).replace(microsecond=0)


def materialize_case_dir(
    tables: Mapping[str, Any],
    *,
    target_dir: str | Path,
    case_id: str,
    description: str = "",
    horizon_start: str | datetime | None = None,
    horizon_weeks: int = 12,
    scenario: str = "baseline",
    scenario_overlay: Mapping[str, Any] | None = None,
    timezone_name: str = "Asia/Shanghai",
    currency: str = "CNY",
) -> Path:
    """把 JSON 表字典物化成临时案例目录，返回案例根目录。

    只写出请求里给出的表；必需表（``sites`` / ``products`` / ``demand_orders``）
    缺失时由案例加载器按既有契约 fail-closed。
    """
    if not isinstance(tables, Mapping) or not tables:
        raise InputMaterializeError("tables 必须是非空对象（表名 → 记录列表）")
    unknown = sorted(set(tables) - set(CASE_TABLE_CSV_FILES))
    if unknown:
        raise InputMaterializeError(
            f"未知的案例表：{unknown}（可选 {sorted(CASE_TABLE_CSV_FILES)}）"
        )

    case_dir = Path(target_dir)
    base_dir = case_dir / "base"
    base_dir.mkdir(parents=True, exist_ok=True)
    for name, records in tables.items():
        frame = frame_from_records(str(name), records)
        frame.to_csv(base_dir / CASE_TABLE_CSV_FILES[str(name)], index=False)

    if horizon_start is None:
        start = _default_horizon_start(tables)
    elif isinstance(horizon_start, datetime):
        start = horizon_start
    else:
        try:
            start = pd.to_datetime(str(horizon_start)).to_pydatetime()
        except (ValueError, TypeError) as exc:
            raise InputMaterializeError(f"horizon_start 不是合法时间：{horizon_start}") from exc

    manifest = {
        "case_id": str(case_id),
        "description": str(description or ""),
        "scenario_version": "3.4.3",
        "scenario_type": "NO",
        "horizon_start": start.isoformat(),
        "horizon_weeks": max(1, int(horizon_weeks)),
        "timezone": str(timezone_name),
        "currency": str(currency),
    }
    (case_dir / "case.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    if scenario_overlay:
        scenarios_dir = case_dir / "scenarios"
        scenarios_dir.mkdir(parents=True, exist_ok=True)
        overlay = dict(scenario_overlay)
        overlay.setdefault("scenario_id", f"{case_id}_{scenario}")
        (scenarios_dir / f"{scenario}.yaml").write_text(
            yaml.safe_dump(overlay, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
    return case_dir


def _locate_case_root(root: Path) -> Path:
    if (root / "case.yaml").is_file():
        return root
    for candidate in sorted(root.rglob("case.yaml")):
        return candidate.parent
    raise InputMaterializeError("ZIP 案例包中未找到 case.yaml")


def extract_case_zip(data: bytes, *, target_dir: str | Path) -> tuple[Path, dict[str, pd.DataFrame]]:
    """解压 ZIP 案例包，返回 ``(案例根目录, NO 规范表帧)``；拒绝路径穿越。"""
    root = Path(target_dir)
    root.mkdir(parents=True, exist_ok=True)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InputMaterializeError(f"不是合法的 ZIP 案例包：{exc}") from exc
    with archive:
        for member in archive.infolist():
            if member.is_dir() or member.filename.endswith("/"):
                continue
            pure = PurePosixPath(member.filename)
            if pure.is_absolute() or ".." in pure.parts:
                raise InputMaterializeError(f"ZIP 含非法路径（拒绝解压）：{member.filename}")
            dest = root.joinpath(*pure.parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)

    case_root = _locate_case_root(root)
    no_tables_dir = case_root / NO_TABLES_DIRNAME
    no_tables = read_no_tables(no_tables_dir) if no_tables_dir.is_dir() else {}
    return case_root, no_tables


# ---------------------------------------------------------------------------
# bundle 视图
# ---------------------------------------------------------------------------


class BundleView:
    """「基础案例包 + 覆盖帧」的属性透传视图（不改动基础对象）。"""

    def __init__(self, base: Any, extra: Mapping[str, Any] | None = None) -> None:
        self._base = base
        self._extra = dict(extra or {})

    @property
    def base(self) -> Any:
        return self._base

    @property
    def extra(self) -> dict[str, Any]:
        return dict(self._extra)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        extra = self.__dict__.get("_extra") or {}
        if name in extra:
            return extra[name]
        base = self.__dict__.get("_base")
        if isinstance(base, Mapping):
            return base.get(name)
        return getattr(base, name, None)


# ---------------------------------------------------------------------------
# 批跑变体 overlay
# ---------------------------------------------------------------------------


def _period_indices(orders: pd.DataFrame, config: Any) -> pd.Series:
    """按编译器口径计算每条需求所属期序：``(due - start).days // period_days``。"""
    created = pd.to_datetime(orders["order_created_at"], errors="raise")
    due = pd.to_datetime(orders["customer_due_at"], errors="raise")
    start = config.start_date
    start_ts = pd.Timestamp(start) if start is not None else created.min()
    return ((due - start_ts).dt.days // int(config.period_days)).astype(int)


def _upsert_facility_states(
    frame: pd.DataFrame | None,
    states: Mapping[str, Any],
    initially_open: Mapping[str, Any],
    known_sites: set[str],
) -> pd.DataFrame:
    columns = registry_columns("site_facility_options") or [
        "site_id",
        "inclusion_type",
        "initially_open",
        "initial_cost",
        "closing_cost",
        "other_cost_per_day",
    ]
    df = frame.copy() if isinstance(frame, pd.DataFrame) and not frame.empty else pd.DataFrame(columns=columns)
    for column in columns:
        if column not in df.columns:
            df[column] = None

    for site_id, state in states.items():
        value = str(state).strip().upper()
        if value not in reg.FACILITY_INCLUSION_TYPES:
            raise InputMaterializeError(
                f"候选站点 {site_id} 的三态取值非法：{state!r}（可选 {reg.FACILITY_INCLUSION_TYPES}）"
            )
        if known_sites and str(site_id) not in known_sites:
            raise InputMaterializeError(f"候选站点 {site_id} 不在 sites 表中")
        mask = df["site_id"].astype(str) == str(site_id)
        if bool(mask.any()):
            df.loc[mask, "inclusion_type"] = value
        else:
            row: dict[str, Any] = {column: None for column in columns}
            row.update(
                {
                    "site_id": str(site_id),
                    "inclusion_type": value,
                    "initially_open": True,
                    "initial_cost": 0.0,
                    "closing_cost": 0.0,
                    "other_cost_per_day": 0.0,
                }
            )
            df = pd.concat([df, pd.DataFrame([row])], ignore_index=True)

    for site_id, flag in (initially_open or {}).items():
        mask = df["site_id"].astype(str) == str(site_id)
        if not bool(mask.any()):
            raise InputMaterializeError(f"initially_open 指向未登记的候选站点：{site_id}")
        df.loc[mask, "initially_open"] = bool(flag)
    return df


def _price_multiplier(value: Any, label: str) -> float:
    """把乘子规范化为「有限正数」，否则 fail-closed。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InputMaterializeError(f"{label} 必须是有限正数：{value!r}")
    try:
        factor = float(value)
    except (TypeError, ValueError) as exc:
        raise InputMaterializeError(f"{label} 必须是有限正数：{value!r}") from exc
    if not math.isfinite(factor) or factor <= 0:
        raise InputMaterializeError(f"{label} 必须是有限正数：{value!r}")
    return factor


def _apply_raw_price_multipliers(
    resolved: dict[str, Any],
    bundle: Any,
    global_factor: float | None,
    by_sku: Mapping[str, float],
) -> dict[str, Any]:
    """缩放采购底表单价，返回已生效摘要；零变更时 **不写任何覆盖帧**。

    * 未传或全部乘子为 1.0 → 直接返回空摘要：不校验底表、不复制帧，基线输入逐字节不变；
    * 两张采购底表（``supply_edges`` / ``supplier_catalog``）**至少其一非空**即可生效
      （纯分销只有 ``supplier_catalog``、精简制造输入只有 ``supply_edges``）；
      非空表缺必需列 / 指向未登记物料 / 两表皆缺失或为空 → fail-closed。
    """
    identity = (global_factor is None or global_factor == 1.0) and all(
        factor == 1.0 for factor in by_sku.values()
    )
    if identity:
        return {}

    frames: dict[str, pd.DataFrame] = {}
    known: set[str] = set()
    for table, required in RAW_PRICE_TABLES.items():
        frame = resolved.get(table)
        if frame is None:
            frame = getattr(bundle, table, None)
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        missing = [column for column in required if column not in frame.columns]
        if missing:
            raise InputMaterializeError(f"{table} 缺少列 {missing}，无法应用原料价格乘子")
        frames[table] = frame.copy()
        known |= {str(value) for value in frame["raw_sku_id"].tolist()}

    if not frames:
        raise InputMaterializeError(
            "原料价格乘子变体要求输入至少包含非空的 supply_edges 或 supplier_catalog"
        )

    unknown = sorted(set(by_sku) - known)
    if unknown:
        raise InputMaterializeError(f"raw_material_price_multipliers 指向未登记的物料：{unknown}")

    for table, frame in frames.items():
        factors = pd.Series(1.0, index=frame.index)
        if by_sku:
            factors = frame["raw_sku_id"].astype(str).map(by_sku).astype(float).fillna(1.0)
        if global_factor is not None:
            factors = factors * global_factor
        frame["unit_cost_cny"] = (
            pd.to_numeric(frame["unit_cost_cny"], errors="raise").astype(float) * factors
        )
        resolved[table] = frame

    applied: dict[str, Any] = {}
    if global_factor is not None and global_factor != 1.0:
        applied["raw_material_price_multiplier"] = global_factor
    changed = {sku: factor for sku, factor in by_sku.items() if factor != 1.0}
    if changed:
        applied["raw_material_price_multipliers"] = changed
    return applied


def apply_variant_overlay(
    bundle: Any,
    extra: Mapping[str, Any] | None,
    variant: Mapping[str, Any] | None,
    *,
    config: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """把批跑变体应用到覆盖帧上，返回 ``(新 extra, 已生效摘要)``。

    口径：

    * ``demand_multiplier`` / ``period_demand_multipliers``（0 基期序）只作用在
      ``demand_orders.order_qty``——NO L0 唯一需求口径；期序与编译器一致；
    * ``tariff_multiplier`` 同时乘 ``no_tariffs.ad_valorem`` 与 ``fixed_per_unit``；
    * ``candidate_site_states`` upsert 到 ``site_facility_options.inclusion_type``
      （其余列取规范字段模型默认值）；
    * ``raw_material_price_multiplier``（全局）与 ``raw_material_price_multipliers``
      （按 ``raw_sku_id``）缩放 ``supply_edges.unit_cost_cny`` 与
      ``supplier_catalog.unit_cost_cny``；未传或全部为 1.0 时零变更；两张采购底表
      **至少其一非空**即可生效（纯分销 / 精简制造输入）。

    底表缺失（无需求行 / 无关税行 / 两张采购底表皆缺失或为空）时 **fail-closed** 抛错，
    不静默空转。
    """
    resolved = dict(extra or {})
    applied: dict[str, Any] = {}
    if not variant:
        return resolved, applied

    unknown = sorted(set(variant) - set(VARIANT_FIELDS))
    if unknown:
        raise InputMaterializeError(f"未知变体字段：{unknown}（可选 {list(VARIANT_FIELDS)}）")

    if variant.get("variant_id"):
        applied["variant_id"] = str(variant["variant_id"])
    if variant.get("label"):
        applied["label"] = str(variant["label"])

    demand_multiplier = variant.get("demand_multiplier")
    period_multipliers = variant.get("period_demand_multipliers") or {}
    if demand_multiplier is not None or period_multipliers:
        orders = resolved.get("demand_orders")
        if orders is None:
            orders = getattr(bundle, "demand_orders", None)
        if not isinstance(orders, pd.DataFrame) or orders.empty:
            raise InputMaterializeError("需求乘子变体要求输入包含非空 demand_orders")
        df = orders.copy()
        df["order_qty"] = pd.to_numeric(df["order_qty"], errors="raise").astype(float)
        if demand_multiplier is not None:
            factor = float(demand_multiplier)
            if factor <= 0:
                raise InputMaterializeError(f"demand_multiplier 必须为正数：{demand_multiplier}")
            df["order_qty"] = df["order_qty"] * factor
            applied["demand_multiplier"] = factor
        if period_multipliers:
            indices = _period_indices(df, config)
            for key, factor in period_multipliers.items():
                index = int(key)
                value = float(factor)
                if value <= 0:
                    raise InputMaterializeError(f"period_demand_multipliers[{key}] 必须为正数")
                mask = indices == index
                df.loc[mask, "order_qty"] = df.loc[mask, "order_qty"] * value
            applied["period_demand_multipliers"] = {
                str(key): float(value) for key, value in period_multipliers.items()
            }
        resolved["demand_orders"] = df

    tariff_multiplier = variant.get("tariff_multiplier")
    if tariff_multiplier is not None:
        tariffs = resolved.get("no_tariffs")
        if not isinstance(tariffs, pd.DataFrame) or tariffs.empty:
            raise InputMaterializeError("tariff_multiplier 变体要求输入登记 no_tariffs 行")
        factor = float(tariff_multiplier)
        if factor < 0:
            raise InputMaterializeError(f"tariff_multiplier 不能为负：{tariff_multiplier}")
        df = tariffs.copy()
        for column in ("ad_valorem", "fixed_per_unit"):
            if column in df.columns:
                df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0.0) * factor
        resolved["no_tariffs"] = df
        applied["tariff_multiplier"] = factor

    raw_global = variant.get("raw_material_price_multiplier")
    raw_by_sku = variant.get("raw_material_price_multipliers") or {}
    if raw_global is not None or raw_by_sku:
        global_factor = (
            _price_multiplier(raw_global, "raw_material_price_multiplier")
            if raw_global is not None
            else None
        )
        if not isinstance(raw_by_sku, Mapping):
            raise InputMaterializeError("raw_material_price_multipliers 必须是 {物料: 乘子} 对象")
        by_sku = {
            str(sku): _price_multiplier(factor, f"raw_material_price_multipliers[{sku}]")
            for sku, factor in raw_by_sku.items()
        }
        applied.update(_apply_raw_price_multipliers(resolved, bundle, global_factor, by_sku))

    states = variant.get("candidate_site_states") or {}
    initially_open = variant.get("initially_open") or {}
    if states or initially_open:
        sites = getattr(bundle, "sites", None)
        known = (
            {str(value) for value in sites["site_id"].tolist()}
            if isinstance(sites, pd.DataFrame) and not sites.empty and "site_id" in sites.columns
            else set()
        )
        resolved["site_facility_options"] = _upsert_facility_states(
            resolved.get("site_facility_options"), states, initially_open, known
        )
        if states:
            applied["candidate_site_states"] = {str(k): str(v).upper() for k, v in states.items()}
        if initially_open:
            applied["initially_open"] = {str(k): bool(v) for k, v in initially_open.items()}

    return resolved, applied
