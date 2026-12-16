"""Anylo 契约校验与沙盘数据集自动化测试（全离线，无需 anyLogistix 实例）。"""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
import pandas as pd

from engine.contracts import validate_canonical_dataset

ROOT_DIR = Path(__file__).resolve().parent.parent
CANONICAL_DIR = ROOT_DIR / "data" / "canonical"
RAW_DIR = ROOT_DIR / "data" / "raw"
EXCEL_PATH = ROOT_DIR / "output" / "alx" / "sandbox_24w" / "inputs" / "sim" / "baseline.xlsx"
TEMPLATE_PATH = ROOT_DIR / "data" / "alx_export_template" / "sim" / "带产线切换的太阳能板生产.xlsx"


def _copy_sandbox(tmp_path: Path) -> tuple[Path, Path]:
    dst_can = tmp_path / "canonical"
    dst_raw = tmp_path / "raw"
    shutil.copytree(CANONICAL_DIR, dst_can)
    shutil.copytree(RAW_DIR, dst_raw)
    return dst_can, dst_raw


def test_sandbox_canonical_dataset_passes_and_covers_three_linkages() -> None:
    report = validate_canonical_dataset(CANONICAL_DIR, RAW_DIR)
    assert report.passed, f"契约校验未通过: {report.errors}"
    assert report.metrics["total_orders"] == 360
    assert report.metrics["sites_count"] == 30
    assert report.metrics["suppliers_count"] == 20
    assert report.metrics["factories_count"] == 2
    assert report.metrics["dcs_count"] == 3
    assert report.metrics["customers_count"] == 5
    assert report.metrics["products_count"] == 16
    assert report.metrics["finished_goods_count"] == 6
    assert report.metrics["raw_materials_count"] == 10
    assert report.metrics["capacity_records"] == 96
    assert report.metrics["effective_cap_ratio_min"] < 1.0
    reasons = report.metrics["delay_reason_counts"]
    assert reasons.get("CHANGEOVER", 0) > 0
    assert reasons.get("BREAKDOWN", 0) > 0
    assert reasons.get("WIP_BLOCK", 0) > 0
    assert reasons.get("MATERIAL_SHORT", 0) > 0
    assert report.metrics["stockout_count"] > 0
    assert report.metrics["missed_cutoff_count"] > 0
    assert report.metrics["late_delivery_count"] > 0


def test_alx_exchange_excel_has_expected_sheets() -> None:
    assert EXCEL_PATH.is_file()
    assert TEMPLATE_PATH.is_file()
    wb = openpyxl.load_workbook(EXCEL_PATH, data_only=False)
    tpl_wb = openpyxl.load_workbook(TEMPLATE_PATH, read_only=True)
    assert wb.sheetnames == tpl_wb.sheetnames
    assert len(wb.sheetnames) == 74

    settings = {
        ws_row[0].value: ws_row[1].value
        for ws_row in wb["Scenario settings"].iter_rows(min_row=2)
    }
    assert settings["Scenario Version"] == "3.4.3"
    assert settings["Type"] == "SIM"

    expected_counts = {
        "Suppliers": 20,
        "Factories": 2,
        "Distribution Centers": 3,
        "Customers": 5,
        "Locations": 30,
        "Products": 16,
        "BOM": 6,
        "BOM Components": 18,
        "Periods": 24,
        "Production Lines": 4,
        "Production": 12,
        "Production Changeovers": 30,
        "Inventory": 50,
        "Demand": 30,
        "Icons": 4,
    }
    for sheet_name, row_count in expected_counts.items():
        assert wb[sheet_name].max_row - 1 == row_count, f"{sheet_name} 数据行数不匹配"

    locations = {r[0].value for r in wb["Locations"].iter_rows(min_row=2)}
    products = {r[0].value for r in wb["Products"].iter_rows(min_row=2)}
    boms = {r[0].value for r in wb["BOM"].iter_rows(min_row=2)}
    lines = {r[0].value for r in wb["Production Lines"].iter_rows(min_row=2)}
    changeovers = {r[0].value for r in wb["Production Changeovers"].iter_rows(min_row=2)}
    all_facilities = (
        {r[0].value for r in wb["Suppliers"].iter_rows(min_row=2)}
        | {r[0].value for r in wb["Factories"].iter_rows(min_row=2)}
        | {r[0].value for r in wb["Distribution Centers"].iter_rows(min_row=2)}
        | {r[0].value for r in wb["Customers"].iter_rows(min_row=2)}
    )

    for sheet_name in ("Suppliers", "Factories", "Distribution Centers", "Customers"):
        loc_col = 3
        for r in wb[sheet_name].iter_rows(min_row=2):
            assert r[loc_col].value in locations

    for r in wb["BOM"].iter_rows(min_row=2):
        assert r[2].value in products
    for r in wb["BOM Components"].iter_rows(min_row=2):
        assert r[0].value in boms
        assert r[1].value in products
    for r in wb["Production"].iter_rows(min_row=2):
        assert r[1].value in all_facilities
        assert r[2].value in products
        assert r[10].value in lines
        assert r[12].value in boms
    for r in wb["Production Lines Changeovers"].iter_rows(min_row=2):
        assert r[0].value in lines
        assert r[1].value in changeovers
    for r in wb["Sourcing Sources"].iter_rows(min_row=2):
        assert r[1].value in all_facilities
    for r in wb["Shipping Destinations"].iter_rows(min_row=2):
        assert r[1].value in all_facilities

    # 检查零旧西班牙场景残留且除汇率表外无 EUR
    legacy_tokens = (
        "Panel Manufacturing",
        "Basic Panel",
        "Smart Panel",
        "First-step Lines",
        "Last-step Lines",
        "Portugal Component Supplier",
        "A Coruña",
    )
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        for row in ws.iter_rows(values_only=True):
            for val in row:
                if isinstance(val, str):
                    for tok in legacy_tokens:
                        assert tok not in val, f"{sheet_name} 存在旧模板残留 '{tok}'"
                    if sheet_name != "Project Unit Conversions":
                        assert val != "EUR" and val != "i18n-Project-Unit-EUR", (
                            f"{sheet_name} 存在未转换的 EUR 单位 '{val}'"
                        )


