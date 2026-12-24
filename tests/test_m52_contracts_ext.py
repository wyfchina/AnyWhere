"""阶段 5 M5.2：循环载具/周转箱回流、批次保质期 FEFO 与厂内物理搬运折减单元测试。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from engine.contracts import ShopfloorCapacityFeedbackRecord
from engine.contracts_ext import (
    ShelfLifeSpecRecord,
    apply_intralogistics_to_capacity,
    extract_intralogistics_from_simio_logs,
    simulate_batch_fefo,
    simulate_returnable_container_loop,
)
from engine.scenario_loader import load_case_scenario
from engine.sop.fast_loop import run_fast_loop

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_returnable_container_loop_delay_block_and_conservation() -> None:
    ctypes_df = pd.DataFrame(
        [
            {
                "container_type_id": "TOTE_STD",
                "description": "标准周转箱",
                "units_per_container": 50.0,
                "tare_weight_kg": 2.5,
                "volume_m3": 0.08,
                "cleaning_hours": 4.0,
                "replacement_cost_cny": 120.0,
            }
        ]
    )
    binds_df = pd.DataFrame(
        [{"sku_id": "COMP_A", "container_type_id": "TOTE_STD", "units_per_container": 50.0}]
    )
    flows_df = pd.DataFrame(
        [
            {
                "trace_id": "TR_01",
                "origin_site_id": "PLANT_1",
                "dest_site_id": "HUB_1",
                "sku_id": "COMP_A",
                "shipped_qty": 300.0,  # 需 6 箱
                "depart_at": "2027-01-04T08:00:00+08:00",
                "arrive_at": "2027-01-04T14:00:00+08:00",
            },
            {
                "trace_id": "TR_02",
                "origin_site_id": "PLANT_1",
                "dest_site_id": "HUB_1",
                "sku_id": "COMP_A",
                "shipped_qty": 300.0,  # 第 2 批亦需 6 箱（48h 后出发）
                "depart_at": "2027-01-06T08:00:00+08:00",
                "arrive_at": "2027-01-06T14:00:00+08:00",
            },
            {
                "trace_id": "TR_UNBOUND",
                "origin_site_id": "PLANT_1",
                "dest_site_id": "HUB_1",
                "sku_id": "UNBOUND_SKU",
                "shipped_qty": 100.0,
                "depart_at": "2027-01-05T08:00:00+08:00",
                "arrive_at": "2027-01-05T14:00:00+08:00",
            },
        ]
    )

    # 1. 对照组 A：充足空箱池（15 箱，24h 回流）-> 无阻断无延误
    pool_healthy = pd.DataFrame(
        [
            {
                "site_id": "PLANT_1",
                "container_type_id": "TOTE_STD",
                "initial_empty_qty": 15,
                "safety_empty_qty": 3,
                "return_lead_time_hours": 24.0,
                "return_loss_rate": 0.0,
            }
        ]
    )
    res_ok = simulate_returnable_container_loop(flows_df, ctypes_df, binds_df, pool_healthy, run_id="CONT_OK")
    assert res_ok.summary["conservation_ok"] is True
    assert res_ok.summary["blocked_shipments_count"] == 0
    assert res_ok.summary["avg_container_delay_hours"] == 0.0
    assert res_ok.summary["containerized_shipments"] == 2

    # 2. 实验组 B：收紧空箱池（8 箱）+ 2.5 倍回流延误（60h + 4h 清洗）-> 第 2 批被迫等待回流而延迟
    pool_tight = pd.DataFrame(
        [
            {
                "site_id": "PLANT_1",
                "container_type_id": "TOTE_STD",
                "initial_empty_qty": 8,
                "safety_empty_qty": 4,
                "return_lead_time_hours": 24.0,
                "return_loss_rate": 0.1,  # 带损耗检验整箱守恒
            }
        ]
    )
    res_delay = simulate_returnable_container_loop(
        flows_df,
        ctypes_df,
        binds_df,
        pool_tight,
        run_id="CONT_DELAY",
        shortage_policy="WAIT_RETURN",
        return_delay_multiplier=2.5,
        return_disruption_windows=[
            {"site_id": "PLANT_1", "container_type_id": "TOTE_STD", "extra_hours": 12.0}
        ],
    )
    assert res_delay.summary["conservation_ok"] is True
    assert res_delay.summary["blocked_shipments_count"] == 1
    assert res_delay.summary["max_container_delay_hours"] > 0.0
    assert res_delay.summary["safety_pool_breaches"] >= 1
    assert res_delay.summary["container_attrition_count"] >= 0

    # 3. PARTIAL_OR_BLOCK 模式：只能发出剩余 2 箱 (100 件)，其余 200 件被阻塞
    res_block = simulate_returnable_container_loop(
        flows_df,
        ctypes_df,
        binds_df,
        pool_tight,
        run_id="CONT_BLOCK",
        shortage_policy="PARTIAL_OR_BLOCK",
        return_delay_multiplier=2.5,
    )
    assert res_block.summary["conservation_ok"] is True
    assert res_block.summary["total_blocked_units"] == pytest.approx(200.0)

    # 4. EXPEDITE_BUY 模式：紧急增购 4 箱补齐，0 阻塞单位但产生应急成本
    res_exp = simulate_returnable_container_loop(
        flows_df,
        ctypes_df,
        binds_df,
        pool_tight,
        run_id="CONT_EXP",
        shortage_policy="EXPEDITE_BUY",
        return_delay_multiplier=2.5,
    )
    assert res_exp.summary["conservation_ok"] is True
    assert res_exp.summary["total_blocked_units"] == 0.0
    assert res_exp.summary["expedite_buy_containers"] == 4
    assert res_exp.summary["emergency_cost_cny"] == pytest.approx(480.0)


def test_returnable_containers_integrate_with_fast_loop_flows() -> None:
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    fl_res = run_fast_loop(bundle=bundle, max_iters=2, validate_contracts=False)
    flows = fl_res.interplant_flows_df.head(20).copy()
    assert not flows.empty

    first_sku = str(flows["sku_id"].iloc[0])
    first_origin = str(flows["origin_site_id"].iloc[0])
    ctypes_df = pd.DataFrame(
        [{"container_type_id": "PALLET_LOOP", "units_per_container": 25.0, "cleaning_hours": 2.0, "replacement_cost_cny": 180.0}]
    )
    binds_df = pd.DataFrame([{"sku_id": first_sku, "container_type_id": "PALLET_LOOP"}])
    pools_df = pd.DataFrame(
        [
            {
                "site_id": first_origin,
                "container_type_id": "PALLET_LOOP",
                "initial_empty_qty": 3,
                "safety_empty_qty": 1,
                "return_lead_time_hours": 36.0,
                "return_loss_rate": 0.0,
            }
        ]
    )
    res = simulate_returnable_container_loop(flows, ctypes_df, binds_df, pools_df, run_id="CONT_SANDBOX")
    assert res.summary["conservation_ok"] is True
    assert res.summary["containerized_shipments"] >= 1


def test_batch_fefo_strict_order_markdown_and_expiry_scrap() -> None:
    specs_df = pd.DataFrame(
        [
            {
                "sku_id": "FRESH_X",
                "shelf_life_days": 30.0,
                "min_remaining_shelf_life_days": 5.0,
                "near_expiry_warning_days": 12.0,
                "expiry_scrap_cost_cny_per_unit": 20.0,
                "near_expiry_markdown_pct": 0.25,
                "unit_value_cny": 40.0,
            }
        ]
    )

    # 非法规则校验（min_remaining >= shelf_life）
    with pytest.raises(ValidationError):
        ShelfLifeSpecRecord.model_validate(
            {
                "sku_id": "BAD_SKU",
                "shelf_life_days": 10.0,
                "min_remaining_shelf_life_days": 10.0,
            }
        )

    # 关键：LOT_B 后生产但更早到期；LOT_A 先生产但更晚到期；LOT_SHORT 低于 5 天门槛不可发；LOT_DEAD 已过期
    initial_lots = pd.DataFrame(
        [
            {
                "lot_id": "LOT_EARLY_PROD_LATE_EXP",
                "site_id": "WH_01",
                "sku_id": "FRESH_X",
                "qty_available": 60.0,
                "produced_at": "2027-01-01T00:00:00+08:00",
                "expires_at": "2027-01-28T00:00:00+08:00",
            },
            {
                "lot_id": "LOT_LATE_PROD_EARLY_EXP",
                "site_id": "WH_01",
                "sku_id": "FRESH_X",
                "qty_available": 50.0,
                "produced_at": "2027-01-03T00:00:00+08:00",
                "expires_at": "2027-01-19T00:00:00+08:00",  # 1/10 出库时剩 9 天 (< 12 临期，>= 5 合规)
            },
            {
                "lot_id": "LOT_TOO_CLOSE_TO_EXP",
                "site_id": "WH_01",
                "sku_id": "FRESH_X",
                "qty_available": 30.0,
                "produced_at": "2026-12-20T00:00:00+08:00",
                "expires_at": "2027-01-13T00:00:00+08:00",  # 1/10 出库时仅剩 3 天 (< 5 拒收)
            },
            {
                "lot_id": "LOT_ALREADY_EXPIRED",
                "site_id": "WH_01",
                "sku_id": "FRESH_X",
                "qty_available": 15.0,
                "produced_at": "2026-12-10T00:00:00+08:00",
                "expires_at": "2027-01-09T00:00:00+08:00",  # 1/10 已过期
            },
        ]
    )
    inbound_lots = pd.DataFrame(
        [
            {
                "lot_id": "LOT_INBOUND_NEW",
                "site_id": "WH_01",
                "sku_id": "FRESH_X",
                "qty_available": 40.0,
                "produced_at": "2027-01-11T00:00:00+08:00",
                "available_at": "2027-01-11T08:00:00+08:00",
                # 省略 expires_at 验证按 produced_at + shelf_life_days 自动推算
            }
        ]
    )
    demands = pd.DataFrame(
        [
            {
                "trace_id": "D_FEFO_1",
                "site_id": "WH_01",
                "sku_id": "FRESH_X",
                "qty": 70.0,
                "dispatch_at": "2027-01-10T10:00:00+08:00",
            },
            {
                "trace_id": "D_FEFO_2_SHORT",
                "site_id": "WH_01",
                "sku_id": "FRESH_X",
                "qty": 100.0,  # 仅余 40(LOT_A 剩) + 40(LOT_INBOUND) = 80，且 LOT_TOO_CLOSE 不可发 -> 缺货 20
                "dispatch_at": "2027-01-12T10:00:00+08:00",
            },
        ]
    )

    res = simulate_batch_fefo(
        initial_lots_df=initial_lots,
        outbound_demands_df=demands,
        shelf_life_specs_df=specs_df,
        inbound_lots_df=inbound_lots,
        horizon_end="2027-01-15T00:00:00+08:00",
        run_id="FEFO_UNIT",
    )
    assert res.summary["conservation_ok"] is True
    assert res.summary["conservation_delta"] == pytest.approx(0.0, abs=1e-4)

    # 1. 第一笔需求 70 件必须先消耗 LOT_LATE_PROD_EARLY_EXP (50)，再消耗 LOT_EARLY_PROD_LATE_EXP (20)
    d1_allocs = res.allocations_df[res.allocations_df["trace_id"] == "D_FEFO_1"].reset_index(drop=True)
    assert d1_allocs.loc[0, "lot_id"] == "LOT_LATE_PROD_EARLY_EXP"
    assert float(d1_allocs.loc[0, "allocated_qty"]) == pytest.approx(50.0)
    assert bool(d1_allocs.loc[0, "near_expiry_flag"]) is True
    assert float(d1_allocs.loc[0, "markdown_cost_cny"]) == pytest.approx(50.0 * 40.0 * 0.25)
    assert d1_allocs.loc[1, "lot_id"] == "LOT_EARLY_PROD_LATE_EXP"
    assert float(d1_allocs.loc[1, "allocated_qty"]) == pytest.approx(20.0)

    # 2. 第二笔需求因 LOT_TOO_CLOSE_TO_EXP 低于最小剩余保质期被拒收，产生 shelf_life_stockout_flag=True
    assert len(res.unfulfilled_df) == 1
    assert bool(res.unfulfilled_df["shelf_life_stockout_flag"].iloc[0]) is True
    assert float(res.unfulfilled_df["shortage_qty"].iloc[0]) == pytest.approx(20.0)

    # 3. 报废明细包含 LOT_ALREADY_EXPIRED (EXPIRED) 与 LOT_TOO_CLOSE_TO_EXP (EXPIRED at 1/15)
    assert res.summary["expired_scrap_qty"] == pytest.approx(45.0)
    assert res.summary["expired_scrap_cost_cny"] == pytest.approx(900.0)


def test_intralogistics_congestion_reduction_from_simio_logs(tmp_path: Path) -> None:
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    line_row = bundle.production_lines.iloc[0]
    lid = str(line_row["line_id"])
    fid = str(line_row["factory_id"])
    nom_h = round(float(line_row["daily_shift_hours"]) * 7.0, 4)

    cap_df = pd.DataFrame(
        [
            {
                "run_id": "RUN_INTRA",
                "factory_id": fid,
                "period_id": "W01",
                "line_or_family_id": lid,
                "nominal_cap_hours": nom_h,
                "changeover_loss_hours": 4.0,
                "downtime_loss_hours": 2.0,
                "effective_cap_ratio": round((nom_h - 6.0) / nom_h, 4),
            }
        ]
    )
    transporter_logs = pd.DataFrame(
        [
            {
                "FactoryId": fid,
                "ResourceName": lid,
                "StartTime": bundle.manifest.horizon_start.isoformat(),
                "WaitMinutes": 180.0,  # 3h 搬运拥堵
                "LoadingDelayMinutes": 24.0,
                "Utilization": 0.91,
            },
            {
                "FactoryId": fid,
                "ResourceName": lid,
                "StartTime": bundle.manifest.horizon_start.isoformat(),
                "WaitMinutes": 120.0,  # +2h 搬运拥堵
                "LoadingDelayMinutes": 16.0,
                "Utilization": 0.85,
            },
        ]
    )
    intra_df = extract_intralogistics_from_simio_logs(transporter_logs, bundle)
    assert len(intra_df) == 1
    assert float(intra_df["congestion_loss_hours"].iloc[0]) == pytest.approx(5.0)
    assert float(intra_df["loading_delay_minutes"].iloc[0]) == pytest.approx(20.0)

    adj_cap, summary = apply_intralogistics_to_capacity(cap_df, intra_df)
    assert summary["affected_line_periods"] == 1
    assert summary["total_congestion_loss_hours"] == pytest.approx(5.0)
    assert summary["avg_effective_cap_ratio_after"] < summary["avg_effective_cap_ratio_before"]
    for _, row in adj_cap.iterrows():
        ShopfloorCapacityFeedbackRecord.model_validate(row.to_dict())

    # CLI 烟雾校验（FEFO 子命令）
    cli_in = tmp_path / "cli_in"
    cli_out = tmp_path / "cli_out"
    cli_in.mkdir()
    pd.DataFrame(
        [{"sku_id": "SKU_T", "shelf_life_days": 20.0, "min_remaining_shelf_life_days": 3.0, "near_expiry_warning_days": 6.0, "expiry_scrap_cost_cny_per_unit": 10.0, "near_expiry_markdown_pct": 0.2, "unit_value_cny": 20.0}]
    ).to_csv(cli_in / "shelf_life_specs.csv", index=False)
    pd.DataFrame(
        [{"lot_id": "L1", "site_id": "S1", "sku_id": "SKU_T", "qty_available": 25.0, "produced_at": "2027-01-01T00:00:00+08:00"}]
    ).to_csv(cli_in / "batch_lots.csv", index=False)
    pd.DataFrame(
        [{"trace_id": "T1", "site_id": "S1", "sku_id": "SKU_T", "qty": 10.0, "dispatch_at": "2027-01-05T08:00:00+08:00"}]
    ).to_csv(cli_in / "outbound_demands.csv", index=False)

    proc = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "run_contracts_ext.py"), "fefo", "--input-dir", str(cli_in), "--output-dir", str(cli_out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert (cli_out / "fefo_summary.json").is_file()
