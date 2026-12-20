"""阶段 6 运营级数字孪生（4 期快照滚动推演、分级预警生命周期与应急对策权衡）验收测试。"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from engine.scenario_loader import load_case_scenario
from engine.storage import sync_case_to_db
from engine.twin import (
    AlertThresholds,
    CountermeasureSpec,
    InTransitShipmentRecord,
    InventorySnapshotRecord,
    OperationalSnapshot,
    WipOrderRecord,
    apply_countermeasure_to_bundle,
    derive_countermeasures_for_alert,
    evaluate_alerts,
    evaluate_countermeasures,
    load_snapshot,
    run_rolling_forecast,
    save_snapshot,
)
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_four_period_rolling_snapshots_and_alert_lifecycle(tmp_path: Path) -> None:
    """阶段 6 门禁 #1：连续注入 4 期滚动周快照，验证初态覆写、静态基线隔离及预警生命周期演进。"""
    base_bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orig_start = base_bundle.manifest.horizon_start
    orig_weeks = base_bundle.manifest.horizon_weeks
    orig_inv_snapshot = base_bundle.inventory_policies["initial_on_hand"].tolist()

    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in base_bundle.sites.iterrows()}
    dc_ids = [sid for sid, st in site_types.items() if st in ("DC", "CROSS_DOCK")]
    fac_ids = [sid for sid, st in site_types.items() if st == "FACTORY"]
    sup_ids = sorted({str(x) for x in base_bundle.supplier_catalog["supplier_id"].tolist()})
    fg_skus = [
        str(r["sku_id"])
        for _, r in base_bundle.products.iterrows()
        if str(r["product_family"]) != "RAW_MAT"
    ]
    raw_skus = [
        str(r["sku_id"])
        for _, r in base_bundle.products.iterrows()
        if str(r["product_family"]) == "RAW_MAT"
    ]
    target_dc = dc_ids[0]
    target_fac = fac_ids[0]
    target_fg = fg_skus[0]
    target_rm = raw_skus[0]
    target_sup = sup_ids[0]
    line_id = str(base_bundle.production_lines["line_id"].iloc[0])

    # 构造 4 期连续周快照
    w1_dt = datetime.fromisoformat("2027-01-04T00:00:00+08:00")
    w2_dt = w1_dt + timedelta(days=7)
    w3_dt = w2_dt + timedelta(days=7)
    w4_dt = w3_dt + timedelta(days=7)

    sn_w1 = OperationalSnapshot(
        snapshot_id="SNAP_W01",
        as_of=w1_dt,
        horizon_weeks=4,
        inventory=[InventorySnapshotRecord(site_id=target_dc, sku_id=target_fg, on_hand_qty=2000.0)],
        in_transit=[
            InTransitShipmentRecord(
                shipment_id="TRN_W01_1",
                origin_site_id=target_fac,
                dest_site_id=target_dc,
                sku_id=target_fg,
                qty=200.0,
                eta_at=w1_dt + timedelta(days=2),
            )
        ],
        wip_orders=[
            WipOrderRecord(
                wo_id="WIP_001",
                factory_id=target_fac,
                sku_id=target_fg,
                remaining_qty=80.0,
                completed_qty=20.0,
                expected_finish_at=w1_dt + timedelta(hours=8),
                line_id=line_id,
            )
        ],
    )
    # 顺带测试 JSON / YAML 快照文件读写往返
    snap_yaml = tmp_path / "snap_w01.yaml"
    save_snapshot(sn_w1, snap_yaml)
    assert load_snapshot(snap_yaml).snapshot_id == "SNAP_W01"

    # W02：注入 DC 低库存（击穿安全线）+ 主供应商关闭窗口（触发 NEW 预警）
    sn_w2 = OperationalSnapshot(
        snapshot_id="SNAP_W02",
        as_of=w2_dt,
        horizon_weeks=4,
        inventory=[
            InventorySnapshotRecord(site_id=target_dc, sku_id=target_fg, on_hand_qty=10.0, reserved_qty=5.0),
            InventorySnapshotRecord(site_id=target_fac, sku_id=target_rm, on_hand_qty=5.0),
        ],
        active_events=[
            {
                "event_id": "EV_SUP_CLOSE_W2",
                "name": "PrimarySupplierOutage",
                "event_type": "FacilityStateChange",
                "target_kind": "Supplier",
                "target_object": target_sup,
                "new_state": "Closed",
                "occurrence_type": "Date",
                "occurrence_at": (w2_dt + timedelta(days=1)).isoformat(),
                "end_at": (w2_dt + timedelta(days=6)).isoformat(),
            }
        ],
    )
    # W03：延续同一供方断供风险并继续承压 -> 验证 PERSISTING/ESCALATED
    sn_w3 = OperationalSnapshot(
        snapshot_id="SNAP_W03",
        as_of=w3_dt,
        horizon_weeks=4,
        inventory=[
            InventorySnapshotRecord(site_id=target_dc, sku_id=target_fg, on_hand_qty=2.0),
        ],
        active_events=[
            {
                "event_id": "EV_SUP_CLOSE_W3",
                "name": "PrimarySupplierOutage",
                "event_type": "FacilityStateChange",
                "target_kind": "Supplier",
                "target_object": target_sup,
                "new_state": "Closed",
                "occurrence_type": "Date",
                "occurrence_at": w3_dt.isoformat(),
                "end_at": (w3_dt + timedelta(days=7)).isoformat(),
            }
        ],
    )
    # W04：补货到位（高库存 + 无断供事件）-> 此前供应商预警进入 RESOLVED
    sn_w4 = OperationalSnapshot(
        snapshot_id="SNAP_W04",
        as_of=w4_dt,
        horizon_weeks=4,
        inventory=[
            InventorySnapshotRecord(site_id=target_dc, sku_id=target_fg, on_hand_qty=5000.0),
            InventorySnapshotRecord(site_id=target_fac, sku_id=target_rm, on_hand_qty=4000.0),
        ],
    )

    thresholds = AlertThresholds(
        safety_stock_breach_warn_ratio=1.0,
        safety_stock_breach_crit_ratio=0.5,
        otif_warn_floor=0.95,
    )

    prev_alerts = []
    reports = []
    for sn in (sn_w1, sn_w2, sn_w3, sn_w4):
        fc = run_rolling_forecast(base_bundle, sn, max_iters=2, seed=42)
        assert fc.horizon_weeks == 4
        assert not fc.projected_inventory_df.empty
        assert not fc.line_load_df.empty
        rep = evaluate_alerts(fc, thresholds=thresholds, previous_alerts=prev_alerts)
        prev_alerts = rep.active_alerts
        reports.append(rep)

    # 验证静态基线零污染
    assert base_bundle.manifest.horizon_start == orig_start
    assert base_bundle.manifest.horizon_weeks == orig_weeks
    assert base_bundle.inventory_policies["initial_on_hand"].tolist() == orig_inv_snapshot

    # W02 应新触发断供预警 (NEW)
    w2_dis = [a for a in reports[1].active_alerts if a.alert_type == "SUPPLY_DISRUPTION_WINDOW"]
    assert w2_dis and w2_dis[0].lifecycle_status == "NEW"
    # W03 同指纹断供预警应演进为 PERSISTING 或 ESCALATED
    w3_dis = [a for a in reports[2].active_alerts if a.fingerprint == w2_dis[0].fingerprint]
    assert w3_dis and w3_dis[0].lifecycle_status in ("PERSISTING", "ESCALATED")
    # W04 解除断供事件后应进入 resolved_alerts (RESOLVED)
    w4_res_fps = {a.fingerprint: a for a in reports[3].resolved_alerts}
    assert w2_dis[0].fingerprint in w4_res_fps
    assert w4_res_fps[w2_dis[0].fingerprint].lifecycle_status == "RESOLVED"


