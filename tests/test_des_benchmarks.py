"""T1–T6 自主 DES vs ALX 同边界基准测试套件（含严格导出模式、物理激活、T6 多复制与裁判门禁验证）。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import openpyxl

from engine.des.contracts import DesConfig
from engine.des.runner import run_des_experiment
from engine.exporters.alx_excel import export_case_to_alx_excel
from engine.parsers.alx_results import AlxScenarioMetrics, parse_alx_results_dir
from engine.scenario_loader import load_case_scenario
from scripts.benchmark_des_vs_alx import (
    _CONFIG_BY_CASE,
    BENCHMARK_DES_CONFIG,
    _extract_alx_value,
    evaluate_benchmark_case,
    evaluate_t6_sandbox_multirep,
    evaluate_t7_lmo_benchmark,
    evaluate_t8_risk_benchmark,
    run_all_benchmarks,
)
from scripts.build_des_benchmarks import build_all_benchmarks, build_all_t1_to_t3_benchmarks

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_alx_exporter_benchmark_strict_mode(tmp_path: Path) -> None:
    """1. 验证 benchmark_strict=True 严格锁定 ALX 导出边界（含 T5a NotAllowed 与 T5b FTL）。"""
    artifacts = build_all_benchmarks(ROOT_DIR)
    bundle_t3 = load_case_scenario(artifacts["bm_t3_changeover_bottleneck"]["case_dir"], "baseline")
    strict_xlsx = tmp_path / "strict_t3.xlsx"
    export_case_to_alx_excel(
        bundle_t3,
        strict_xlsx,
        template_path=ROOT_DIR / "data" / "alx_export_template" / "sim" / "带产线切换的太阳能板生产.xlsx",
        benchmark_strict=True,
    )

    wb = openpyxl.load_workbook(strict_xlsx, data_only=True)

    # 1) Inventory: Safety stock == 0.0 且 Minimum Split Ratio == 0.99
    ws_inv = wb["Inventory"]
    inv_headers = [c.value for c in ws_inv[1]]
    ss_idx = inv_headers.index("Col 6")
    pt_idx = inv_headers.index("Policy Type")
    msr_idx = inv_headers.index("Minimum Split Ratio")
    for row in ws_inv.iter_rows(min_row=2, values_only=True):
        if row[0] is not None:
            assert abs(float(row[msr_idx]) - 0.99) < 1e-6
        if row[pt_idx] == "InventoryPolicyMinMaxSafetyStock":
            assert float(row[ss_idx]) == 0.0

    # 2) Demand: 22 列确定性 PeriodicDemand (First day / Value / Value)
    ws_dem = wb["Demand"]
    dem_headers = [c.value for c in ws_dem[1]]
    assert len(dem_headers) == 22
    r1 = [c.value for c in ws_dem[2]]
    assert r1[5] == "First day"
    assert r1[7] == "Value" and r1[8] == "Value"
    assert r1[11] == "Value" and r1[12] == "Value"

    # 3) Paths: Straight=True 且按件公里单价对齐 0.005 USD/pcs/km
    ws_path = wb["Paths"]
    path_headers = [c.value for c in ws_path[1]]
    straight_idx = path_headers.index("Straight")
    rate_idx = path_headers.index("Col 4")
    p_row = [c.value for c in ws_path[2]]
    assert p_row[straight_idx] is True
    assert abs(float(p_row[rate_idx]) - 0.005) < 1e-4

    # 4) Shipping: 00:00:00 ~ 23:59:00 连续发运
    ws_ship = wb["Shipping"]
    ship_headers = [c.value for c in ws_ship[1]]
    st_idx = ship_headers.index("Start Time")
    et_idx = ship_headers.index("End Time")
    for row in ws_ship.iter_rows(min_row=2, values_only=True):
        if row[0] is not None:
            assert row[st_idx] == "00:00:00"
            assert row[et_idx] == "23:59:00"

    # 5) Production Changeovers: 窄三角 min < mode < max (误差 <= 0.2%)
    ws_co = wb["Production Changeovers"]
    for row in ws_co.iter_rows(min_row=2, values_only=True):
        if row[0] is not None and float(row[8]) > 0.0:
            min_h, max_h, mode_h = float(row[6]), float(row[7]), float(row[8])
            assert min_h < mode_h < max_h
            assert (max_h - min_h) / mode_h < 0.01

    # 6) Fleets: benchmark_strict=True 时必须清空默认车队（无 $50/天车队费泄漏）
    ws_fleets = wb["Fleets"]
    fleet_rows = [r for r in ws_fleets.iter_rows(min_row=2, values_only=True) if r[0] is not None]
    assert fleet_rows == []

    # 7) T2 Sourcing: DC 必须导出为 SourcingTypeMultipleClosest 以支持停机切备
    wb_t2 = openpyxl.load_workbook(artifacts["bm_t2_multi_route_failover"]["alx_input"], data_only=True)
    ws_src = wb_t2["Sourcing"]
    dc_src_types = {
        str(r[3])
        for r in ws_src.iter_rows(min_row=2, values_only=True)
        if r[0] is not None and str(r[1]).startswith("DC_")
    }
    assert dc_src_types == {"SourcingTypeMultipleClosest"}

    # 8) T5a Demand: Backorder Policy == NotAllowed
    wb_t5a = openpyxl.load_workbook(artifacts["bm_t5a_lost_sales"]["alx_input"], data_only=True)
    ws_d5a = wb_t5a["Demand"]
    d5a_hdr = [c.value for c in ws_d5a[1]]
    bp_idx = d5a_hdr.index("Backorder Policy")
    bp_vals = {r[bp_idx] for r in ws_d5a.iter_rows(min_row=2, values_only=True) if r[0] is not None}
    assert bp_vals == {"NotAllowed"}

    # 9) T5b Shipping: FTL 线路导出 ShippingPolicyFTL / Min load ratio / 0.7
    wb_t5b = openpyxl.load_workbook(artifacts["bm_t5b_ftl_consolidation"]["alx_input"], data_only=True)
    ws_s5b = wb_t5b["Shipping"]
    ftl_rows = [
        r for r in ws_s5b.iter_rows(min_row=2, values_only=True) if r[0] is not None and r[4] == "ShippingPolicyFTL"
    ]
    assert len(ftl_rows) >= 1
    assert ftl_rows[0][5] == "Min load ratio"
    assert abs(float(ftl_rows[0][6]) - 0.7) < 1e-6

    # 10) T4 Shipping: 多车型供应商按具体 origin_site_id 拆行，避免混用 (All suppliers)
    wb_t4 = openpyxl.load_workbook(artifacts["bm_t4_bom_shortage"]["alx_input"], data_only=True)
    ws_s4 = wb_t4["Shipping"]
    sup_ship_pairs = {
        (str(r[1]), str(r[3]))
        for r in ws_s4.iter_rows(min_row=2, values_only=True)
        if r[0] is not None and str(r[1]).startswith("SUP_")
    }
    assert sup_ship_pairs == {("SUP_FAST", "TRUCK_5T_LTL"), ("SUP_SLOW", "TRUCK_SLOW")}


def test_build_and_run_t1_t2_t3_benchmarks() -> None:
    """2. 验证 T1–T3 基准用例在 DES 确定性配置下的物质守恒、P&L 平衡与机制精确激活。"""
    artifacts = build_all_t1_to_t3_benchmarks(ROOT_DIR)
    assert set(artifacts.keys()) == {
        "bm_t1_single_chain",
        "bm_t2_multi_route_failover",
        "bm_t3_changeover_bottleneck",
    }

    # T1 极简单链
    b1 = load_case_scenario(artifacts["bm_t1_single_chain"]["case_dir"], "baseline")
    r1 = run_des_experiment(b1, config=BENCHMARK_DES_CONFIG)
    assert r1.conservation_audit.passed and r1.conservation_audit.max_abs_error < 1e-8
    assert r1.pnl_balanced
    assert r1.service_level_summary["orders_end_mean"] == 1.0
    assert abs(r1.total_produced_qty - 1200.0) < 1e-6
    assert abs(r1.pnl["Inventory Spend"] - 60000.0) < 1e-6
    assert r1.pnl["Transportation Cost"] > 5000.0

    # T2 多厂多仓路由 + 14天停机切换
    b2 = load_case_scenario(artifacts["bm_t2_multi_route_failover"]["case_dir"], "baseline")
    r2 = run_des_experiment(b2, config=BENCHMARK_DES_CONFIG)
    assert r2.conservation_audit.passed and r2.pnl_balanced
    assert r2.events_triggered_count >= 1
    assert {t["assigned_dc_id"] for t in r2.representative_traces} == {"DC_EAST", "DC_NORTH", "DC_CENTRAL"}
    assert {f["origin_site_id"] for f in r2.representative_flows} == {"PLT_EAST", "PLT_NORTH"}
    assert any(
        f["origin_site_id"] == "PLT_NORTH" and f["dest_site_id"] in {"DC_EAST", "DC_CENTRAL"}
        for f in r2.representative_flows
    )

    # T3 单线瓶颈与序列换型
    b3 = load_case_scenario(artifacts["bm_t3_changeover_bottleneck"]["case_dir"], "baseline")
    r3 = run_des_experiment(b3, config=BENCHMARK_DES_CONFIG)
    assert r3.conservation_audit.passed and r3.pnl_balanced
    util = float(r3.line_stats["LINE_BN"]["utilization"])
    assert 0.55 <= util <= 1.0
    assert r3.changeover_total_hours > 20.0


def test_build_and_run_t4_t5_benchmarks() -> None:
    """3. 验证 T4 (BOM 缺料阻塞)、T5a (丢单)、T5b (FTL 合运降车次) 物理机制精准生效。"""
    artifacts = build_all_benchmarks(ROOT_DIR)

    # T4 BOM 缺料阻塞
    b4 = load_case_scenario(artifacts["bm_t4_bom_shortage"]["case_dir"], "baseline")
    r4 = run_des_experiment(b4, config=BENCHMARK_DES_CONFIG)
    assert r4.conservation_audit.passed and r4.conservation_audit.min_on_hand >= 0.0
    assert r4.backlog_orders_count >= 1
    assert r4.max_backlog_hours > 10.0

    # T5a 丢单模式
    b5a = load_case_scenario(artifacts["bm_t5a_lost_sales"]["case_dir"], "baseline")
    r5a = run_des_experiment(b5a, config=_CONFIG_BY_CASE["bm_t5a_lost_sales"])
    assert r5a.conservation_audit.passed and r5a.pnl_balanced
    assert r5a.fulfillment_summary["dropped_qty"] > 0.0
    assert r5a.service_level_summary["orders_end_mean"] < 0.9

    # T5b FTL 合运降车次
    b5b = load_case_scenario(artifacts["bm_t5b_ftl_consolidation"]["case_dir"], "baseline")
    r5b_imm = run_des_experiment(b5b, config=BENCHMARK_DES_CONFIG)
    r5b_ftl = run_des_experiment(b5b, config=_CONFIG_BY_CASE["bm_t5b_ftl_consolidation"])
    assert r5b_ftl.conservation_audit.passed and r5b_ftl.pnl_balanced
    imm_trucks = len({f["flow_id"] for f in r5b_imm.representative_flows})
    ftl_trucks = len({f["flow_id"] for f in r5b_ftl.representative_flows})
    assert ftl_trucks < imm_trucks


def test_t6_sandbox_multirep_ranking_consistency() -> None:
    """4. 验证 T6 sandbox_24w 3套方案多复制守恒、置信带非退化且决策排序与 ALX 一致。"""
    t6 = evaluate_t6_sandbox_multirep(ROOT_DIR, n_replications=4)
    assert t6["all_conserved"]
    assert t6["band_valid"]
    assert t6["ranking_ok"]
    assert t6["status"] == "PASS"


def test_benchmark_referee_pass_fail_and_pending_report(tmp_path: Path) -> None:
    """5. 验证自动化裁判脚本在 PENDING_ALX、PASS 与 FAIL 场景下的门禁判定与报告输出。"""
    build_all_benchmarks(tmp_path)
    results, report_path = run_all_benchmarks(tmp_path, include_t6=False)
    assert report_path.is_file()
    assert len(results) == 6
    for item in results:
        assert item["status"] == "PENDING_ALX"

    b1 = load_case_scenario(tmp_path / "cases" / "benchmarks" / "bm_t1_single_chain", "baseline")
    des_r1 = run_des_experiment(b1, config=BENCHMARK_DES_CONFIG)
    rate = float(b1.manifest.cny_per_usd)

    alx_ok = AlxScenarioMetrics(
        scenario_id="BM_T1_Baseline",
        source_dir="mock",
        orders_summary={"total_orders": des_r1.orders_summary["total_orders"]},
        pnl={k: round(v / rate, 2) for k, v in des_r1.pnl.items()},
        total_cost=round(des_r1.total_cost / rate, 2),
        inventory_summary={"total_network_mean": des_r1.inventory_summary["total_network_mean"]},
        service_level_summary={
            "mean": 0.25,
            "orders_end_mean": des_r1.service_level_summary["orders_end_mean"],
        },
    )
    ev_pass = evaluate_benchmark_case("bm_t1_single_chain", des_r1, alx_ok, cny_per_usd=rate)
    assert ev_pass["status"] == "PASS"
    assert ev_pass["checks"][-1].alx_value == des_r1.service_level_summary["orders_end_mean"]

    alx_partial_orders = replace(
        alx_ok,
        orders_summary={"total_orders": des_r1.orders_summary["total_orders"] - 1},
    )
    ev_incomplete = evaluate_benchmark_case("bm_t1_single_chain", des_r1, alx_partial_orders, cny_per_usd=rate)
    assert ev_incomplete["status"] == "INCOMPLETE"
    assert ev_incomplete["checks"][-1].status == "INCOMPLETE"

    # Product ELT mean is not an order-level substitute when order metrics are absent.
    alx_without_order_metric = AlxScenarioMetrics(
        scenario_id="BM_T1_Baseline",
        source_dir="mock",
        service_level_summary={"mean": 0.25},
        orders_summary={"satisfied_ratio": 1.0},
    )
    assert _extract_alx_value(alx_without_order_metric, "otif", "orders_end_mean") is None
    assert _extract_alx_value(alx_without_order_metric, "otif_orders", "orders_end_mean") is None

    alx_bad_pnl = dict(alx_ok.pnl)
    alx_bad_pnl["Facility Cost"] = round(alx_bad_pnl["Facility Cost"] * 1.25, 2)
    alx_bad = AlxScenarioMetrics(
        scenario_id="BM_T1_Baseline",
        source_dir="mock",
        pnl=alx_bad_pnl,
        total_cost=alx_ok.total_cost,
        inventory_summary=alx_ok.inventory_summary,
        service_level_summary=alx_ok.service_level_summary,
    )
    ev_fail = evaluate_benchmark_case("bm_t1_single_chain", des_r1, alx_bad, cny_per_usd=rate)
    assert ev_fail["status"] == "FAIL"

    # T5a 丢单模式口径校验: 忽略 ELT Service Level(=1.0)，按 orders_end_mean(=0.5) 对账
    b5a = load_case_scenario(tmp_path / "cases" / "benchmarks" / "bm_t5a_lost_sales", "baseline")
    des_r5a = run_des_experiment(b5a, config=_CONFIG_BY_CASE["bm_t5a_lost_sales"])
    rate_5a = float(b5a.manifest.cny_per_usd)
    alx_5a = AlxScenarioMetrics(
        scenario_id="BM_T5A_Baseline",
        source_dir="mock",
        pnl={k: round(v / rate_5a, 2) for k, v in des_r5a.pnl.items()},
        total_cost=round(des_r5a.total_cost / rate_5a, 2),
        inventory_summary={"total_network_mean": des_r5a.inventory_summary["total_network_mean"]},
        service_level_summary={"mean": 1.0, "orders_end_mean": 0.5},
    )
    ev_5a = evaluate_benchmark_case("bm_t5a_lost_sales", des_r5a, alx_5a, cny_per_usd=rate_5a)
    assert ev_5a["status"] == "PASS"
    assert ev_5a["checks"][-1].metric == "Order Fill Rate (Lost Sales)"
    assert ev_5a["checks"][-1].alx_value == 0.5


def test_t7_lmo_vrp_strict_export_and_referee(tmp_path: Path) -> None:
    """6. 验证 T7a (严格 LMO 导出 + 3 聚类 4 点环线收敛 + PASS/FAIL 裁判) 与 T7b 已有实跑交叉验证。"""
    artifacts = build_all_benchmarks(tmp_path)
    t7_xlsx = artifacts["bm_t7_lmo_vrp"]["alx_input"]
    wb = openpyxl.load_workbook(t7_xlsx, data_only=True)

    # 校验 Vehicle Types=150 pcs, Fleets=6 辆 VAN_LMO, Paths.Straight=True, Time Windows & Gates 非空
    vt_rows = [r for r in wb["Vehicle Types"].iter_rows(min_row=2, values_only=True) if r[0] is not None]
    assert vt_rows[0][0] == "VAN_LMO" and float(vt_rows[0][2]) == 150.0
    fleet_rows = [r for r in wb["Fleets"].iter_rows(min_row=2, values_only=True) if r[0] is not None]
    assert len(fleet_rows) == 1 and fleet_rows[0][1] == "DC_HUB" and float(fleet_rows[0][3]) == 6.0
    ws_path = wb["Paths"]
    path_hdr = [c.value for c in ws_path[1]]
    assert [r for r in ws_path.iter_rows(min_row=2, values_only=True) if r[0] is not None][0][
        path_hdr.index("Straight")
    ] is True
    assert any(r[0] is not None for r in wb["Time Windows"].iter_rows(min_row=2, values_only=True))
    assert any(r[0] is not None for r in wb["Loading and Unloading Gates"].iter_rows(min_row=2, values_only=True))
    lmo_exp = {
        r[1]: r[2]
        for r in wb["Experiments"].iter_rows(min_row=2, values_only=True)
        if r[0] == "Last mile optimization"
    }
    assert str(lmo_exp["stopDate"]).startswith("2027-01-05")
    wb.close()

    # T7a PENDING_ALX + 3 条 4 点环线精准收敛
    ev_pend = evaluate_t7_lmo_benchmark(tmp_path)
    assert ev_pend["t7a_status"] == "PENDING_ALX"
    s7 = ev_pend["t7a_vrp_summary"]
    assert s7["total_routes"] == 3
    assert s7["multi_stop_routes"] == 3
    assert s7["late_delivery_count"] == 0
    assert abs(float(s7["total_delivered_qty"]) - 420.0) < 1e-6

    # T7a PASS / FAIL 裁判分支
    alx_ok = AlxScenarioMetrics(
        scenario_id="BM_T7_LMO_Baseline",
        source_dir="mock",
        shipments_summary={
            "milk_runs_count": 3,
            "total_distance_km": s7["total_distance_km"],
            "shipped_total_pcs": 420.0,
            "milk_runs": [{"destinations": "a, b"}, {"destinations": "c, d"}, {"destinations": "e, f"}],
            "shipments": [
                {"source": "DC_HUB", "destinations": "a, b", "amount_pcs": 140.0},
                {"source": "DC_HUB", "destinations": "c, d", "amount_pcs": 140.0},
                {"source": "DC_HUB", "destinations": "e, f", "amount_pcs": 140.0},
            ],
        },
    )
    ev_pass = evaluate_t7_lmo_benchmark(tmp_path, alx_t7a_override=alx_ok)
    assert ev_pass["t7a_status"] == "PASS"

    alx_bad = AlxScenarioMetrics(
        scenario_id="BM_T7_LMO_Baseline",
        source_dir="mock",
        shipments_summary={
            "milk_runs_count": 3,
            "total_distance_km": s7["total_distance_km"] * 1.25,
            "shipped_total_pcs": 420.0,
            "milk_runs": [],
            "shipments": [],
        },
    )
    ev_fail = evaluate_t7_lmo_benchmark(tmp_path, alx_t7a_override=alx_bad)
    assert ev_fail["t7a_status"] == "FAIL"

    # T7b 已有 sandbox_24w 真实 ALX LMO 交叉验证
    if (ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "mitigation" / "Milk Runs.xlsx").is_file():
        t7_real = evaluate_t7_lmo_benchmark(ROOT_DIR)
        assert t7_real["t7b_status"] == "PASS"
        assert t7_real["t7b_alx_totals"]["total_routes"] == 5.0
        assert t7_real["t7b_vrp_summary"]["total_routes"] == 5
        assert t7_real["t7b_vrp_summary"]["multi_stop_routes"] == 3


def test_t8_risk_distribution_export_and_referee(tmp_path: Path) -> None:
    """7. 验证 T8-Risk 导出表结构、Random+Delay 编译抽样、双阈值 TTR 与 T8a/T8b 裁判。"""
    from dataclasses import replace

    import pandas as pd

    artifacts = build_all_benchmarks(tmp_path)
    t8_xlsx = artifacts["bm_t8_risk_analysis"]["alx_input"]
    wb = openpyxl.load_workbook(t8_xlsx, data_only=True)

    # 1) Events 13列4行 + Demand NotAllowed interval=1 + Experiments Risk analysis 30 reps / 0.96 / 0.98
    ev_rows = [r for r in wb["Events"].iter_rows(min_row=2, values_only=True) if r[0] is not None]
    assert len(ev_rows) == 4
    assert [c.value for c in wb["Events"][1]][0] == "ID"
    assert len([c.value for c in wb["Events"][1]]) == 13
    assert ev_rows[0][7] == "Date" and abs(float(ev_rows[0][12]) - 0.5) < 1e-6
    assert ev_rows[1][7] == "Delay" and float(ev_rows[1][10]) == 8.0 and ev_rows[1][11] == "T8_Early_Outage"

    ws_d8 = wb["Demand"]
    d8_hdr = [c.value for c in ws_d8[1]]
    d8_row = [r for r in ws_d8.iter_rows(min_row=2, values_only=True) if r[0] is not None][0]
    assert float(d8_row[d8_hdr.index("Col 6")]) == 1.0
    assert d8_row[d8_hdr.index("Backorder Policy")] == "NotAllowed"

    risk_exp = {
        r[1]: r[2]
        for r in wb["Experiments"].iter_rows(min_row=2, values_only=True)
        if r[0] == "Risk analysis"
    }
    assert float(risk_exp["replicationsNumber"]) == 30.0
    assert abs(float(risk_exp["failureServiceLevel"]) - 0.96) < 1e-6
    assert abs(float(risk_exp["recoveryServiceLevel"]) - 0.98) < 1e-6
    assert risk_exp["targetStatName"] == "Service Level by Products"
    wb.close()

    # 2) 验证 occurrence_type='Random' + Delay 在 DES 内核正常按窗口概率抽样并生成非零双阈值 TTR
    b8 = load_case_scenario(artifacts["bm_t8_risk_analysis"]["case_dir"], "baseline")
    rand_events = pd.DataFrame(
        [
            {
                "event_id": "EVT_RAND_STOP",
                "name": "RandOutage",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_01",
                "new_state": "Temporarily closed",
                "occurrence_type": "Random",
                "occurrence_at": "2027-01-18T00:00:00",
                "end_at": "2027-02-25T00:00:00",
                "probability": 0.60,
            },
            {
                "event_id": "EVT_RAND_OPEN",
                "name": "RandOpen",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_01",
                "new_state": "Open",
                "occurrence_type": "Delay",
                "delay_days": 10.0,
                "trigger": "RandOutage",
                "probability": 1.0,
            },
        ]
    )
    b8_rand = replace(b8, events=rand_events)
    res_rand = run_des_experiment(
        b8_rand,
        config=DesConfig(
            n_replications=15,
            base_seed=42,
            demand_cv=0.0,
            lead_time_cv=0.0,
            backorder_mode="lost_sales",
            enable_disruptions=True,
            parallel_mode="serial",
        ),
    )
    assert res_rand.conservation_audit.passed
    assert 0.20 <= res_rand.recovery_summary["trigger_rate"] <= 0.95
    assert res_rand.recovery_summary["alx_ttr_max_days"] > 0.0

    # 3) 验证 T8a PENDING_ALX / PASS / FAIL 分支
    ev_pend = evaluate_t8_risk_benchmark(tmp_path, n_replications=30)
    assert ev_pend["t8a_status"] == "PENDING_ALX"
    d8 = ev_pend["t8a_des_dist"]
    assert d8["all_conserved"]
    assert d8["profit_best_usd"] > d8["profit_worst_usd"]
    assert d8["alx_ttr_max_days"] > 0.0

    alx_ok = AlxScenarioMetrics(
        scenario_id="BM_T8_Risk_Baseline",
        source_dir="mock",
        risk_summary={
            "n_replications": d8["n_replications"],
            "ttr_complete": True,
            "ttr_censored": False,
            "trigger_rate": d8["trigger_rate"],
            "revenue": {"mean": d8["revenue_mean_usd"]},
            "total_cost": {"mean": d8["total_cost_mean_usd"]},
            "profit": {
                "mean": d8["profit_mean_usd"],
                "best": d8["profit_best_usd"],
                "worst": d8["profit_worst_usd"],
            },
            "ttr_mean_days": d8["alx_ttr_mean_days"],
            "ttr_max_days": d8["alx_ttr_max_days"],
        },
    )
    assert evaluate_t8_risk_benchmark(tmp_path, n_replications=30, alx_t8a_override=alx_ok)["t8a_status"] == "PASS"

    alx_bad = AlxScenarioMetrics(
        scenario_id="BM_T8_Risk_Baseline",
        source_dir="mock",
        risk_summary={
            "n_replications": d8["n_replications"],
            "ttr_complete": True,
            "ttr_censored": False,
            "trigger_rate": 0.05,
            "revenue": {"mean": d8["revenue_mean_usd"] * 0.80},
            "total_cost": {"mean": d8["total_cost_mean_usd"] * 1.25},
            "profit": {
                "mean": d8["profit_mean_usd"] * 0.50,
                "best": d8["profit_best_usd"],
                "worst": d8["profit_worst_usd"] * 0.60,
            },
            "ttr_mean_days": d8["alx_ttr_mean_days"] + 12.0,
            "ttr_max_days": d8["alx_ttr_max_days"] + 15.0,
        },
    )
    assert evaluate_t8_risk_benchmark(tmp_path, n_replications=30, alx_t8a_override=alx_bad)["t8a_status"] == "FAIL"

    # 4) 真实 T8b 为 20 vs 10 次复制，样本量不一致时不得报告 PASS。
    if (ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "shock" / "Events and Recovery （所有数据）.xlsx").is_file():
        t8_real = evaluate_t8_risk_benchmark(ROOT_DIR, n_replications=20)
        assert t8_real["t8b_status"] == "INCOMPLETE"


def test_t8_daily_ttr_uses_alx_inclusive_recovery_day() -> None:
    """ALX T8 daily TTR counts the failed and recovery observation days."""
    bundle = load_case_scenario(ROOT_DIR / "cases" / "benchmarks" / "bm_t8_risk_analysis", "baseline")
    cfg = BENCHMARK_DES_CONFIG.model_copy(
        update={
            "n_replications": 30,
            "enable_disruptions": True,
            "failure_service_level": 0.96,
            "recovery_service_level": 0.98,
            "backorder_mode": "lost_sales",
            "allow_split_orders": False,
        }
    )
    result = run_des_experiment(bundle, config=cfg, run_id="TEST_T8_TTR_DAY_BUCKET")
    ttrs = [float(row["alx_ttr_days"]) for row in result.replications_summary]

    assert result.conservation_audit.passed
    assert set(ttrs).issubset({0.0, 5.0, 9.0, 14.0})
    assert max(ttrs) == 14.0


def test_alx_recovery_parser_marks_right_censored_replications(tmp_path: Path) -> None:
    """恢复表有开始日但无结束日时标记右删失，不将缺失时长当作完整 TTR。"""
    from openpyxl import Workbook

    wb = Workbook()
    ws_events = wb.active
    ws_events.title = "Events"
    for row in (
        ("Chart type", "Custom Table"),
        ("Statistics list", "[Events Table]"),
        ("Chart name", "Events Table"),
        ("Display type", "Accumulative"),
        (None, None),
        ("Replication", "Event", "Date", "Day #"),
        ("Replication 1", "Facility outage", "2027-01-05", 1),
    ):
        ws_events.append(row)

    ws_recovery = wb.create_sheet("Recovery")
    for row in (
        ("Chart type", "Custom Table"),
        ("Statistics list", "[Recovery Time]"),
        ("Chart name", "Recovery Time"),
        ("Display type", "Accumulative"),
        (None, None),
        ("Replication", "Product", "Start day", "End day", "Duration, days"),
        ("Replication 1", "SKU_A", 1, None, None),
        ("Replication 2", "SKU_A", "No failure", None, 0),
    ):
        ws_recovery.append(row)

    results_dir = tmp_path / "risk-export"
    results_dir.mkdir()
    wb.save(results_dir / "Events and Recovery.xlsx")
    wb.close()

    metrics = parse_alx_results_dir(results_dir, scenario_id="censored-test")
    assert metrics.risk_summary is not None
    assert metrics.risk_summary["n_replications"] == 2
    assert metrics.risk_summary["ttr_censored_replications"] == 1
    assert metrics.risk_summary["ttr_censored"] is True
    assert metrics.risk_summary["ttr_complete"] is False
