"""NO-First Phase 2 / 2.3：NO-L2 内核接线、输入编译与 GFA 衔接的独立验收。

覆盖范围：

- ``kernel.py`` 行数红线与 L2 默认模块选择（无 L2 要素时与 L0/L1 完全一致）；
- L2 三段为空时输入/配置指纹逐字节不变（2.1/2.2 证据基线不被破坏）；
- ``attach_no_l2`` 的 fail-closed 行为（未知站点、非法枚举、重复主键、期间无法映射等）；
- 站点未进入 NO 节点时的显式补登与告警；
- GFA 选址结果 → NO-L2 ``Consider`` 候选站点输入的纯引擎转换与并入；
- ``solution_pool_size`` 配置校验与结果包摘要。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import engine.no.kernel as kernel_module
from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l2 import attach_no_l2
from engine.no.contracts import NoRunConfig
from engine.no.gfa_bridge import apply_gfa_inputs_to_bundle, gfa_result_to_no_l2_inputs
from engine.no.ir import CONSIDER_FACILITY, TRANSIT_ROLE
from engine.no.kernel import default_l0_modules, default_l1_modules, default_l2_modules, default_modules_for

START = date(2027, 1, 1)
KERNEL_PATH = Path(kernel_module.__file__)


def _lane(lane_id: str, origin: str, dest: str) -> dict[str, Any]:
    return {
        "lane_id": lane_id,
        "origin_site_id": origin,
        "dest_site_id": dest,
        "transport_mode": "FTL",
        "rate_type": "PER_KG_WITH_MIN",
        "distance_km": 100.0,
        "capacity_weight_kg": 5000.0,
        "min_charge_cny": 0.0,
        "fixed_trip_cost_cny": 0.0,
        "rate_per_km_cny": 0.0,
        "rate_per_kg_cny": 0.2,
    }


def _bundle(*, with_l2: bool = False) -> dict[str, Any]:
    bundle: dict[str, Any] = {
        "sites": pd.DataFrame(
            [
                {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"},
                {"site_id": "DC_A", "site_name": "总仓", "site_type": "DC"},
                {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"},
            ]
        ),
        "products": pd.DataFrame(
            [
                {
                    "sku_id": "SKU_A",
                    "sku_name": "A",
                    "base_unit": "pcs",
                    "unit_weight_kg": 10.0,
                    "unit_volume_m3": 0.1,
                    "units_per_pallet": 20.0,
                    "unit_value": 100.0,
                }
            ]
        ),
        "transport_lanes": pd.DataFrame(
            [_lane("L_IN", "SUP_1", "DC_A"), _lane("L_OUT", "DC_A", "CUST_1")]
        ),
        "demand_orders": pd.DataFrame(
            [
                {
                    "trace_id": "D1",
                    "customer_id": "CUST_1",
                    "sku_id": "SKU_A",
                    "order_qty": 50.0,
                    "order_created_at": "2027-01-01",
                    "customer_due_at": "2027-01-15",
                }
            ]
        ),
        "inventory_policies": pd.DataFrame(),
    }
    if with_l2:
        bundle["site_facility_options"] = pd.DataFrame(
            [
                {
                    "site_id": "DC_A",
                    "inclusion_type": "CONSIDER",
                    "initially_open": True,
                    "initial_cost": 0.0,
                    "closing_cost": 0.0,
                    "other_cost_per_day": 0.0,
                }
            ]
        )
    return bundle


def _config() -> NoRunConfig:
    return NoRunConfig(period_days=30, num_periods=2, start_date=START)


# ---------------------------------------------------------------- 内核红线与模块选择


def test_kernel_stays_under_400_lines() -> None:
    assert len(KERNEL_PATH.read_text(encoding="utf-8").splitlines()) < 400


def test_default_modules_for_selects_l2_only_when_l2_inputs_exist() -> None:
    config = _config()
    l0_input = compile_no_model_input(_bundle(), config)
    assert [module.name for module in default_modules_for(l0_input, config)] == [
        module.name for module in default_l0_modules()
    ]

    l2_bundle = _bundle(with_l2=True)
    l2_input = attach_no_l2(l0_input, l2_bundle)
    assert [module.name for module in default_modules_for(l2_input, config)] == [
        module.name for module in default_l2_modules(config)
    ]
    assert [module.name for module in default_l2_modules(config)][-2:] == [
        "facility_open_close",
        "assets_constraints",
    ]
    assert [module.name for module in default_l1_modules(config)] == [
        "flow_balance",
        "demand_fulfillment",
        "inventory_carry",
        "bom_production",
        "shift_capacity",
        "warehouse_capacity",
        "transport_pools",
        "rolling_stability",
    ]


def test_l2_modules_require_mip() -> None:
    for module in default_l2_modules(_config())[-2:]:
        assert module.requires_mip is True


# ---------------------------------------------------------------- 指纹保全


def test_empty_l2_sections_do_not_change_input_fingerprint() -> None:
    config = _config()
    base = compile_no_model_input(_bundle(), config)
    with_empty = replace(base, facilities=(), assets_constraints=(), capacity_tiers=())
    assert with_empty.fingerprint() == base.fingerprint()


def test_attach_no_l2_without_l2_tables_returns_same_object() -> None:
    config = _config()
    bundle = _bundle()
    base = compile_no_model_input(bundle, config)
    assert attach_no_l2(base, bundle) is base


def test_attaching_l2_changes_input_fingerprint() -> None:
    config = _config()
    bundle = _bundle(with_l2=True)
    base = compile_no_model_input(bundle, config)
    attached = attach_no_l2(base, bundle)
    assert attached.fingerprint() != base.fingerprint()
    assert len(attached.facilities) == 1


def test_default_solution_pool_size_does_not_change_config_fingerprint() -> None:
    assert NoRunConfig().fingerprint() == NoRunConfig(solution_pool_size=1).fingerprint()
    assert NoRunConfig(solution_pool_size=3).fingerprint() != NoRunConfig().fingerprint()


def test_solution_pool_size_is_validated() -> None:
    with pytest.raises(ValueError, match="solution_pool_size"):
        NoRunConfig(solution_pool_size=0)


# ---------------------------------------------------------------- 编译器 fail-closed


def _l2_bundle(**overrides: pd.DataFrame) -> dict[str, Any]:
    bundle = _bundle()
    bundle.update(overrides)
    return bundle


def test_attach_no_l2_rejects_unknown_site() -> None:
    config = _config()
    bundle = _l2_bundle(
        site_facility_options=pd.DataFrame(
            [{"site_id": "DC_UNKNOWN", "inclusion_type": "CONSIDER", "initially_open": False}]
        )
    )
    base = compile_no_model_input(bundle, config)
    with pytest.raises(ValueError, match="sites 表中不存在的站点"):
        attach_no_l2(base, bundle)


def test_attach_no_l2_rejects_illegal_inclusion_type() -> None:
    config = _config()
    bundle = _l2_bundle(
        site_facility_options=pd.DataFrame(
            [{"site_id": "DC_A", "inclusion_type": "MAYBE", "initially_open": False}]
        )
    )
    base = compile_no_model_input(bundle, config)
    with pytest.raises(ValueError, match="inclusion_type 非法"):
        attach_no_l2(base, bundle)


def test_attach_no_l2_accepts_case_insensitive_inclusion_and_bool_tokens() -> None:
    config = _config()
    bundle = _l2_bundle(
        site_facility_options=pd.DataFrame(
            [{"site_id": "DC_A", "inclusion_type": "consider", "initially_open": "false"}]
        )
    )
    attached = attach_no_l2(compile_no_model_input(bundle, config), bundle)
    facility = attached.facilities[0]
    assert facility.inclusion_type == CONSIDER_FACILITY
    assert facility.initially_open is False


def test_attach_no_l2_rejects_duplicate_site_and_negative_cost() -> None:
    config = _config()
    duplicated = _l2_bundle(
        site_facility_options=pd.DataFrame(
            [
                {"site_id": "DC_A", "inclusion_type": "CONSIDER"},
                {"site_id": "DC_A", "inclusion_type": "INCLUDE"},
            ]
        )
    )
    with pytest.raises(ValueError, match="重复 site_id"):
        attach_no_l2(compile_no_model_input(duplicated, config), duplicated)

    negative = _l2_bundle(
        site_facility_options=pd.DataFrame(
            [{"site_id": "DC_A", "inclusion_type": "CONSIDER", "initial_cost": -1.0}]
        )
    )
    with pytest.raises(ValueError, match="不能为负数"):
        attach_no_l2(compile_no_model_input(negative, config), negative)


def test_attach_no_l2_rejects_assets_constraint_on_unregistered_site() -> None:
    config = _config()
    bundle = _l2_bundle(
        site_facility_options=pd.DataFrame([{"site_id": "DC_A", "inclusion_type": "CONSIDER"}]),
        assets_constraints=pd.DataFrame(
            [
                {
                    "constraint_id": "AC_1",
                    "group_name": "组",
                    "site_ids": "DC_A,SUP_1",
                    "min_open": 1,
                    "max_open": 1,
                }
            ]
        ),
    )
    with pytest.raises(ValueError, match="未登记选址属性的站点"):
        attach_no_l2(compile_no_model_input(bundle, config), bundle)


def test_attach_no_l2_rejects_unmappable_period_and_accepts_period_id_map() -> None:
    config = _config()
    frame = pd.DataFrame(
        [
            {
                "constraint_id": "AC_1",
                "group_name": "组",
                "site_ids": "DC_A",
                "min_open": 1,
                "max_open": 1,
                "period_from": "M02",
                "period_to": "M02",
            }
        ]
    )
    bundle = _l2_bundle(
        site_facility_options=pd.DataFrame([{"site_id": "DC_A", "inclusion_type": "CONSIDER"}]),
        assets_constraints=frame,
    )
    base = compile_no_model_input(bundle, config)
    with pytest.raises(ValueError, match="无法映射到 NO 期间标签"):
        attach_no_l2(base, bundle)

    attached = attach_no_l2(base, bundle, period_id_map={"M02": "P2"})
    constraint = attached.assets_constraints[0]
    assert (constraint.period_from, constraint.period_to) == ("P2", "P2")


def test_attach_no_l2_rejects_bad_capacity_tiers() -> None:
    config = _config()
    options = pd.DataFrame([{"site_id": "DC_A", "inclusion_type": "CONSIDER"}])

    unknown_site = _l2_bundle(
        site_facility_options=options,
        facility_capacity_tiers=pd.DataFrame(
            [{"site_id": "SUP_1", "tier_name": "S", "capacity_pallets": 10.0}]
        ),
    )
    with pytest.raises(ValueError, match="未登记选址属性的站点"):
        attach_no_l2(compile_no_model_input(unknown_site, config), unknown_site)

    non_positive = _l2_bundle(
        site_facility_options=options,
        facility_capacity_tiers=pd.DataFrame(
            [{"site_id": "DC_A", "tier_name": "S", "capacity_pallets": 0.0}]
        ),
    )
    with pytest.raises(ValueError, match="必须为正数"):
        attach_no_l2(compile_no_model_input(non_positive, config), non_positive)

    duplicated = _l2_bundle(
        site_facility_options=options,
        facility_capacity_tiers=pd.DataFrame(
            [
                {"site_id": "DC_A", "tier_name": "S", "capacity_pallets": 10.0},
                {"site_id": "DC_A", "tier_name": "S", "capacity_pallets": 20.0},
            ]
        ),
    )
    with pytest.raises(ValueError, match="重复的站点×档位"):
        attach_no_l2(compile_no_model_input(duplicated, config), duplicated)


def test_attach_no_l2_registers_unreferenced_candidate_site_as_transit_node() -> None:
    """候选站点没有可达车道时仍登记开闭变量，并以告警显式披露。"""
    config = _config()
    bundle = _bundle()
    bundle["sites"] = pd.concat(
        [
            bundle["sites"],
            pd.DataFrame([{"site_id": "DC_IDLE", "site_name": "闲置候选", "site_type": "DC"}]),
        ],
        ignore_index=True,
    )
    bundle["site_facility_options"] = pd.DataFrame(
        [{"site_id": "DC_IDLE", "inclusion_type": "CONSIDER", "initially_open": False}]
    )
    attached = attach_no_l2(compile_no_model_input(bundle, config), bundle)

    node = next(item for item in attached.nodes if item.site_id == "DC_IDLE")
    assert node.role == TRANSIT_ROLE
    assert any("DC_IDLE" in line for line in attached.warnings)
    assert any("选址" in line for line in attached.assumptions)


def test_attach_no_l2_fills_sku_specs_when_l1_is_not_attached() -> None:
    config = _config()
    bundle = _bundle(with_l2=True)
    base = compile_no_model_input(bundle, config)
    assert base.sku_specs == ()
    attached = attach_no_l2(base, bundle)
    assert [spec.sku_id for spec in attached.sku_specs] == ["SKU_A"]
    assert attached.sku_specs[0].units_per_pallet == pytest.approx(20.0)


# ---------------------------------------------------------------- GFA 衔接


def _gfa_result() -> dict[str, Any]:
    return {
        "facilities": [
            {
                "facility_id": "DC_A",
                "label_zh": "现有总仓",
                "source_type": "EXISTING_DC",
                "is_existing": True,
                "latitude": 31.2,
                "longitude": 121.5,
            },
            {
                "facility_id": "GFA_OPT_1",
                "label_zh": "候选中心一",
                "source_type": "WEISZFELD",
                "is_existing": False,
                "latitude": 30.5,
                "longitude": 114.3,
            },
        ]
    }


def test_gfa_result_converts_to_consider_candidates() -> None:
    inputs = gfa_result_to_no_l2_inputs(_gfa_result(), initial_cost=1000.0, other_cost_per_day=5.0)

    assert list(inputs.sites["site_id"]) == ["GFA_OPT_1"]
    assert list(inputs.sites.columns) == [
        "site_id",
        "site_name",
        "site_type",
        "latitude",
        "longitude",
    ]
    assert inputs.sites["site_type"].tolist() == ["DC"]

    options = inputs.facility_options.set_index("site_id")
    assert options.loc["DC_A", "inclusion_type"] == CONSIDER_FACILITY
    assert bool(options.loc["DC_A", "initially_open"]) is True
    assert bool(options.loc["GFA_OPT_1", "initially_open"]) is False
    assert options.loc["GFA_OPT_1", "initial_cost"] == pytest.approx(1000.0)
    assert options.loc["GFA_OPT_1", "other_cost_per_day"] == pytest.approx(5.0)
    assert any("新增候选站点 1 个" in note for note in inputs.notes)


def test_gfa_inputs_merge_into_bundle_without_overwriting_existing_rows() -> None:
    inputs = gfa_result_to_no_l2_inputs(_gfa_result())
    bundle = _bundle(with_l2=True)
    merged = apply_gfa_inputs_to_bundle(bundle, inputs)

    assert set(merged["sites"]["site_id"]) == {"SUP_1", "DC_A", "CUST_1", "GFA_OPT_1"}
    options = merged["site_facility_options"].set_index("site_id")
    # 既有 DC_A 的选址属性不被覆盖（保持用户已登记口径）
    assert len(merged["site_facility_options"]) == 2
    assert options.loc["DC_A", "inclusion_type"] == "CONSIDER"
    assert options.loc["GFA_OPT_1", "inclusion_type"] == CONSIDER_FACILITY
    # 原 bundle 不被就地修改
    assert len(bundle["sites"]) == 3


def test_gfa_bridge_rejects_illegal_arguments() -> None:
    with pytest.raises(ValueError, match="new_inclusion_type 非法"):
        gfa_result_to_no_l2_inputs(_gfa_result(), new_inclusion_type="MAYBE")
    with pytest.raises(ValueError, match="initial_cost 不能为负数"):
        gfa_result_to_no_l2_inputs(_gfa_result(), initial_cost=-1.0)
    with pytest.raises(ValueError, match="缺少 facilities"):
        gfa_result_to_no_l2_inputs({"summary": {}})
    with pytest.raises(ValueError, match="缺少 facility_id"):
        gfa_result_to_no_l2_inputs({"facilities": [{"label_zh": "无编号"}]})


def test_gfa_candidates_can_drive_no_l2_run() -> None:
    """GFA 候选并入案例后可直接跑 NO-L2：新增候选按 Consider 参与开闭决策。"""
    config = _config()
    inputs = gfa_result_to_no_l2_inputs(_gfa_result(), initial_cost=5000.0)
    bundle = apply_gfa_inputs_to_bundle(_bundle(with_l2=True), inputs)
    bundle["transport_lanes"] = pd.concat(
        [
            bundle["transport_lanes"],
            pd.DataFrame([_lane("L_OPT_OUT", "GFA_OPT_1", "CUST_1")]),
        ],
        ignore_index=True,
    )
    attached = attach_no_l2(compile_no_model_input(bundle, config), bundle)

    assert {item.site_id for item in attached.facilities} == {"DC_A", "GFA_OPT_1"}
    assert len(attached.arcs) == 3
