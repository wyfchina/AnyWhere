"""Simio ISA-95 / B2MML 标准数据表双向映射与跨层守恒校验核（零案例硬编码）。

以 Simio 官方 ``ISA95SchemaProductBasedRoutings.spfx``（9 张表 + 换型矩阵 + 原生日志）
为主契约基准，并支持 ``routing_mode="product" | "order"`` 兼容按产品工艺与按单工艺两类模型。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import pandas as pd
from pydantic import ValidationError

from engine.adapters._calendar import (
    DEFAULT_WORKDAYS_PER_WEEK,
    resolve_tz,
    resolve_workdays_per_week,
    to_aware_dt,
    weekly_nominal_hours,
)
from engine.contracts import ShopfloorCapacityFeedbackRecord, ShopfloorWoFeedbackRecord
from engine.scenario_loader import CaseBundle

SIMIO_CONTRACT_VERSION = "1.0"

ISA95_INPUT_TABLES: tuple[str, ...] = (
    "Resources",
    "RoutingDestinations",
    "Materials",
    "MaterialLots",
    "ManufacturingOrders",
    "Routings",
    "BillOfMaterials",
    "WorkInProcess",
)

ISA95_OUTPUT_TABLES: tuple[str, ...] = ("ManufacturingOrdersOutput",)

ISA95_LOG_TYPES: tuple[str, ...] = (
    "ResourceUsage",
    "ResourceState",
    "ResourceCapacity",
    "Constraint",
    "MaterialUsage",
    "TransporterUsage",
)

SimioRunMode = Literal["plan", "sim", "experiment"]
SimioRoutingMode = Literal["product", "order"]


class SimioContractError(ValueError):
    """Simio ISA-95 输入输出契约缺失、RunId 错配或守恒校验失败异常。"""


@dataclass
class SimioIsa95Package:
    """面向 Simio 的标准化 ISA-95 交换数据包（与物理传输方式无关）。"""

    run_id: str
    case_id: str
    scenario_id: str
    horizon_start: str
    horizon_end: str
    timezone: str
    mode: SimioRunMode
    routing_mode: SimioRoutingMode
    schema_version: str
    input_hash: str
    tables: dict[str, pd.DataFrame]
    changeover_matrix: pd.DataFrame
    factory_id: str | None = None
    material_warnings: list[str] = field(default_factory=list)
    workdays_per_week: float = DEFAULT_WORKDAYS_PER_WEEK

    def to_manifest(self) -> dict[str, Any]:
        """导出供文件包与 Web API 共用的批次清单字典。"""
        return {
            "run_id": self.run_id,
            "case_id": self.case_id,
            "scenario_id": self.scenario_id,
            "factory_id": self.factory_id,
            "horizon_start": self.horizon_start,
            "horizon_end": self.horizon_end,
            "timezone": self.timezone,
            "mode": self.mode,
            "routing_mode": self.routing_mode,
            "schema_version": self.schema_version,
            "input_hash": self.input_hash,
            "input_tables": {name: int(len(df)) for name, df in self.tables.items()},
            "changeover_matrix_size": int(len(self.changeover_matrix)),
            "material_warnings": list(self.material_warnings),
        }


def _compute_package_hash(
    tables: dict[str, pd.DataFrame],
    changeover_matrix: pd.DataFrame,
    meta: dict[str, Any],
) -> str:
    hasher = hashlib.sha256()
    hasher.update(json.dumps(meta, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    for name in sorted(tables.keys()):
        hasher.update(name.encode("utf-8"))
        df = tables[name]
        payload = df.to_json(orient="records", date_format="iso")
        hasher.update(payload.encode("utf-8"))
    hasher.update(changeover_matrix.to_json(orient="split").encode("utf-8"))
    return hasher.hexdigest()[:16]


def _normalize_wip_table(wip_df: Any) -> pd.DataFrame:
    cols = [
        "OrderId",
        "CurrentRouteNumber",
        "CurrentResource",
        "FractionOfSetupCompleted",
        "CompletedQuantity",
        "AccruedCost",
    ]
    if wip_df is None or not isinstance(wip_df, pd.DataFrame) or wip_df.empty:
        return pd.DataFrame(columns=cols)
    out = wip_df.copy()
    for col in cols:
        if col not in out.columns:
            out[col] = 0 if col in ("CurrentRouteNumber",) else (0.0 if col != "OrderId" and col != "CurrentResource" else "")
    return out[cols]


def _build_changeover_square(bundle: CaseBundle) -> pd.DataFrame:
    skus: list[str] = []
    if not bundle.products.empty:
        skus = sorted({str(x) for x in bundle.products["sku_id"].tolist()})
    if not bundle.changeover_matrix.empty:
        extra = {str(x) for x in bundle.changeover_matrix["from_sku_id"].tolist()} | {
            str(x) for x in bundle.changeover_matrix["to_sku_id"].tolist()
        }
        skus = sorted(set(skus) | extra)
    if not skus:
        return pd.DataFrame()
    mat = pd.DataFrame(0.0, index=skus, columns=skus, dtype=float)
    mat.index.name = "FromSku"
    if not bundle.changeover_matrix.empty:
        for _, r in bundle.changeover_matrix.iterrows():
            f_sku = str(r["from_sku_id"])
            t_sku = str(r["to_sku_id"])
            if f_sku != t_sku:
                # 对齐 Simio MaterialColorMatrix 默认时间单位 (Hours)
                mat.loc[f_sku, t_sku] = round(float(r["changeover_minutes"]) / 60.0, 6)
    return mat


def build_isa95_package(
    bundle: CaseBundle,
    orders: pd.DataFrame,
    shopfloor_params: dict[str, Any] | None = None,
) -> SimioIsa95Package:
    """将 Anylo ``CaseBundle`` 与生产工单转换为 Simio ISA-95 标准数据表包。"""
    params = dict(shopfloor_params or {})
    mode_raw = str(params.get("mode", "plan")).strip().lower()
    if mode_raw not in ("plan", "sim", "experiment"):
        raise SimioContractError(f"不支持的 Simio 运行口径 mode={mode_raw}，应为 plan|sim|experiment")
    mode: SimioRunMode = mode_raw  # type: ignore[assignment]

    routing_raw = str(params.get("routing_mode", "product")).strip().lower()
    if routing_raw not in ("product", "order"):
        raise SimioContractError(f"不支持的路由模式 routing_mode={routing_raw}，应为 product|order")
    routing_mode: SimioRoutingMode = routing_raw  # type: ignore[assignment]

    target_factory_raw = params.get("factory_id")
    target_factory_id: str | None = (
        str(target_factory_raw).strip() if target_factory_raw is not None and str(target_factory_raw).strip() else None
    )

    all_factory_ids = (
        {
            str(s["site_id"])
            for _, s in bundle.sites[bundle.sites["site_type"] == "FACTORY"].iterrows()
        }
        if not bundle.sites.empty
        else set()
    )
    if target_factory_id is not None and all_factory_ids and target_factory_id not in all_factory_ids:
        raise SimioContractError(f"单厂切片指定的 factory_id='{target_factory_id}' 不存在于 sites 中")

    run_id = str(
        params.get("run_id")
        or (orders["run_id"].iloc[0] if isinstance(orders, pd.DataFrame) and not orders.empty and "run_id" in orders.columns else "")
        or (f"SIMIO_{bundle.scenario_id}_{target_factory_id}" if target_factory_id else f"SIMIO_{bundle.scenario_id}")
    )

    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start_dt = to_aware_dt(bundle.manifest.horizon_start, tz)
    horizon_end_dt = horizon_start_dt + timedelta(days=int(bundle.manifest.horizon_weeks) * 7)

    # 预索引制造能力边（优先使用纯图边表）
    mfg_edges_df = getattr(bundle, "manufacturing_edges", pd.DataFrame())
    if target_factory_id is not None and mfg_edges_df is not None and not mfg_edges_df.empty:
        mfg_edges_df = mfg_edges_df[mfg_edges_df["factory_id"].astype(str) == target_factory_id]

    mfg_by_fac_sku: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if mfg_edges_df is not None and not mfg_edges_df.empty:
        for _, mr in mfg_edges_df.sort_values(["priority_rank", "line_id"]).iterrows():
            fid_m = str(mr["factory_id"])
            lid_m = str(mr["line_id"])
            sku_m = str(mr["sku_id"])
            mfg_by_fac_sku.setdefault((fid_m, sku_m), []).append(
                {
                    "line_id": lid_m,
                    "factory_id": fid_m,
                    "rate": max(1.0, float(mr["rate_units_per_hour"])),
                    "proc_cost": float(mr.get("processing_cost_cny_per_unit", 0.0)),
                }
            )

    # 1. Resources & RoutingDestinations（按 factory_id 隔离，杜绝跨厂串单）
    lines_df = bundle.production_lines
    if target_factory_id is not None and not lines_df.empty:
        lines_df = lines_df[lines_df["factory_id"].astype(str) == target_factory_id]

    res_rows: list[dict[str, Any]] = []
    dest_rows: list[dict[str, Any]] = []
    lines_by_fac: dict[str, list[dict[str, Any]]] = {}
    all_lines: list[dict[str, Any]] = []
    line_info_by_id: dict[str, dict[str, Any]] = {}
    fac_group_to_lines: dict[tuple[str, str], list[dict[str, Any]]] = {}
    sku_fam_map = (
        {str(r["sku_id"]): str(r["product_family"]) for _, r in bundle.products.iterrows()}
        if not bundle.products.empty
        else {}
    )
    for line_idx, (_, lr) in enumerate(lines_df.iterrows()):
        lid = str(lr["line_id"])
        fid = str(lr["factory_id"])
        shift_h = float(lr["daily_shift_hours"])
        rate = max(1.0, float(lr.get("rate_units_per_hour", 100.0) or 100.0))
        fams = sorted({x.strip() for x in str(lr.get("supported_families", "")).split(";") if x.strip()})
        sku_wl = sorted(
            {x.strip() for x in str(lr.get("supported_skus", "") if pd.notna(lr.get("supported_skus")) else "").split(";") if x.strip()}
        )
        line_info = {
            "line_id": lid,
            "factory_id": fid,
            "supported_families": set(fams),
            "supported_skus": set(sku_wl),
            "rate": rate,
            "daily_shift_hours": shift_h,
            "cost_rate": float(lr.get("processing_cost_cny_per_unit", 0.0) or 0.0) * rate,
        }
        lines_by_fac.setdefault(fid, []).append(line_info)
        all_lines.append(line_info)
        line_info_by_id[lid] = line_info
        if not mfg_by_fac_sku:
            for fam in fams or ["DEFAULT"]:
                fac_group_to_lines.setdefault((fid, fam), []).append(line_info)
        grid_x = -2.0 + (line_idx % 4) * 5.0
        grid_z = 2.0 + (line_idx // 4) * 4.0
        res_rows.append(
            {
                "ResourceName": lid,
                "Description": str(lr.get("line_name", lid)),
                "DisplayCategory": fid,
                "ObjectType": "SchedServer",
                "XLocation": grid_x,
                "ZLocation": grid_z,
                "WorkSchedule": str(params.get("work_schedule_name", "5DayWeek") or ""),
                "Capacity": 1,
                "CostRate": round(line_info["cost_rate"], 4),
                "ChangeoverMatrix": "MaterialColorMatrix",
                "SecondaryResourceName": "",
                "FactoryId": fid,
                "SupportedFamilies": str(lr.get("supported_families", "")),
                "DailyShiftHours": shift_h,
                "RateUnitsPerHour": rate,
            }
        )

    # 若存在 manufacturing_edges，则按 (factory_id, sku_id) 建隔离路由枢纽 WC_<fid>_<sku>
    if mfg_by_fac_sku:
        for (fid_m, sku_m), edges_m in sorted(mfg_by_fac_sku.items()):
            for em in edges_m:
                if em["line_id"] in line_info_by_id:
                    fac_group_to_lines.setdefault((fid_m, sku_m), []).append(line_info_by_id[em["line_id"]])

    hub_by_fac_key: dict[tuple[str, str], str] = {}
    for hub_idx, ((fid_h, key_h), matched_lines) in enumerate(sorted(fac_group_to_lines.items())):
        hub_name = f"WC_{fid_h}_{key_h}"
        hub_by_fac_key[(fid_h, key_h)] = hub_name
        res_rows.append(
            {
                "ResourceName": hub_name,
                "Description": f"Isolated routing hub for {fid_h} / {key_h}",
                "DisplayCategory": "RoutingHub",
                "ObjectType": "SchedTransferNode",
                "XLocation": -8.0,
                "ZLocation": 2.0 + hub_idx * 3.0,
                "WorkSchedule": str(params.get("hub_work_schedule_name", "") or ""),
                "Capacity": 1,
                "CostRate": 0.0,
                "ChangeoverMatrix": "",
                "SecondaryResourceName": "",
                "FactoryId": fid_h,
                "SupportedFamilies": key_h if mfg_by_fac_sku else key_h,
                "DailyShiftHours": 24.0,
                "RateUnitsPerHour": 0.0,
            }
        )
        seen_dests: set[str] = set()
        for ln in matched_lines:
            node_ref = f"Input@{ln['line_id']}"
            if node_ref not in seen_dests:
                seen_dests.add(node_ref)
                dest_rows.append({"ResourceName": hub_name, "Node": node_ref})

    resources_df = pd.DataFrame(
        res_rows,
        columns=[
            "ResourceName",
            "Description",
            "DisplayCategory",
            "ObjectType",
            "XLocation",
            "ZLocation",
            "WorkSchedule",
            "Capacity",
            "CostRate",
            "ChangeoverMatrix",
            "SecondaryResourceName",
            "FactoryId",
            "SupportedFamilies",
            "DailyShiftHours",
            "RateUnitsPerHour",
        ],
    )
    destinations_df = pd.DataFrame(dest_rows, columns=["ResourceName", "Node"])

    # 2. Materials & MaterialLots
    bom_components: set[str] = (
        {str(x) for x in bundle.bom["component_sku_id"].tolist()} if not bundle.bom.empty else set()
    )
    sup_src_df = bundle.supply_edges if not bundle.supply_edges.empty else bundle.supplier_catalog
    supplier_skus: set[str] = (
        {str(x) for x in sup_src_df["raw_sku_id"].tolist()}
        if not sup_src_df.empty
        else set()
    )
    raw_skus = bom_components | supplier_skus
    factory_ids = (
        {target_factory_id}
        if target_factory_id is not None
        else all_factory_ids
    )
    stocked_raw_skus: set[str] = set()
    lot_rows: list[dict[str, Any]] = []
    if not bundle.inventory_policies.empty:
        for _, inv in bundle.inventory_policies.iterrows():
            fid = str(inv["facility_id"])
            sku = str(inv["sku_id"])
            qty = float(inv["initial_on_hand"])
            if fid in factory_ids and qty > 0:
                stocked_raw_skus.add(sku)
                lot_rows.append(
                    {
                        "MaterialName": sku,
                        "LotId": "",
                        "Quantity": round(qty, 4),
                        "FactoryId": fid,
                    }
                )

    enforce_material_lots = bool(params.get("enforce_material_lots", True))

    # 自产半成品判定：BOM 组件中本身被制造（出现在 BOM 成品侧 / 制造能力边 / 当前工单）
    manufactured_skus: set[str] = set()
    if not bundle.bom.empty:
        manufactured_skus |= {str(x) for x in bundle.bom["finished_sku_id"].tolist()}
    if mfg_edges_df is not None and not mfg_edges_df.empty:
        manufactured_skus |= {str(x) for x in mfg_edges_df["sku_id"].tolist()}
    if isinstance(orders, pd.DataFrame) and not orders.empty and "sku_id" in orders.columns:
        manufactured_skus |= {str(x) for x in orders["sku_id"].tolist()}
    semi_finished_skus = {c for c in bom_components if c in manufactured_skus}

    # 额外声明的供给批（上游已完工的半成品或外部已到货原料）
    extra_supply_skus: set[str] = set()
    for item in params.get("semi_supply_lots") or []:
        if not isinstance(item, dict):
            continue
        m_name = str(item.get("MaterialName") or item.get("sku_id") or "").strip()
        qty_v = float(item.get("Quantity", item.get("quantity", 0.0)) or 0.0)
        if not m_name or qty_v <= 0:
            continue
        extra_supply_skus.add(m_name)
        lot_rows.append(
            {
                "MaterialName": m_name,
                "LotId": str(item.get("LotId") or item.get("lot_id") or ""),
                "Quantity": round(qty_v, 4),
                "FactoryId": str(
                    item.get("FactoryId") or item.get("factory_id") or (target_factory_id or "")
                ),
            }
        )
    supplied_skus = stocked_raw_skus | extra_supply_skus
    mat_rows: list[dict[str, Any]] = []
    sku_family: dict[str, str] = dict(sku_fam_map)
    for _, pr in bundle.products.iterrows():
        sku = str(pr["sku_id"])
        fam = str(pr["product_family"])
        sku_family[sku] = fam
        is_raw = sku in raw_skus
        is_semi = sku in semi_finished_skus
        if is_semi:
            inf_avail = False  # 自产半成品一律受物料约束，禁止下游凭空开工
        elif is_raw:
            inf_avail = bool(not enforce_material_lots or sku not in supplied_skus)
        else:
            inf_avail = False
        u_val = pr.get("unit_value")
        mat_cost = float(u_val) if pd.notna(u_val) else 0.0
        mat_rows.append(
            {
                "MaterialName": sku,
                "DisplayCategory": fam,
                "MaterialClass": "RawMaterial" if is_raw else "FinishedGood",
                "InfiniteAvailability": inf_avail,
                "MaterialCost": round(mat_cost, 4),
                "MaterialColor": sku,
                "GanttColor": "SlateGray" if is_raw else "SteelBlue",
            }
        )
    materials_df = pd.DataFrame(
        mat_rows,
        columns=[
            "MaterialName",
            "DisplayCategory",
            "MaterialClass",
            "InfiniteAvailability",
            "MaterialCost",
            "MaterialColor",
            "GanttColor",
        ],
    )
    material_lots_df = pd.DataFrame(lot_rows, columns=["MaterialName", "LotId", "Quantity", "FactoryId"])

    # 3. ManufacturingOrders（若指定 factory_id 则仅导出该厂工单）
    mo_rows: list[dict[str, Any]] = []
    filtered_orders = orders
    if target_factory_id is not None and isinstance(orders, pd.DataFrame) and not orders.empty:
        filtered_orders = orders[orders["factory_id"].astype(str) == target_factory_id]
    if isinstance(filtered_orders, pd.DataFrame) and not filtered_orders.empty:
        for _, o in filtered_orders.iterrows():
            rel_dt = to_aware_dt(o["earliest_start_at"], tz)
            due_dt = to_aware_dt(o["shopfloor_due_at"], tz)
            mo_rows.append(
                {
                    "Enabled": True,
                    "OrderId": str(o["wo_id"]),
                    "MaterialName": str(o["sku_id"]),
                    "ReleaseDate": rel_dt.replace(tzinfo=None).isoformat(),
                    "DueDate": due_dt.replace(tzinfo=None).isoformat(),
                    "OrderStatus": "New",
                    "Priority": int(o.get("priority", 1)),
                    "Quantity": float(o["planned_qty"]),
                    "TraceId": str(o["trace_id"]),
                    "RunId": run_id,
                    "FactoryId": str(o["factory_id"]),
                }
            )
    orders_df = pd.DataFrame(
        mo_rows,
        columns=[
            "Enabled",
            "OrderId",
            "MaterialName",
            "ReleaseDate",
            "DueDate",
            "OrderStatus",
            "Priority",
            "Quantity",
            "TraceId",
            "RunId",
            "FactoryId",
        ],
    )

    # 4. Routings & BillOfMaterials（严格匹配制造边，禁止兜底；多厂使用隔离枢纽 WC_<fid>_<key>）
    routing_rows: list[dict[str, Any]] = []
    routing_keys_by_sku: dict[str, list[str]] = {}
    if routing_mode == "product":
        order_skus = (
            {str(x) for x in filtered_orders["sku_id"].tolist()}
            if isinstance(filtered_orders, pd.DataFrame) and not filtered_orders.empty
            else set()
        )
        fg_skus = sorted(
            {
                str(pr["sku_id"])
                for _, pr in bundle.products.iterrows()
                if str(pr["sku_id"]) not in raw_skus or str(pr["sku_id"]) in order_skus
            }
            | order_skus
        )
        active_fids = sorted(lines_by_fac.keys())
        for fid in active_fids:
            fac_lines = lines_by_fac[fid]
            for sku in fg_skus:
                fam = sku_family.get(sku, "")
                if mfg_by_fac_sku:
                    matched_edges = mfg_by_fac_sku.get((fid, sku), [])
                    matched = [line_info_by_id[em["line_id"]] for em in matched_edges if em["line_id"] in line_info_by_id]
                else:
                    matched = [
                        ln
                        for ln in fac_lines
                        if (ln["supported_skus"] and sku in ln["supported_skus"])
                        or (not ln["supported_skus"] and ln["supported_families"] and fam in ln["supported_families"])
                    ]
                if not matched:
                    continue
                if mfg_by_fac_sku:
                    avg_rate = sum(em["rate"] for em in mfg_by_fac_sku[(fid, sku)]) / len(mfg_by_fac_sku[(fid, sku)])
                    hub_name = hub_by_fac_key.get((fid, sku)) or f"WC_{fid}_{sku}"
                else:
                    avg_rate = sum(ln["rate"] for ln in matched) / len(matched)
                    hub_name = hub_by_fac_key.get((fid, fam)) or f"WC_{fid}_{fam}"
                primary_ln = matched[0]
                prefix = "" if len(active_fids) == 1 else f"{fid}_"
                rkey_op = f"{prefix}{sku}_10"
                routing_keys_by_sku.setdefault(sku, []).append(rkey_op)
                routing_rows.append(
                    {
                        "RoutingKey": rkey_op,
                        "Sequence": hub_name,
                        "MaterialName": sku,
                        "RouteNumber": 10,
                        "SetupTime": 0.0,
                        "ProcessTime": round(1.0 / max(1.0, avg_rate), 6),
                        "FactoryId": fid,
                        "ResourceName": primary_ln["line_id"],
                    }
                )
                routing_rows.append(
                    {
                        "RoutingKey": f"{prefix}{sku}_20",
                        "Sequence": "Ship",
                        "MaterialName": sku,
                        "RouteNumber": 20,
                        "SetupTime": 0.0,
                        "ProcessTime": 0.0,
                        "FactoryId": fid,
                        "ResourceName": "Ship",
                    }
                )

        # 严格拦截：若工单中的 (factory_id, sku_id) 没有任何制造路由资质，直接抛 SimioContractError
        if isinstance(filtered_orders, pd.DataFrame) and not filtered_orders.empty:
            valid_fac_sku_pairs = {(r["FactoryId"], r["MaterialName"]) for r in routing_rows}
            for _, mo_chk in filtered_orders.iterrows():
                pair = (str(mo_chk["factory_id"]), str(mo_chk["sku_id"]))
                if pair not in valid_fac_sku_pairs:
                    raise SimioContractError(
                        f"工单 {mo_chk['wo_id']} 指派工厂 {pair[0]} 生产 {pair[1]}，但该厂无对应制造能力边/产线资质 (Deny by Default)"
                    )

        routings_df = pd.DataFrame(
            routing_rows,
            columns=[
                "RoutingKey",
                "Sequence",
                "MaterialName",
                "RouteNumber",
                "SetupTime",
                "ProcessTime",
                "FactoryId",
                "ResourceName",
            ],
        )
    else:
        for _, mo in orders_df.iterrows():
            wo_id = str(mo["OrderId"])
            sku = str(mo["MaterialName"])
            fid = str(mo["FactoryId"])
            fam = sku_family.get(sku, "")
            fac_lines = lines_by_fac.get(fid, [])
            if mfg_by_fac_sku:
                matched_edges = mfg_by_fac_sku.get((fid, sku), [])
                matched = [
                    {**line_info_by_id[em["line_id"]], "rate": em["rate"]}
                    for em in matched_edges
                    if em["line_id"] in line_info_by_id
                ]
            else:
                matched = [
                    ln
                    for ln in fac_lines
                    if (ln["supported_skus"] and sku in ln["supported_skus"])
                    or (not ln["supported_skus"] and ln["supported_families"] and fam in ln["supported_families"])
                ]
            if not matched:
                raise SimioContractError(
                    f"工单 {wo_id} 指派工厂 {fid} 生产 {sku}，但该厂无对应制造能力边/产线资质 (Deny by Default)"
                )
            hub_seq = (
                hub_by_fac_key.get((fid, sku), f"WC_{fid}_{sku}")
                if mfg_by_fac_sku
                else hub_by_fac_key.get((fid, fam), f"WC_{fid}_{fam}")
            )
            for idx, ln in enumerate(matched, start=1):
                rkey = f"{wo_id}@{ln['line_id']}"
                routing_keys_by_sku.setdefault(sku, []).append(rkey)
                routing_rows.append(
                    {
                        "RoutingKey": rkey,
                        "Sequence": hub_seq,
                        "OrderId": wo_id,
                        "OperationNumber": idx,
                        "MaterialName": sku,
                        "SetupTime": 0.0,
                        "ProcessTime": round(1.0 / max(1.0, ln["rate"]), 6),
                        "FactoryId": fid,
                        "ResourceName": ln["line_id"],
                    }
                )
        routings_df = pd.DataFrame(
            routing_rows,
            columns=[
                "RoutingKey",
                "Sequence",
                "OrderId",
                "OperationNumber",
                "MaterialName",
                "SetupTime",
                "ProcessTime",
                "FactoryId",
                "ResourceName",
            ],
        )

    bom_rows: list[dict[str, Any]] = []
    if not bundle.bom.empty:
        for _, br in bundle.bom.iterrows():
            fg = str(br["finished_sku_id"])
            comp = str(br["component_sku_id"])
            comp_qty = float(br["component_qty"])
            for rkey in routing_keys_by_sku.get(fg, []):
                bom_rows.append(
                    {
                        "RoutingKey": rkey,
                        "ComponentMaterial": comp,
                        "RequiredQuantity": comp_qty,
                        "RequiredLotId": "",
                        "MaterialUse": "Consume",
                    }
                )
    bom_df = pd.DataFrame(
        bom_rows,
        columns=["RoutingKey", "ComponentMaterial", "RequiredQuantity", "RequiredLotId", "MaterialUse"],
    )

    # 半成品供给门禁：被当前工单实际消耗的自产半成品必须有料（初始库存或显式供给批），
    # 否则下游产线会在上游完工前“凭空开工”。
    bom_by_fg: dict[str, list[str]] = {}
    if not bundle.bom.empty:
        for _, br in bundle.bom.iterrows():
            bom_by_fg.setdefault(str(br["finished_sku_id"]), []).append(str(br["component_sku_id"]))
    needed_components = {
        comp for fg in routing_keys_by_sku for comp in bom_by_fg.get(fg, [])
    }
    missing_semi = sorted(c for c in needed_components if c in semi_finished_skus and c not in supplied_skus)
    material_warnings: list[str] = []
    if missing_semi:
        if bool(params.get("allow_unstocked_semi_finished", False)):
            material_warnings.append(
                "自产半成品无供给批但已显式放行（allow_unstocked_semi_finished=True）: "
                + ", ".join(missing_semi)
            )
        else:
            raise SimioContractError(
                "以下自产半成品组件既无初始库存也未声明上游供给批，禁止下游凭空开工: "
                + ", ".join(missing_semi)
                + "（请补充 inventory_policies 初始库存，或通过 semi_supply_lots 传入上游供给批）"
            )
    if enforce_material_lots:
        unstocked_raw = sorted(
            c
            for c in needed_components
            if c in raw_skus and c not in semi_finished_skus and c not in supplied_skus
        )
        if unstocked_raw:
            material_warnings.append("外购原料无初始库存，仍按无限供应处理: " + ", ".join(unstocked_raw))

    wip_df = _normalize_wip_table(params.get("wip_snapshot"))
    co_matrix = _build_changeover_square(bundle)

    tables: dict[str, pd.DataFrame] = {
        "Resources": resources_df,
        "RoutingDestinations": destinations_df,
        "Materials": materials_df,
        "MaterialLots": material_lots_df,
        "ManufacturingOrders": orders_df,
        "Routings": routings_df,
        "BillOfMaterials": bom_df,
        "WorkInProcess": wip_df,
    }
    input_hash = _compute_package_hash(
        tables,
        co_matrix,
        {
            "run_id": run_id,
            "case_id": bundle.manifest.case_id,
            "scenario_id": bundle.scenario_id,
            "factory_id": target_factory_id,
            "horizon_start": horizon_start_dt.isoformat(),
            "horizon_end": horizon_end_dt.isoformat(),
            "mode": mode,
            "routing_mode": routing_mode,
            "schema_version": SIMIO_CONTRACT_VERSION,
        },
    )

    return SimioIsa95Package(
        run_id=run_id,
        case_id=bundle.manifest.case_id,
        scenario_id=bundle.scenario_id,
        factory_id=target_factory_id,
        horizon_start=horizon_start_dt.isoformat(),
        horizon_end=horizon_end_dt.isoformat(),
        timezone=bundle.manifest.timezone,
        mode=mode,
        routing_mode=routing_mode,
        schema_version=SIMIO_CONTRACT_VERSION,
        input_hash=input_hash,
        tables=tables,
        changeover_matrix=co_matrix,
        material_warnings=material_warnings,
        workdays_per_week=resolve_workdays_per_week(params.get("workdays_per_week")),
    )


def _normalize_output_columns(df: pd.DataFrame) -> pd.DataFrame:
    """统一剥离 ``_Plan`` 后缀并归一化核心字段名。"""
    if df is None or df.empty:
        return pd.DataFrame()
    rename_map: dict[str, str] = {}
    alias_lookup = {
        "orderid": "OrderId",
        "orderid_plan": "OrderId",
        "routingkey": "RoutingKey",
        "routingkey_plan": "RoutingKey",
        "scheduledresource": "ScheduledResource",
        "scheduledresource_plan": "ScheduledResource",
        "scheduledstarttime": "ScheduledStartTime",
        "scheduledstarttime_plan": "ScheduledStartTime",
        "scheduledendtime": "ScheduledEndTime",
        "scheduledendtime_plan": "ScheduledEndTime",
        "scheduledquantity": "ScheduledQuantity",
        "scheduledquantity_plan": "ScheduledQuantity",
        "runid": "RunId",
        "runid_plan": "RunId",
        "traceid": "TraceId",
        "traceid_plan": "TraceId",
        "setupminutes": "SetupMinutes",
        "changeoverminutes": "ChangeoverMinutes",
        "shipdate": "ShipDate",
        "shipdate_plan": "ShipDate",
    }
    for col in df.columns:
        key = str(col).strip().lower().replace(" ", "")
        if key in alias_lookup:
            target = alias_lookup[key]
            if target not in rename_map.values():
                rename_map[col] = target
    return df.rename(columns=rename_map)


def _first_present(row: dict[str, Any], candidates: tuple[str, ...]) -> Any:
    for c in candidates:
        if c in row and pd.notna(row[c]) and str(row[c]).strip() != "":
            return row[c]
    return None


def _duration_minutes_from_log_row(row: dict[str, Any], tz: Any) -> float:
    for col in ("DurationMinutes", "ChangeoverMinutes", "SetupMinutes", "WaitMinutes", "DelayMinutes"):
        if col in row and pd.notna(row[col]) and str(row[col]).strip() != "":
            return max(0.0, float(row[col]))
    for col in ("DurationHours", "Duration"):
        if col in row and pd.notna(row[col]) and str(row[col]).strip() != "":
            return max(0.0, float(row[col]) * 60.0)
    s_raw = _first_present(row, ("StartTime", "OccurredAt", "BeginTime"))
    e_raw = _first_present(row, ("EndTime", "ClearedAt", "FinishTime"))
    if s_raw is not None and e_raw is not None:
        s_dt = to_aware_dt(s_raw, tz)
        e_dt = to_aware_dt(e_raw, tz)
        return max(0.0, (e_dt - s_dt).total_seconds() / 60.0)
    return 0.0


def _week_period_id(dt: datetime, horizon_start: datetime, horizon_weeks: int) -> str:
    wk = int((dt - horizon_start).total_seconds() // (7 * 86400)) + 1
    clamped = min(max(1, wk), horizon_weeks)
    return f"W{clamped:02d}"


def _allocate_interval_across_weeks(
    s_dt: datetime,
    e_dt: datetime,
    total_val: float,
    horizon_start: datetime,
    horizon_weeks: int,
) -> list[tuple[str, float]]:
    """按周时间窗精确切分跨周区间的工时或产能数值。"""
    if total_val <= 0.0:
        return []
    total_sec = (e_dt - s_dt).total_seconds()
    if total_sec <= 0.0:
        return [(_week_period_id(s_dt, horizon_start, horizon_weeks), total_val)]
    allocs: list[tuple[str, float]] = []
    for wk in range(1, horizon_weeks + 1):
        w_s = horizon_start + timedelta(days=(wk - 1) * 7)
        w_e = horizon_start + timedelta(days=wk * 7)
        ov_s = max(s_dt, w_s)
        ov_e = min(e_dt, w_e)
        if ov_e > ov_s:
            ratio = (ov_e - ov_s).total_seconds() / total_sec
            allocs.append((f"W{wk:02d}", total_val * ratio))
    return allocs


def _classify_reason_token(text: str) -> str | None:
    low = text.lower()
    if any(k in low for k in ("break", "fail", "repair", "down", "fault")):
        return "BREAKDOWN"
    if any(k in low for k in ("material", "short", "stock", "component", "lot")):
        return "MATERIAL_SHORT"
    if any(k in low for k in ("setup", "changeover")):
        return "CHANGEOVER"
    if any(k in low for k in ("wip", "block", "buffer", "queue", "congest", "transporter", "destination", "resourcecapacity")):
        return "WIP_BLOCK"
    return None


def parse_isa95_outputs(
    package: SimioIsa95Package,
    outputs: dict[str, pd.DataFrame],
    logs: dict[str, pd.DataFrame],
    bundle: CaseBundle,
    orders: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """将 Simio 输出表与原生日志映射为标准 ``(wo_feedback_df, capacity_feedback_df)`` 并执行强校验。"""
    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    horizon_weeks = int(bundle.manifest.horizon_weeks)

    # 1. 选择工单调度输出主表（ProductBased -> ManufacturingOrdersOutput；OrderBased -> Routings）
    primary_raw = outputs.get("ManufacturingOrdersOutput")
    if primary_raw is None or primary_raw.empty:
        if package.routing_mode == "order" and "Routings" in outputs and not outputs["Routings"].empty:
            primary_raw = outputs["Routings"]
        elif "ManufacturingOrders" in outputs and not outputs["ManufacturingOrders"].empty:
            primary_raw = outputs["ManufacturingOrders"]

    orders_is_empty = orders is None or orders.empty
    if (primary_raw is None or primary_raw.empty) and not orders_is_empty:
        raise SimioContractError("Simio 输出缺少非空的 ManufacturingOrdersOutput（或按单 Routings 排程结果）")

    # 校验所有输出表中的 RunId（若携带）
    for tbl_name, raw_df in outputs.items():
        norm_check = _normalize_output_columns(raw_df)
        if not norm_check.empty and "RunId" in norm_check.columns:
            bad = [
                str(v)
                for v in norm_check["RunId"].dropna().tolist()
                if str(v).strip() and str(v).strip() != package.run_id
            ]
            if bad:
                raise SimioContractError(
                    f"输出表 {tbl_name} 的 RunId={bad[0]} 与预期 {package.run_id} 不一致"
                )

    norm_out = _normalize_output_columns(primary_raw) if primary_raw is not None else pd.DataFrame()
    if not norm_out.empty and "OrderId" not in norm_out.columns:
        raise SimioContractError("Simio 输出主表缺少 OrderId 列")

    # 2. 解析日志（Setup/Changeover、Breakdown、MaterialShort、WIPBlock、ResourceCapacity）
    wo_co_mins: dict[str, float] = {}
    wo_reasons: dict[str, set[str]] = {}
    line_week_co_h: dict[tuple[str, str], float] = {}
    line_week_dt_h: dict[tuple[str, str], float] = {}
    line_week_nominal_h: dict[tuple[str, str], float] = {}

    line_to_factory = {
        str(r["line_id"]): str(r["factory_id"]) for _, r in bundle.production_lines.iterrows()
    }
    line_shift_hours = {
        str(r["line_id"]): max(1.0, float(r["daily_shift_hours"]))
        for _, r in bundle.production_lines.iterrows()
    }

    # 2a. ResourceUsage & ResourceState
    res_setup_intervals: dict[str, list[tuple[datetime, datetime, float]]] = {}
    for log_name in ("ResourceUsage", "ResourceState"):
        ldf = logs.get(log_name)
        if ldf is None or ldf.empty:
            continue
        for row in ldf.to_dict("records"):
            res_name = str(_first_present(row, ("ResourceName", "Resource", "ObjectName")) or "").strip()
            oid = str(_first_present(row, ("OrderId", "EntityName", "ManufacturingOrder")) or "").strip()
            tag = " ".join(
                str(_first_present(row, (col,)) or "")
                for col in ("UsageType", "StateName", "Reason", "Activity", "TaskType")
            ).strip()
            dur_mins = _duration_minutes_from_log_row(row, tz)
            cls = _classify_reason_token(tag)
            s_raw = _first_present(row, ("StartTime", "OccurredAt", "BeginTime"))
            e_raw = _first_present(row, ("EndTime", "ClearedAt", "FinishTime"))
            s_dt = to_aware_dt(s_raw, tz) if s_raw is not None else None
            e_dt = to_aware_dt(e_raw, tz) if e_raw is not None else None
            if s_dt is not None and e_dt is not None and e_dt > s_dt and e_dt.year < 9999:
                week_splits = _allocate_interval_across_weeks(s_dt, e_dt, dur_mins / 60.0, horizon_start, horizon_weeks)
            else:
                pid = (
                    _week_period_id(s_dt, horizon_start, horizon_weeks)
                    if s_dt is not None
                    else (str(row.get("PeriodId")).strip() if row.get("PeriodId") else "W01")
                )
                week_splits = [(pid, dur_mins / 60.0)]

            if cls == "CHANGEOVER":
                if oid:
                    wo_co_mins[oid] = wo_co_mins.get(oid, 0.0) + dur_mins
                    wo_reasons.setdefault(oid, set()).add("CHANGEOVER")
                elif res_name and s_dt is not None and e_dt is not None:
                    res_setup_intervals.setdefault(res_name, []).append((s_dt, e_dt, dur_mins))
                if res_name:
                    for pid, val_h in week_splits:
                        line_week_co_h[(res_name, pid)] = line_week_co_h.get((res_name, pid), 0.0) + val_h
            elif cls == "BREAKDOWN":
                if oid:
                    wo_reasons.setdefault(oid, set()).add("BREAKDOWN")
                if res_name:
                    for pid, val_h in week_splits:
                        line_week_dt_h[(res_name, pid)] = line_week_dt_h.get((res_name, pid), 0.0) + val_h
            elif cls == "WIP_BLOCK" and oid:
                wo_reasons.setdefault(oid, set()).add("WIP_BLOCK")

    # 2b. Constraint / MaterialUsage / TransporterUsage
    for log_name, default_reason in (
        ("Constraint", None),
        ("MaterialUsage", "MATERIAL_SHORT"),
        ("TransporterUsage", "WIP_BLOCK"),
    ):
        ldf = logs.get(log_name)
        if ldf is None or ldf.empty:
            continue
        for row in ldf.to_dict("records"):
            oid = str(_first_present(row, ("OrderId", "EntityName", "ManufacturingOrder")) or "").strip()
            if not oid:
                continue
            tag = " ".join(
                str(_first_present(row, (col,)) or "")
                for col in ("ConstraintType", "Reason", "UsageType", "StateName", "Status")
            ).strip()
            cls = _classify_reason_token(tag)
            if cls is None and log_name == "MaterialUsage":
                short_val = _first_present(row, ("ShortageQuantity", "WaitMinutes"))
                if short_val is not None and float(short_val) > 0:
                    cls = default_reason
            if cls is None and log_name == "TransporterUsage":
                wait_val = _first_present(row, ("WaitMinutes", "BlockedMinutes", "DelayMinutes"))
                if wait_val is not None and float(wait_val) > 0:
                    cls = default_reason
            if cls is not None:
                wo_reasons.setdefault(oid, set()).add(cls)

    # 2c. ResourceCapacity（跨周区间按重叠时长精确分配）
    cap_log = logs.get("ResourceCapacity")
    if cap_log is not None and not cap_log.empty:
        for row in cap_log.to_dict("records"):
            res_name = str(_first_present(row, ("ResourceName", "Resource", "ObjectName")) or "").strip()
            if not res_name:
                continue
            nom_h = _first_present(row, ("NominalHours", "ScheduledCapacityHours", "CapacityHours"))
            if nom_h is None and "CapacityScheduled" in row and "Duration" in row:
                try:
                    nom_h = float(row["CapacityScheduled"]) * float(row["Duration"])
                except (TypeError, ValueError):
                    nom_h = None
            if nom_h is None or float(nom_h) <= 0:
                continue

            pid_raw = _first_present(row, ("PeriodId", "Period"))
            if pid_raw is not None:
                pid = str(pid_raw).strip()
                line_week_nominal_h[(res_name, pid)] = line_week_nominal_h.get((res_name, pid), 0.0) + float(nom_h)
            else:
                s_raw = _first_present(row, ("StartTime", "PeriodStart"))
                e_raw = _first_present(row, ("EndTime", "PeriodEnd"))
                s_dt = to_aware_dt(s_raw, tz) if s_raw is not None else None
                e_dt = to_aware_dt(e_raw, tz) if e_raw is not None else None
                if s_dt is not None and e_dt is not None and e_dt > s_dt and e_dt.year < 9999:
                    for pid, val_h in _allocate_interval_across_weeks(s_dt, e_dt, float(nom_h), horizon_start, horizon_weeks):
                        line_week_nominal_h[(res_name, pid)] = line_week_nominal_h.get((res_name, pid), 0.0) + val_h
                else:
                    pid = _week_period_id(s_dt, horizon_start, horizon_weeks) if s_dt is not None else "W01"
                    line_week_nominal_h[(res_name, pid)] = line_week_nominal_h.get((res_name, pid), 0.0) + float(nom_h)

    # 3. 工单级输出聚合与守恒校验
    out_by_wo: dict[str, list[dict[str, Any]]] = {}
    if not norm_out.empty:
        for row in norm_out.to_dict("records"):
            oid = str(row["OrderId"]).strip()
            out_by_wo.setdefault(oid, []).append(row)

    wo_rows: list[dict[str, Any]] = []
    used_setup_keys: set[tuple[str, int]] = set()
    if not orders_is_empty:
        for _, ord_row in orders.iterrows():
            wo_id = str(ord_row["wo_id"])
            trace_id = str(ord_row["trace_id"])
            est_dt = to_aware_dt(ord_row["earliest_start_at"], tz)
            due_dt = to_aware_dt(ord_row["shopfloor_due_at"], tz)
            planned_qty = float(ord_row["planned_qty"])

            matched_rows = out_by_wo.get(wo_id)
            if not matched_rows:
                raise SimioContractError(f"Simio 输出缺少输入工单 wo_id={wo_id}")

            starts: list[datetime] = []
            finishes: list[datetime] = []
            qty_sum = 0.0
            has_qty = False
            explicit_setup = 0.0
            assigned_lines: list[str] = []

            for mr in matched_rows:
                s_val = _first_present(mr, ("ScheduledStartTime", "ActualStartTime"))
                e_val = _first_present(mr, ("ScheduledEndTime", "ShipDate", "ActualFinishTime"))
                if s_val is None or e_val is None:
                    raise SimioContractError(f"工单 wo_id={wo_id} 缺少排程起止时间戳")
                s_dt = to_aware_dt(s_val, tz)
                e_dt = to_aware_dt(e_val, tz)
                if s_dt.year >= 9999 or e_dt.year >= 9999:
                    continue
                if e_dt < s_dt:
                    raise SimioContractError(
                        f"工单 wo_id={wo_id} 完工时间 {e_dt.isoformat()} 早于开工时间 {s_dt.isoformat()}"
                    )
                starts.append(s_dt)
                finishes.append(e_dt)

                q_val = _first_present(mr, ("ScheduledQuantity", "CompletedQuantity", "Quantity"))
                if q_val is not None:
                    has_qty = True
                    qty_sum += float(q_val)

                su_val = _first_present(mr, ("SetupMinutes", "ChangeoverMinutes"))
                if su_val is not None:
                    explicit_setup += max(0.0, float(su_val))

                r_val = _first_present(mr, ("ScheduledResource", "ResourceName"))
                if r_val is not None:
                    assigned_lines.append(str(r_val).strip())

            if not starts or not finishes:
                raise SimioContractError(f"工单 wo_id={wo_id} 仅包含未完工/哨兵时间戳，未完成实际排程")

            actual_start_dt = min(starts)
            actual_finish_dt = max(finishes)
            completed_qty = round(qty_sum if has_qty else planned_qty, 4)
            if completed_qty < 0.0:
                raise SimioContractError(f"工单 wo_id={wo_id} 完工数量为负: {completed_qty}")

            inferred_setup = 0.0
            if wo_id not in wo_co_mins and explicit_setup <= 0.0:
                for lid in assigned_lines:
                    for idx_su, (su_s, su_e, su_m) in enumerate(res_setup_intervals.get(lid, [])):
                        if (lid, idx_su) in used_setup_keys:
                            continue
                        overlap = min(actual_finish_dt, su_e) - max(actual_start_dt, su_s)
                        precedes = abs((actual_start_dt - su_e).total_seconds()) <= 2.0
                        if overlap.total_seconds() > 0.0 or precedes:
                            inferred_setup += su_m
                            used_setup_keys.add((lid, idx_su))

            co_m = round(wo_co_mins.get(wo_id, explicit_setup if explicit_setup > 0 else inferred_setup), 2)
            # 若日志仅挂在资源级而非工单级，但工单有显式换型，仍需计入周统计；如已从日志累加则不重复
            if wo_id not in wo_co_mins and explicit_setup > 0 and assigned_lines:
                pid = _week_period_id(actual_start_dt, horizon_start, horizon_weeks)
                lid = assigned_lines[0]
                if lid in line_to_factory and (lid, pid) not in line_week_co_h:
                    line_week_co_h[(lid, pid)] = explicit_setup / 60.0

            q_wait_m = round(max(0.0, (actual_start_dt - est_dt).total_seconds() / 60.0), 2)
            delay_m = round((actual_finish_dt - due_dt).total_seconds() / 60.0, 2)

            reasons = set(wo_reasons.get(wo_id, set()))
            if co_m > 0:
                reasons.add("CHANGEOVER")
            reason_code = "NONE"
            for candidate in ("BREAKDOWN", "MATERIAL_SHORT", "WIP_BLOCK", "CHANGEOVER"):
                if candidate in reasons:
                    reason_code = candidate
                    break

            record_payload = {
                "run_id": package.run_id,
                "wo_id": wo_id,
                "trace_id": trace_id,
                "adapter_level": "L2_EXTERNAL",
                "actual_start_at": actual_start_dt.isoformat(),
                "actual_finish_at": actual_finish_dt.isoformat(),
                "completed_qty": completed_qty,
                "changeover_minutes": co_m,
                "queue_wait_minutes": q_wait_m,
                "delay_minutes": delay_m,
                "delay_reason_code": reason_code,
            }
            try:
                ShopfloorWoFeedbackRecord.model_validate(record_payload)
            except ValidationError as exc:
                raise SimioContractError(f"工单反馈行校验失败 ({wo_id}): {exc}") from exc
            wo_rows.append(record_payload)

    # 4. 周级产线有效产能反馈
    cap_rows: list[dict[str, Any]] = []
    for lid, fid in line_to_factory.items():
        default_nominal = weekly_nominal_hours(
            line_shift_hours[lid], getattr(package, "workdays_per_week", None)
        )
        for wk in range(1, horizon_weeks + 1):
            pid = f"W{wk:02d}"
            nominal = round(line_week_nominal_h.get((lid, pid), default_nominal), 4)
            nominal = max(0.5, nominal)
            co_h = float(line_week_co_h.get((lid, pid), 0.0))
            dt_h = float(line_week_dt_h.get((lid, pid), 0.0))
            max_total_loss = max(0.01, nominal * 0.94)
            if co_h + dt_h > max_total_loss:
                scale = max_total_loss / (co_h + dt_h)
                co_h *= scale
                dt_h *= scale
            eff = round(max(0.05, min(1.0, (nominal - co_h - dt_h) / nominal)), 4)
            cap_payload = {
                "run_id": package.run_id,
                "factory_id": fid,
                "period_id": pid,
                "line_or_family_id": lid,
                "nominal_cap_hours": nominal,
                "changeover_loss_hours": round(co_h, 4),
                "downtime_loss_hours": round(dt_h, 4),
                "effective_cap_ratio": eff,
            }
            try:
                ShopfloorCapacityFeedbackRecord.model_validate(cap_payload)
            except ValidationError as exc:
                raise SimioContractError(f"产能反馈行校验失败 ({lid}/{pid}): {exc}") from exc
            cap_rows.append(cap_payload)

    wo_cols = [
        "run_id",
        "wo_id",
        "trace_id",
        "adapter_level",
        "actual_start_at",
        "actual_finish_at",
        "completed_qty",
        "changeover_minutes",
        "queue_wait_minutes",
        "delay_minutes",
        "delay_reason_code",
    ]
    cap_cols = [
        "run_id",
        "factory_id",
        "period_id",
        "line_or_family_id",
        "nominal_cap_hours",
        "changeover_loss_hours",
        "downtime_loss_hours",
        "effective_cap_ratio",
    ]
    return pd.DataFrame(wo_rows, columns=wo_cols), pd.DataFrame(cap_rows, columns=cap_cols)
