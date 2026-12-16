"""anyLogistix 3.4.3 多场景原生 SQLite 导出器（零案例硬编码）。

以只读原生导出样本 ``shock_disruption.db`` 的 74 表 DDL 为结构基准，支持将同一项目的
多个 ``CaseBundle``（如 baseline / shock / mitigation）按首列 ``Scenario`` 打包写入同一
``.db`` 文件，用于 anyLogistix 桌面端通过 Database 通道批量导入。
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from engine.exporters._alx_common import (
    build_gate_specs,
    build_sourcing_rows_from_edges,
    build_time_window_specs,
    compute_lmo_stop_date,
    format_alx_dt_str,
    naive_dt,
    select_manufacturing_edges_for_factory_sku,
    to_export_ccy,
)
from engine.scenario_loader import CaseBundle

DEFAULT_SQLITE_TEMPLATE_REL = "data/alx_export_template/sim/shock_disruption.db"


def _resolve_sqlite_template(bundle: CaseBundle, template_db: Path | None) -> Path:
    if template_db is not None:
        if not template_db.is_file():
            raise FileNotFoundError(f"缺少 ALX SQLite 原生结构模板: {template_db}")
        return template_db
    for candidate in (
        Path(DEFAULT_SQLITE_TEMPLATE_REL),
        bundle.case_dir.parent.parent / DEFAULT_SQLITE_TEMPLATE_REL,
    ):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"未找到默认 ALX SQLite 结构模板: {DEFAULT_SQLITE_TEMPLATE_REL}")


def _copy_schema_from_template(tpl_conn: sqlite3.Connection, dst_conn: sqlite3.Connection) -> None:
    rows = tpl_conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL ORDER BY name"
    ).fetchall()
    for _, ddl in rows:
        dst_conn.execute(ddl)
    dst_conn.commit()


def _copy_template_metadata_tables(
    tpl_conn: sqlite3.Connection,
    dst_conn: sqlite3.Connection,
    bundle: CaseBundle,
    horizon_start: datetime,
    horizon_end: datetime,
) -> None:
    sc = bundle.scenario_id
    ccy = bundle.manifest.alx_export_currency
    lmo_stop = compute_lmo_stop_date(bundle, horizon_start, horizon_end)
    start_str = format_alx_dt_str(horizon_start)
    end_str = format_alx_dt_str(horizon_end)
    lmo_stop_str = format_alx_dt_str(lmo_stop)

    # 1. 单位换算（若模板中未含当前币种也可安全沿用）
    conv_rows = tpl_conn.execute(
        'SELECT description, inclusionType, unitFrom, unitTo, coefficientFrom, coefficientTo '
        'FROM export_sim_project_unit_conversions'
    ).fetchall()
    if conv_rows:
        dst_conn.executemany(
            'INSERT INTO export_sim_project_unit_conversions '
            '(Scenario, description, inclusionType, unitFrom, unitTo, coefficientFrom, coefficientTo) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            [(sc, *r) for r in conv_rows],
        )

    # 2. 实验参数（保留全部 6 类实验配置，动态改写币种与时间边界）
    exp_rows = tpl_conn.execute(
        'SELECT Experiment, Property, Value, "Value 1" FROM export_sim_experiments'
    ).fetchall()
    out_exp: list[tuple[Any, ...]] = []
    for exp_name, prop, val, val1 in exp_rows:
        new_val = val
        if prop == "Finances Unit":
            new_val = ccy
        elif prop == "startDate":
            new_val = start_str
        elif prop == "stopDate":
            new_val = lmo_stop_str if exp_name == "Last mile optimization" else end_str
        out_exp.append((sc, exp_name, prop, new_val, val1))
    dst_conn.executemany(
        'INSERT INTO export_sim_experiments (Scenario, Experiment, Property, Value, "Value 1") '
        'VALUES (?, ?, ?, ?, ?)',
        out_exp,
    )

    # 3. 实验指标与统计设定
    met_rows = tpl_conn.execute(
        'SELECT Experiment, "Metric Index", Property, Value FROM export_sim_experiment_metrics'
    ).fetchall()
    out_met = [
        (
            sc,
            exp,
            met_idx,
            prop,
            f"i18n-Project-Unit-{ccy}" if val and str(val).startswith("i18n-Project-Unit-") else val,
        )
        for exp, met_idx, prop, val in met_rows
    ]
    dst_conn.executemany(
        'INSERT INTO export_sim_experiment_metrics '
        '(Scenario, Experiment, "Metric Index", Property, Value) VALUES (?, ?, ?, ?, ?)',
        out_met,
    )

    stat_rows = tpl_conn.execute(
        'SELECT Experiment, "Statistics Name", Property, Value, "Value 1" FROM export_sim_experiment_statistics_settings'
    ).fetchall()
    dst_conn.executemany(
        'INSERT INTO export_sim_experiment_statistics_settings '
        '(Scenario, Experiment, "Statistics Name", Property, Value, "Value 1") VALUES (?, ?, ?, ?, ?, ?)',
        [(sc, *r) for r in stat_rows],
    )

    # 4. 实验看板（动态将模板产线名映射为当前案例产线）
    tpl_lines = [
        str(r[0])
        for r in tpl_conn.execute(
            "SELECT DISTINCT ID FROM export_sim_production_lines ORDER BY rowid"
        ).fetchall()
    ]
    line_ids = (
        [str(x) for x in bundle.production_lines["line_id"].tolist()]
        if not bundle.production_lines.empty
        else []
    )
    p1 = line_ids[0] if len(line_ids) >= 1 else ""
    p2 = line_ids[1] if len(line_ids) >= 2 else p1
    line_map: dict[str, str] = {"First-step Lines": p1, "Last-step Lines": p2}
    if len(tpl_lines) >= 1:
        line_map[tpl_lines[0]] = p1
    if len(tpl_lines) >= 2:
        line_map[tpl_lines[1]] = p2

    dash_rows = tpl_conn.execute(
        'SELECT Experiment, "Page Name", "Chart Name", "Chart ID", Property, Value, "Value 1" '
        'FROM export_sim_experiment_dashboards'
    ).fetchall()
    out_dash: list[tuple[Any, ...]] = []
    for exp, page, cname, cid, prop, val, val1 in dash_rows:
        n_cname = cname
        n_val = val
        if isinstance(cname, str):
            for old_l, new_l in line_map.items():
                if old_l and new_l:
                    n_cname = n_cname.replace(old_l, new_l)
        if isinstance(val, str):
            for old_l, new_l in line_map.items():
                if old_l and new_l:
                    n_val = n_val.replace(old_l, new_l)
        out_dash.append((sc, exp, page, n_cname, cid, prop, n_val, val1))
    dst_conn.executemany(
        'INSERT INTO export_sim_experiment_dashboards '
        '(Scenario, Experiment, "Page Name", "Chart Name", "Chart ID", Property, Value, "Value 1") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        out_dash,
    )


def _write_single_bundle(
    dst_conn: sqlite3.Connection,
    tpl_conn: sqlite3.Connection,
    bundle: CaseBundle,
) -> None:
    sc = bundle.scenario_id
    ccy = bundle.manifest.alx_export_currency
    horizon_start = naive_dt(bundle.manifest.horizon_start)
    assert horizon_start is not None
    horizon_end = horizon_start + pd.Timedelta(days=bundle.manifest.horizon_weeks * 7 - 1)
    created_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    eav_rows: list[tuple[str, str, str, str, str, str | None]] = []

    def add_eav(tbl: str, oid: str, oparam: str, param: str, val: Any = None) -> None:
        v_str = None if val is None else str(val)
        eav_rows.append((sc, tbl, oid, oparam, param, v_str))

    # 1. Scenario settings & Icons
    dst_conn.execute(
        'INSERT INTO export_scenario_settings '
        '(Scenario, Name, Type, Description, "Creation date", "Scenario Version") '
        'VALUES (?, ?, ?, ?, ?, ?)',
        (
            sc,
            sc,
            bundle.manifest.scenario_type,
            bundle.scenario_description or bundle.manifest.description or sc,
            created_iso,
            bundle.manifest.scenario_version,
        ),
    )
    dst_conn.executemany(
        'INSERT INTO export_sim_icons (Scenario, id, "Facility Type", Red, Green, Blue) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        [
            (sc, "319", "DC", "222", "62", "38"),
            (sc, "320", "FACTORY", "240", "134", "33"),
            (sc, "321", "CUSTOMER", "75", "127", "255"),
            (sc, "322", "SUPPLIER", "45", "203", "145"),
        ],
    )

    # 2. Locations & Sites
    sites_df = bundle.sites
    loc_rows: list[tuple[Any, ...]] = []
    for _, s in sites_df.iterrows():
        sid = str(s["site_id"])
        loc_id = f"{sid}_LOC"
        city = str(s["city"]) if "city" in sites_df.columns and pd.notna(s["city"]) else str(s["site_name"])
        region = str(s["region"]) if "region" in sites_df.columns and pd.notna(s["region"]) else ""
        country = (
            str(s["country"])
            if "country" in sites_df.columns and pd.notna(s["country"])
            else bundle.manifest.default_country
        )
        loc_rows.append(
            (sc, loc_id, sid, loc_id, city, region, country, None, float(s["latitude"]), float(s["longitude"]), 0)
        )
    dst_conn.executemany(
        'INSERT INTO export_sim_locations '
        '(Scenario, ID, Code, Name, City, Region, Country, Address, Latitude, Longitude, "Autofill Coordinates") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        loc_rows,
    )

    sup_df = sites_df[sites_df["site_type"] == "SUPPLIER"]
    sup_rows = []
    for idx, (_, s) in enumerate(sup_df.iterrows(), 1):
        oid = f"Supplier {idx}"
        sid = str(s["site_id"])
        sup_rows.append((sc, oid, sid, "Supplier", f"{sid}_LOC", 1, "Include", "322"))
        add_eav("Suppliers", oid, "Type", "Supplier")
    dst_conn.executemany(
        'INSERT INTO export_sim_suppliers '
        '(Scenario, ID, Name, Type, Location, "Initially Open", "Inclusion Type", Icon) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        sup_rows,
    )

    products_df = bundle.products
    finished_df = products_df[products_df["product_family"].astype(str) != "RAW_MAT"]
    if finished_df.empty:
        finished_df = products_df

    fac_df = sites_df[sites_df["site_type"] == "FACTORY"]
    fac_rows = []
    ppp_rows = []
    fam_order = sorted({str(x) for x in finished_df["product_family"].tolist()})
    fam_priority = {fam: idx + 1 for idx, fam in enumerate(fam_order)}
    mfg_df = getattr(bundle, "manufacturing_edges", pd.DataFrame())
    qual_fac_skus: set[tuple[str, str]] = (
        {(str(mr["factory_id"]), str(mr["sku_id"])) for _, mr in mfg_df.iterrows()}
        if mfg_df is not None and not mfg_df.empty
        else set()
    )
    for idx, (_, s) in enumerate(fac_df.iterrows(), 1):
        oid = f"Factory {idx}"
        sid = str(s["site_id"])
        fac_rows.append(
            (
                sc,
                oid,
                sid,
                "Factory",
                f"{sid}_LOC",
                1,
                "Include",
                "FIFO",
                "FREE_LINES_AND_UNCOMMITTED_MATERIALS",
                0,
                "pcs",
                "EQUAL",
                0,
                "320",
            )
        )
        add_eav("Factories", oid, "Type", "Factory")
        for _, p in finished_df.iterrows():
            sku_p = str(p["sku_id"])
            if qual_fac_skus and (sid, sku_p) not in qual_fac_skus:
                continue
            ppp_rows.append((sc, oid, sku_p, fam_priority.get(str(p["product_family"]), 1)))
    dst_conn.executemany(
        'INSERT INTO export_sim_factories '
        '(Scenario, ID, Name, Type, Location, "Initially Open", "Inclusion Type", '
        '"Production Orders Priority", "Priority Exceptions", Capacity, "Capacity Unit", '
        'Priority, "Aggregate Orders by Location", Icon) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        fac_rows,
    )
    dst_conn.executemany(
        'INSERT INTO export_sim_factories_ppp (Scenario, "Factories ID", Product, Priority) VALUES (?, ?, ?, ?)',
        ppp_rows,
    )

    dc_df = sites_df[sites_df["site_type"] == "DC"]
    dc_rows = []
    for idx, (_, s) in enumerate(dc_df.iterrows(), 1):
        oid = f"Distribution Center {idx}"
        sid = str(s["site_id"])
        dc_rows.append((sc, oid, sid, "DC", f"{sid}_LOC", 1, "Include", 0, "pcs", "EQUAL", 0, "319"))
        add_eav("Distribution Centers", oid, "Type", "DC")
    dst_conn.executemany(
        'INSERT INTO export_sim_distribution_centers '
        '(Scenario, ID, Name, Type, Location, "Initially Open", "Inclusion Type", '
        'Capacity, "Capacity Unit", Priority, "Aggregate Orders by Location", Icon) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        dc_rows,
    )

    cust_df = sites_df[sites_df["site_type"] == "CUSTOMER"]
    cust_rows = []
    for idx, (_, s) in enumerate(cust_df.iterrows(), 1):
        oid = f"Customer {idx}"
        sid = str(s["site_id"])
        cust_rows.append((sc, oid, sid, "Customer", f"{sid}_LOC", "Include", "321"))
        add_eav("Customers", oid, "Type", "Customer")
    dst_conn.executemany(
        'INSERT INTO export_sim_customers '
        '(Scenario, ID, Name, Type, Location, "Inclusion Type", Icon) VALUES (?, ?, ?, ?, ?, ?, ?)',
        cust_rows,
    )

    # 3. Products & BOM
    prod_rows = []
    for _, p in products_df.iterrows():
        val_cny = float(p["unit_value"]) if pd.notna(p.get("unit_value")) else 100.0
        val_ccy = to_export_ccy(val_cny, bundle)
        sell_ccy = round(val_ccy * (1.15 if str(p["product_family"]) == "RAW_MAT" else 1.25), 2)
        cost_ccy = round(val_ccy, 2)
        prod_rows.append((sc, str(p["sku_id"]), str(p["sku_id"]), str(p["base_unit"]), sell_ccy, cost_ccy, ccy))
    dst_conn.executemany(
        'INSERT INTO export_sim_products '
        '(Scenario, ID, Name, Unit, "Selling Price", Cost, Currency) VALUES (?, ?, ?, ?, ?, ?, ?)',
        prod_rows,
    )

    bom_by_fg: dict[str, str] = {}
    if not bundle.bom.empty:
        bom_pairs = bundle.bom[["bom_id", "finished_sku_id"]].drop_duplicates()
        bom_by_fg = dict(zip(bom_pairs["finished_sku_id"].astype(str), bom_pairs["bom_id"].astype(str)))
        dst_conn.executemany(
            'INSERT INTO export_sim_bom (Scenario, ID, Name, "End Product", Quantity) VALUES (?, ?, ?, ?, ?)',
            [(sc, str(r["bom_id"]), str(r["bom_id"]), str(r["finished_sku_id"]), 1.0) for _, r in bom_pairs.iterrows()],
        )
        dst_conn.executemany(
            'INSERT INTO export_sim_bom_components (Scenario, "BOM ID", Product, Quantity) VALUES (?, ?, ?, ?)',
            [
                (sc, str(r["bom_id"]), str(r["component_sku_id"]), float(r["component_qty"]))
                for _, r in bundle.bom.iterrows()
            ],
        )

    # 4. Periods
    period_rows = []
    for wk in range(1, bundle.manifest.horizon_weeks + 1):
        p_start = horizon_start + pd.Timedelta(days=(wk - 1) * 7)
        p_end = p_start + pd.Timedelta(days=6)
        pid = f"W{wk:02d}"
        coeff = float(bundle.period_demand_multipliers.get(pid, 1.0))
        period_rows.append((sc, pid, pid, format_alx_dt_str(p_start), format_alx_dt_str(p_end), coeff))
    dst_conn.executemany(
        'INSERT INTO export_sim_periods (Scenario, ID, Name, Start, End, "Demand Coefficient") '
        'VALUES (?, ?, ?, ?, ?, ?)',
        period_rows,
    )

    # 5. Production Lines / Changeovers / Production
    lines_df = bundle.production_lines
    dst_conn.executemany(
        'INSERT INTO export_sim_production_lines (Scenario, ID, Name, Factory, Quantity, "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?)',
        [(sc, str(r["line_id"]), str(r["line_id"]), str(r["factory_id"]), 1, "Include") for _, r in lines_df.iterrows()],
    )

    sku_fam = {str(p["sku_id"]): str(p["product_family"]) for _, p in products_df.iterrows()}
    line_fams = {
        str(r["line_id"]): {x.strip() for x in str(r.get("supported_families", "")).split(";") if x.strip()}
        for _, r in lines_df.iterrows()
    }
    line_mfg_skus: dict[str, set[str]] = {}
    if mfg_df is not None and not mfg_df.empty:
        for _, mr in mfg_df.iterrows():
            line_mfg_skus.setdefault(str(mr["line_id"]), set()).add(str(mr["sku_id"]))
    co_rows = []
    plc_rows = []
    co_idx = 0
    for _, r in bundle.changeover_matrix.iterrows():
        f_sku, t_sku = str(r["from_sku_id"]), str(r["to_sku_id"])
        if f_sku == t_sku:
            continue
        co_idx += 1
        cid = f"CO_{co_idx:02d}_{f_sku}_TO_{t_sku}"
        mode_h = round(float(r["changeover_minutes"]) / 60.0, 3)
        min_h = round(mode_h * 0.75, 3)
        max_h = round(mode_h * 1.35, 3)
        cost_ccy = round(to_export_ccy(float(r["changeover_cost_cny"]), bundle), 2)
        co_rows.append(
            (sc, cid, cid, f_sku, t_sku, f"Triangular({min_h}, {max_h}, {mode_h})", "hour", cost_ccy, ccy, "Include")
        )
        for lid, fams in line_fams.items():
            if line_mfg_skus:
                skus_l = line_mfg_skus.get(lid, set())
                if f_sku in skus_l and t_sku in skus_l:
                    plc_rows.append((sc, lid, cid))
            elif not fams or (sku_fam.get(f_sku) in fams and sku_fam.get(t_sku) in fams):
                plc_rows.append((sc, lid, cid))
    dst_conn.executemany(
        'INSERT INTO export_sim_production_changeovers '
        '(Scenario, ID, Name, "Current Product", "New Product", Time, "Time Unit", Cost, Currency, "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        co_rows,
    )
    dst_conn.executemany(
        'INSERT INTO export_sim_production_lines_changeovers (Scenario, "Production Lines ID", Contents) '
        'VALUES (?, ?, ?)',
        plc_rows,
    )

    prod_rules = []
    pr_idx = 0
    for _, fac in fac_df.iterrows():
        fid = str(fac["site_id"])
        for _, p in finished_df.iterrows():
            sku = str(p["sku_id"])
            m_edges = select_manufacturing_edges_for_factory_sku(fid, sku, bundle, str(p["product_family"]))
            if m_edges.empty:
                continue
            lrow = m_edges.iloc[0]
            pr_idx += 1
            oid = f"Production {pr_idx}"
            mins_per_unit = round(60.0 / float(lrow["rate_units_per_hour"]), 3)
            cost_ccy = round(to_export_ccy(float(lrow["processing_cost_cny_per_unit"]), bundle), 2)
            bom_ref = str(lrow["bom_id"]) if lrow.get("bom_id") and pd.notna(lrow.get("bom_id")) else bom_by_fg.get(sku)
            prod_rules.append(
                (
                    sc,
                    oid,
                    fid,
                    sku,
                    "ProductionTypeMake",
                    str(lrow["line_id"]),
                    "SINGLE_LINE",
                    bom_ref,
                    cost_ccy,
                    ccy,
                    0.0,
                    "(All periods)",
                    "Include",
                )
            )
            add_eav("Production", oid, "Type", "ProductionTypeMake")
            add_eav("Production", oid, "Type", "Production time per unit", f"Value({mins_per_unit})")
            add_eav("Production", oid, "Type", "Time unit", "minute")
    dst_conn.executemany(
        'INSERT INTO export_sim_production '
        '(Scenario, ID, Site, Product, Type, "Production Line", "Line Allocation", BOM, '
        '"Production Cost", Currency, "CO2 per product", "Time Period", "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        prod_rules,
    )

    # 6. Inventory
    inv_rows = []
    inv_idx = 0
    configured_inv: set[tuple[str, str]] = set()
    first_check_str = format_alx_dt_str(horizon_start)
    for _, r in bundle.inventory_policies.iterrows():
        inv_idx += 1
        oid = f"Inventory {inv_idx}"
        fac_id, sku_id = str(r["facility_id"]), str(r["sku_id"])
        configured_inv.add((fac_id, sku_id))
        ss_min = float(r["safety_stock_s"])
        inv_rows.append(
            (
                sc,
                oid,
                fac_id,
                sku_id,
                "InventoryPolicyMinMaxSafetyStock",
                float(r["initial_on_hand"]),
                0,
                1,
                first_check_str,
                "Quantity",
                0,
                "day",
                1,
                "(All periods)",
                "Include",
            )
        )
        add_eav("Inventory", oid, "Policy Type", "InventoryPolicyMinMaxSafetyStock")
        add_eav("Inventory", oid, "Policy Type", "Max", float(r["target_max_S"]))
        add_eav("Inventory", oid, "Policy Type", "Min", ss_min)
        add_eav("Inventory", oid, "Policy Type", "Safety stock", round(ss_min * 0.35, 1))
    for _, fac in fac_df.iterrows():
        fid = str(fac["site_id"])
        for _, p in finished_df.iterrows():
            sku_id = str(p["sku_id"])
            if (fid, sku_id) in configured_inv:
                continue
            inv_idx += 1
            oid = f"Inventory {inv_idx}"
            inv_rows.append(
                (
                    sc,
                    oid,
                    fid,
                    sku_id,
                    "InventoryPolicyOnDemand",
                    0,
                    0,
                    1,
                    first_check_str,
                    "Quantity",
                    0,
                    "day",
                    1,
                    "(All periods)",
                    "Include",
                )
            )
            add_eav("Inventory", oid, "Policy Type", "InventoryPolicyOnDemand")
    dst_conn.executemany(
        'INSERT INTO export_sim_inventory '
        '(Scenario, ID, Facility, Product, "Policy Type", "Initial Stock, units", "Periodic Check", '
        'Period, "First Periodic Check", "Policy Basis", "Stock Calculation Window", "Time Unit", '
        '"Minimum Split Ratio", "Time Period", "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        inv_rows,
    )

    # 7. Sourcing
    src_rows = []
    src_sub_rows = []
    for idx, (dest_id, sku_id, stype, src_list) in enumerate(build_sourcing_rows_from_edges(bundle), 1):
        oid = f"Sourcing {idx}"
        src_rows.append((sc, oid, dest_id, sku_id, stype, "(All periods)", "Include"))
        add_eav("Sourcing", oid, "Type", stype)
        for src in src_list:
            src_sub_rows.append((sc, oid, src))
    dst_conn.executemany(
        'INSERT INTO export_sim_sourcing '
        '(Scenario, ID, "Delivery Destination", Product, Type, "Time Period", "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        src_rows,
    )
    dst_conn.executemany(
        'INSERT INTO export_sim_sourcing_sources (Scenario, "Sourcing ID", Contents) VALUES (?, ?, ?)',
        src_sub_rows,
    )

    # 8. Vehicle Types, Paths, Shipping, Fleets, Gates, Time Windows
    lanes_df = bundle.transport_lanes
    avg_upp = float(products_df["units_per_pallet"].mean()) if not products_df.empty else 30.0
    vt_rows = []
    path_rows = []
    if not lanes_df.empty:
        for p_idx, (vtype, grp) in enumerate(lanes_df.groupby("vehicle_type", sort=False), 1):
            vname = str(vtype)
            avg_pal = float(grp["capacity_pallets"].mean()) if "capacity_pallets" in grp.columns else 16.0
            cap_pcs = max(50.0, round(avg_pal * avg_upp, 1))
            dists = grp["distance_km"].astype(float)
            trs = grp["transit_hours"].astype(float).clip(lower=0.25)
            speed_kmh = max(30.0, min(95.0, round(float((dists / trs).mean()), 1)))
            vt_rows.append((sc, vname, vname, cap_pcs, "pcs", f"Value({speed_kmh})", "km/h"))

            avg_cost_cny = (
                float(grp["fixed_trip_cost_cny"].mean()) / max(1.0, cap_pcs * max(1.0, float(dists.mean())))
                + float(grp["rate_per_km_cny"].mean()) / max(1.0, cap_pcs)
            )
            cost_per_unit_km = max(0.0005, round(to_export_ccy(avg_cost_cny, bundle), 5))
            co2_val = float(bundle.path_co2_per_unit.get(vname, 0.0))
            oid = f"Path {p_idx}"
            path_rows.append(
                (
                    sc,
                    oid,
                    "(All locations)",
                    "(All locations)",
                    "TransportationCostCalculatorVolumeDistance",
                    ccy,
                    0,
                    "km",
                    "Value(0.0)",
                    "day",
                    0,
                    vname,
                    "(All periods)",
                    f"{vname}_RATE",
                    "Include",
                )
            )
            add_eav("Paths", oid, "Cost Calculation", "TransportationCostCalculatorVolumeDistance")
            add_eav("Paths", oid, "Cost Calculation", "CO2 per unit", co2_val)
            add_eav("Paths", oid, "Cost Calculation", "Cost per unit", cost_per_unit_km)
            add_eav("Paths", oid, "Cost Calculation", "Amount unit", "pcs")
    dst_conn.executemany(
        'INSERT INTO export_sim_vehicle_types '
        '(Scenario, ID, Name, Capacity, "Capacity Unit", Speed, "Speed Unit") VALUES (?, ?, ?, ?, ?, ?, ?)',
        vt_rows,
    )
    dst_conn.executemany(
        'INSERT INTO export_sim_paths '
        '(Scenario, ID, "From", "To", "Cost Calculation", Currency, Distance, "Distance Unit", '
        '"Transportation Time", "Time Unit", Straight, "Vehicle Type", "Time Period", Name, "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        path_rows,
    )

    site_type_map = dict(zip(sites_df["site_id"].astype(str), sites_df["site_type"].astype(str)))
    ship_rows = []
    ship_dest_rows = []
    if not lanes_df.empty:
        sup_lanes = lanes_df[lanes_df["origin_site_id"].astype(str).map(site_type_map) == "SUPPLIER"]
        other_lanes = lanes_df[lanes_df["origin_site_id"].astype(str).map(site_type_map) != "SUPPLIER"]
        ship_idx = 0
        if not sup_lanes.empty:
            for (vtype, cutoff), grp in sup_lanes.groupby(["vehicle_type", "cutoff_time_hhmm"], sort=False):
                ship_idx += 1
                oid = f"Shipping {ship_idx}"
                end_t = f"{str(cutoff).strip()}:00" if len(str(cutoff).strip()) == 5 else "23:59:00"
                ship_rows.append(
                    (sc, oid, "(All suppliers)", "(All products)", str(vtype), "ShippingPolicyLTL", "FIFO", "00:00:00", end_t, "(All periods)", "Include")
                )
                add_eav("Shipping", oid, "Type", "ShippingPolicyLTL")
                add_eav("Shipping", oid, "Type", "Forbid partial delivery", "false")
                for dest_id in sorted({str(x) for x in grp["dest_site_id"].tolist()}):
                    ship_dest_rows.append((sc, oid, dest_id))
        if not other_lanes.empty:
            for (org, vtype, cutoff), grp in other_lanes.groupby(
                ["origin_site_id", "vehicle_type", "cutoff_time_hhmm"], sort=False
            ):
                ship_idx += 1
                oid = f"Shipping {ship_idx}"
                start_t = "06:00:00" if site_type_map.get(str(org)) == "FACTORY" else "07:00:00"
                end_t = f"{str(cutoff).strip()}:00" if len(str(cutoff).strip()) == 5 else "19:00:00"
                ship_rows.append(
                    (sc, oid, str(org), "(All products)", str(vtype), "ShippingPolicyLTL", "FIFO", start_t, end_t, "(All periods)", "Include")
                )
                add_eav("Shipping", oid, "Type", "ShippingPolicyLTL")
                add_eav("Shipping", oid, "Type", "Forbid partial delivery", "false")
                for dest_id in sorted({str(x) for x in grp["dest_site_id"].tolist()}):
                    ship_dest_rows.append((sc, oid, dest_id))
    dst_conn.executemany(
        'INSERT INTO export_sim_shipping '
        '(Scenario, ID, Sources, Product, "Vehicle Type", Type, Priority, "Start Time", "End Time", "Time Period", "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        ship_rows,
    )
    dst_conn.executemany(
        'INSERT INTO export_sim_shipping_destinations (Scenario, "Shipping ID", Contents) VALUES (?, ?, ?)',
        ship_dest_rows,
    )

    if not bundle.fleets.empty:
        dst_conn.executemany(
            'INSERT INTO export_sim_fleets '
            '(Scenario, ID, Facility, "Vehicle Type", Quantity, Cost, Currency, "Time Unit") '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            [
                (
                    sc,
                    f"Fleets {idx}",
                    str(fr["facility_id"]),
                    str(fr["vehicle_type"]),
                    float(fr["quantity"]),
                    round(to_export_ccy(float(fr.get("fixed_cost_cny", 0.0)), bundle), 2),
                    ccy,
                    str(fr.get("cost_time_unit") or "day"),
                )
                for idx, (_, fr) in enumerate(bundle.fleets.iterrows(), 1)
            ],
        )

    gate_specs = build_gate_specs(bundle)
    if gate_specs:
        dst_conn.executemany(
            'INSERT INTO export_sim_loading_and_unloading_gates '
            '(Scenario, ID, Name, Facility, Type, "Number of Gates", Units, "Processing Time", "Time Unit") '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [
                (
                    sc,
                    gs.gate_id,
                    gs.gate_id,
                    gs.facility_id,
                    gs.gate_type,
                    int(gs.num_gates),
                    gs.units,
                    f"Value({gs.processing_minutes})",
                    "minute",
                )
                for gs in gate_specs
            ],
        )
        dst_conn.executemany(
            'INSERT INTO export_sim_loading_and_unloading_gates_vt '
            '(Scenario, "Loading and Unloading Gates ID", Contents) VALUES (?, ?, ?)',
            [(sc, gs.gate_id, vt) for gs in gate_specs for vt in gs.vehicle_types],
        )

    tw_specs = build_time_window_specs(bundle)
    if tw_specs:
        dst_conn.executemany(
            'INSERT INTO export_sim_time_windows '
            '(Scenario, ID, Facility, Operation, "Start Time", "End Time", "Time Period") '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            [(sc, tw.window_id, tw.facility_id, tw.operation, tw.start_time, tw.end_time, "(All periods)") for tw in tw_specs],
        )

    # 9. Demand & Facility Expenses & Events
    prod_val_map = {
        str(p["sku_id"]): float(p["unit_value"]) if pd.notna(p.get("unit_value")) else 100.0
        for _, p in products_df.iterrows()
    }
    horizon_days = float(bundle.manifest.horizon_weeks * 7)
    dem_rows = []
    if not bundle.demand_orders.empty:
        for dem_idx, ((cid, sku), sub) in enumerate(
            bundle.demand_orders.groupby(["customer_id", "sku_id"], sort=False), 1
        ):
            q_min = round(float(sub["order_qty"].min()), 1)
            q_max = round(float(sub["order_qty"].max()), 1)
            q_mode = round(float(sub["order_qty"].mean()), 1)
            if q_max <= q_min:
                q_max = round(q_min + 1.0, 1)
            q_mode = min(max(q_mode, q_min), q_max)
            avg_int = max(2.0, round(horizon_days / max(1, len(sub)), 1))
            int_min, int_max = round(avg_int * 0.75, 1), round(avg_int * 1.25, 1)
            rev_ccy = round(to_export_ccy(prod_val_map.get(str(sku), 100.0) * 1.25, bundle), 2)
            oid = f"Demand {dem_idx}"
            dem_rows.append(
                (sc, oid, str(cid), str(sku), "PeriodicDemand", "(All periods)", rev_ccy, ccy, 3.0, "day", 1.0, "AllowedTotal", "Include")
            )
            add_eav("Demand", oid, "Demand Type", "PeriodicDemand")
            add_eav("Demand", oid, "Demand Type", "First occurrence", "Random time within interval")
            add_eav("Demand", oid, "Demand Type", "Order interval, days", f"Uniform({int_min}, {int_max})")
            add_eav("Demand", oid, "Demand Type", "Quantity", f"Triangular({q_min}, {q_max}, {q_mode})")
    dst_conn.executemany(
        'INSERT INTO export_sim_demand '
        '(Scenario, ID, Customer, Product, "Demand Type", "Time Period", Revenue, Currency, '
        '"Expected Lead Time", "Time Unit", "Minimum Split Ratio", "Backorder Policy", "Inclusion Type") '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        dem_rows,
    )

    if not bundle.facility_expenses.empty:
        exp_rows = []
        for e_idx, (_, r) in enumerate(bundle.facility_expenses.iterrows(), 1):
            p_unit = r.get("product_unit")
            p_unit_clean = str(p_unit) if pd.notna(p_unit) and str(p_unit).strip() else None
            exp_rows.append(
                (
                    sc,
                    f"Facility Expense {e_idx}",
                    str(r["facility_id"]),
                    str(r["expense_type"]),
                    round(to_export_ccy(float(r["value_cny"]), bundle), 4),
                    ccy,
                    str(r.get("time_unit") or "day"),
                    p_unit_clean,
                    str(r.get("time_period") or "(All periods)"),
                )
            )
        dst_conn.executemany(
            'INSERT INTO export_sim_facility_expenses '
            '(Scenario, ID, Facility, "Expense Type", Value, Currency, "Time Unit", "Product Unit", "Time Period") '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            exp_rows,
        )

    if not bundle.events.empty:
        ev_rows = []
        for _, r in bundle.events.iterrows():
            eid = str(r["event_id"])
            etype = str(r["event_type"])
            otype = str(r.get("occurrence_type") or "Date")
            tkind = str(r["target_kind"])
            tobj = str(r["target_object"])
            trig = str(r["trigger"]) if pd.notna(r.get("trigger")) and str(r.get("trigger")).strip() else None
            prob = float(r["probability"]) if pd.notna(r.get("probability")) and not (isinstance(r["probability"], float) and math.isnan(r["probability"])) else 1.0

            if otype == "Delay":
                d_val = float(r["delay_days"]) if pd.notna(r.get("delay_days")) else 1.0
                occ_time = f"Value({d_val})"
            else:
                dt = naive_dt(r.get("occurrence_at")) or horizon_start
                occ_time = format_alx_dt_str(dt)

            ev_rows.append((sc, eid, str(r["name"]), etype, otype, occ_time, trig, prob))
            add_eav("Events", eid, "Event Type", etype)
            if etype == "DemandCoefficient":
                coeff = float(r["coefficient"]) if pd.notna(r.get("coefficient")) else 1.0
                add_eav("Events", eid, "Event Type", "Coefficient", coeff)
            else:
                state = str(r["new_state"]) if pd.notna(r.get("new_state")) else "Temporarily closed"
                add_eav("Events", eid, "Event Type", "Changes state to", state)
            add_eav("Events", eid, "Event Type", tkind, tobj)
        dst_conn.executemany(
            'INSERT INTO export_sim_events '
            '(Scenario, ID, Name, "Event Type", "Occurrence Type", "Occurrence Time", Trigger, Probability) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            ev_rows,
        )

    dst_conn.executemany(
        'INSERT INTO export_sim_custom_parameters_entries '
        '(Scenario, "Table Name", "Object ID", "Object Parameter", Parameter, Value) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        eav_rows,
    )

    _copy_template_metadata_tables(tpl_conn, dst_conn, bundle, horizon_start, horizon_end)


def export_bundles_to_alx_sqlite(
    bundles: list[CaseBundle],
    out_path: Path,
    template_db: Path | None = None,
) -> Path:
    """将一个或多个 ``CaseBundle`` 打包导出为与 anyLogistix 3.4.3 兼容的原生 SQLite 数据库。"""
    if not bundles:
        raise ValueError("至少需要 1 个 CaseBundle 才能导出 SQLite 数据库")
    seen_ids = [b.scenario_id for b in bundles]
    if len(set(seen_ids)) != len(seen_ids):
        raise ValueError(f"单库批量导出不允许重复的 scenario_id: {seen_ids}")

    tpl_path = _resolve_sqlite_template(bundles[0], template_db)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(f"{out_path.suffix}.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    tpl_conn = sqlite3.connect(f"file:{tpl_path}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(str(tmp_path))
    try:
        _copy_schema_from_template(tpl_conn, dst_conn)
        for bundle in bundles:
            _write_single_bundle(dst_conn, tpl_conn, bundle)
        dst_conn.commit()
    finally:
        tpl_conn.close()
        dst_conn.close()

    tmp_path.replace(out_path)
    return out_path