def test_countermeasures_derivation_five_actions_and_tradeoff() -> None:
    """阶段 6 门禁 #2：断供与产能超负荷预警派生 >= 3 套对策并在快循环下产出量化权衡表。"""
    base_bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in base_bundle.sites.iterrows()}
    dc_ids = [sid for sid, st in site_types.items() if st in ("DC", "CROSS_DOCK")]
    fac_ids = [sid for sid, st in site_types.items() if st == "FACTORY"]
    sup_ids = sorted({str(x) for x in base_bundle.supplier_catalog["supplier_id"].tolist()})
    fg_skus = [
        str(r["sku_id"])
        for _, r in base_bundle.products.iterrows()
        if str(r["product_family"]) != "RAW_MAT"
    ]

    as_of_dt = datetime.fromisoformat("2027-01-04T00:00:00+08:00")
    snap = OperationalSnapshot(
        snapshot_id="SNAP_DISRUPT",
        as_of=as_of_dt,
        horizon_weeks=4,
        inventory=[InventorySnapshotRecord(site_id=dc_ids[0], sku_id=fg_skus[0], on_hand_qty=5.0)],
        active_events=[
            {
                "event_id": "EV_SUP_BLK",
                "name": "SupplierOutage",
                "event_type": "FacilityStateChange",
                "target_kind": "Supplier",
                "target_object": sup_ids[0],
                "new_state": "Closed",
                "occurrence_type": "Date",
                "occurrence_at": as_of_dt.isoformat(),
                "end_at": (as_of_dt + timedelta(days=10)).isoformat(),
            }
        ],
    )
    forecast = run_rolling_forecast(base_bundle, snap, max_iters=2, seed=42)
    rep = evaluate_alerts(forecast)
    dis_alerts = [a for a in rep.active_alerts if a.alert_type == "SUPPLY_DISRUPTION_WINDOW"]
    assert dis_alerts

    specs = derive_countermeasures_for_alert(dis_alerts[0], forecast.rolling_bundle)
    assert len(specs) >= 3
    assert len({s.action_type for s in specs}) >= 3

    tradeoff = evaluate_countermeasures(forecast, specs, alert=dis_alerts[0], max_iters=2, seed=42)
    assert tradeoff.total_elapsed_seconds < 300.0  # 远快于 5 分钟门限
    df = tradeoff.to_dataframe()
    assert len(df) == len(specs)
    for col in (
        "incremental_action_cost_cny",
        "otif_delta",
        "saved_stockout_orders",
        "recovered_value_cny",
        "net_benefit_cny",
        "roi_ratio",
    ):
        assert col in df.columns

    # 逐一单测全部 5 类标准化应急动作变换与成本核算
    for atype, t_site in (
        ("OVERTIME_SHIFT", fac_ids[0]),
        ("CROSS_PLANT_TRANSFER", fac_ids[0]),
        ("EXPEDITED_TRANSPORT", dc_ids[0]),
        ("DC_REBALANCE", dc_ids[0]),
        ("BACKUP_SUPPLIER", sup_ids[0]),
    ):
        cm = CountermeasureSpec(
            action_id=f"UNIT_{atype}",
            action_type=atype,  # type: ignore[arg-type]
            name=atype,
            target_site_id=t_site,
            target_sku_id=fg_skus[0],
        )
        mod_b, cost = apply_countermeasure_to_bundle(forecast.rolling_bundle, cm)
        assert cost > 0.0
        assert mod_b is not forecast.rolling_bundle

    # 验证 LINE_OVERLOAD 场景也能派生 >= 3 套异构对策
    from engine.twin import TwinAlert

    overload_alert = TwinAlert(
        alert_id="ALT_OVL_TEST",
        fingerprint=f"LINE_OVERLOAD:{base_bundle.production_lines['line_id'].iloc[0]}:*",
        snapshot_id="SNAP_DISRUPT",
        as_of=as_of_dt.isoformat(),
        alert_type="LINE_OVERLOAD",
        severity="CRITICAL",
        entity_type="PRODUCTION_LINE",
        entity_id=str(base_bundle.production_lines["line_id"].iloc[0]),
        metric_name="utilization_proxy",
        observed_value=1.08,
        threshold_value=0.93,
        estimated_financial_impact_cny=15000.0,
        summary_zh="产线负荷超限",
    )
    ovl_specs = derive_countermeasures_for_alert(overload_alert, forecast.rolling_bundle)
    assert len(ovl_specs) >= 3
    assert "OVERTIME_SHIFT" in {s.action_type for s in ovl_specs}
    assert "CROSS_PLANT_TRANSFER" in {s.action_type for s in ovl_specs}


