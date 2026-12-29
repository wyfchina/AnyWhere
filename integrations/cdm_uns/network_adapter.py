"""Anylo 模式 A/B/D 边界适配器（sc-cdm-core >= 0.3.0）。

- 模式 A（消费主档）：离线全量验签 `AnchorBundle` → 生产来源隔离 → 导出声明式 CSV 案例包
  （`case.yaml` + `base/{sites,products,bom,production_lines,customer_demand_orders}.csv`）；
- 模式 B（消费实绩）：只读拉取 `GET /api/v1/fdl/calibration`，生成 `shopfloor_capacity_feedback`
  风格的有效产能校准建议，独立保留设备级 `operationDefId=None` 换型桶；
- 模式 D（仿真回流）：仅写 `network_gis_cost` 与 `solver_opt` 外挂视图，仿真结论标
  `dataOrigin="simulation"` 与 `authorityStatus="candidate_not_approved"`，保持 `anchorSha256` 不变。
"""

from __future__ import annotations

import copy
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from sc_cdm_core import (
    CdmUnsReadonlyClient,
    ExternalIdLookup,
    build_hash_receipt,
    extract_fdl_bucket_metrics,
    verify_anchor_bundle_local,
)

DEFAULT_EXTERNAL_SYSTEM = "Anylo"


