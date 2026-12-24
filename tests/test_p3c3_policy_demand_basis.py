"""P3.2 Slice C3-2b 后端验收：BOM 需求依据折算与显式最低库存保底。

覆盖范围（用户 2026-12-22 拍板「② 为主、③ 补充」）：

- ② **BOM 消耗折算进日均需求**：工厂生产成品时按 BOM 消耗原料 / 半成品，原料组合因此具备真实
  需求依据，DOS 不再因「缺少需求依据」而无法补货；只在 FACTORY 站点折算，多级 BOM 递归展开并做
  环保护，不跨站点传递组件需求；
- ③ **显式最低库存保底**：只在「缺少需求依据」（DOS 零需求）时生效，库存位置低于保底值即补到保底值
  （按最小生产批量取整），**绝不读取基础行 s / S**；未配置保底时保持 Q4「不补货并标注」；
  保底只能由用户显式录入，不做迁移回填，也**不会激活**无基础行组合（Q2 红线）。
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.des import DesConfig, compile_case_to_des_network, run_des_experiment
from engine.des.policies import (
    DosReplenishmentPolicy,
    RqReplenishmentPolicy,
    SsReplenishmentPolicy,
)
from engine.des.policy_binding import build_plan_for_network
from engine.inventory_policy import (
    LEVEL_BASE_ROW,
    LEVEL_INDEPENDENT,
    PolicyResolver,
    RunLevelDefaults,
    build_policy_plan,
)
from engine.scenario_loader import load_case_scenario
from engine.storage.models import InventoryPolicyFloorRow, ScenarioRow
from engine.storage.repository import (
    init_project_db,
    load_inventory_policy_config,
    load_inventory_policy_floors,
    migrate_inventory_policy_extensions,
    sync_case_to_db,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
CASE_DIR = ROOT_DIR / "cases" / "benchmarks" / "bm_t1_single_chain"
BOM_HEADER = "bom_id,finished_sku_id,component_sku_id,component_qty\n"


def _copy_case(tmp_path: Path, name: str = "case") -> Path:
    dst = tmp_path / f"{name}_{time.time_ns()}"
    shutil.copytree(CASE_DIR, dst)
    return dst


def _pair_idx(net, site_id: str, sku_id: str) -> int:
    return net.site_to_idx[site_id] * net.n_skus + net.sku_to_idx[sku_id]


def _dos_config(**overrides) -> DesConfig:
    base = {
        "replenishment_policy": "dos",
        "n_replications": 1,
        "base_seed": 42,
        "demand_cv": 0.0,
        "lead_time_cv": 0.0,
        "parallel_mode": "serial",
    }
    base.update(overrides)
    return DesConfig(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# ② BOM 消耗折算进日均需求
# ---------------------------------------------------------------------------
def test_bom_consumption_creates_demand_basis_for_raw_material() -> None:
    net = compile_case_to_des_network(load_case_scenario(CASE_DIR, "baseline"))
    fg = net.avg_daily_demand[_pair_idx(net, "PLT_01", "FG_A")]
    assert fg > 0.0
    # BOM: FG_A -> RM_01 × 1.0，工厂原料组合因此具备真实需求依据
    assert net.avg_daily_demand[_pair_idx(net, "PLT_01", "RM_01")] == pytest.approx(fg * 1.0)
    # 非生产站点不发生 BOM 消耗
    assert net.avg_daily_demand[_pair_idx(net, "DC_01", "RM_01")] == 0.0
    assert net.avg_daily_demand[_pair_idx(net, "CUST_01", "RM_01")] == 0.0


def test_multi_level_bom_is_exploded_with_cycle_guard(tmp_path: Path) -> None:
    cdir = _copy_case(tmp_path, "multilevel")
    (cdir / "base" / "bom.csv").write_text(
        BOM_HEADER
        + "BOM_FG_A,FG_A,RM_01,1.0\n"
        + "BOM_RM_01,RM_01,RM_02,2.0\n"
        + "BOM_RM_02,RM_02,FG_A,1.0\n",  # 环：指回成品，展开时必须被路径保护跳过
        encoding="utf-8",
    )
    products = (cdir / "base" / "products.csv").read_text(encoding="utf-8").rstrip("\n")
    (cdir / "base" / "products.csv").write_text(
        products + "\nRM_02,标准原料02,RAW_MAT,pcs,10.0,0.05,20.0,30.0\n",
        encoding="utf-8",
    )

    net = compile_case_to_des_network(load_case_scenario(cdir, "baseline"))
    fg = net.avg_daily_demand[_pair_idx(net, "PLT_01", "FG_A")]
    assert net.avg_daily_demand[_pair_idx(net, "PLT_01", "RM_01")] == pytest.approx(fg * 1.0)
    # 半成品/二级原料按 BOM 用量逐级折算
    assert net.avg_daily_demand[_pair_idx(net, "PLT_01", "RM_02")] == pytest.approx(fg * 1.0 * 2.0)
    # 环保护：RM_02 的 BOM 指回 FG_A，不会无限展开，也不会给 FG_A 再加需求
    assert net.avg_daily_demand[_pair_idx(net, "PLT_01", "FG_A")] == pytest.approx(fg)
    assert net.avg_daily_demand[_pair_idx(net, "DC_01", "RM_02")] == 0.0


def test_no_bom_keeps_zero_demand_basis(tmp_path: Path) -> None:
    cdir = _copy_case(tmp_path, "nobom")
    (cdir / "base" / "bom.csv").write_text(BOM_HEADER, encoding="utf-8")
    net = compile_case_to_des_network(load_case_scenario(cdir, "baseline"))
    assert net.avg_daily_demand[_pair_idx(net, "PLT_01", "RM_01")] == 0.0


def test_dos_run_no_longer_lacks_demand_basis_on_benchmark() -> None:
    bundle = load_case_scenario(CASE_DIR, "baseline")
    res = run_des_experiment(bundle, config=_dos_config(n_replications=2))
    assert res.policy_summary["dos_zero_demand_pairs"] == []
    assert res.service_level_summary["orders_end_mean"] >= 0.99
    assert res.production_orders_completed >= 1


# ---------------------------------------------------------------------------
# ③ 显式最低库存保底（策略层）
# ---------------------------------------------------------------------------
def test_floor_orders_up_to_floor_rounded_to_min_batch() -> None:
    pol = DosReplenishmentPolicy(target_days=14.0, rop_days=7.0)
    qty = pol.compute_order_qty(
        inv_pos=30.0,
        s_level=200.0,
        S_level=600.0,
        avg_daily_demand=0.0,
        lead_time_days=1.0,
        batch_size=25.0,
        min_batch=25.0,
        min_stock_floor=100.0,
    )
    # 缺口 70 → 按最小生产批量 25 向上取整为 75
    assert qty == pytest.approx(75.0)


def test_floor_never_reads_base_row_s_or_S() -> None:
    pol = DosReplenishmentPolicy(target_days=14.0, rop_days=7.0)
    common = {
        "s_level": 200.0,
        "S_level": 600.0,
        "avg_daily_demand": 0.0,
        "lead_time_days": 1.0,
        "batch_size": 1.0,
    }
    # 库存位置高于保底 → 不补货（不会因为基础行 s=200 而触发）
    assert (
        pol.compute_order_qty(inv_pos=150.0, min_stock_floor=100.0, **common)  # type: ignore[arg-type]
        == 0.0
    )
    # 缺口只补到保底值，不补到 S
    assert pol.compute_order_qty(
        inv_pos=50.0, min_stock_floor=100.0, **common  # type: ignore[arg-type]
    ) == pytest.approx(50.0)


def test_floor_ignored_when_demand_basis_exists() -> None:
    pol = DosReplenishmentPolicy(target_days=14.0, rop_days=7.0)
    common = {
        "inv_pos": 0.0,
        "s_level": 50.0,
        "S_level": 140.0,
        "avg_daily_demand": 10.0,
        "lead_time_days": 1.0,
        "batch_size": 1.0,
    }
    with_floor = pol.compute_order_qty(min_stock_floor=999.0, **common)  # type: ignore[arg-type]
    without_floor = pol.compute_order_qty(min_stock_floor=0.0, **common)  # type: ignore[arg-type]
    assert with_floor == without_floor
    assert with_floor > 0.0


def test_no_floor_keeps_q4_no_replenishment() -> None:
    pol = DosReplenishmentPolicy(target_days=14.0, rop_days=7.0)
    assert (
        pol.compute_order_qty(
            inv_pos=-30.0,
            s_level=60.0,
            S_level=140.0,
            avg_daily_demand=0.0,
            lead_time_days=1.0,
            batch_size=1.0,
        )
        == 0.0
    )


def test_ss_and_rq_ignore_floor() -> None:
    common = {
        "inv_pos": 0.0,
        "s_level": 60.0,
        "S_level": 140.0,
        "avg_daily_demand": 0.0,
        "lead_time_days": 1.0,
        "batch_size": 1.0,
    }
    for pol in (SsReplenishmentPolicy(), RqReplenishmentPolicy()):
        assert pol.compute_order_qty(min_stock_floor=999.0, **common) == pol.compute_order_qty(  # type: ignore[arg-type]
            min_stock_floor=0.0, **common  # type: ignore[arg-type]
        )


# ---------------------------------------------------------------------------
# ③ 解析层：级别、来源、默认与不激活
# ---------------------------------------------------------------------------
def test_resolver_floor_level_source_and_default() -> None:
    resolver = PolicyResolver(
        floors=[
            {
                "facility_id": "PLT_01",
                "sku_id": "RM_01",
                "min_stock_floor": 120.0,
                "source": "user_entered",
            }
        ]
    )
    pol = resolver.resolve_pair("PLT_01", "RM_01", has_base_row=True)
    assert pol.min_stock_floor == 120.0
    assert pol.field_levels["min_stock_floor"] == LEVEL_INDEPENDENT
    assert pol.value_sources["min_stock_floor"] == "user_entered"

    plain = PolicyResolver().resolve_pair("PLT_01", "RM_01", has_base_row=True)
    assert plain.min_stock_floor == 0.0
    assert plain.field_levels["min_stock_floor"] == LEVEL_BASE_ROW
    assert plain.value_sources["min_stock_floor"] == registry.NO_FLOOR_SOURCE


def test_floor_does_not_activate_pair_without_base_row() -> None:
    resolver = PolicyResolver(
        floors=[
            {
                "facility_id": "DC_01",
                "sku_id": "RM_01",
                "min_stock_floor": 120.0,
                "source": "user_entered",
            }
        ]
    )
    pol = resolver.resolve_pair("DC_01", "RM_01", has_base_row=False)
    assert pol.active is False  # Q2 红线：保底不激活无基础行组合
    assert pol.min_stock_floor == 120.0

    plan = build_policy_plan(resolver, [("DC_01", "RM_01", False)])
    assert plan.counts["floor_pairs"] == 1
    snapshot = plan.to_snapshot()
    assert snapshot["pairs"][0]["min_stock_floor"] == 120.0


def test_floor_negative_is_clamped_with_note() -> None:
    resolver = PolicyResolver(
        floors=[{"facility_id": "PLT_01", "sku_id": "RM_01", "min_stock_floor": -5.0}]
    )
    pol = resolver.resolve_pair("PLT_01", "RM_01", has_base_row=True)
    assert pol.min_stock_floor == 0.0
    assert pol.field_levels["min_stock_floor"] == LEVEL_BASE_ROW
    assert any("保底" in note for note in pol.notes)


def test_floor_source_constant_and_field_model_registration() -> None:
    assert registry.NO_FLOOR_SOURCE in registry.INVENTORY_VALUE_SOURCES
    # NO-First Phase 2 / 2.0-a：保底表已补登记字段级规则（不再刻意不登记）
    assert registry.has_table("inventory_policy_floors")
    assert registry.get_field("inventory_policy_floors", "source").enum == registry.INVENTORY_VALUE_SOURCES


# ---------------------------------------------------------------------------
# ③ 仓储层：只读读取、唯一约束、迁移不回填
# ---------------------------------------------------------------------------
def test_floor_table_roundtrip_and_config(tmp_path: Path) -> None:
    case_copy = tmp_path / CASE_DIR.name
    shutil.copytree(CASE_DIR, case_copy)
    db_path = tmp_path / "project.sqlite"
    res = sync_case_to_db(case_copy, db_path)
    project_id = str(res["project_id"])
    scenario_id = str(res["scenarios"][0])

    # 旧案例：保底表为空（系统绝不隐式生成）
    assert load_inventory_policy_floors(db_path, project_id, scenario_id) == []
    assert load_inventory_policy_config(db_path, project_id, scenario_id)["floors"] == []

    engine = init_project_db(db_path)
    try:
        with Session(engine) as session:
            spk = int(
                session.scalar(
                    select(ScenarioRow.id).where(
                        ScenarioRow.project_id == project_id,
                        ScenarioRow.scenario_id == scenario_id,
                    )
                )
            )
            session.add(
                InventoryPolicyFloorRow(
                    scenario_pk=spk,
                    facility_id="PLT_01",
                    sku_id="RM_01",
                    min_stock_floor=150.0,
                    source="user_entered",
                )
            )
            session.commit()
            with pytest.raises(IntegrityError):
                session.add(
                    InventoryPolicyFloorRow(
                        scenario_pk=spk,
                        facility_id="PLT_01",
                        sku_id="RM_01",
                        min_stock_floor=99.0,
                    )
                )
                session.commit()
            session.rollback()
    finally:
        engine.dispose()

    rows = load_inventory_policy_floors(db_path, project_id, scenario_id)
    assert len(rows) == 1
    assert rows[0]["min_stock_floor"] == 150.0
    assert rows[0]["source"] == "user_entered"
    assert load_inventory_policy_config(db_path, project_id, scenario_id)["floors"][0][
        "min_stock_floor"
    ] == 150.0

    # 迁移只补扩展行，不回填保底
    migrate_inventory_policy_extensions(db_path)
    assert len(load_inventory_policy_floors(db_path, project_id, scenario_id)) == 1


# ---------------------------------------------------------------------------
# ③ 内核集成：缺少需求依据时按保底补货并与「未触发」区分标注
# ---------------------------------------------------------------------------
def test_kernel_floor_replenishes_and_annotates(tmp_path: Path) -> None:
    cdir = _copy_case(tmp_path, "floor")
    # 去掉 BOM → 工厂原料组合重新变为「缺少需求依据」
    (cdir / "base" / "bom.csv").write_text(BOM_HEADER, encoding="utf-8")
    policies = (cdir / "base" / "inventory_policies.csv").read_text(encoding="utf-8")
    (cdir / "base" / "inventory_policies.csv").write_text(
        policies.replace("PLT_01,RM_01,400.0,200.0,600.0", "PLT_01,RM_01,50.0,200.0,600.0"),
        encoding="utf-8",
    )

    bundle = load_case_scenario(cdir, "baseline")
    net = compile_case_to_des_network(bundle)
    assert net.avg_daily_demand[_pair_idx(net, "PLT_01", "RM_01")] == 0.0
    cfg = _dos_config()

    # 无保底：Q4 不补货并标注「缺少需求依据」
    res_no_floor = run_des_experiment(bundle, config=cfg, network=net)
    assert res_no_floor.policy_summary["dos_zero_demand_pairs"] == ["PLT_01/RM_01"]
    assert res_no_floor.policy_summary["dos_zero_demand_skipped"] >= 1
    assert res_no_floor.policy_summary["dos_floor_pairs"] == []

    # 显式保底：按保底补货，标注与「未触发」区分
    plan = build_plan_for_network(
        net,
        {
            "floors": [
                {
                    "facility_id": "PLT_01",
                    "sku_id": "RM_01",
                    "min_stock_floor": 200.0,
                    "source": "user_entered",
                }
            ]
        },
        RunLevelDefaults.from_des_config(cfg),
    )
    res_floor = run_des_experiment(bundle, config=cfg, network=net, policy_plan=plan)
    assert res_floor.policy_summary["dos_zero_demand_pairs"] == []
    assert res_floor.policy_summary["dos_floor_pairs"] == ["PLT_01/RM_01"]
    assert res_floor.policy_summary["dos_floor_orders"] >= 1
    # 保底生效后不再出现「缺少需求依据」跳过
    assert res_floor.policy_summary["dos_zero_demand_skipped"] == 0
