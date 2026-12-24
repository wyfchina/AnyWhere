"""P3.2 Slice C3-2 后端验收：库存策略继承解析、按组合生效与安全库存持有成本。

覆盖范围（差异方案 ``docs/p3-inventory-policy-diff-plan.md`` v4）：

- 继承优先级：独立配置 > 站点默认 > 全局默认 > 情景运行级兜底 > 运行请求全局设置 > 既有 16 表基础行，
  **按字段**回退并记录取值级别与来源标记；
- 新增默认值**默认关闭**（Q2）；无基础行组合在无显式默认时不激活，显式启用的全局/站点默认才激活，
  情景运行级兜底**不**激活无基础行组合；
- 独立批量优先并向上取整到最小生产批量（Q3）；推导值路径逐位不变；
- DOS 零需求不补货并标注「缺少需求依据」（Q4）；
- 安全库存持有成本**口径 A**：计提基数取「实际库存与安全库存取大」，「其中：安全库存占用」仅作拆分、
  不重复计算；安全库存为 0 时逐位等于旧口径；
- 显式周期检查的组合屏蔽事件驱动的即时评审（INV-04）；目标上限低于再订货点按 max 修正并留痕；
- 运行快照与策略统计随运行结果返回；无配置时完全等价于旧行为（旧案例结果不变）。
"""

from __future__ import annotations

import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.des import DesConfig, compile_case_to_des_network, run_des_experiment, run_single_replication
from engine.des.policies import (
    DOS_MIN_DEMAND_EPS,
    DosReplenishmentPolicy,
    RqReplenishmentPolicy,
)
from engine.des.policy_binding import build_plan_for_network
from engine.inventory_policy import (
    LEVEL_BASE_ROW,
    LEVEL_GLOBAL_DEFAULT,
    LEVEL_INDEPENDENT,
    LEVEL_RUN_CONFIG,
    LEVEL_RUN_FALLBACK,
    LEVEL_SITE_DEFAULT,
    PolicyResolver,
    RunLevelDefaults,
    build_policy_plan,
)
from engine.scenario_loader import CaseBundle, load_case_scenario
from engine.storage.models import (
    InventoryPolicyAssignmentRow,
    InventoryPolicyExtensionRow,
    InventoryPolicyTemplateRow,
    ScenarioRow,
)
from engine.storage.repository import (
    init_project_db,
    load_inventory_policy_config,
    sync_case_to_db,
)
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
CASE_DIR = ROOT_DIR / "cases" / "benchmarks" / "bm_t1_single_chain"