def test_twin_api_and_cli_smoke(tmp_path: Path) -> None:
    db_path = tmp_path / "project.sqlite"
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    sync_case_to_db(SANDBOX_CASE, db_path, ["baseline"])

    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()}
    dc_id = next(sid for sid, st in site_types.items() if st in ("DC", "CROSS_DOCK"))
    sup_id = str(bundle.supplier_catalog["supplier_id"].iloc[0])
    fg_sku = next(
        str(r["sku_id"])
        for _, r in bundle.products.iterrows()
        if str(r["product_family"]) != "RAW_MAT"
    )

    snap = OperationalSnapshot(
        snapshot_id="SNAP_API_E2E",
        as_of=datetime.fromisoformat("2027-01-04T00:00:00+08:00"),
        horizon_weeks=4,
        inventory=[InventorySnapshotRecord(site_id=dc_id, sku_id=fg_sku, on_hand_qty=10.0)],
        active_events=[
            {
                "event_id": "EV_API_BLK",
                "name": "SupplierOutage",
                "event_type": "FacilityStateChange",
                "target_kind": "Supplier",
                "target_object": sup_id,
                "new_state": "Closed",
                "occurrence_type": "Date",
                "occurrence_at": "2027-01-05T00:00:00+08:00",
                "end_at": "2027-01-12T00:00:00+08:00",
            }
        ],
    )
    snap_json = tmp_path / "snap.json"
    save_snapshot(snap, snap_json)

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        project_db=db_path,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "no_ui",
        auto_bootstrap=False,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        r1 = client.post(
            "/api/twin/rolling-forecast",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "snapshot": snap.model_dump(mode="json"),
                "persist": True,
            },
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["alerts"]["summary"]["active_count"] >= 1
        assert pd.DataFrame(d1["projected_inventory"]).shape[0] >= 1

        # 验证已以 backend=L1_TWIN 写入工程库并可由 /api/runs 查出
        runs_resp = client.get("/api/runs?backend=L1_TWIN")
        assert runs_resp.status_code == 200
        assert any(item["run_id"] == d1["run_id"] for item in runs_resp.json()["runs"])

        r2 = client.post(
            "/api/twin/countermeasures/evaluate",
            json={
                "project_id": bundle.manifest.case_id,
                "scenario_id": bundle.scenario_id,
                "snapshot": snap.model_dump(mode="json"),
            },
        )
        assert r2.status_code == 200, r2.text
        d2 = r2.json()
        assert len(d2["tradeoff_report"]["outcomes"]) >= 3
        assert d2["tradeoff_report"]["recommended_action_id"] is not None

    # CLI 子进程烟雾测试
    cli_out = tmp_path / "cli_out"
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT_DIR / "scripts" / "run_digital_twin.py"),
            "countermeasures",
            "--case-dir",
            str(SANDBOX_CASE),
            "--scenario",
            "baseline",
            "--snapshot",
            str(snap_json),
            "--output-dir",
            str(cli_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert (cli_out / "SNAP_API_E2E_countermeasures.csv").is_file()
