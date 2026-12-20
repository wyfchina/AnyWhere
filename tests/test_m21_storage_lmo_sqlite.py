"""阶段 2 M2.1 验收测试：SQLite 规范库、ALX LMO 导出增强、多场景 SQLite 导出及实跑解析修复。"""

from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.exporters.alx_excel import GATES_10_HEADERS, export_case_to_alx_excel
from engine.exporters.alx_sqlite import export_bundles_to_alx_sqlite
from engine.parsers.alx_results import parse_alx_results_dir
from engine.reconcile import compare_scenarios, render_comparison_markdown
from engine.scenario_loader import load_case_scenario
from engine.storage import (
    init_project_db,
    load_bundle_from_db,
    save_alx_run_to_db,
    sync_case_to_db,
)
from engine.storage.models import RunKpiRow, RunTimeseriesRow, SimulationRunRow

ROOT_DIR = Path(__file__).resolve().parent.parent
CASE_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"
RUNS_DIR = ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "sim"
SQLITE_TEMPLATE = ROOT_DIR / "data" / "alx_export_template" / "sim" / "shock_disruption.db"


def test_project_sqlite_bidirectional_sync_and_run_persistence(tmp_path: Path) -> None:
    """验证 project.sqlite 幂等同步、完整还原 CaseBundle 与实跑指标/时序落盘。"""
    db_path = tmp_path / "project.sqlite"
    res1 = sync_case_to_db(CASE_DIR, db_path, scenario_names=["baseline", "shock_disruption"])
    assert res1["project_id"] == "sandbox_24w"
    assert len(res1["scenarios"]) == 2

    # 幂等重复同步不重复造行
    sync_case_to_db(CASE_DIR, db_path, scenario_names=["baseline", "shock_disruption"])

    src_bundle = load_case_scenario(CASE_DIR, "shock_disruption")
    db_bundle = load_bundle_from_db(db_path, "sandbox_24w", "shock_disruption")
    assert db_bundle.scenario_id == src_bundle.scenario_id
    assert len(db_bundle.sites) == len(src_bundle.sites)
    assert len(db_bundle.products) == len(src_bundle.products)
    assert len(db_bundle.fleets) == len(src_bundle.fleets) > 0
    assert len(db_bundle.events) == len(src_bundle.events) == 4
    assert db_bundle.period_demand_multipliers == src_bundle.period_demand_multipliers

    if (RUNS_DIR / "shock").is_dir():
        shock_m = parse_alx_results_dir(RUNS_DIR / "shock", "shock_disruption")
        rid = save_alx_run_to_db(db_path, "sandbox_24w", "shock_disruption", shock_m, run_id="RUN_SHOCK_1")
        assert rid == "RUN_SHOCK_1"

        engine = init_project_db(db_path)
        try:
            with Session(engine) as s:
                assert s.get(SimulationRunRow, "RUN_SHOCK_1") is not None
                kpis = s.scalars(select(RunKpiRow).where(RunKpiRow.run_id == "RUN_SHOCK_1")).all()
                ts = s.scalars(select(RunTimeseriesRow).where(RunTimeseriesRow.run_id == "RUN_SHOCK_1")).all()
                assert len(kpis) >= 10
                assert len(ts) > 100
        finally:
            engine.dispose()


def test_alx_excel_lmo_readiness(tmp_path: Path) -> None:
    """验证 Excel 导出器完整填充 Fleets / Gates / Time Windows 与 7 天 LMO 实验窗口。"""
    bundle = load_case_scenario(CASE_DIR, "baseline")
    assert not bundle.fleets.empty
    out_xlsx = tmp_path / "lmo_ready.xlsx"
    export_case_to_alx_excel(bundle, out_xlsx)

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    supplier_ids = set(bundle.sites.loc[bundle.sites["site_type"] == "SUPPLIER", "site_id"].astype(str))
    non_supplier_count = int((bundle.sites["site_type"] != "SUPPLIER").sum())
    assert wb["Fleets"].max_row - 1 == len(bundle.fleets)
    assert [c.value for c in wb["Loading and Unloading Gates"][1]] == GATES_10_HEADERS
    assert wb["Loading and Unloading Gates"].max_row - 1 == non_supplier_count
    assert wb["Loading and Unloading Gates VT"].max_row - 1 > 0
    gate_facs = {str(r[2]) for r in wb["Loading and Unloading Gates"].iter_rows(min_row=2, values_only=True) if r[2]}
    assert not (gate_facs & supplier_ids)

    tw_rows = list(wb["Time Windows"].iter_rows(min_row=2, values_only=True))
    assert len(tw_rows) > 0
    tw_facs = {str(r[1]) for r in tw_rows if r[1]}
    assert not (tw_facs & supplier_ids)
    # 同一站点不应出现重复时间窗操作或重叠报错风险
    per_fac: dict[str, list[tuple[str, str]]] = {}
    for _, fac, op, st, et, _ in tw_rows:
        assert op in {"PRODUCTION", "LOADING_AND_DISPATCHING", "RECEIVING_AND_UNLOADING"}
        for prev_st, prev_et in per_fac.setdefault(str(fac), []):
            assert str(et) <= prev_st or str(st) >= prev_et
        per_fac[str(fac)].append((str(st), str(et)))

    exp_rows = {
        (r[0].value, r[1].value): r[2].value for r in wb["Experiments"].iter_rows(min_row=2)
    }
    lmo_start = exp_rows[("Last mile optimization", "startDate")]
    lmo_stop = exp_rows[("Last mile optimization", "stopDate")]
    assert isinstance(lmo_start, datetime) and isinstance(lmo_stop, datetime)
    assert (lmo_stop - lmo_start).days == bundle.manifest.lmo_window_days

    with zipfile.ZipFile(out_xlsx, "r") as zf:
        assert "xl/sharedStrings.xml" in zf.namelist()
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for el in rels_root:
            assert not el.attrib.get("Target", "").startswith("/xl/")


