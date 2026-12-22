"""ALX 仿真导出 ``Inventory`` 表的库存策略解析、阻断判定与来源标注（P3.2 Slice C3-3a）。

口径（差异方案 ``docs/p3-inventory-policy-diff-plan.md`` v4 ⑤，用户 2026-12-23 拍板）：

- **Min = 再订货点**、**Max = 目标上限**、**Safety stock = 用户填的安全库存**；
  **取消 0.35 × s 的推导**（不保留兼容开关）。
- 取值一律来自继承解析（``engine.inventory_policy``），与 DES 引擎共用同一套解析结果；
  导出没有「运行请求」，因此运行级设置取模块默认（等价于基础行 (s,S) 语义）。
- **无等价映射即阻断（fail-closed）**：ALX 3.4.3 本地模板与案例工作簿中实际观察到的
  ``Inventory`` Policy Type 只有 ``InventoryPolicyMinMax`` / ``InventoryPolicyMinMaxSafetyStock`` /
  ``InventoryPolicyNoReplenishment`` / ``InventoryPolicyOnDemand``（见
  ``docs/evidence/p3c3/alx-inventory-policy-types-c3-3a.md``）。Anylo 的 (R,Q) 与 DOS 没有等价映射，
  显式周期检查的列语义未在 ALX 3.4.3 实跑核对，因此这些组合**阻断导出并列出清单**，
  绝不静默改成 MinMax，也不在未核对前宣称已对齐。
- **来源标注**：每个导出行的每个值都记录取值级别与来源标记，写入工作簿旁的
  ``<名称>_policy_sources.csv``；**不改动 ALX 工作簿结构**（不新增工作表、不加列），
  以免影响 ALX 导入。
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine.inventory_policy import (
    PolicyPlan,
    PolicyResolver,
    RunLevelDefaults,
    build_policy_plan,
)

#: 观察到的 ALX 3.4.3 Inventory Policy Type（本轮本地模板 + 案例工作簿实测）
OBSERVED_ALX_POLICY_TYPES: tuple[str, ...] = (
    "InventoryPolicyMinMax",
    "InventoryPolicyMinMaxSafetyStock",
    "InventoryPolicyNoReplenishment",
    "InventoryPolicyOnDemand",
)

#: 导出实际写入的两种策略类型
ALX_POLICY_MIN_MAX_SAFETY_STOCK = "InventoryPolicyMinMaxSafetyStock"
ALX_POLICY_ON_DEMAND = "InventoryPolicyOnDemand"

#: Anylo 侧无 ALX 等价映射的策略类型
UNMAPPED_ANYLO_POLICY_TYPES: tuple[str, ...] = ("rq", "dos")

#: 跟踪站点（与 DES 引擎一致：DC + 工厂）
TRACKED_SITE_TYPES: tuple[str, ...] = ("DC", "FACTORY")

SIDECAR_SUFFIX = "_policy_sources.csv"

SIDECAR_COLUMNS: tuple[str, ...] = (
    "alx_row_id",
    "facility_id",
    "sku_id",
    "alx_policy_type",
    "anylo_policy_type",
    "policy_type_level",
    "policy_type_source",
    "min_value",
    "min_level",
    "min_source",
    "max_value",
    "max_level",
    "max_source",
    "safety_stock_value",
    "safety_stock_level",
    "safety_stock_source",
    "min_stock_floor",
    "min_stock_floor_source",
    "has_base_row",
    "active",
    "notes",
)


class AlxPolicyExportBlocked(RuntimeError):
    """导出被阻断：存在 ALX 无法如实表达的库存策略配置（fail-closed）。"""

    def __init__(self, blockers: list[dict[str, str]]) -> None:
        self.blockers = list(blockers)
        head = "ALX 导出被阻断：存在 ALX 无法如实表达的库存策略配置（不静默改成 MinMax）。"
        lines = [f"- {b['facility_id']}/{b['sku_id']}: {b['reason']}" for b in self.blockers[:20]]
        more = "" if len(self.blockers) <= 20 else f"\n- 其余 {len(self.blockers) - 20} 个组合见 blockers"
        super().__init__("\n".join([head, *lines, more]) if lines else head)


@dataclass(frozen=True)
class ExportPairPolicy:
    """单个（站点, 产品）组合的导出取值与来源标注。"""

    facility_id: str
    sku_id: str
    has_base_row: bool
    active: bool
    anylo_policy_type: str
    alx_policy_type: str
    min_value: float | None
    max_value: float | None
    safety_stock: float
    initial_on_hand: float
    policy_type_level: str
    policy_type_source: str
    min_level: str
    min_source: str
    max_level: str
    max_source: str
    safety_stock_level: str
    safety_stock_source: str
    floor_value: float
    floor_source: str
    notes: tuple[str, ...] = ()

    def sidecar_row(self, alx_row_id: str) -> dict[str, Any]:
        """来源标注行（列顺序见 ``SIDECAR_COLUMNS``）。"""
        return {
            "alx_row_id": alx_row_id,
            "facility_id": self.facility_id,
            "sku_id": self.sku_id,
            "alx_policy_type": self.alx_policy_type,
            "anylo_policy_type": self.anylo_policy_type,
            "policy_type_level": self.policy_type_level,
            "policy_type_source": self.policy_type_source,
            "min_value": "" if self.min_value is None else self.min_value,
            "min_level": self.min_level,
            "min_source": self.min_source,
            "max_value": "" if self.max_value is None else self.max_value,
            "max_level": self.max_level,
            "max_source": self.max_source,
            "safety_stock_value": self.safety_stock,
            "safety_stock_level": self.safety_stock_level,
            "safety_stock_source": self.safety_stock_source,
            "min_stock_floor": self.floor_value,
            "min_stock_floor_source": self.floor_source,
            "has_base_row": self.has_base_row,
            "active": self.active,
            "notes": "；".join(self.notes),
        }


@dataclass(frozen=True)
class AlxPolicyResolution:
    """一次导出的策略解析结果。"""

    pairs: dict[tuple[str, str], ExportPairPolicy]
    blockers: list[dict[str, str]] = field(default_factory=list)
    plan: PolicyPlan | None = None

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    def raise_if_blocked(self) -> None:
        if self.blockers:
            raise AlxPolicyExportBlocked(self.blockers)


def sidecar_path_for(workbook_path: Path) -> Path:
    """来源标注文件路径：与工作簿同名加后缀。"""
    return workbook_path.with_name(f"{workbook_path.stem}{SIDECAR_SUFFIX}")


def write_policy_sources(path: Path, rows: list[dict[str, Any]]) -> Path:
    """写来源标注 CSV（UTF-8 BOM，便于 Excel 直接打开中文）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(SIDECAR_COLUMNS))
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in SIDECAR_COLUMNS})
    return path