def test_alx_exchange_excel_ooxml_compatibility() -> None:
    assert EXCEL_PATH.is_file()
    with zipfile.ZipFile(EXCEL_PATH, "r") as zf:
        names = set(zf.namelist())
        assert "xl/sharedStrings.xml" in names
        ct_xml = zf.read("[Content_Types].xml").decode("utf-8")
        assert "/xl/sharedStrings.xml" in ct_xml
        assert "sharedStrings+xml" in ct_xml

        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rels = list(rels_root)
        assert any(
            el.attrib.get("Type", "").endswith("/sharedStrings") and el.attrib.get("Target") == "sharedStrings.xml"
            for el in rels
        )
        for el in rels:
            assert not el.attrib.get("Target", "").startswith("/xl/"), f"存在绝对路径 Target: {el.attrib}"

        custom_xml = zf.read("docProps/custom.xml").decode("utf-8")
        assert "export-file-type" in custom_xml and "SCENARIO" in custom_xml

    wb = openpyxl.load_workbook(EXCEL_PATH, data_only=False)
    for sheet_name in ("Scenario settings", "Periods", "Inventory", "Experiments"):
        ws = wb[sheet_name]
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, datetime):
                    assert cell.number_format == "M/d/yy HH:mm:ss", (
                        f"{sheet_name}!{cell.coordinate} 日期格式异常: {cell.number_format}"
                    )


def test_rejects_orphan_trace_id(tmp_path: Path) -> None:
    can_dir, raw_dir = _copy_sandbox(tmp_path)
    p = can_dir / "interplant_and_dc_flows.csv"
    df = pd.read_csv(p)
    df.loc[0, "trace_id"] = "TRC-ORPHAN-9999"
    df.to_csv(p, index=False, encoding="utf-8-sig")

    report = validate_canonical_dataset(can_dir, raw_dir)
    assert not report.passed
    assert any("孤儿 trace_id" in e or "未完全闭环" in e for e in report.errors)


def test_rejects_zero_pallet_conversion_for_ftl(tmp_path: Path) -> None:
    can_dir, raw_dir = _copy_sandbox(tmp_path)
    p = can_dir / "products.csv"
    df = pd.read_csv(p)
    df.loc[0, "units_per_pallet"] = 0.0
    df.to_csv(p, index=False, encoding="utf-8-sig")

    report = validate_canonical_dataset(can_dir, raw_dir)
    assert not report.passed
    assert any("products.csv" in e for e in report.errors)


def test_rejects_non_monotonic_wo_timestamps(tmp_path: Path) -> None:
    can_dir, raw_dir = _copy_sandbox(tmp_path)
    p = can_dir / "shopfloor_wo_feedback.csv"
    df = pd.read_csv(p)
    df.loc[0, "actual_finish_at"] = "2026-01-01T00:00:00+08:00"
    df.to_csv(p, index=False, encoding="utf-8-sig")

    report = validate_canonical_dataset(can_dir, raw_dir)
    assert not report.passed
    assert any("actual_finish_at" in e for e in report.errors)


def test_rejects_inconsistent_missed_cutoff_flag(tmp_path: Path) -> None:
    can_dir, raw_dir = _copy_sandbox(tmp_path)
    p = can_dir / "lastmile_schedule_and_constraints.csv"
    df = pd.read_csv(p)
    idx = df.index[df["missed_cutoff_flag"] == True][0]  # noqa: E712
    df.loc[idx, "missed_cutoff_flag"] = False
    df.to_csv(p, index=False, encoding="utf-8-sig")

    report = validate_canonical_dataset(can_dir, raw_dir)
    assert not report.passed
    assert any("missed_cutoff_flag" in e for e in report.errors)


def test_rejects_shopfloor_vendor_specific_column(tmp_path: Path) -> None:
    can_dir, raw_dir = _copy_sandbox(tmp_path)
    p = can_dir / "plant_production_orders.csv"
    df = pd.read_csv(p)
    df["plantsim_internal_id"] = "PS-001"
    df.to_csv(p, index=False, encoding="utf-8-sig")

    report = validate_canonical_dataset(can_dir, raw_dir)
    assert not report.passed
    assert any("工具解耦契约" in e for e in report.errors)