# ---------------------------------------------------------------------------
# 极简 3 节点案例（供应商 -> 工厂 -> DC -> 客户），可手算核验
# ---------------------------------------------------------------------------
def _make_case(
    tmp_path: Path,
    *,
    init_dc: float = 100.0,
    dc_s: float = 60.0,
    dc_S: float = 140.0,
    orders: list[tuple[str, str, float, int, int]] | None = None,
) -> CaseBundle:
    cdir = tmp_path / f"mini_{time.time_ns()}"
    bdir = cdir / "base"
    sdir = cdir / "scenarios"
    bdir.mkdir(parents=True)
    sdir.mkdir(parents=True)

    manifest = {
        "case_id": "mini_3node",
        "description": "3-Node Hand-Verified Case",
        "scenario_version": "3.4.3",
        "scenario_type": "SIM",
        "horizon_start": "2027-01-04T00:00:00",
        "horizon_weeks": 4,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": 7.2,
        "default_country": "China",
    }
    (cdir / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    (sdir / "baseline.yaml").write_text(
        yaml.safe_dump({"scenario_id": "Mini_Baseline", "description": "Baseline"}, sort_keys=False),
        encoding="utf-8",
    )

    pd.DataFrame(
        [
            {"site_id": "SUP_A", "site_name": "Sup A", "site_type": "SUPPLIER", "latitude": 31.0, "longitude": 120.5, "timezone": "Asia/Shanghai"},
            {"site_id": "PLT_A", "site_name": "Plant A", "site_type": "FACTORY", "latitude": 31.3, "longitude": 120.6, "timezone": "Asia/Shanghai"},
            {"site_id": "DC_A", "site_name": "DC A", "site_type": "DC", "latitude": 31.2, "longitude": 121.4, "timezone": "Asia/Shanghai"},
            {"site_id": "CUST_1", "site_name": "Cust 1", "site_type": "CUSTOMER", "latitude": 31.25, "longitude": 121.5, "timezone": "Asia/Shanghai"},
        ]
    ).to_csv(bdir / "sites.csv", index=False)

    pd.DataFrame(
        [
            {"sku_id": "FG_1", "sku_name": "FG 1", "product_family": "FAM_1", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 100.0},
            {"sku_id": "RM_1", "sku_name": "RM 1", "product_family": "RAW", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 100.0, "unit_value": 20.0},
        ]
    ).to_csv(bdir / "products.csv", index=False)

    pd.DataFrame(
        [{"bom_id": "B1", "finished_sku_id": "FG_1", "component_sku_id": "RM_1", "component_qty": 1.0}]
    ).to_csv(bdir / "bom.csv", index=False)

    pd.DataFrame(
        [
            {"supplier_id": "SUP_A", "raw_sku_id": "RM_1", "supply_role": "PRIMARY", "lead_time_hours": 12.0, "unit_cost_cny": 20.0, "reliability_pct": 1.0},
        ]
    ).to_csv(bdir / "supplier_catalog.csv", index=False)

    pd.DataFrame(
        [
            {"line_id": "L1", "factory_id": "PLT_A", "line_name": "Line 1", "supported_families": "FAM_1", "daily_shift_hours": 16.0, "rate_units_per_hour": 50.0, "processing_cost_cny_per_unit": 10.0},
        ]
    ).to_csv(bdir / "production_lines.csv", index=False)

    pd.DataFrame(
        [{"from_sku_id": "FG_1", "to_sku_id": "FG_1", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    ).to_csv(bdir / "changeover_matrix.csv", index=False)

    pd.DataFrame(
        [
            {"lane_id": "LANE_SUP_PLT", "origin_site_id": "SUP_A", "dest_site_id": "PLT_A", "transport_mode": "LTL", "vehicle_type": "TRUCK_5T_LTL", "rate_type": "FIXED_PER_TRIP", "distance_km": 40.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 20.0, "capacity_pallets": 10.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 100.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 12.0, "cutoff_time_hhmm": "18:00"},
            {"lane_id": "LANE_PLT_DCA", "origin_site_id": "PLT_A", "dest_site_id": "DC_A", "transport_mode": "FTL", "vehicle_type": "TRUCK_10T_FTL", "rate_type": "FIXED_PER_TRIP", "distance_km": 100.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 25.0, "capacity_pallets": 20.0, "min_charge_cny": 500.0, "fixed_trip_cost_cny": 500.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 4.0, "cutoff_time_hhmm": "19:00"},
            {"lane_id": "LANE_DCA_CUST1", "origin_site_id": "DC_A", "dest_site_id": "CUST_1", "transport_mode": "LTL", "vehicle_type": "VAN_3T_LM", "rate_type": "FIXED_PER_TRIP", "distance_km": 20.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 12.0, "capacity_pallets": 6.0, "min_charge_cny": 120.0, "fixed_trip_cost_cny": 120.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 2.0, "cutoff_time_hhmm": "17:00"},
        ]
    ).to_csv(bdir / "transport_lanes_and_rates.csv", index=False)

    pd.DataFrame(
        [
            {"facility_id": "DC_A", "sku_id": "FG_1", "initial_on_hand": init_dc, "safety_stock_s": dc_s, "target_max_S": dc_S, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0},
            {"facility_id": "PLT_A", "sku_id": "RM_1", "initial_on_hand": 300.0, "safety_stock_s": 120.0, "target_max_S": 360.0, "annual_holding_rate": 0.16, "stockout_penalty_cny_per_unit": 10.0},
        ]
    ).to_csv(bdir / "inventory_policies.csv", index=False)

    pd.DataFrame(
        [
            {"destination_id": "CUST_1", "sku_id": "FG_1", "sourcing_type": "PRIORITY", "source_ids": "DC_A"},
            {"destination_id": "DC_A", "sku_id": "FG_1", "sourcing_type": "PRIORITY", "source_ids": "PLT_A"},
        ]
    ).to_csv(bdir / "sourcing_rules.csv", index=False)

    if orders is None:
        orders = [
            ("ORD-1", "FG_1", 50.0, 24, 60),
            ("ORD-2", "FG_1", 60.0, 96, 132),
            ("ORD-3", "FG_1", 40.0, 168, 204),
        ]
    base_dt = datetime(2027, 1, 4, 0, 0, 0)
    dem_rows = [
        {
            "trace_id": tid,
            "customer_id": "CUST_1",
            "sku_id": sku,
            "order_qty": qty,
            "order_created_at": pd.Timestamp(base_dt + pd.Timedelta(hours=c_h)).isoformat(),
            "customer_due_at": pd.Timestamp(base_dt + pd.Timedelta(hours=d_h)).isoformat(),
        }
        for tid, sku, qty, c_h, d_h in orders
    ]
    pd.DataFrame(dem_rows, columns=["trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at"]).to_csv(
        bdir / "customer_demand_orders.csv", index=False
    )

    pd.DataFrame(
        [
            {"facility_id": "DC_A", "expense_type": "facilityCost", "value_cny": 100.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        ]
    ).to_csv(bdir / "facility_expenses.csv", index=False)

    return load_case_scenario(cdir, "baseline")


def _det_cfg(**overrides) -> DesConfig:
    """确定性配置（无需求/提前期波动、无中断），便于逐位核对。"""
    base = {
        "n_replications": 1,
        "demand_cv": 0.0,
        "lead_time_cv": 0.0,
        "enable_disruptions": False,
        "parallel_mode": "serial",
        "base_seed": 42,
    }
    base.update(overrides)
    return DesConfig(**base)  # type: ignore[arg-type]


def _plan(net, cfg: DesConfig, *, extensions=None, assignments=None, templates=None):
    return build_plan_for_network(
        net,
        {"extensions": extensions or [], "assignments": assignments or [], "templates": templates or []},
        RunLevelDefaults.from_des_config(cfg),
    )


# ---------------------------------------------------------------------------
# 1. 继承优先级与字段级回退
# ---------------------------------------------------------------------------
def test_resolver_priority_independent_site_global_fallback() -> None:
    """独立配置 > 站点默认 > 全局默认 > 情景运行级兜底，且按字段分别回退。"""
    resolver = PolicyResolver(
        extensions=[
            {
                "facility_id": "DC_01",
                "sku_id": "FG_A",
                "policy_type": "rq",
                "policy_source": "user_entered",
                "order_qty": 25.0,
                "order_qty_source": "user_entered",
            }
        ],
        assignments=[
            {
                "scope": "site_default",
                "facility_id": "DC_01",
                "enabled": True,
                "policy_type": "dos",
                "reorder_point": 50.0,
                "source": "user_entered",
            },
            {
                "scope": "global_default",
                "facility_id": "",
                "enabled": True,
                "policy_type": "ss",
                "reorder_point": 30.0,
                "order_up_to_S": 90.0,
                "source": "user_entered",
            },
            {
                "scope": "run_fallback",
                "facility_id": "",
                "enabled": True,
                "policy_type": "ss",
                "review_mode": "periodic",
                "review_period_days": 7,
                "source": "user_entered",
            },
        ],
        run_defaults=RunLevelDefaults(policy_type="ss", review_mode="continuous", review_period_days=0),
    )
    pol = resolver.resolve_pair("DC_01", "FG_A", has_base_row=True)

    assert pol.policy_type == "rq"  # 独立配置最高
    assert pol.order_qty == 25.0
    assert pol.reorder_point == 50.0  # 站点默认
    assert pol.order_up_to_S == 90.0  # 全局默认
    assert pol.review_mode == "periodic" and pol.review_period_days == 7  # 运行级兜底

    assert pol.field_levels["policy_type"] == LEVEL_INDEPENDENT
    assert pol.field_levels["order_qty"] == LEVEL_INDEPENDENT
    assert pol.field_levels["reorder_point"] == LEVEL_SITE_DEFAULT
    assert pol.field_levels["order_up_to_S"] == LEVEL_GLOBAL_DEFAULT
    assert pol.field_levels["review_mode"] == LEVEL_RUN_FALLBACK
    assert pol.value_sources["policy_type"] == "user_entered"
    assert pol.explicit_review is True
    assert pol.active is True and pol.activated_by_default is False


def test_field_level_fallback_keeps_base_row_and_marks_sources() -> None:
    """独立行只填安全库存时，其余字段回落到运行请求 / 基础行，并如实标记来源。"""
    resolver = PolicyResolver(
        extensions=[
            {
                "facility_id": "DC_01",
                "sku_id": "FG_A",
                "safety_stock": 15.0,
                "safety_stock_source": "user_entered",
            }
        ],
        run_defaults=RunLevelDefaults(policy_type="ss", review_mode="continuous", review_period_days=0),
    )
    pol = resolver.resolve_pair("DC_01", "FG_A", has_base_row=True)

    assert pol.safety_stock == 15.0
    assert pol.field_levels["safety_stock"] == LEVEL_INDEPENDENT
    assert pol.value_sources["safety_stock"] == "user_entered"

    assert pol.policy_type == "ss"
    assert pol.field_levels["policy_type"] == LEVEL_RUN_CONFIG
    assert pol.value_sources["policy_type"] == registry.INHERITED_POLICY_SOURCE

    # 再订货点 / 目标上限 / 独立批量留空 = 沿用既有 16 表基础行与推导值
    assert pol.reorder_point is None and pol.field_levels["reorder_point"] == LEVEL_BASE_ROW
    assert pol.value_sources["reorder_point"] == registry.MIGRATED_REORDER_POINT_SOURCE
    assert pol.order_up_to_S is None and pol.field_levels["order_up_to_S"] == LEVEL_BASE_ROW
    assert pol.order_qty is None and pol.value_sources["order_qty"] == registry.DERIVED_ORDER_QTY_SOURCE
    assert pol.explicit_review is False

    # 无基础行组合：安全库存缺省 0，来源不冒充「已迁移」
    orphan = resolver.resolve_pair("DC_02", "FG_A", has_base_row=False)
    assert orphan.safety_stock == 0.0
    assert orphan.value_sources["safety_stock"] == registry.DERIVED_ORDER_QTY_SOURCE


def test_defaults_disabled_by_default_and_activation_rules() -> None:
    """Q2：新增默认值默认关闭；显式启用的全局/站点默认才激活无基础行组合，运行级兜底不激活。"""
    rd = RunLevelDefaults()

    disabled = PolicyResolver(
        assignments=[
            {"scope": "global_default", "facility_id": "", "enabled": False, "policy_type": "rq"}
        ],
        run_defaults=rd,
    )
    pol = disabled.resolve_pair("DC_02", "FG_A", has_base_row=False)
    assert pol.active is False and pol.activated_by_default is False
    assert pol.policy_type == "ss"  # 未启用的默认值不参与解析
    assert disabled.defaults_enabled()["global_default"] is False

    enabled = PolicyResolver(
        assignments=[
            {
                "scope": "global_default",
                "facility_id": "",
                "enabled": True,
                "policy_type": "rq",
                "reorder_point": 10.0,
                "order_up_to_S": 40.0,
            }
        ],
        run_defaults=rd,
    )
    pol2 = enabled.resolve_pair("DC_02", "FG_A", has_base_row=False)
    assert pol2.active is True and pol2.activated_by_default is True
    assert pol2.policy_type == "rq" and pol2.reorder_point == 10.0
    assert enabled.defaults_enabled()["global_default"] is True

    fallback = PolicyResolver(
        assignments=[{"scope": "run_fallback", "facility_id": "", "enabled": True, "policy_type": "rq"}],
        run_defaults=rd,
    )
    pol3 = fallback.resolve_pair("DC_02", "FG_A", has_base_row=False)
    assert pol3.active is False  # 运行级兜底不凭空创建补货策略
    assert fallback.run_fallback_enabled is True
    pol4 = fallback.resolve_pair("DC_01", "FG_A", has_base_row=True)
    assert pol4.active is True and pol4.activated_by_default is False
    assert pol4.policy_type == "rq"  # 有基础行时兜底照常生效


def test_template_version_pinning_and_row_override() -> None:
    """模板引用可钉住版本；不钉版本取当前版本；行内值覆盖模板值。"""
    templates = [
        {
            "template_code": "T1",
            "version": 1,
            "is_current": False,
            "policy_type": "ss",
            "reorder_point": 10.0,
            "order_up_to_S": 30.0,
        },
        {
            "template_code": "T1",
            "version": 2,
            "is_current": True,
            "policy_type": "rq",
            "reorder_point": 12.0,
            "order_up_to_S": 40.0,
            "order_qty": 20.0,
        },
    ]
    pinned = PolicyResolver(
        extensions=[
            {"facility_id": "DC_01", "sku_id": "FG_A", "template_code": "T1", "template_version": 1}
        ],
        templates=templates,
        run_defaults=RunLevelDefaults(),
    ).resolve_pair("DC_01", "FG_A", has_base_row=True)
    assert pinned.template_code == "T1" and pinned.template_version == 1
    assert pinned.policy_type == "ss"
    assert pinned.reorder_point == 10.0 and pinned.order_up_to_S == 30.0
    assert pinned.value_sources["policy_type"] == "template"

    current = PolicyResolver(
        extensions=[
            {"facility_id": "DC_01", "sku_id": "FG_A", "template_code": "T1", "reorder_point": 99.0}
        ],
        templates=templates,
        run_defaults=RunLevelDefaults(),
    ).resolve_pair("DC_01", "FG_A", has_base_row=True)
    assert current.template_version == 2
    assert current.policy_type == "rq" and current.order_qty == 20.0
    assert current.reorder_point == 99.0  # 行内值覆盖模板
    assert current.value_sources["reorder_point"] == "user_entered"
    assert current.value_sources["policy_type"] == "template"


def test_plan_counts_and_snapshot_shape() -> None:
    """计划统计按取值级别计数；快照只保留生效或有配置的组合。"""
    resolver = PolicyResolver(
        extensions=[{"facility_id": "DC_01", "sku_id": "FG_A", "policy_type": "rq"}],
        assignments=[
            {"scope": "global_default", "facility_id": "", "enabled": True, "policy_type": "ss"}
        ],
        run_defaults=RunLevelDefaults(),
    )
    plan = build_policy_plan(
        resolver,
        [("DC_01", "FG_A", True), ("DC_02", "FG_A", False), ("PLT_01", "RM_01", True)],
    )
    assert plan.counts["active_pairs"] == 3
    assert plan.counts["inactive_pairs"] == 0
    assert plan.counts[LEVEL_INDEPENDENT] == 1
    assert plan.counts[LEVEL_GLOBAL_DEFAULT] == 2
    assert plan.counts["activated_by_default_pairs"] == 1
    assert plan.defaults_enabled["global_default"] is True

    snap = plan.to_snapshot()
    assert snap["schema"] == "p3c3-policy-plan/1"
    assert {p["facility_id"] for p in snap["pairs"]} == {"DC_01", "DC_02", "PLT_01"}
    assert all("field_levels" in p and "value_sources" in p for p in snap["pairs"])

    # 未生效且无配置的组合不进快照
    plain = build_policy_plan(
        PolicyResolver(run_defaults=RunLevelDefaults()),
        [("DC_01", "FG_A", True), ("DC_02", "FG_A", False)],
    )
    assert plain.counts["active_pairs"] == 1 and plain.counts["inactive_pairs"] == 1
    assert [p["facility_id"] for p in plain.to_snapshot()["pairs"]] == ["DC_01"]


# ---------------------------------------------------------------------------
# 2. 策略层：独立批量取整与 DOS 零需求
# ---------------------------------------------------------------------------
def test_rq_independent_batch_priority_and_min_batch_rounding() -> None:
    """Q3：独立批量优先，实际下单量向上取整到最小生产批量；推导值路径逐位不变。"""
    rq = RqReplenishmentPolicy()
    common = {"s_level": 50.0, "S_level": 140.0, "avg_daily_demand": 10.0, "lead_time_days": 1.0}

    # 推导值路径（不传 order_qty）：fixed_q = max(S - s, batch, 1) = 90
    assert rq.compute_order_qty(inv_pos=20.0, batch_size=1.0, **common) == 90.0

    # 独立批量优先：缺口 30 -> 1 批 × 30
    assert rq.compute_order_qty(inv_pos=20.0, batch_size=1.0, order_qty=30.0, min_batch=1.0, **common) == 30.0
    # 缺口 65 -> 3 批 × 30 = 90
    assert rq.compute_order_qty(inv_pos=-15.0, batch_size=1.0, order_qty=30.0, min_batch=1.0, **common) == 90.0
    # 未跌破再订货点不补货
    assert rq.compute_order_qty(inv_pos=80.0, batch_size=1.0, order_qty=30.0, min_batch=1.0, **common) == 0.0
    # 最小生产批量取整：25 -> 30
    assert (
        rq.compute_order_qty(
            inv_pos=50.0,
            s_level=75.0,
            S_level=140.0,
            avg_daily_demand=10.0,
            lead_time_days=1.0,
            batch_size=10.0,
            order_qty=25.0,
            min_batch=10.0,
        )
        == 30.0
    )


def test_dos_zero_demand_returns_zero() -> None:
    """Q4：DOS 零需求不补货（不再隐式回退 (s,S)），有需求时行为不变。"""
    dos = DosReplenishmentPolicy(target_days=14.0, rop_days=7.0)
    assert DOS_MIN_DEMAND_EPS > 0.0
    assert (
        dos.compute_order_qty(
            inv_pos=0.0, s_level=60.0, S_level=140.0, avg_daily_demand=0.0, lead_time_days=1.0, batch_size=1.0
        )
        == 0.0
    )
    # 即使库存位置为负（存在欠单）也不补货：缺少需求依据
    assert (
        dos.compute_order_qty(
            inv_pos=-30.0, s_level=60.0, S_level=140.0, avg_daily_demand=0.0, lead_time_days=1.0, batch_size=1.0
        )
        == 0.0
    )
    assert (
        dos.compute_order_qty(
            inv_pos=0.0, s_level=60.0, S_level=140.0, avg_daily_demand=10.0, lead_time_days=1.0, batch_size=1.0
        )
        > 0.0
    )


# ---------------------------------------------------------------------------
# 3. 引擎：旧行为不变、安全库存持有成本口径 A、DOS 零需求、独立批量、周期检查
# ---------------------------------------------------------------------------
def test_legacy_invariance_plan_none_equals_empty_plan(tmp_path: Path) -> None:
    """无任何策略配置时，计划路径与旧路径逐位一致（红线：旧案例结果不变）。"""
    bundle = _make_case(tmp_path)
    net = compile_case_to_des_network(bundle)
    cfg = _det_cfg()

    legacy = run_single_replication(net, cfg, seed=42)
    empty_plan = _plan(net, cfg)
    planned = run_single_replication(net, cfg, seed=42, policy_plan=empty_plan)

    assert legacy.pnl == planned.pnl
    assert legacy.total_cost == planned.total_cost
    assert legacy.otif_ratio == planned.otif_ratio
    assert legacy.production_orders_completed == planned.production_orders_completed
    assert planned.carrying_cost_safety_stock == 0.0
    assert planned.dos_zero_demand_skipped == 0
    assert planned.policy_clamped_pairs == []
    assert planned.conservation_audit.passed


def test_safety_stock_carrying_cost_basis_a_and_split(tmp_path: Path) -> None:
    """口径 A：计提基数取 max(实际在库, 安全库存)，「其中：安全库存占用」只做拆分不重复计算。"""
    bundle = _make_case(tmp_path, init_dc=100.0, dc_s=60.0, dc_S=140.0)
    net = compile_case_to_des_network(bundle)
    cfg = _det_cfg()

    base = run_single_replication(net, cfg, seed=42)
    plan = _plan(
        net,
        cfg,
        extensions=[
            {
                "facility_id": "DC_A",
                "sku_id": "FG_1",
                "safety_stock": 200.0,
                "safety_stock_source": "user_entered",
            }
        ],
    )
    rep = run_single_replication(net, cfg, seed=42, policy_plan=plan)

    # DC_A 实际在库始终低于安全库存 200 -> 每日计提基数恒为 200
    per_day = 200.0 * 100.0 * (0.18 / 365.0)
    assert abs(rep.carrying_cost_safety_stock - net.horizon_days * per_day) < 0.01
    assert round(rep.carrying_cost_safety_stock / per_day) == net.horizon_days

    # 基数取大 -> 持有成本高于旧口径；拆分不超过总额（不重复计算）
    assert rep.pnl["Inventory Carrying Cost"] > base.pnl["Inventory Carrying Cost"]
    assert rep.carrying_cost_safety_stock <= rep.pnl["Inventory Carrying Cost"] + 0.01
    assert base.carrying_cost_safety_stock == 0.0

    # 聚合结果：拆分之和等于总额
    res = run_des_experiment(bundle, config=cfg, network=net, policy_plan=plan)
    cs = res.carrying_cost_summary
    assert cs["safety_stock"] > 0.0
    assert abs(cs["safety_stock"] + cs["other"] - cs["total"]) < 0.01
    assert res.policy_summary["plan_applied"] is True
    assert res.policy_snapshot is not None
    assert res.policy_snapshot["schema"] == "p3c3-policy-plan/1"
    assert res.policy_summary["counts"]["safety_stock_pairs"] == 1


def test_dos_zero_demand_pair_skipped_and_annotated(tmp_path: Path) -> None:
    """Q4：零需求依据的 DOS 组合不补货，并在结果中标注。"""
    bundle = _make_case(tmp_path, init_dc=10.0, dc_s=60.0, dc_S=140.0, orders=[])
    net = compile_case_to_des_network(bundle)
    cfg = _det_cfg(record_traces=True)

    # 对照：同样条件下 (s,S) 会因为库存位置低于再订货点而补货
    ss_rep = run_single_replication(net, cfg, seed=42)
    assert [f for f in ss_rep.interplant_flows if f["dest_site_id"] == "DC_A"]

    plan = _plan(
        net,
        cfg,
        extensions=[
            {
                "facility_id": "DC_A",
                "sku_id": "FG_1",
                "policy_type": "dos",
                "policy_source": "user_entered",
            }
        ],
    )
    rep = run_single_replication(net, cfg, seed=42, policy_plan=plan)

    assert "DC_A/FG_1" in rep.dos_zero_demand_pairs
    assert rep.dos_zero_demand_skipped >= 1
    assert [f for f in rep.interplant_flows if f["dest_site_id"] == "DC_A"] == []
    assert rep.conservation_audit.passed


def test_independent_batch_takes_effect_in_engine(tmp_path: Path) -> None:
    """独立批量优先：与推导值路径结果不同，且两者都守恒。"""
    bundle = _make_case(tmp_path)
    net = compile_case_to_des_network(bundle)
    cfg = _det_cfg(replenishment_policy="rq")

    derived = run_single_replication(net, cfg, seed=42)
    plan = _plan(
        net,
        cfg,
        extensions=[
            {
                "facility_id": "DC_A",
                "sku_id": "FG_1",
                "policy_type": "rq",
                "policy_source": "user_entered",
                "order_qty": 30.0,
                "order_qty_source": "user_entered",
            }
        ],
    )
    independent = run_single_replication(net, cfg, seed=42, policy_plan=plan)

    assert derived.conservation_audit.passed
    assert independent.conservation_audit.passed
    assert derived.pnl != independent.pnl


def test_explicit_periodic_review_blocks_event_driven_replenishment(tmp_path: Path) -> None:
    """INV-04：显式周期检查的组合在未到检查时点不产生补货。"""
    bundle = _make_case(
        tmp_path,
        init_dc=100.0,
        dc_s=60.0,
        dc_S=140.0,
        orders=[("ORD-1", "FG_1", 50.0, 24, 60)],
    )
    net = compile_case_to_des_network(bundle)
    cfg = _det_cfg(record_traces=True)

    continuous = run_single_replication(net, cfg, seed=42)
    plan = _plan(
        net,
        cfg,
        extensions=[
            {
                "facility_id": "DC_A",
                "sku_id": "FG_1",
                "review_mode": "periodic",
                "review_period_days": 7,
            }
        ],
    )
    periodic = run_single_replication(net, cfg, seed=42, policy_plan=plan)

    t_first_review = datetime.fromisoformat(net.horizon_start_iso) + timedelta(hours=168)
    cont_dc = [f for f in continuous.interplant_flows if f["dest_site_id"] == "DC_A"]
    per_dc = [f for f in periodic.interplant_flows if f["dest_site_id"] == "DC_A"]

    assert cont_dc, "连续检查应在客户订单触发后立即评审补货"
    assert any(datetime.fromisoformat(f["dispatch_at"]) < t_first_review for f in cont_dc)
    assert per_dc, "周期检查应在首个检查时点补货"
    assert all(datetime.fromisoformat(f["dispatch_at"]) >= t_first_review for f in per_dc)
    assert periodic.conservation_audit.passed


def test_target_below_reorder_point_is_clamped_and_recorded(tmp_path: Path) -> None:
    """目标上限低于再订货点时按 max 修正并留痕，不静默。"""
    bundle = _make_case(tmp_path, init_dc=100.0, dc_s=60.0, dc_S=140.0)
    net = compile_case_to_des_network(bundle)
    cfg = _det_cfg()

    plan = _plan(
        net,
        cfg,
        extensions=[
            {
                "facility_id": "DC_A",
                "sku_id": "FG_1",
                "reorder_point": 200.0,
                "reorder_point_source": "user_entered",
            }
        ],
    )
    rep = run_single_replication(net, cfg, seed=42, policy_plan=plan)
    assert "DC_A/FG_1" in rep.policy_clamped_pairs
    assert rep.conservation_audit.passed


def test_three_replenishment_rules_and_mixed_plan_conserve(tmp_path: Path) -> None:
    """三种补货规则同源样例 + 按组合混合策略均守恒。"""
    bundle = _make_case(tmp_path)
    net = compile_case_to_des_network(bundle)

    for pol in ("ss", "rq", "dos"):
        cfg = _det_cfg(replenishment_policy=pol, n_replications=2, demand_cv=0.05)
        res = run_des_experiment(bundle, config=cfg, network=net)
        assert res.conservation_audit.passed, pol
        assert res.conservation_audit.max_abs_error < 1e-6, pol

    cfg_ss = _det_cfg()
    mixed = _plan(
        net,
        cfg_ss,
        extensions=[
            {
                "facility_id": "DC_A",
                "sku_id": "FG_1",
                "policy_type": "rq",
                "policy_source": "user_entered",
                "order_qty": 40.0,
                "order_qty_source": "user_entered",
            },
            {
                "facility_id": "PLT_A",
                "sku_id": "RM_1",
                "policy_type": "dos",
                "policy_source": "user_entered",
            },
        ],
    )
    res = run_des_experiment(bundle, config=cfg_ss, network=net, policy_plan=mixed)
    assert res.conservation_audit.passed
    assert res.policy_summary["counts"]["active_pairs"] == 2
    assert res.policy_summary["counts"][LEVEL_INDEPENDENT] == 2


# ---------------------------------------------------------------------------
# 4. 仓储与接口接线
# ---------------------------------------------------------------------------
@pytest.fixture()
def policy_db(tmp_path: Path) -> SimpleNamespace:
    case_copy = tmp_path / CASE_DIR.name
    shutil.copytree(CASE_DIR, case_copy)
    db_path = tmp_path / "project.sqlite"
    res = sync_case_to_db(case_copy, db_path)
    return SimpleNamespace(
        db_path=db_path,
        project_id=str(res["project_id"]),
        scenario_id=str(res["scenarios"][0]),
        tmp_path=tmp_path,
    )


def _make_app_cfg(policy_db: SimpleNamespace) -> AppConfig:
    tmp_path = policy_db.tmp_path
    return AppConfig(
        root_dir=tmp_path,
        project_db=policy_db.db_path,
        cases_dir=tmp_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist_missing",
        auto_bootstrap=False,
    )


def test_load_inventory_policy_config_reads_all_three_tables(policy_db) -> None:
    """一次性读取扩展行 / 分配行 / 模板库；无配置时三张表都为空。"""
    cfg = load_inventory_policy_config(
        policy_db.db_path, policy_db.project_id, policy_db.scenario_id
    )
    assert len(cfg["extensions"]) == 2  # 迁移补齐的扩展行
    assert cfg["assignments"] == []
    assert cfg["templates"] == []

    engine = init_project_db(policy_db.db_path)
    try:
        with Session(engine) as session:
            spk = int(session.scalar(select(ScenarioRow.id)))
            session.add(
                InventoryPolicyAssignmentRow(
                    scenario_pk=spk,
                    scope="site_default",
                    facility_id="DC_01",
                    enabled=True,
                    policy_type="rq",
                    reorder_point=20.0,
                    order_up_to_S=60.0,
                )
            )
            session.add(
                InventoryPolicyTemplateRow(
                    project_id=policy_db.project_id,
                    template_code="T1",
                    version=1,
                    is_current=True,
                    policy_type="ss",
                    reorder_point=10.0,
                    order_up_to_S=30.0,
                )
            )
            session.commit()
    finally:
        engine.dispose()

    cfg2 = load_inventory_policy_config(
        policy_db.db_path, policy_db.project_id, policy_db.scenario_id
    )
    assert len(cfg2["assignments"]) == 1
    assert cfg2["assignments"][0]["scope"] == "site_default"
    assert cfg2["assignments"][0]["enabled"] is True
    assert len(cfg2["templates"]) == 1
    assert cfg2["templates"][0]["template_code"] == "T1"


def test_des_run_endpoint_applies_plan_and_persists_snapshot(policy_db) -> None:
    """`/des/run` 读取策略配置、返回策略统计与成本拆分，并写入可回读的运行快照。"""
    engine = init_project_db(policy_db.db_path)
    try:
        with Session(engine) as session:
            spk = int(session.scalar(select(ScenarioRow.id)))
            row = session.scalar(
                select(InventoryPolicyExtensionRow).where(
                    InventoryPolicyExtensionRow.scenario_pk == spk,
                    InventoryPolicyExtensionRow.facility_id == "DC_01",
                    InventoryPolicyExtensionRow.sku_id == "FG_A",
                )
            )
            assert row is not None
            row.policy_type = "rq"
            row.policy_source = "user_entered"
            row.order_qty = 25.0
            row.order_qty_source = "user_entered"
            session.commit()
    finally:
        engine.dispose()

    with TestClient(create_app(_make_app_cfg(policy_db))) as client:
        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post(
            f"/api/projects/{policy_db.project_id}/scenarios/{policy_db.scenario_id}/confirm"
        )
        assert ok.status_code == 200, ok.text
        resp = client.post(
            "/api/des/run",
            json={
                "project_id": policy_db.project_id,
                "scenario_id": policy_db.scenario_id,
                "config": {
                    "n_replications": 1,
                    "base_seed": 42,
                    "demand_cv": 0.0,
                    "lead_time_cv": 0.0,
                    "parallel_mode": "serial",
                },
                "persist_to_db": True,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["policy_summary"]["plan_applied"] is True
        assert body["policy_summary"]["counts"]["active_pairs"] >= 1
        assert body["carrying_cost_summary"]["total"] > 0.0

        run_id = body["run_id"]
        snap = client.get(f"/api/des/runs/{run_id}/policy-snapshot")
        assert snap.status_code == 200, snap.text
        assert snap.json()["snapshot"]["schema"] == "p3c3-policy-plan/1"

        missing = client.get("/api/des/runs/RUN_NOT_EXIST/policy-snapshot")
        assert missing.status_code == 404
