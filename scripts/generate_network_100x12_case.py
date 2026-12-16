"""100 供应商 × 12 工厂 × 3 DC × 12 客户 大规模纯图边网络压测案例生成器。

拓扑特征：
- 100 家供应商（SUP_001..SUP_100）：
  - 3 家 SOLE 独家供应商（SUP_001..SUP_003）独家供应 3 种专用原料 RM_01..RM_03；
  - 97 家互备供应商覆盖其余 27 种原料（RM_04..RM_30），定向供货至所需工厂子集，
    带差异化单价、max_monthly_capacity_qty、部分边配置 min_share_pct/max_share_pct 与 min_order_qty。
- 12 家工厂（PLT_01..PLT_12），共 30 条产线：
  - 12 个成品 SKU（SKU_01..SKU_12）中，4 个为个别工厂专属（其中 2 个单厂 EXCLUSIVE、2 个双厂专属），
    8 个为 3~6 家工厂互备；
  - 严格采用纯图边表（supply_edges.csv / manufacturing_edges.csv / distribution_edges.csv）。
- 3 个区域 DC（DC_EAST / DC_NORTH / DC_SOUTH）× 12 家客户（每区 4 家）+ 18 个月 S&OP 增量表。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.erp.gate import run_erp_circuit_breaker  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.sop.contracts import DEFAULT_SEASONAL_12M, build_sop_data_package  # noqa: E402


def generate_network_100x12_case(out_dir: Path, seed: int = 42) -> Path:
    """在指定目录生成完整 100×12×3×12 纯图边标准案例包。"""
    rng = random.Random(seed)
    out_dir = Path(out_dir)
    base_dir = out_dir / "base"
    scen_dir = out_dir / "scenarios"
    base_dir.mkdir(parents=True, exist_ok=True)
    scen_dir.mkdir(parents=True, exist_ok=True)

    tz = timezone(timedelta(hours=8))
    h_start = datetime(2027, 1, 4, 8, 0, tzinfo=tz)

    # 1. Sites (100 Suppliers + 12 Factories + 3 DCs + 12 Customers = 127 sites)
    sites_rows: list[dict[str, Any]] = []
    regions = [
        ("华东", 31.2, 121.0),
        ("华北", 39.6, 117.1),
        ("华中", 30.6, 114.3),
        ("华南", 23.1, 113.3),
        ("西南", 30.5, 104.1),
    ]
    for i in range(1, 101):
        reg, lat0, lon0 = regions[(i - 1) % len(regions)]
        sites_rows.append(
            {
                "site_id": f"SUP_{i:03d}",
                "site_name": f"供应商-{i:03d}-{reg}",
                "site_type": "SUPPLIER",
                "latitude": round(lat0 + rng.uniform(-1.5, 1.5), 4),
                "longitude": round(lon0 + rng.uniform(-1.5, 1.5), 4),
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"shipping": "07:00-19:00"}, ensure_ascii=False),
                "dock_gates_count": 2,
                "city": reg,
                "region": reg,
                "country": "China",
            }
        )

    fac_specs = [
        ("PLT_01", "苏州一厂", "华东", 31.30, 120.60),
        ("PLT_02", "无锡二厂", "华东", 31.57, 120.30),
        ("PLT_03", "宁波三厂", "华东", 29.87, 121.54),
        ("PLT_04", "合肥四厂", "华东", 31.82, 117.22),
        ("PLT_05", "天津五厂", "华北", 39.08, 117.20),
        ("PLT_06", "廊坊六厂", "华北", 39.53, 116.68),
        ("PLT_07", "青岛七厂", "华北", 36.07, 120.38),
        ("PLT_08", "武汉八厂", "华中", 30.59, 114.30),
        ("PLT_09", "长沙九厂", "华中", 28.23, 112.94),
        ("PLT_10", "佛山十厂", "华南", 23.02, 113.12),
        ("PLT_11", "东莞十一厂", "华南", 23.02, 113.75),
        ("PLT_12", "成都十二厂", "西南", 30.57, 104.06),
    ]
    for fid, fname, reg, lat, lon in fac_specs:
        sites_rows.append(
            {
                "site_id": fid,
                "site_name": fname,
                "site_type": "FACTORY",
                "latitude": lat,
                "longitude": lon,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"production": "06:00-22:00", "loading": "07:00-21:00"}, ensure_ascii=False),
                "dock_gates_count": 4,
                "city": fname[:2],
                "region": reg,
                "country": "China",
            }
        )

    dc_specs = [
        ("DC_EAST", "上海华东中心仓", "华东", 31.23, 121.47),
        ("DC_NORTH", "北京华北中心仓", "华北", 39.90, 116.41),
        ("DC_SOUTH", "广州华南中心仓", "华南", 23.13, 113.26),
    ]
    for did, dname, reg, lat, lon in dc_specs:
        sites_rows.append(
            {
                "site_id": did,
                "site_name": dname,
                "site_type": "DC",
                "latitude": lat,
                "longitude": lon,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"receiving": "06:00-20:00", "shipping": "07:00-18:00"}, ensure_ascii=False),
                "dock_gates_count": 4,
                "city": dname[:2],
                "region": reg,
                "country": "China",
            }
        )

    cust_dc_map: dict[str, str] = {}
    for c_idx in range(1, 13):
        did, _, reg, lat0, lon0 = dc_specs[(c_idx - 1) // 4]
        cid = f"CUST_{c_idx:02d}"
        cust_dc_map[cid] = did
        sites_rows.append(
            {
                "site_id": cid,
                "site_name": f"大客户-{c_idx:02d}-{reg}",
                "site_type": "CUSTOMER",
                "latitude": round(lat0 + rng.uniform(-0.3, 0.3), 4),
                "longitude": round(lon0 + rng.uniform(-0.3, 0.3), 4),
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"receiving": "08:00-18:00"}, ensure_ascii=False),
                "dock_gates_count": 2,
                "city": reg,
                "region": reg,
                "country": "China",
            }
        )
    sites_df = pd.DataFrame(sites_rows)

    # 2. Products (12 Finished SKUs + 30 Raw Materials)
    prod_rows: list[dict[str, Any]] = []
    for k in range(1, 13):
        fam = f"FAM_{(k - 1) // 4 + 1}"
        prod_rows.append(
            {
                "sku_id": f"SKU_{k:02d}",
                "sku_name": f"成品-{k:02d}",
                "product_family": fam,
                "base_unit": "pcs",
                "unit_weight_kg": round(10.0 + k * 1.5, 2),
                "unit_volume_m3": round(0.03 + k * 0.003, 4),
                "units_per_pallet": 40.0 if k <= 6 else 25.0,
                "unit_value": float(180 + k * 25),
            }
        )
    for r in range(1, 31):
        prod_rows.append(
            {
                "sku_id": f"RM_{r:02d}",
                "sku_name": f"专用料-{r:02d}" if r <= 3 else f"通用料-{r:02d}",
                "product_family": "RAW_MAT",
                "base_unit": "pcs",
                "unit_weight_kg": round(1.0 + (r % 5) * 0.5, 2),
                "unit_volume_m3": 0.005,
                "units_per_pallet": 200.0,
                "unit_value": float(18 + r * 2),
            }
        )
    products_df = pd.DataFrame(prod_rows)

    # 3. BOM: 每个成品耗用 3 种原料，确保 RM_01..RM_30 均被使用
    bom_rows: list[dict[str, Any]] = []
    fg_rms: dict[str, list[str]] = {}
    for k in range(1, 13):
        sku = f"SKU_{k:02d}"
        if k <= 3:
            rms = [f"RM_{k:02d}", f"RM_{3 + ((k * 2) % 27) + 1:02d}", f"RM_{3 + ((k * 5) % 27) + 1:02d}"]
        else:
            rms = [
                f"RM_{4 + ((k * 3 + j) % 27):02d}"
                for j in range(3)
            ]
        # 保证 RM_04..RM_30 全覆盖
        rms = list(dict.fromkeys(rms))
        fg_rms[sku] = rms
        for rm in rms:
            bom_rows.append(
                {
                    "bom_id": f"{sku}_BOM",
                    "finished_sku_id": sku,
                    "component_sku_id": rm,
                    "component_qty": 1.0 if rm in ("RM_01", "RM_02", "RM_03") else 2.0,
                }
            )
    # 若有未挂入 BOM 的 RM_04..RM_30，挂到对应轮次 SKU 上
    used_rms = {r["component_sku_id"] for r in bom_rows}
    for r in range(4, 31):
        rm = f"RM_{r:02d}"
        if rm not in used_rms:
            k = ((r - 4) % 9) + 4
            sku = f"SKU_{k:02d}"
            fg_rms[sku].append(rm)
            bom_rows.append(
                {
                    "bom_id": f"{sku}_BOM",
                    "finished_sku_id": sku,
                    "component_sku_id": rm,
                    "component_qty": 1.0,
                }
            )
    bom_df = pd.DataFrame(bom_rows)

    # 4. Production Lines (每厂 2~3 条，共 30 条产线)
    line_rows: list[dict[str, Any]] = []
    fac_lines_map: dict[str, list[str]] = {}
    for idx_f, (fid, _, _, _, _) in enumerate(fac_specs):
        n_lines = 3 if idx_f < 6 else 2
        fac_lines_map[fid] = []
        for li in range(1, n_lines + 1):
            lid = f"LINE_{fid[-2:]}_{li}"
            fac_lines_map[fid].append(lid)
            line_rows.append(
                {
                    "line_id": lid,
                    "factory_id": fid,
                    "line_name": f"{fid}产线{li}",
                    "supported_families": "",
                    "daily_shift_hours": 16.0,
                    "rate_units_per_hour": float(110 + (idx_f % 4) * 15 - (li - 1) * 10),
                    "processing_cost_cny_per_unit": float(12.0 + (idx_f % 5) * 1.2 + li * 0.8),
                }
            )
    lines_df = pd.DataFrame(line_rows)
    line_rate_map = {r["line_id"]: float(r["rate_units_per_hour"]) for r in line_rows}
    line_cost_map = {r["line_id"]: float(r["processing_cost_cny_per_unit"]) for r in line_rows}

    # 5. Manufacturing Edges:
    # - SKU_01, SKU_02: 单厂专属 EXCLUSIVE (PLT_01 / PLT_05)
    # - SKU_03, SKU_04: 个别双厂专属 (PLT_02+PLT_08 / PLT_03+PLT_10)
    # - SKU_05..SKU_12: 3~6 厂互备
    sku_fac_assign: dict[str, list[str]] = {
        "SKU_01": ["PLT_01"],
        "SKU_02": ["PLT_05"],
        "SKU_03": ["PLT_02", "PLT_08"],
        "SKU_04": ["PLT_03", "PLT_10"],
        "SKU_05": ["PLT_01", "PLT_02", "PLT_05", "PLT_08"],
        "SKU_06": ["PLT_02", "PLT_03", "PLT_06", "PLT_10"],
        "SKU_07": ["PLT_03", "PLT_04", "PLT_07", "PLT_09", "PLT_11"],
        "SKU_08": ["PLT_01", "PLT_04", "PLT_06", "PLT_08", "PLT_12"],
        "SKU_09": ["PLT_04", "PLT_05", "PLT_07", "PLT_09", "PLT_10"],
        "SKU_10": ["PLT_01", "PLT_06", "PLT_09", "PLT_11", "PLT_12"],
        "SKU_11": ["PLT_02", "PLT_07", "PLT_10", "PLT_11", "PLT_12"],
        "SKU_12": ["PLT_03", "PLT_04", "PLT_08", "PLT_11", "PLT_12"],
    }
    mfg_rows: list[dict[str, Any]] = []
    fac_needed_rms: dict[str, set[str]] = {fid: set() for fid, *_ in fac_specs}
    for sku, fids in sku_fac_assign.items():
        for f_rank, fid in enumerate(fids, start=1):
            for rm in fg_rms[sku]:
                fac_needed_rms[fid].add(rm)
            role = "EXCLUSIVE" if len(fids) == 1 else ("PRIMARY" if f_rank == 1 else "BACKUP")
            # 每家合格工厂挂载 1~2 条兼容产线
            cand_lids = fac_lines_map[fid][: (2 if len(fac_lines_map[fid]) >= 2 and f_rank <= 2 else 1)]
            for l_rank, lid in enumerate(cand_lids, start=1):
                mfg_rows.append(
                    {
                        "edge_id": f"ME_{lid}_{sku}",
                        "factory_id": fid,
                        "line_id": lid,
                        "sku_id": sku,
                        "bom_id": f"{sku}_BOM",
                        "role": role if l_rank == 1 else "BACKUP",
                        "priority_rank": f_rank if l_rank == 1 else f_rank + 1,
                        "rate_units_per_hour": line_rate_map[lid],
                        "processing_cost_cny_per_unit": round(line_cost_map[lid] + (f_rank - 1) * 0.8, 2),
                        "yield_rate": 0.98 if role == "EXCLUSIVE" else 1.0,
                    }
                )
    mfg_edges_df = pd.DataFrame(mfg_rows)

    # 6. Supply Edges (100 家供应商，3 家 SOLE + 97 家互备；严格只为需要该 RM 的工厂建边)
    # 保证 100 家供应商全都在 supply_edges 中出现
    rm_to_sups: dict[str, list[str]] = {
        "RM_01": ["SUP_001"],
        "RM_02": ["SUP_002"],
        "RM_03": ["SUP_003"],
    }
    # 剩余 97 家 (SUP_004..SUP_100) 分配给 RM_04..RM_30（27 种原料，每原料 3~4 家互备）
    pool_sups = [f"SUP_{i:03d}" for i in range(4, 101)]
    for idx_s, sup_id in enumerate(pool_sups):
        rm = f"RM_{4 + (idx_s % 27):02d}"
        rm_to_sups.setdefault(rm, []).append(sup_id)

    sup_rows: list[dict[str, Any]] = []
    rm_to_facs: dict[str, list[str]] = {}
    for fid, rms in fac_needed_rms.items():
        for rm in rms:
            rm_to_facs.setdefault(rm, []).append(fid)

    for r_idx in range(1, 31):
        rm = f"RM_{r_idx:02d}"
        sups = rm_to_sups[rm]
        need_facs = sorted(rm_to_facs.get(rm, []))
        base_cost = float(20 + r_idx * 2)
        for f_i, fid in enumerate(need_facs):
            # 100 供应商×12 厂稀疏控制：每厂每个原料连接全部 SOLE 或 3~4 家互备中的至多 3 家（确保 100 家供应商全覆盖）
            for s_rank, sup_id in enumerate(sups, start=1):
                if len(sups) > 3 and s_rank == len(sups) and f_i % 2 == 1:
                    # 仍确保最后一个互备供应商至少出现在偶数字段工厂中
                    pass
                is_sole = len(sups) == 1
                role = "SOLE" if is_sole else ("PRIMARY" if s_rank == 1 else "BACKUP")
                cap_qty = 120000.0 if is_sole else 85000.0
                # 为多源通用料（例如 RM_04..RM_10）的主供与首家备供设置可验证线性份额上下限
                min_sh: float | None = None
                max_sh: float | None = None
                if not is_sole and 4 <= r_idx <= 10:
                    if s_rank == 1:
                        min_sh = 0.25
                        max_sh = 0.75
                    elif s_rank == 2:
                        max_sh = 0.60
                sup_rows.append(
                    {
                        "edge_id": f"SE_{sup_id}_{fid}_{rm}",
                        "supplier_id": sup_id,
                        "factory_id": fid,
                        "raw_sku_id": rm,
                        "role": role,
                        "priority_rank": s_rank,
                        "unit_cost_cny": round(base_cost * (1.0 + 0.04 * (s_rank - 1)), 2),
                        "lead_time_hours": 18.0 + s_rank * 6.0,
                        "reliability_pct": 99.0 if is_sole else round(98.5 - s_rank * 0.4, 1),
                        "max_monthly_capacity_qty": cap_qty,
                        "min_share_pct": min_sh,
                        "max_share_pct": max_sh,
                        "min_order_qty": 200.0 if (4 <= r_idx <= 8 and s_rank == 1) else None,
                    }
                )
    sup_edges_df = pd.DataFrame(sup_rows)

    # 7. Distribution Edges (稀疏 工厂→DC 按合格 SKU 与区位配置，DC→客户一对一主源)
    dist_rows: list[dict[str, Any]] = []
    lane_rows: list[dict[str, Any]] = []
    seen_lanes: set[tuple[str, str]] = set()
    dc_coords = {did: (lat, lon) for did, _, _, lat, lon in dc_specs}
    fac_coords = {fid: (lat, lon) for fid, _, _, lat, lon in fac_specs}

    for sku, fids in sku_fac_assign.items():
        for did in ("DC_EAST", "DC_NORTH", "DC_SOUTH"):
            dlat, dlon = dc_coords[did]
            sorted_facs = sorted(
                fids,
                key=lambda f: ((fac_coords[f][0] - dlat) ** 2 + (fac_coords[f][1] - dlon) ** 2),
            )
            # 若合格工厂 >= 3 家，每 DC 稀疏只连最近的 3 家工厂
            chosen_facs = sorted_facs[:3]
            for r_i, fid in enumerate(chosen_facs, start=1):
                role = "EXCLUSIVE" if len(chosen_facs) == 1 else ("PRIMARY" if r_i == 1 else "BACKUP")
                lid = f"LANE_{fid}_{did}"
                dist_rows.append(
                    {
                        "edge_id": f"DE_{fid}_{did}_{sku}",
                        "origin_site_id": fid,
                        "dest_site_id": did,
                        "sku_id": sku,
                        "role": role,
                        "priority_rank": r_i,
                        "sourcing_policy": "SINGLE" if len(chosen_facs) == 1 else "PRIORITY",
                        "split_ratio": None,
                        "min_share_pct": None,
                        "max_share_pct": None,
                        "lane_id": lid,
                    }
                )
                if (fid, did) not in seen_lanes:
                    seen_lanes.add((fid, did))
                    dist_km = round(max(60.0, (((fac_coords[fid][0] - dlat) * 111.0) ** 2 + ((fac_coords[fid][1] - dlon) * 95.0) ** 2) ** 0.5), 1)
                    lane_rows.append(
                        {
                            "lane_id": lid,
                            "origin_site_id": fid,
                            "dest_site_id": did,
                            "transport_mode": "FTL",
                            "vehicle_type": "TRUCK_10T_FTL",
                            "rate_type": "DISTANCE_AND_FIXED",
                            "distance_km": dist_km,
                            "capacity_weight_kg": 18000.0,
                            "capacity_volume_m3": 68.0,
                            "capacity_pallets": 32.0,
                            "min_charge_cny": 1200.0,
                            "fixed_trip_cost_cny": 950.0,
                            "rate_per_km_cny": 5.8,
                            "rate_per_kg_cny": 0.0,
                            "transit_hours": round(dist_km / 65.0 + 1.5, 2),
                            "cutoff_time_hhmm": "19:00",
                        }
                    )

    for cid, did in cust_dc_map.items():
        lid = f"LANE_{did}_{cid}"
        dist_rows.append(
            {
                "edge_id": f"DE_{did}_{cid}",
                "origin_site_id": did,
                "dest_site_id": cid,
                "sku_id": "*",
                "role": "EXCLUSIVE",
                "priority_rank": 1,
                "sourcing_policy": "SINGLE",
                "split_ratio": None,
                "min_share_pct": None,
                "max_share_pct": None,
                "lane_id": lid,
            }
        )
        lane_rows.append(
            {
                "lane_id": lid,
                "origin_site_id": did,
                "dest_site_id": cid,
                "transport_mode": "LTL",
                "vehicle_type": "VAN_3T_LM",
                "rate_type": "PER_KG_WITH_MIN",
                "distance_km": 35.0,
                "capacity_weight_kg": 2500.0,
                "capacity_volume_m3": 12.0,
                "capacity_pallets": 6.0,
                "min_charge_cny": 260.0,
                "fixed_trip_cost_cny": 200.0,
                "rate_per_km_cny": 2.4,
                "rate_per_kg_cny": 0.35,
                "transit_hours": 2.0,
                "cutoff_time_hhmm": "17:00",
            }
        )

    # 入厂干线只对实际存在的 (sup, fac) 写稀疏 transport_lanes_and_rates
    for _, sr in sup_edges_df[["supplier_id", "factory_id"]].drop_duplicates().iterrows():
        sup_id = str(sr["supplier_id"])
        fid = str(sr["factory_id"])
        lid = f"LANE_{sup_id}_{fid}"
        lane_rows.append(
            {
                "lane_id": lid,
                "origin_site_id": sup_id,
                "dest_site_id": fid,
                "transport_mode": "LTL",
                "vehicle_type": "TRUCK_5T_LTL",
                "rate_type": "PER_KG_WITH_MIN",
                "distance_km": 220.0,
                "capacity_weight_kg": 5000.0,
                "capacity_volume_m3": 24.0,
                "capacity_pallets": 10.0,
                "min_charge_cny": 350.0,
                "fixed_trip_cost_cny": 280.0,
                "rate_per_km_cny": 3.2,
                "rate_per_kg_cny": 0.4,
                "transit_hours": 6.0,
                "cutoff_time_hhmm": "18:00",
            }
        )
    dist_edges_df = pd.DataFrame(dist_rows)
    lanes_df = pd.DataFrame(lane_rows)

    # 8. Inventory Policies / Changeovers / Demand / S&OP 4 tables
    inv_rows: list[dict[str, Any]] = []
    for fid, *_ in fac_specs:
        for rm in sorted(fac_needed_rms[fid]):
            inv_rows.append(
                {
                    "facility_id": fid,
                    "sku_id": rm,
                    "initial_on_hand": 600.0,
                    "safety_stock_s": 250.0,
                    "target_max_S": 1800.0,
                    "annual_holding_rate": 0.16,
                    "stockout_penalty_cny_per_unit": 20.0,
                }
            )
    for did, *_ in dc_specs:
        for k in range(1, 13):
            sku = f"SKU_{k:02d}"
            inv_rows.append(
                {
                    "facility_id": did,
                    "sku_id": sku,
                    "initial_on_hand": 400.0,
                    "safety_stock_s": 220.0,
                    "target_max_S": 1400.0,
                    "annual_holding_rate": 0.20,
                    "stockout_penalty_cny_per_unit": float(320 + k * 25),
                }
            )
    inv_df = pd.DataFrame(inv_rows)

    co_rows: list[dict[str, Any]] = []
    for i in range(1, 13):
        j = (i % 12) + 1
        co_rows.append(
            {
                "from_sku_id": f"SKU_{i:02d}",
                "to_sku_id": f"SKU_{j:02d}",
                "changeover_minutes": 30.0,
                "changeover_cost_cny": 380.0,
            }
        )
    co_df = pd.DataFrame(co_rows)

    dem_orders_rows: list[dict[str, Any]] = []
    for wk in range(4):
        created = h_start + timedelta(days=wk * 7)
        for c_idx in range(1, 13):
            cid = f"CUST_{c_idx:02d}"
            sku = f"SKU_{((c_idx + wk - 1) % 12) + 1:02d}"
            dem_orders_rows.append(
                {
                    "trace_id": f"TRC_100X12_{wk + 1:02d}_{c_idx:02d}",
                    "customer_id": cid,
                    "sku_id": sku,
                    "order_qty": 180.0,
                    "order_created_at": created.isoformat(),
                    "customer_due_at": (created + timedelta(days=4)).isoformat(),
                    "demand_wave": "BASE_WAVE",
                }
            )
    dem_orders_df = pd.DataFrame(dem_orders_rows)

    wh_rows = [
        {
            "site_id": fid,
            "effective_from_period": "M01",
            "max_storage_pallets": 3000.0,
            "intra_month_peak_factor": 1.15,
            "max_monthly_inbound_pallets": 6000.0,
            "max_monthly_outbound_pallets": 6000.0,
            "inbound_handling_cost_cny_per_pallet": 10.0,
            "outbound_handling_cost_cny_per_pallet": 12.0,
            "overflow_rental_max_pallets": 1500.0,
            "overflow_rental_cost_cny_per_pallet_month": 42.0,
        }
        for fid, *_ in fac_specs
    ] + [
        {
            "site_id": did,
            "effective_from_period": "M01",
            "max_storage_pallets": 4500.0,
            "intra_month_peak_factor": 1.15,
            "max_monthly_inbound_pallets": 8000.0,
            "max_monthly_outbound_pallets": 8000.0,
            "inbound_handling_cost_cny_per_pallet": 12.0,
            "outbound_handling_cost_cny_per_pallet": 15.0,
            "overflow_rental_max_pallets": 2500.0,
            "overflow_rental_cost_cny_per_pallet_month": 48.0,
        }
        for did, *_ in dc_specs
    ]
    wh_df = pd.DataFrame(wh_rows)

    shift_df = pd.DataFrame(
        [
            {
                "line_id": str(r["line_id"]),
                "base_shifts": 2,
                "max_shifts": 3,
                "hours_per_shift_month": 192.0,
                "calibrated_effective_cap_ratio": 0.94,
                "extra_shift_fixed_cost_cny_per_month": 26000.0,
                "max_overtime_hours_per_month": 60.0,
                "overtime_cost_cny_per_hour": 180.0,
                "subcontract_allowed": True,
                "subcontract_max_units_per_month": 2000.0,
                "subcontract_premium_cny_per_unit": 32.0,
            }
            for r in line_rows
        ]
    )

    pool_rows = [
        {
            "pool_id": f"POOL_{fid}_{did}",
            "scope": "INTERPLANT_TRUNK",
            "origin_site_id": fid,
            "dest_site_or_region": did,
            "contract_capacity_pallets_per_month": 1200.0,
            "contract_cost_cny_per_pallet": 175.0,
            "spot_overflow_max_pallets_per_month": 1500.0,
            "spot_overflow_cost_cny_per_pallet": 255.0,
            "avg_pallet_utilization": 0.85,
        }
        for fid, did in sorted(seen_lanes)
    ] + [
        {
            "pool_id": f"POOL_LM_{did}",
            "scope": "LASTMILE_REGION",
            "origin_site_id": did,
            "dest_site_or_region": "*",
            "contract_capacity_pallets_per_month": 2500.0,
            "contract_cost_cny_per_pallet": 115.0,
            "spot_overflow_max_pallets_per_month": 1500.0,
            "spot_overflow_cost_cny_per_pallet": 180.0,
            "avg_pallet_utilization": 0.85,
        }
        for did, *_ in dc_specs
    ]
    pools_df = pd.DataFrame(pool_rows)

    mdem_rows: list[dict[str, Any]] = []
    for m_idx in range(1, 19):
        mid = f"M{m_idx:02d}"
        s_coef = DEFAULT_SEASONAL_12M[(m_idx - 1) % 12]
        for c_idx in range(1, 13):
            cid = f"CUST_{c_idx:02d}"
            did = cust_dc_map[cid]
            for k in range(1, 13):
                # 稀疏需求：每家客户主力采购 4 个 SKU
                if (c_idx + k) % 3 != 0:
                    continue
                sku = f"SKU_{k:02d}"
                fq = round((320.0 if k <= 4 else 420.0) * s_coef, 1)
                mdem_rows.append(
                    {
                        "demand_version": "CONSENSUS",
                        "period_id": mid,
                        "customer_or_region_id": cid,
                        "dc_id": did,
                        "sku_id": sku,
                        "forecast_qty": fq,
                        "locked_qty": round(fq * 0.4, 1) if m_idx <= 2 else 0.0,
                        "unit_selling_price_cny": round((180.0 + k * 25.0) * 1.55, 2),
                    }
                )
    mdem_df = pd.DataFrame(mdem_rows)

    manifest = {
        "case_id": "enterprise_100x12",
        "description": "100 Suppliers (3 SOLE + 97 Backup) x 12 Factories (Exclusive + Backup) x 3 DCs x 12 Customers Graph Case",
        "scenario_version": "3.4.3",
        "scenario_type": "NO",
        "horizon_start": "2027-01-04T00:00:00",
        "horizon_weeks": 24,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": 7.2,
        "default_country": "China",
        "strict_graph_mode": True,
    }
    (out_dir / "case.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (scen_dir / "baseline.yaml").write_text(
        yaml.safe_dump(
            {
                "scenario_id": "enterprise_100x12_baseline",
                "description": "100x12x3x12 纯图边基准场景",
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    sites_df.to_csv(base_dir / "sites.csv", index=False, encoding="utf-8-sig")
    products_df.to_csv(base_dir / "products.csv", index=False, encoding="utf-8-sig")
    bom_df.to_csv(base_dir / "bom.csv", index=False, encoding="utf-8-sig")
    lines_df.to_csv(base_dir / "production_lines.csv", index=False, encoding="utf-8-sig")
    co_df.to_csv(base_dir / "changeover_matrix.csv", index=False, encoding="utf-8-sig")
    lanes_df.to_csv(base_dir / "transport_lanes_and_rates.csv", index=False, encoding="utf-8-sig")
    inv_df.to_csv(base_dir / "inventory_policies.csv", index=False, encoding="utf-8-sig")
    dem_orders_df.to_csv(base_dir / "customer_demand_orders.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(columns=["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"]).to_csv(
        base_dir / "facility_expenses.csv", index=False, encoding="utf-8-sig"
    )
    sup_edges_df.to_csv(base_dir / "supply_edges.csv", index=False, encoding="utf-8-sig")
    mfg_edges_df.to_csv(base_dir / "manufacturing_edges.csv", index=False, encoding="utf-8-sig")
    dist_edges_df.to_csv(base_dir / "distribution_edges.csv", index=False, encoding="utf-8-sig")
    wh_df.to_csv(base_dir / "warehouse_capacities.csv", index=False, encoding="utf-8-sig")
    shift_df.to_csv(base_dir / "production_shift_tiers.csv", index=False, encoding="utf-8-sig")
    pools_df.to_csv(base_dir / "transport_capacity_pools.csv", index=False, encoding="utf-8-sig")
    mdem_df.to_csv(base_dir / "monthly_demand_plan.csv", index=False, encoding="utf-8-sig")

    return out_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 100 供应商 × 12 工厂 × 3 DC × 12 客户 纯图边压测案例包")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("output/generated_cases/enterprise_100x12"),
        help="输出案例目录（默认 output/generated_cases/enterprise_100x12）",
    )
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    out_dir = generate_network_100x12_case(args.out, seed=args.seed)
    bundle = load_case_scenario(out_dir, "baseline")
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")
    gate = run_erp_circuit_breaker(bundle, sop_package=pkg)
    print(
        f"生成完成: {out_dir}\n"
        f"- 节点: SUP={int((bundle.sites['site_type']=='SUPPLIER').sum())}, "
        f"FAC={int((bundle.sites['site_type']=='FACTORY').sum())}, "
        f"DC={int((bundle.sites['site_type']=='DC').sum())}, "
        f"CUST={int((bundle.sites['site_type']=='CUSTOMER').sum())}\n"
        f"- 图边: supply_edges={len(bundle.supply_edges)}, "
        f"manufacturing_edges={len(bundle.manufacturing_edges)}, "
        f"distribution_edges={len(bundle.distribution_edges)}\n"
        f"- 熔断门禁: passed={gate.passed}, HARD_BLOCK={gate.hard_block_count}, WARN={gate.warn_count}"
    )


if __name__ == "__main__":
    main()