def test_alx_sqlite_multi_scenario_export(tmp_path: Path) -> None:
    """验证多场景原生 SQLite 导出器 74 表 DDL 一致性、EAV 参数与多场景共存。"""
    bundles = [
        load_case_scenario(CASE_DIR, "baseline"),
        load_case_scenario(CASE_DIR, "shock_disruption"),
        load_case_scenario(CASE_DIR, "mitigation_buffer"),
    ]
    out_db = tmp_path / "alx_all.db"
    export_bundles_to_alx_sqlite(bundles, out_db, template_db=SQLITE_TEMPLATE)

    conn = sqlite3.connect(f"file:{out_db}?mode=ro", uri=True)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert len(tables) == 74

        scens = [
            r[0]
            for r in conn.execute("SELECT Scenario FROM export_scenario_settings ORDER BY rowid").fetchall()
        ]
        assert len(scens) == 3
        assert len(set(scens)) == 3

        assert conn.execute("SELECT COUNT(*) FROM export_sim_fleets").fetchone()[0] == sum(
            len(b.fleets) for b in bundles
        )
        sup_ids = set(bundles[0].sites.loc[bundles[0].sites["site_type"] == "SUPPLIER", "site_id"].astype(str))
        non_sup_cnt = int((bundles[0].sites["site_type"] != "SUPPLIER").sum())
        assert conn.execute("SELECT COUNT(*) FROM export_sim_loading_and_unloading_gates").fetchone()[0] == non_sup_cnt * 3
        assert conn.execute("SELECT COUNT(*) FROM export_sim_time_windows").fetchone()[0] == non_sup_cnt * 3
        db_gate_facs = {r[0] for r in conn.execute("SELECT DISTINCT Facility FROM export_sim_loading_and_unloading_gates").fetchall()}
        db_tw_facs = {r[0] for r in conn.execute("SELECT DISTINCT Facility FROM export_sim_time_windows").fetchall()}
        assert not (db_gate_facs & sup_ids)
        assert not (db_tw_facs & sup_ids)
        assert conn.execute("SELECT COUNT(*) FROM export_sim_events").fetchone()[0] == 8
        assert conn.execute("SELECT COUNT(*) FROM export_sim_custom_parameters_entries").fetchone()[0] > 500
    finally:
        conn.close()


@pytest.mark.skipif(not RUNS_DIR.is_dir(), reason="缺少本地 runs 实跑输出目录")
def test_parse_live_base_shock_mitigation_runs() -> None:
    """验证修复后的解析器在真实导出的 base / shock / mitigation 上无换型误算且指标完整。"""
    m_base = parse_alx_results_dir(RUNS_DIR / "base", "base")
    m_shock = parse_alx_results_dir(RUNS_DIR / "shock", "shock")
    m_mit = parse_alx_results_dir(RUNS_DIR / "mitigation", "mitigation")

    for m in (m_base, m_shock, m_mit):
        assert m.pnl_balanced is True
        assert m.monotonic_violations == 0
        assert m.service_level_summary is not None
        assert 0.5 < m.service_level_summary["mean"] <= 1.0
        # 确认不再将 168 天空闲时间(4033h)误算进换型时长
        assert 40.0 < m.changeover_total_hours < 200.0
        for info in m.line_stats.values():
            assert info["changeover_hours"] < 150.0

    assert m_mit.changeover_total_cost < m_base.changeover_total_cost
    assert m_mit.production_orders_total > 0
    assert m_mit.total_produced_qty > 50000.0
    assert m_shock.events_triggered_count > 0
    assert m_shock.bullwhip_summary is not None
    assert m_shock.recovery_summary is not None

    comp = compare_scenarios([m_base, m_shock, m_mit])
    md = render_comparison_markdown(comp)
    assert "base" in md and "shock" in md and "mitigation" in md
    assert "闭合 / 0 笔" in md
