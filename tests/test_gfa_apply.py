"""Phase 4 / 4.2-1：GFA → NO 一键入口（候选站点 + 选址属性）单测。

离线口径：GFA 统一走 ``routing_mode="haversine"``（不依赖 GraphHopper / OSRM），
与真实路网实测（见 ``docs/evidence/phase4/4.2-1-gfa-apply/``）互不干扰。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi import HTTPException

from engine.no.gfa_apply import (
    TIMEZONE_SOURCE_EXPLICIT,
    TIMEZONE_SOURCE_INHERITED,
    TIMEZONE_SOURCE_MISSING,
    build_gfa_apply_plan,
)
from engine.storage.repository import load_bundle_from_db, load_no_scenario_table
from tests.headless_support import make_case_copy, prepare_project

SITES = pd.DataFrame(
    [
        {
            "site_id": "DC_EXIST",
            "site_name": "现状仓",
            "site_type": "DC",
            "latitude": 31.20,
            "longitude": 121.40,
            "timezone": "Asia/Shanghai",
        },
        {
            "site_id": "CUST_A",
            "site_name": "客户A",
            "site_type": "CUSTOMER",
            "latitude": 31.30,
            "longitude": 121.50,
            "timezone": "Asia/Shanghai",
        },
        {
            "site_id": "CUST_B",
            "site_name": "客户B",
            "site_type": "CUSTOMER",
            "latitude": 31.60,
            "longitude": 121.90,
            "timezone": "Asia/Shanghai",
        },
    ]
)

LANES = pd.DataFrame(
    [
        {"lane_id": "L1", "origin_site_id": "DC_EXIST", "dest_site_id": "CUST_A"},
    ]
)

GFA_RESULT: dict[str, Any] = {
    "facilities": [
        {
            "facility_id": "DC_EXIST",
            "label_zh": "现状仓（现状仓）",
            "is_existing": True,
            "latitude": 31.20,
            "longitude": 121.40,
        },
        {
            "facility_id": "GFA_OPT_1",
            "label_zh": "上海重心仓 #1",
            "is_existing": False,
            "latitude": 31.35,
            "longitude": 121.55,
        },
    ],
    "assignments": [
        {
            "facility_id": "GFA_OPT_1",
            "customer_id": "CUST_A",
            "distance_km": 12.5,
            "transit_hours": 0.4,
            "annual_tons": 100.0,
        },
        {
            "facility_id": "GFA_OPT_1",
            "customer_id": "CUST_B",
            "distance_km": 30.0,
            "transit_hours": 0.9,
            "annual_tons": 50.0,
        },
        {
            "facility_id": "DC_EXIST",
            "customer_id": "CUST_A",
            "distance_km": 8.0,
            "transit_hours": 0.3,
            "annual_tons": 20.0,
        },
    ],
}


def _plan(**kwargs: Any):
    tables = {
        "sites": SITES.copy(),
        "site_facility_options": pd.DataFrame(),
        "transport_lanes": LANES.copy(),
    }
    if "options" in kwargs:
        tables["site_facility_options"] = kwargs.pop("options")
    if "sites" in kwargs:
        tables["sites"] = kwargs.pop("sites")
    return build_gfa_apply_plan(tables, GFA_RESULT, **kwargs)


def test_plan_only_contains_new_candidates_as_consider() -> None:
    plan = _plan()
    assert plan.new_site_ids == ("GFA_OPT_1",)
    assert plan.new_sites.iloc[0]["site_type"] == "DC"
    options = plan.new_facility_options
    assert list(options["site_id"]) == ["GFA_OPT_1"]
    assert options.iloc[0]["inclusion_type"] == "CONSIDER"
    assert bool(options.iloc[0]["initially_open"]) is False
    # 现状仓一律不进入写入集合
    assert "DC_EXIST" not in set(plan.new_facility_options["site_id"])


def test_plan_reports_missing_lanes_and_never_generates_them() -> None:
    plan = _plan()
    assert plan.lanes_complete is False
    pairs = {(row["origin_site_id"], row["dest_site_id"]) for row in plan.missing_lanes}
    assert pairs == {("GFA_OPT_1", "CUST_A"), ("GFA_OPT_1", "CUST_B")}
    # 现状仓的分配不进入待补清单
    assert ("DC_EXIST", "CUST_A") not in pairs
    reference = next(row for row in plan.missing_lanes if row["dest_site_id"] == "CUST_A")
    assert reference["reference_distance_km"] == 12.5
    assert "rate_per_kg_cny" in reference["fields_to_register"]
    # 计划里只有两张表，绝不含车道行
    assert set(plan.sites_rows[0]) >= {"site_id", "timezone"}
    assert "lane_id" not in set(plan.facility_option_rows[0])


def test_plan_never_overwrites_registered_rows() -> None:
    registered_options = pd.DataFrame(
        [
            {
                "site_id": "GFA_OPT_1",
                "inclusion_type": "INCLUDE",
                "initially_open": True,
                "initial_cost": 1.0,
                "closing_cost": 2.0,
                "other_cost_per_day": 3.0,
            }
        ]
    )
    sites = pd.concat(
        [
            SITES,
            pd.DataFrame(
                [
                    {
                        "site_id": "GFA_OPT_1",
                        "site_name": "人工登记候选仓",
                        "site_type": "DC",
                        "latitude": 31.35,
                        "longitude": 121.55,
                        "timezone": "Asia/Shanghai",
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    plan = _plan(sites=sites, options=registered_options)
    assert plan.skipped_site_ids == ("GFA_OPT_1",)
    assert plan.skipped_facility_option_site_ids == ("GFA_OPT_1",)
    # 合并结果保留人工登记口径，不被 GFA 覆盖
    option_row = next(row for row in plan.facility_option_rows if row["site_id"] == "GFA_OPT_1")
    assert option_row["inclusion_type"] == "INCLUDE"
    assert bool(option_row["initially_open"]) is True
    site_row = next(row for row in plan.sites_rows if row["site_id"] == "GFA_OPT_1")
    assert site_row["site_name"] == "人工登记候选仓"


def test_timezone_explicit_inherited_and_missing() -> None:
    explicit = _plan(site_timezone="Europe/Berlin")
    assert explicit.timezone_sources["GFA_OPT_1"] == TIMEZONE_SOURCE_EXPLICIT
    assert explicit.new_sites.iloc[0]["timezone"] == "Europe/Berlin"

    inherited = _plan()
    assert inherited.timezone_sources["GFA_OPT_1"] == TIMEZONE_SOURCE_INHERITED
    assert inherited.new_sites.iloc[0]["timezone"] == "Asia/Shanghai"
    assert inherited.timezone_missing_site_ids == ()

    no_tz_sites = SITES.drop(columns=["timezone"])
    missing = _plan(sites=no_tz_sites)
    assert missing.timezone_sources["GFA_OPT_1"] == TIMEZONE_SOURCE_MISSING
    assert missing.timezone_missing_site_ids == ("GFA_OPT_1",)


def test_mcp_exposes_no_write_tool() -> None:
    from engine.headless.mcp_server import TOOL_NAMES, assert_read_only_tools

    assert_read_only_tools()
    assert not any("gfa" in name or "apply" in name for name in TOOL_NAMES)


# ---------------------------------------------------------------------------
# 有状态落库（临时工程库；绝不指向 output/project.sqlite）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Any:
    base = tmp_path_factory.mktemp("gfa_apply")
    case_dir = make_case_copy(base / "case_src")
    cfg, project_id, scenario_id = prepare_project(case_dir, base)
    return cfg, project_id, scenario_id


def _apply(cfg: Any, project_id: str, scenario_id: str, **payload: Any) -> dict[str, Any]:
    from web.api.routers.headless import gfa_apply_body

    body = {"gfa": {"k_facilities": 1, "routing_mode": "haversine"}, **payload}
    return gfa_apply_body(cfg, body, project_id=project_id, scenario_id=scenario_id)


def test_dry_run_writes_nothing(project: Any) -> None:
    cfg, project_id, scenario_id = project
    sites_before = load_bundle_from_db(cfg.project_db, project_id, scenario_id).sites
    lanes_before = load_bundle_from_db(cfg.project_db, project_id, scenario_id).transport_lanes

    body = _apply(cfg, project_id, scenario_id, dry_run=True)
    assert body["applied"] is False
    assert body["dry_run"] is True
    assert body["writes"] == {}
    assert body["plan"]["new_site_count"] >= 1

    sites_after = load_bundle_from_db(cfg.project_db, project_id, scenario_id).sites
    lanes_after = load_bundle_from_db(cfg.project_db, project_id, scenario_id).transport_lanes
    assert list(sites_after["site_id"]) == list(sites_before["site_id"])
    assert lanes_after.equals(lanes_before)


def test_apply_writes_candidates_and_requires_reconfirm(project: Any) -> None:
    cfg, project_id, scenario_id = project
    before = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    existing_site_ids = set(before.sites["site_id"].astype(str))
    lanes_before = before.transport_lanes.copy()

    body = _apply(cfg, project_id, scenario_id, dry_run=False)
    assert body["applied"] is True
    new_ids = {str(row["site_id"]) for row in body["plan"]["new_sites"]}
    assert new_ids and not (new_ids & existing_site_ids)

    after = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    after_ids = set(after.sites["site_id"].astype(str))
    assert new_ids <= after_ids
    assert existing_site_ids <= after_ids  # 既有站点全部保留
    # 既有行内容未被改写（落库会按规范字段模型重新规范化数值类型，故不比较 dtype）
    kept = after.sites[after.sites["site_id"].astype(str).isin(existing_site_ids)]
    pd.testing.assert_frame_equal(
        kept.sort_values("site_id").reset_index(drop=True),
        before.sites.sort_values("site_id").reset_index(drop=True),
        check_dtype=False,
    )

    options = load_no_scenario_table(cfg.project_db, project_id, scenario_id, "site_facility_options")
    option_ids = set(options["site_id"].astype(str))
    assert new_ids <= option_ids
    for _, row in options[options["site_id"].astype(str).isin(new_ids)].iterrows():
        assert row["inclusion_type"] == "CONSIDER"
        assert not bool(row["initially_open"])

    # 绝不生成车道
    assert after.transport_lanes.equals(lanes_before)
    assert body["lane_gap"]["lanes_complete"] is False
    assert body["lane_gap"]["error_code"] == "GFA_LANES_MISSING"
    assert body["lane_gap"]["missing_lane_count"] == len(body["lane_gap"]["missing_lanes"])
    assert body["lane_gap"]["blocking_for_no_run"] is True

    # 落库后输入版本变化 → 必须重新确认
    assert body["requires_reconfirm"] is True
    assert body["run_gate_after"]["reason_code"] == "DATA_CHANGED"


def test_second_apply_blocked_by_run_gate(project: Any) -> None:
    cfg, project_id, scenario_id = project
    with pytest.raises(HTTPException) as exc:
        _apply(cfg, project_id, scenario_id, dry_run=False)
    assert exc.value.status_code == 409


def test_apply_rejects_invalid_gfa_config(project: Any) -> None:
    cfg, project_id, scenario_id = project
    from web.api.routers.headless import gfa_apply_body

    with pytest.raises(HTTPException) as exc:
        gfa_apply_body(
            cfg,
            {"gfa": {"k_facilities": 0}},
            project_id=project_id,
            scenario_id=scenario_id,
        )
    assert exc.value.status_code == 422
    assert exc.value.detail["error"] == "GFA_CONFIG_INVALID"


def test_apply_requires_scope() -> None:
    from web.api.routers.headless import _gfa_scope

    with pytest.raises(HTTPException) as exc:
        _gfa_scope({"project_id": "P1"})
    assert exc.value.status_code == 422
    assert exc.value.detail["error"] == "SCOPE_REQUIRED"


def test_module_has_no_case_hardcoding() -> None:
    src = Path("engine/no/gfa_apply.py").read_text(encoding="utf-8")
    for token in ("SUP_01", "PLT_01", "DC_01", "CUST_01"):
        assert token not in src