def resolve_alx_inventory_policies(
    bundle: Any,
    policy_config: dict[str, Any] | None = None,
) -> AlxPolicyResolution:
    """按继承解析得到每个组合的导出取值、来源标注与阻断清单。

    ``policy_config`` 形状与 ``engine.storage.repository.load_inventory_policy_config`` 一致：
    ``{"extensions": [...], "assignments": [...], "templates": [...], "floors": [...]}``；
    为 ``None`` 时等价于「只有既有 16 表基础行」（旧案例行为）。
    """
    cfg = policy_config or {}
    sites = bundle.sites
    products = bundle.products
    inv = bundle.inventory_policies

    base_rows: dict[tuple[str, str], dict[str, float]] = {}
    for _, row in inv.iterrows():
        key = (str(row["facility_id"]), str(row["sku_id"]))
        base_rows[key] = {
            "reorder_point": float(row["safety_stock_s"]),
            "order_up_to_S": float(row["target_max_S"]),
            "initial_on_hand": float(row["initial_on_hand"]),
        }

    tracked_sites = [
        str(v)
        for v in sites.loc[
            sites["site_type"].astype(str).isin(TRACKED_SITE_TYPES), "site_id"
        ].tolist()
    ]
    all_skus = [str(v) for v in products["sku_id"].tolist()]

    pair_keys: dict[tuple[str, str], bool] = {}
    for site_id in tracked_sites:
        for sku_id in all_skus:
            pair_keys[(site_id, sku_id)] = (site_id, sku_id) in base_rows
    for key in base_rows:
        pair_keys.setdefault(key, True)

    resolver = PolicyResolver(
        extensions=cfg.get("extensions"),
        assignments=cfg.get("assignments"),
        templates=cfg.get("templates"),
        floors=cfg.get("floors"),
        run_defaults=RunLevelDefaults(),
    )
    plan = build_policy_plan(
        resolver,
        [(fac, sku, has_base) for (fac, sku), has_base in sorted(pair_keys.items())],
    )

    pairs: dict[tuple[str, str], ExportPairPolicy] = {}
    blockers: list[dict[str, str]] = []
    for key, pol in sorted(plan.pairs.items()):
        base = base_rows.get(key)
        notes: list[str] = list(pol.notes)

        min_value = pol.reorder_point
        max_value = pol.order_up_to_S
        if min_value is None and base is not None:
            min_value = base["reorder_point"]
        if max_value is None and base is not None:
            max_value = base["order_up_to_S"]

        alx_type = ALX_POLICY_ON_DEMAND
        if pol.active:
            if pol.policy_type in UNMAPPED_ANYLO_POLICY_TYPES:
                blockers.append(
                    {
                        "facility_id": pol.facility_id,
                        "sku_id": pol.sku_id,
                        "reason": (
                            f"策略类型 {pol.policy_type} 在 ALX 3.4.3 无等价映射"
                            f"（观察到的策略类型：{', '.join(OBSERVED_ALX_POLICY_TYPES)}）"
                        ),
                    }
                )
            elif pol.review_mode == "periodic":
                blockers.append(
                    {
                        "facility_id": pol.facility_id,
                        "sku_id": pol.sku_id,
                        "reason": (
                            f"显式周期检查（每 {pol.review_period_days} 天）未在 ALX 3.4.3 实跑核对，"
                            "导出固定写连续检查会与 Anylo 不一致"
                        ),
                    }
                )
            elif min_value is None or max_value is None:
                blockers.append(
                    {
                        "facility_id": pol.facility_id,
                        "sku_id": pol.sku_id,
                        "reason": "组合已生效但缺少再订货点或目标上限（无基础行且默认值未给出）",
                    }
                )
            else:
                alx_type = ALX_POLICY_MIN_MAX_SAFETY_STOCK
                if max_value < min_value:
                    notes.append("目标上限低于再订货点，已按再订货点修正（与引擎口径一致）")
                    max_value = min_value
                if pol.safety_stock > min_value:
                    notes.append("安全库存大于再订货点；ALX 对 Min 与 Safety stock 的大小关系未核对")

        if pol.min_stock_floor > 0.0:
            if pol.policy_type == "dos":
                notes.append("最低库存保底在 ALX 侧无等价映射，未导出")
            else:
                notes.append(
                    "最低库存保底在 ALX 侧无等价映射，未导出；Anylo 侧亦不生效"
                    "（保底仅在 DOS 且缺少需求依据时生效）"
                )
        if pol.order_qty is not None and pol.policy_type != "rq":
            notes.append("独立批量仅 (R,Q) 适用，本组合未生效，未导出")
        if not pol.active and not pol.has_base_row:
            notes.append("Anylo 侧未配置（不补货）；ALX 侧按需补货，等价性未核对")

        pairs[key] = ExportPairPolicy(
            facility_id=pol.facility_id,
            sku_id=pol.sku_id,
            has_base_row=pol.has_base_row,
            active=pol.active,
            anylo_policy_type=pol.policy_type,
            alx_policy_type=alx_type,
            min_value=min_value,
            max_value=max_value,
            safety_stock=pol.safety_stock,
            initial_on_hand=base["initial_on_hand"] if base is not None else 0.0,
            policy_type_level=pol.field_levels.get("policy_type", ""),
            policy_type_source=pol.value_sources.get("policy_type", ""),
            min_level=pol.field_levels.get("reorder_point", ""),
            min_source=pol.value_sources.get("reorder_point", ""),
            max_level=pol.field_levels.get("order_up_to_S", ""),
            max_source=pol.value_sources.get("order_up_to_S", ""),
            safety_stock_level=pol.field_levels.get("safety_stock", ""),
            safety_stock_source=pol.value_sources.get("safety_stock", ""),
            floor_value=pol.min_stock_floor,
            floor_source=pol.value_sources.get("min_stock_floor", ""),
            notes=tuple(notes),
        )

    return AlxPolicyResolution(pairs=pairs, blockers=blockers, plan=plan)