class AnyloCdmAdapterError(Exception):
    """Anylo 边界适配异常。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.details = details


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def import_anchor_bundle_to_anylo_case(
    bundle: dict[str, Any],
    output_dir: Path,
    *,
    case_id: str,
    allow_non_production: bool = False,
) -> dict[str, Any]:
    """前置验签并导出为 Anylo 声明式案例包目录（严禁从主锚点读取计划产量）。"""
    local_check = verify_anchor_bundle_local(bundle)
    if not local_check.passed:
        code = (
            "E_ANCHOR_BUNDLE_HASH_MISMATCH"
            if any("$.hashReceipt" in err for err in local_check.errors)
            else "E_ANCHOR_BUNDLE_INVALID"
        )
        raise AnyloCdmAdapterError(
            code,
            "；".join(local_check.errors),
            details=local_check.to_dict(),
        )

    anchors = bundle.get("anchors") or {}
    if not allow_non_production:
        non_prod = [
            f"{kind}:{item.get('id')} ({item.get('dataOrigin')})"
            for kind, items in anchors.items()
            for item in items
            if isinstance(item, dict) and item.get("dataOrigin") != "production"
        ]
        if non_prod:
            raise AnyloCdmAdapterError(
                "E_NON_PRODUCTION_FORBIDDEN",
                f"默认禁止将非生产来源主锚点导入 Anylo 案例：{', '.join(non_prod)}",
                details={"nonProductionAnchors": non_prod},
            )

    sites = anchors.get("Site") or []
    materials = anchors.get("MaterialDefinition") or []
    boms = anchors.get("BOMDefinition") or []
    ops = anchors.get("OperationDefinition") or []
    calendars = anchors.get("CalendarProfile") or []
    demands = anchors.get("OrderDemand") or []
    domain_views = bundle.get("domainViews") or {}

    # 优先从 network_gis_cost 读取 GIS 坐标
    gis_by_site_id: dict[str, tuple[Any, Any]] = {}
    gis_view = domain_views.get("network_gis_cost")
    if isinstance(gis_view, dict) and isinstance(gis_view.get("records"), list):
        for rec in gis_view["records"]:
            tref = (rec or {}).get("targetRef") or {}
            if tref.get("kind") == "Site" and tref.get("id"):
                lat = rec.get("pos_lat")
                lon = rec.get("pos_lon")
                if lat is not None and lon is not None:
                    gis_by_site_id[str(tref["id"])] = (lat, lon)

    # 优先从 planning_scenario 读取计划需求（不读 MaterialDefinition）
    planned_qty_by_mat: dict[str, float] = {}
    plan_view = domain_views.get("planning_scenario")
    if isinstance(plan_view, dict) and isinstance(plan_view.get("records"), list):
        for rec in plan_view["records"]:
            tref = (rec or {}).get("targetRef") or {}
            if tref.get("kind") == "MaterialDefinition" and rec.get("planning_plannedVolumePerPeriod") is not None:
                planned_qty_by_mat[str(tref["id"])] = float(rec["planning_plannedVolumePerPeriod"])

    warnings: list[str] = []
    site_rows: list[dict[str, Any]] = []
    for s in sites:
        sid = str(s["id"])
        coords = gis_by_site_id.get(sid)
        if coords is None:
            lat, lon = "", ""
            coord_status = "candidate_not_approved_missing_gis"
            warnings.append(f"站点 {sid} 缺少 network_gis_cost 坐标，保留空值待补测")
        else:
            lat, lon = coords
            coord_status = "from_network_gis_cost"
        site_rows.append(
            {
                "site_id": sid,
                "site_code": s.get("siteCode", sid),
                "site_name": s.get("displayName", sid),
                "site_type": s.get("siteType", "FACTORY"),
                "latitude": lat,
                "longitude": lon,
                "timezone": s.get("timezone", ""),
                "coord_status": coord_status,
            }
        )

    product_rows = [
        {
            "sku_id": str(m["id"]),
            "material_code": m.get("materialCode", m["id"]),
            "sku_name": m.get("displayName", m["id"]),
            "material_class": m.get("materialClass", "wip"),
            "product_family": m.get("materialFamily", ""),
            "base_unit": m.get("baseUnit", ""),
        }
        for m in materials
    ]

    bom_rows: list[dict[str, Any]] = []
    for b in boms:
        parent_id = str((b.get("parentMaterialRef") or {}).get("id") or "")
        for comp in b.get("components") or []:
            cid = str((comp.get("componentMaterialRef") or {}).get("id") or "")
            bom_rows.append(
                {
                    "bom_id": b.get("id", ""),
                    "parent_sku_id": parent_id,
                    "component_sku_id": cid,
                    "qty_per_parent": comp.get("qtyPerParent", 1.0),
                    "uom": comp.get("uom", ""),
                }
            )

    eff_hours = float(calendars[0].get("effectiveHoursPerDay") or 16.0) if calendars else 16.0
    line_rows = [
        {
            "line_id": str(op["id"]),
            "operation_code": op.get("operationCode", op["id"]),
            "line_name": op.get("operationName", op["id"]),
            "cycle_time_sec": op.get("standardCycleTimeSec", ""),
            "changeover_sec": op.get("standardChangeoverSec", ""),
            "yield_rate": op.get("standardYieldRate", ""),
            "effective_hours_per_day": eff_hours,
        }
        for op in ops
    ]

    order_rows: list[dict[str, Any]] = []
    for d in demands:
        mid = str((d.get("materialRef") or {}).get("id") or "")
        qty = planned_qty_by_mat.get(mid, float(d.get("qty") or 0.0))
        order_rows.append(
            {
                "trace_id": d.get("traceId", d["id"]),
                "customer_id": str((d.get("customerSiteRef") or {}).get("id") or ""),
                "sku_id": mid,
                "order_qty": qty,
                "qty_source": "planning_scenario" if mid in planned_qty_by_mat else "OrderDemand",
                "uom": d.get("uom", ""),
                "order_created_at": d.get("createdAt", ""),
                "customer_due_at": d.get("dueAt", ""),
            }
        )

    case_dir = Path(output_dir) / case_id
    base_dir = case_dir / "base"
    base_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(
        base_dir / "sites.csv",
        ["site_id", "site_code", "site_name", "site_type", "latitude", "longitude", "timezone", "coord_status"],
        site_rows,
    )
    _write_csv(
        base_dir / "products.csv",
        ["sku_id", "material_code", "sku_name", "material_class", "product_family", "base_unit"],
        product_rows,
    )
    _write_csv(
        base_dir / "bom.csv",
        ["bom_id", "parent_sku_id", "component_sku_id", "qty_per_parent", "uom"],
        bom_rows,
    )
    _write_csv(
        base_dir / "production_lines.csv",
        ["line_id", "operation_code", "line_name", "cycle_time_sec", "changeover_sec", "yield_rate", "effective_hours_per_day"],
        line_rows,
    )
    _write_csv(
        base_dir / "customer_demand_orders.csv",
        ["trace_id", "customer_id", "sku_id", "order_qty", "qty_source", "uom", "order_created_at", "customer_due_at"],
        order_rows,
    )

    data_origin_label = "production" if not allow_non_production else "simulation"
    case_yaml = (
        f"case_id: {case_id}\n"
        f"source_site_id: {bundle.get('siteId')}\n"
        f"source_as_of: {bundle.get('asOf')}\n"
        f"data_origin: {data_origin_label}\n"
        f"authority_status: candidate_not_approved\n"
        f"generated_at: {_utc_now()}\n"
    )
    (case_dir / "case.yaml").write_text(case_yaml, encoding="utf-8")

    # 构建 Anylo 外部编号映射（Site + MaterialDefinition + OperationDefinition）
    raw_maps: list[dict[str, Any]] = []
    for s in sites:
        raw_maps.append(
            {
                "externalSystem": DEFAULT_EXTERNAL_SYSTEM,
                "externalId": f"{case_id}:site:{s['id']}",
                "externalVersion": "0.1.0",
                "mappingRef": f"anylo:{case_id}/base/sites.csv#{s['id']}",
                "targetRef": {"kind": "Site", "id": s["id"], "revision": s["revision"]},
                "status": "ACTIVE",
            }
        )
    for m in materials:
        raw_maps.append(
            {
                "externalSystem": DEFAULT_EXTERNAL_SYSTEM,
                "externalId": f"{case_id}:sku:{m['id']}",
                "externalVersion": "0.1.0",
                "mappingRef": f"anylo:{case_id}/base/products.csv#{m['id']}",
                "targetRef": {"kind": "MaterialDefinition", "id": m["id"], "revision": m["revision"]},
                "status": "ACTIVE",
            }
        )
    lookup = ExternalIdLookup.from_records(raw_maps)

    receipt = {
        "caseId": case_id,
        "caseDir": str(case_dir),
        "sourceSiteId": bundle.get("siteId"),
        "sourceAsOf": bundle.get("asOf"),
        "sourceHashReceipt": bundle.get("hashReceipt"),
        "rowCounts": {
            "sites": len(site_rows),
            "products": len(product_rows),
            "bom": len(bom_rows),
            "production_lines": len(line_rows),
            "customer_demand_orders": len(order_rows),
        },
        "warnings": warnings,
        "externalIdMaps": lookup.to_records(),
    }
    (case_dir / "cdm_uns_import_receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return receipt


def fetch_and_import_anchor_bundle(
    client: CdmUnsReadonlyClient,
    *,
    site_id: str,
    output_dir: Path,
    case_id: str,
    temporal_group: str = "historical_current_state",
    as_of: str | None = None,
    allow_non_production: bool = False,
) -> dict[str, Any]:
    """模式 A 在线入口：经轻客户端拉取并离线验签，再导出为 Anylo 声明式案例包。"""
    bundle = client.fetch_anchor_bundle(
        site_id=site_id,
        temporal_group=temporal_group,
        as_of=as_of,
        allow_non_production=allow_non_production,
        verify_local=True,
    )
    return import_anchor_bundle_to_anylo_case(
        bundle,
        output_dir,
        case_id=case_id,
        allow_non_production=allow_non_production,
    )


def pull_fdl_to_anylo_capacity_calibration(
    client: CdmUnsReadonlyClient,
    *,
    external_id_maps: list[dict[str, Any]],
    window_start: str,
    window_end: str,
    role_id: str | None = None,
    operation_def_id: str | None = None,
    allow_non_production: bool = False,
) -> dict[str, Any]:
    """模式 B（只读）：将 FDL 实绩统计转化为 Anylo `shopfloor_capacity_feedback` 校准建议。"""
    lookup = ExternalIdLookup.from_records(external_id_maps)
    feed = client.fetch_fdl_calibration(
        window_start=window_start,
        window_end=window_end,
        role_id=role_id,
        operation_def_id=operation_def_id,
        allow_non_production=allow_non_production,
    )
    buckets = feed.get("buckets") or []
    capacity_feedback_rows: list[dict[str, Any]] = []
    device_level_changeovers: list[dict[str, Any]] = []
    role_level_unassigned_buckets: list[dict[str, Any]] = []

    def _find_ext(kind: str, obj_id: str | None) -> str | None:
        if not obj_id:
            return None
        for rec in lookup.to_records():
            target = rec["targetRef"]
            if target["kind"] == kind and target["id"] == obj_id:
                return rec["externalId"]
        return None

    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        b_op_id = bucket.get("operationDefId")
        b_role_id = bucket.get("roleId")
        metrics = extract_fdl_bucket_metrics(bucket, feed)
        if b_op_id is None:
            if metrics["isDeviceLevelChangeover"]:
                device_level_changeovers.append(
                    {
                        "roleId": b_role_id,
                        "externalId": _find_ext("ManufacturingRole", b_role_id),
                        "changeoverAvgSec": metrics["changeoverAvgSec"],
                        "changeoverCount": metrics["changeoverCount"],
                        "unitMode": metrics["unitMode"],
                        "rawBucket": bucket,
                    }
                )
            else:
                role_level_unassigned_buckets.append(
                    {
                        "roleId": b_role_id,
                        "externalId": _find_ext("ManufacturingRole", b_role_id),
                        "unitMode": metrics["unitMode"],
                        "yieldRate": metrics["yieldRate"],
                        "yieldBasis": metrics["yieldBasis"],
                        "yieldSampleCount": metrics["yieldSampleCount"],
                        "rawBucket": bucket,
                    }
                )
            continue

        yield_rate = metrics["yieldRate"]
        mtbf = metrics["mtbfSec"]
        mttr = metrics["mttrSec"]
        avail_ratio = (
            float(mtbf) / (float(mtbf) + float(mttr))
            if (mtbf is not None and mttr is not None and (float(mtbf) + float(mttr)) > 0)
            else 1.0
        )
        eff_ratio = round(
            avail_ratio * (float(yield_rate) if yield_rate is not None else 1.0), 4
        )
        capacity_feedback_rows.append(
            {
                "roleId": b_role_id,
                "operationDefId": b_op_id,
                "externalId": _find_ext("OperationDefinition", b_op_id),
                "cycleTimeAvgSec": metrics["cycleTimeAvgSec"],
                "cycleTimeSampleCount": metrics["cycleTimeSampleCount"],
                "changeoverAvgSec": metrics["changeoverAvgSec"],
                "changeoverCount": metrics["changeoverCount"],
                "yieldRate": yield_rate,
                "yieldBasis": metrics["yieldBasis"],
                "yieldSampleCount": metrics["yieldSampleCount"],
                "yieldCalibrated": metrics["yieldCalibrated"],
                "mtbfSec": mtbf,
                "mttrSec": mttr,
                "effectiveCapRatio": eff_ratio,
                "authorityStatus": "candidate_not_approved",
                "dataOrigin": "production" if not allow_non_production else "simulation",
            }
        )

    return {
        "readOnly": True,
        "windowStart": window_start,
        "windowEnd": window_end,
        "capacityFeedbackRows": capacity_feedback_rows,
        "deviceLevelChangeovers": device_level_changeovers,
        "roleLevelUnassignedBuckets": role_level_unassigned_buckets,
        "rawFeedSummary": {
            "calibrationFeedVersion": (
                feed.get("calibrationFeedVersion")
                or feed.get("calibrationVersion")
                or feed.get("schemaVersion")
            ),
            "bucketCount": len(buckets),
            "isProductionCalibration": feed.get("isProductionCalibration"),
        },
    }


def export_anylo_simulation_bundle(
    source_bundle: dict[str, Any],
    *,
    network_gis_records: list[dict[str, Any]] | None = None,
    solver_records: list[dict[str, Any]] | None = None,
    evaluation_summary: dict[str, Any] | None = None,
    scenario_name: str = "anylo-sim",
) -> dict[str, Any]:
    """模式 D 回流：仅写 `network_gis_cost`/`solver_opt` 视图与仿真假设，严禁改写主锚点。"""
    out_bundle = copy.deepcopy(source_bundle)
    domain_views = dict(out_bundle.get("domainViews") or {})

    if network_gis_records is not None:
        domain_views["network_gis_cost"] = {
            "viewDomain": "network_gis_cost",
            "schemaVersion": "0.3.0",
            "records": copy.deepcopy(network_gis_records),
        }
    if solver_records is not None:
        domain_views["solver_opt"] = {
            "viewDomain": "solver_opt",
            "schemaVersion": "0.3.0",
            "records": copy.deepcopy(solver_records),
        }
    out_bundle["domainViews"] = domain_views

    base_asm = out_bundle.get("assumptions")
    if isinstance(base_asm, dict) and isinstance(base_asm.get("assumptions"), list):
        asm_list = copy.deepcopy(base_asm["assumptions"])
    elif isinstance(base_asm, list):
        asm_list = copy.deepcopy(base_asm)
    else:
        asm_list = []

    asm_list.append(
        {
            "assumptionId": f"asm-anylo-sim-{scenario_name}",
            "assumptionKey": "conceptualNetworkOptimizationResult",
            "dataOrigin": "simulation",
            "authorityStatus": "candidate_not_approved",
            "temporalGroup": "projected_suggestion",
            "scenarioName": scenario_name,
            "evaluationSummary": copy.deepcopy(evaluation_summary or {}),
        }
    )
    assumptions_doc = {"schemaVersion": "0.3.0", "assumptions": asm_list}
    out_bundle["assumptions"] = assumptions_doc
    out_bundle["hashReceipt"] = build_hash_receipt(
        out_bundle["anchors"],
        assumptions=assumptions_doc,
        domain_views=domain_views,
        envelope=out_bundle,
    )

    check = verify_anchor_bundle_local(out_bundle)
    if not check.passed:
        raise AnyloCdmAdapterError(
            "E_SIMULATION_BUNDLE_INVALID",
            "；".join(check.errors),
            details=check.to_dict(),
        )
    return out_bundle
