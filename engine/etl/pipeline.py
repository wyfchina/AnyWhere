"""声明式脏数据 ETL 主流水线（衔接 ``cases/``、``CaseBundle`` 与 ``project.sqlite``）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from engine.adapters._calendar import resolve_tz
from engine.etl.cleaners import (
    TableCleanResult,
    apply_column_mapping_and_defaults,
    apply_currency_conversion,
    apply_joins,
    apply_unit_conversion,
    clean_bom,
    clean_demand_orders,
    clean_foreign_key_table,
    clean_inventory_policies,
    clean_products,
    clean_sites,
    load_geo_lookup,
    load_source_dataframe,
)
from engine.etl.config import EtlMappingConfig, TransformHook, load_etl_config
from engine.etl.report import EtlAuditReport, TableAuditSummary, write_etl_artifacts
from engine.scenario_loader import (
    DISTRIBUTION_EDGE_COLS,
    MANUFACTURING_EDGE_COLS,
    SUPPLY_EDGE_COLS,
    CaseBundle,
    _derive_default_fleets,
    _derive_default_sourcing,
    convert_legacy_to_graph_edges,
)
from engine.storage import sync_case_to_db

_DEFAULT_TABLE_COLS: dict[str, list[str]] = {
    "sites": ["site_id", "site_name", "site_type", "latitude", "longitude", "timezone", "open_hours_json", "dock_gates_count", "city", "region", "country"],
    "products": ["sku_id", "sku_name", "product_family", "base_unit", "unit_weight_kg", "unit_volume_m3", "units_per_pallet", "unit_value"],
    "bom": ["bom_id", "finished_sku_id", "component_sku_id", "component_qty"],
    "supplier_catalog": ["supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny", "reliability_pct"],
    "production_lines": ["line_id", "factory_id", "line_name", "supported_families", "daily_shift_hours", "rate_units_per_hour", "processing_cost_cny_per_unit"],
    "changeover_matrix": ["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"],
    "transport_lanes": ["lane_id", "origin_site_id", "dest_site_id", "transport_mode", "vehicle_type", "rate_type", "distance_km", "capacity_weight_kg", "capacity_volume_m3", "capacity_pallets", "min_charge_cny", "fixed_trip_cost_cny", "rate_per_km_cny", "rate_per_kg_cny", "transit_hours", "cutoff_time_hhmm"],
    "inventory_policies": ["facility_id", "sku_id", "initial_on_hand", "safety_stock_s", "target_max_S", "annual_holding_rate", "stockout_penalty_cny_per_unit"],
    "sourcing_rules": ["destination_id", "sku_id", "sourcing_type", "source_ids"],
    "demand_orders": ["trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at"],
    "facility_expenses": ["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"],
    "events": ["event_id", "name", "event_type", "target_kind", "target_object", "new_state", "coefficient", "occurrence_type", "occurrence_at", "end_at", "delay_days", "trigger", "probability"],
    "fleets": ["facility_id", "vehicle_type", "quantity", "fixed_cost_cny", "cost_time_unit"],
    "supply_edges": SUPPLY_EDGE_COLS,
    "manufacturing_edges": MANUFACTURING_EDGE_COLS,
    "distribution_edges": DISTRIBUTION_EDGE_COLS,
}

_CASE_CSV_FILENAMES: dict[str, str] = {
    "sites": "sites.csv",
    "products": "products.csv",
    "bom": "bom.csv",
    "supplier_catalog": "supplier_catalog.csv",
    "production_lines": "production_lines.csv",
    "changeover_matrix": "changeover_matrix.csv",
    "transport_lanes": "transport_lanes_and_rates.csv",
    "inventory_policies": "inventory_policies.csv",
    "sourcing_rules": "sourcing_rules.csv",
    "demand_orders": "customer_demand_orders.csv",
    "facility_expenses": "facility_expenses.csv",
    "events": "events.csv",
    "fleets": "fleets.csv",
    "supply_edges": "supply_edges.csv",
    "manufacturing_edges": "manufacturing_edges.csv",
    "distribution_edges": "distribution_edges.csv",
}


@dataclass
class EtlRunResult:
    """声明式 ETL 运行产物总包。"""

    bundle: CaseBundle
    tables: dict[str, pd.DataFrame]
    quarantined: dict[str, pd.DataFrame]
    audit: EtlAuditReport
    report_paths: dict[str, Path] = field(default_factory=dict)


def _strip_internal_audit_cols(df: pd.DataFrame) -> pd.DataFrame:
    drop_cols = [c for c in ("_source_file", "_source_row_index", "_outlier_flag") if c in df.columns]
    return df.drop(columns=drop_cols) if drop_cols else df


def _merge_quarantine(
    target_map: dict[str, pd.DataFrame],
    table_name: str,
    part: pd.DataFrame,
) -> None:
    if part is None or part.empty:
        return
    if table_name not in target_map or target_map[table_name].empty:
        target_map[table_name] = part.reset_index(drop=True)
    else:
        target_map[table_name] = pd.concat([target_map[table_name], part], ignore_index=True)


def _write_clean_case_dir(bundle: CaseBundle, out_case_dir: Path, scenario_name: str) -> None:
    base_dir = out_case_dir / "base"
    scen_dir = out_case_dir / "scenarios"
    base_dir.mkdir(parents=True, exist_ok=True)
    scen_dir.mkdir(parents=True, exist_ok=True)

    manifest_dict = bundle.manifest.model_dump(mode="json")
    (out_case_dir / "case.yaml").write_text(
        yaml.safe_dump(manifest_dict, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    for attr_name, fname in _CASE_CSV_FILENAMES.items():
        df: pd.DataFrame = getattr(bundle, attr_name)
        df.to_csv(base_dir / fname, index=False, encoding="utf-8-sig")

    overlay_dict = {
        "scenario_id": bundle.scenario_id,
        "description": bundle.scenario_description or bundle.manifest.description,
    }
    (scen_dir / f"{scenario_name}.yaml").write_text(
        yaml.safe_dump(overlay_dict, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def run_etl_pipeline(
    config: EtlMappingConfig | Path,
    scenario_name: str = "baseline",
    pre_clean_hooks: list[TransformHook] | None = None,
    post_clean_hooks: list[TransformHook] | None = None,
    out_case_dir: Path | None = None,
    report_dir: Path | None = None,
    project_db: Path | None = None,
) -> EtlRunResult:
    """运行声明式脏数据 ETL：源装配 → 两级换算 → 清洗隔离 → 规范 CaseBundle 组装与落盘。"""
    cfg = load_etl_config(config) if isinstance(config, Path) else config
    base_dir = Path(cfg.base_dir) if cfg.base_dir else Path(".")
    tz = resolve_tz(cfg.case_manifest.timezone)

    # 1. 加载各逻辑数据源，并处理直接入库表与 Join 装配表
    raw_sources: dict[str, pd.DataFrame] = {}
    tables: dict[str, pd.DataFrame] = {}
    for s_spec in cfg.sources:
        src_df = load_source_dataframe(s_spec, base_dir)
        raw_sources[s_spec.source_id] = src_df
        if s_spec.target_table:
            tname = s_spec.target_table
            tables[tname] = (
                pd.concat([tables[tname], src_df], ignore_index=True)
                if tname in tables
                else src_df
            )

    if cfg.joins:
        joined = apply_joins(raw_sources, cfg.joins)
        for tname, jdf in joined.items():
            tables[tname] = (
                pd.concat([tables[tname], jdf], ignore_index=True)
                if tname in tables
                else jdf
            )

    # 2. 执行清洗前自定义转换钩子
    for hook in pre_clean_hooks or []:
        tables = hook(tables, cfg)

    # 3. 执行列名映射、默认值填充、两级单位换算与多币种折算
    quarantined: dict[str, pd.DataFrame] = {}
    pre_input_counts: dict[str, int] = {}
    pre_converted_counts: dict[str, int] = {}
    pre_flagged_counts: dict[str, int] = {}
    pre_issue_counts: dict[str, dict[str, int]] = {}

    for tname in list(tables.keys()):
        df = tables[tname]
        pre_input_counts[tname] = len(df)
        df = apply_column_mapping_and_defaults(
            df,
            cfg.column_mappings.get(tname),
            cfg.defaults.get(tname),
        )
        conv_cnt = 0
        flag_cnt = 0
        iss_cnt: dict[str, int] = {}

        if tname in cfg.unit_conversions:
            df, q_unit, u_conv, u_flag = apply_unit_conversion(df, cfg.unit_conversions[tname])
            conv_cnt += u_conv
            flag_cnt += u_flag
            if not q_unit.empty:
                _merge_quarantine(quarantined, tname, q_unit)
                iss_cnt["UNKNOWN_UNIT"] = iss_cnt.get("UNKNOWN_UNIT", 0) + len(q_unit)

        if tname in cfg.currency_conversions:
            df, q_ccy, c_conv = apply_currency_conversion(df, cfg.currency_conversions[tname])
            conv_cnt += c_conv
            if not q_ccy.empty:
                _merge_quarantine(quarantined, tname, q_ccy)
                iss_cnt["UNKNOWN_CURRENCY"] = iss_cnt.get("UNKNOWN_CURRENCY", 0) + len(q_ccy)

        tables[tname] = df
        pre_converted_counts[tname] = conv_cnt
        pre_flagged_counts[tname] = flag_cnt
        pre_issue_counts[tname] = iss_cnt

    for tname, cols in _DEFAULT_TABLE_COLS.items():
        if tname not in tables:
            tables[tname] = pd.DataFrame(columns=cols)
            pre_input_counts[tname] = 0
            pre_converted_counts[tname] = 0
            pre_flagged_counts[tname] = 0
            pre_issue_counts[tname] = {}

    # 补全 demand_orders 可选 trace_id
    dem_df = tables["demand_orders"]
    if not dem_df.empty and "trace_id" not in dem_df.columns:
        dem_df = dem_df.copy()
        dem_df["trace_id"] = [f"TRC_{i:05d}" for i in range(1, len(dem_df) + 1)]
        tables["demand_orders"] = dem_df

    # 4. 依拓扑外键顺序执行 5 类脏数据清洗
    geo_lookup = load_geo_lookup(cfg.geo_lookup_path, base_dir)
    clean_results: list[TableCleanResult] = []

    res_sites = clean_sites(tables["sites"], geo_lookup, cfg.cleaning, cfg.case_manifest.timezone)
    clean_results.append(res_sites)
    tables["sites"] = res_sites.clean_df
    _merge_quarantine(quarantined, "sites", res_sites.quarantine_df)

    res_prods = clean_products(tables["products"])
    clean_results.append(res_prods)
    tables["products"] = res_prods.clean_df
    _merge_quarantine(quarantined, "products", res_prods.quarantine_df)

    valid_sites = set(tables["sites"]["site_id"].astype(str).tolist())
    valid_customers = set(
        tables["sites"].loc[tables["sites"]["site_type"] == "CUSTOMER", "site_id"].astype(str).tolist()
    )
    valid_suppliers = set(
        tables["sites"].loc[tables["sites"]["site_type"] == "SUPPLIER", "site_id"].astype(str).tolist()
    )
    valid_factories = set(
        tables["sites"].loc[tables["sites"]["site_type"] == "FACTORY", "site_id"].astype(str).tolist()
    )
    valid_skus = set(tables["products"]["sku_id"].astype(str).tolist())

    res_bom = clean_bom(tables["bom"], valid_skus, cfg.cleaning)
    clean_results.append(res_bom)
    tables["bom"] = res_bom.clean_df
    _merge_quarantine(quarantined, "bom", res_bom.quarantine_df)

    res_sup = clean_foreign_key_table(
        "supplier_catalog",
        tables["supplier_catalog"],
        [("supplier_id", valid_suppliers, "ORPHAN_SUPPLIER"), ("raw_sku_id", valid_skus, "ORPHAN_SKU")],
        cfg.cleaning,
    )
    clean_results.append(res_sup)
    tables["supplier_catalog"] = res_sup.clean_df
    _merge_quarantine(quarantined, "supplier_catalog", res_sup.quarantine_df)

    res_lines = clean_foreign_key_table(
        "production_lines",
        tables["production_lines"],
        [("factory_id", valid_factories, "ORPHAN_FACTORY")],
        cfg.cleaning,
    )
    clean_results.append(res_lines)
    tables["production_lines"] = res_lines.clean_df
    _merge_quarantine(quarantined, "production_lines", res_lines.quarantine_df)

    res_co = clean_foreign_key_table(
        "changeover_matrix",
        tables["changeover_matrix"],
        [("from_sku_id", valid_skus, "ORPHAN_SKU"), ("to_sku_id", valid_skus, "ORPHAN_SKU")],
        cfg.cleaning,
    )
    clean_results.append(res_co)
    tables["changeover_matrix"] = res_co.clean_df
    _merge_quarantine(quarantined, "changeover_matrix", res_co.quarantine_df)

    res_lanes = clean_foreign_key_table(
        "transport_lanes",
        tables["transport_lanes"],
        [("origin_site_id", valid_sites, "ORPHAN_SITE"), ("dest_site_id", valid_sites, "ORPHAN_SITE")],
        cfg.cleaning,
    )
    clean_results.append(res_lanes)
    tables["transport_lanes"] = res_lanes.clean_df
    _merge_quarantine(quarantined, "transport_lanes", res_lanes.quarantine_df)

    res_inv = clean_inventory_policies(tables["inventory_policies"], valid_sites, valid_skus, cfg.cleaning)
    clean_results.append(res_inv)
    tables["inventory_policies"] = res_inv.clean_df
    _merge_quarantine(quarantined, "inventory_policies", res_inv.quarantine_df)

    res_dem = clean_demand_orders(tables["demand_orders"], valid_customers, valid_skus, cfg.cleaning, tz)
    clean_results.append(res_dem)
    tables["demand_orders"] = res_dem.clean_df
    _merge_quarantine(quarantined, "demand_orders", res_dem.quarantine_df)

    valid_lines = set(tables["production_lines"]["line_id"].astype(str).tolist())
    if not tables["supply_edges"].empty:
        res_se = clean_foreign_key_table(
            "supply_edges",
            tables["supply_edges"],
            [
                ("supplier_id", valid_suppliers, "ORPHAN_SUPPLIER"),
                ("factory_id", valid_factories, "ORPHAN_FACTORY"),
                ("raw_sku_id", valid_skus, "ORPHAN_SKU"),
            ],
            cfg.cleaning,
        )
        clean_results.append(res_se)
        tables["supply_edges"] = res_se.clean_df
        _merge_quarantine(quarantined, "supply_edges", res_se.quarantine_df)

    if not tables["manufacturing_edges"].empty:
        res_me = clean_foreign_key_table(
            "manufacturing_edges",
            tables["manufacturing_edges"],
            [
                ("factory_id", valid_factories, "ORPHAN_FACTORY"),
                ("line_id", valid_lines, "ORPHAN_LINE"),
                ("sku_id", valid_skus, "ORPHAN_SKU"),
            ],
            cfg.cleaning,
        )
        clean_results.append(res_me)
        tables["manufacturing_edges"] = res_me.clean_df
        _merge_quarantine(quarantined, "manufacturing_edges", res_me.quarantine_df)

    if not tables["distribution_edges"].empty:
        valid_dist_skus = valid_skus | {"*"}
        res_de = clean_foreign_key_table(
            "distribution_edges",
            tables["distribution_edges"],
            [
                ("origin_site_id", valid_sites, "ORPHAN_SITE"),
                ("dest_site_id", valid_sites, "ORPHAN_SITE"),
                ("sku_id", valid_dist_skus, "ORPHAN_SKU"),
            ],
            cfg.cleaning,
        )
        clean_results.append(res_de)
        tables["distribution_edges"] = res_de.clean_df
        _merge_quarantine(quarantined, "distribution_edges", res_de.quarantine_df)

    # 5. 执行清洗后钩子
    for hook in post_clean_hooks or []:
        tables = hook(tables, cfg)

    # 6. 自动补全可选的 sourcing_rules 与 fleets（或从旧表严格派生图边）
    if tables["sourcing_rules"].empty and not tables["sites"].empty and not tables["products"].empty:
        tables["sourcing_rules"] = _derive_default_sourcing(
            tables["sites"], tables["products"], tables["bom"], tables["supplier_catalog"]
        )
    if tables["fleets"].empty and not tables["sites"].empty and not tables["transport_lanes"].empty:
        tables["fleets"] = _derive_default_fleets(tables["sites"], tables["transport_lanes"])
    if (
        tables["supply_edges"].empty
        and tables["manufacturing_edges"].empty
        and tables["distribution_edges"].empty
        and not tables["production_lines"].empty
    ):
        sup_e, mfg_e, dist_e = convert_legacy_to_graph_edges(
            tables["sites"],
            tables["products"],
            tables["bom"],
            tables["supplier_catalog"],
            tables["production_lines"],
            tables["sourcing_rules"],
            tables["transport_lanes"],
        )
        tables["supply_edges"] = sup_e
        tables["manufacturing_edges"] = mfg_e
        tables["distribution_edges"] = dist_e

    clean_tables = {k: _strip_internal_audit_cols(v) for k, v in tables.items()}
    case_out = out_case_dir or Path(".")
    bundle = CaseBundle(
        case_dir=case_out,
        manifest=cfg.case_manifest,
        scenario_id=f"{cfg.case_manifest.case_id}_{scenario_name}",
        scenario_description=cfg.case_manifest.description,
        sites=clean_tables["sites"],
        products=clean_tables["products"],
        bom=clean_tables["bom"],
        supplier_catalog=clean_tables["supplier_catalog"],
        production_lines=clean_tables["production_lines"],
        changeover_matrix=clean_tables["changeover_matrix"],
        transport_lanes=clean_tables["transport_lanes"],
        inventory_policies=clean_tables["inventory_policies"],
        sourcing_rules=clean_tables["sourcing_rules"],
        demand_orders=clean_tables["demand_orders"],
        facility_expenses=clean_tables["facility_expenses"],
        events=clean_tables["events"],
        supply_edges=clean_tables["supply_edges"],
        manufacturing_edges=clean_tables["manufacturing_edges"],
        distribution_edges=clean_tables["distribution_edges"],
        fleets=clean_tables["fleets"],
    )

    # 7. 汇总《数据质量体检报告》
    table_summaries: list[TableAuditSummary] = []
    tot_in = 0
    tot_ok = 0
    tot_rep = 0
    tot_flg = 0
    tot_q = 0
    tot_conv = 0
    for r in clean_results:
        tname = r.table_name
        in_rows = pre_input_counts.get(tname, r.input_rows)
        q_df = quarantined.get(tname, pd.DataFrame())
        q_cnt = len(q_df)
        merged_issues = dict(pre_issue_counts.get(tname, {}))
        for k, v in r.issue_counts.items():
            merged_issues[k] = merged_issues.get(k, 0) + v

        samples: list[dict[str, Any]] = []
        if not q_df.empty:
            for rec in q_df.head(10).to_dict("records"):
                samples.append(
                    {
                        "_source_file": rec.get("_source_file", ""),
                        "_source_row_index": rec.get("_source_row_index", ""),
                        "_issue_code": rec.get("_issue_code", ""),
                        "_issue_detail": rec.get("_issue_detail", ""),
                    }
                )

        conv_rows = pre_converted_counts.get(tname, 0)
        flg_rows = pre_flagged_counts.get(tname, 0) + r.flagged_rows
        table_summaries.append(
            TableAuditSummary(
                table_name=tname,
                input_rows=in_rows,
                valid_rows=len(clean_tables[tname]),
                repaired_rows=r.repaired_rows,
                flagged_rows=flg_rows,
                quarantined_rows=q_cnt,
                converted_rows=conv_rows,
                missing_rates=r.missing_rates,
                issue_counts=merged_issues,
                sample_issues=samples,
            )
        )
        tot_in += in_rows
        tot_ok += len(clean_tables[tname])
        tot_rep += r.repaired_rows
        tot_flg += flg_rows
        tot_q += q_cnt
        tot_conv += conv_rows

    audit = EtlAuditReport(
        case_id=cfg.case_manifest.case_id,
        total_input_rows=tot_in,
        total_valid_rows=tot_ok,
        total_repaired_rows=tot_rep,
        total_flagged_rows=tot_flg,
        total_quarantined_rows=tot_q,
        total_converted_rows=tot_conv,
        tables=table_summaries,
    )

    if out_case_dir is not None:
        _write_clean_case_dir(bundle, out_case_dir, scenario_name)
    if project_db is not None and out_case_dir is not None:
        sync_case_to_db(out_case_dir, project_db, scenario_names=[scenario_name])
    report_paths = (
        write_etl_artifacts(audit, quarantined, report_dir)
        if report_dir is not None
        else {}
    )

    return EtlRunResult(
        bundle=bundle,
        tables=clean_tables,
        quarantined=quarantined,
        audit=audit,
        report_paths=report_paths,
    )
