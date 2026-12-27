"""Phase 4 切片 4.2-2 单测：NO → DES 显式桥接（``engine/no/des_bridge.py``）。

覆盖：

* overlay 构建（``operating_sites.status`` 优先 / ``site_state.new_state`` 备选、EXCLUDE 三态、
  跨期开闭不一与口径冲突一律 fail-closed）；
* 按 overlay 过滤站点相关表（车道 / 边 / 产线 / 寻源规则 / 事件）并留痕，需求明细不剔除；
* 编译前校验：车道缺失、需求不可达（BOM 感知）、剔除后孤岛、无站点可用全部 fail-closed；
* 过滤后仍可编译并真实跑 DES（多站点冗余案例关闭单厂后仍连通）；
* NO 结果表装载（主结果 / 解池候选目录 / 缺失与空目录）。

本文件零 DB、零求解器、零案例硬编码（案例只读装载，不写 ``cases/``）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from engine.des.contracts import DesConfig
from engine.des.runner import run_des_experiment
from engine.no.des_bridge import (
    DECISION_CLOSED,
    DECISION_OPEN,
    DES_OVERLAY_VERSION,
    ERR_DES_DEMAND_UNREACHABLE,
    ERR_DES_LANE_MISSING,
    ERR_DES_NETWORK_DISCONNECTED,
    ERR_DES_OVERLAY_EMPTY,
    ERR_NO_RESULT_TABLES_MISSING,
    ERR_NO_SITE_STATE_CONFLICT,
    ERR_NO_SITE_STATE_INVALID,
    ERR_NO_SITE_STATE_MIXED,
    REASON_EXCLUDE_OPTION,
    REASON_NO_STATE_ABSENT,
    REASON_NO_STATE_ALL_CLOSED,
    REASON_NO_STATE_ALL_OPEN,
    DesBridgeError,
    OverlayBundleView,
    apply_des_overlay,
    build_des_overlay,
    load_no_result_tables,
    pool_iteration_dirname,
    prepare_des_with_overlay,
)
from engine.scenario_loader import load_case_scenario

ROOT = Path(__file__).resolve().parents[1]
CASE_SINGLE_CHAIN = ROOT / "cases" / "benchmarks" / "bm_t1_single_chain"
CASE_FAILOVER = ROOT / "cases" / "benchmarks" / "bm_t2_multi_route_failover"


@pytest.fixture(scope="module")
def single_chain() -> object:
    """单链案例（无冗余：关闭任一中间站点必致需求不可达）。"""
    return load_case_scenario(CASE_SINGLE_CHAIN)


@pytest.fixture(scope="module")
def failover() -> object:
    """多站点冗余案例（关闭单个工厂后仍连通，适合正向桥接实测）。"""
    return load_case_scenario(CASE_FAILOVER)


def _site_ids(bundle: object) -> list[str]:
    return [str(value) for value in bundle.sites["site_id"].tolist()]  # type: ignore[attr-defined]


def _states(
    site_ids: list[str],
    closed: set[str],
    *,
    periods: tuple[int, ...] = (1, 2),
    table: str = "operating_sites",
    column: str = "status",
) -> dict[str, pd.DataFrame]:
    rows = [
        {
            "period": period,
            "site_id": site_id,
            column: ("Closed" if site_id in closed else "Open"),
        }
        for period in periods
        for site_id in site_ids
    ]
    return {table: pd.DataFrame(rows)}


def _options(*rows: tuple[str, str]) -> pd.DataFrame:
    return pd.DataFrame([{"site_id": site_id, "inclusion_type": kind} for site_id, kind in rows])


# ---------------------------------------------------------------------------
# 1. overlay 构建
# ---------------------------------------------------------------------------


def test_overlay_without_no_tables_keeps_all_sites_open(single_chain: object) -> None:
    overlay = build_des_overlay(single_chain.sites)  # type: ignore[attr-defined]

    assert overlay.state_source == "none"
    assert overlay.included_site_ids == tuple(_site_ids(single_chain))
    assert overlay.excluded_site_ids == ()
    assert {decision.reason_code for decision in overlay.decisions} == {REASON_NO_STATE_ABSENT}
    assert any("常开" in note for note in overlay.notes)


def test_overlay_reads_operating_sites_status(single_chain: object) -> None:
    site_ids = _site_ids(single_chain)
    tables = _states(site_ids, {"DC_01"})

    overlay = build_des_overlay(single_chain.sites, no_result_tables=tables, iteration=1)  # type: ignore[attr-defined]

    assert overlay.state_source == "operating_sites"
    assert overlay.iteration == 1
    assert overlay.excluded_site_ids == ("DC_01",)
    decisions = overlay.decision_map()
    assert decisions["DC_01"].decision == DECISION_CLOSED
    assert decisions["DC_01"].reason_code == REASON_NO_STATE_ALL_CLOSED
    assert decisions["DC_01"].states == (("1", "Closed"), ("2", "Closed"))
    assert decisions["PLT_01"].decision == DECISION_OPEN
    assert decisions["PLT_01"].reason_code == REASON_NO_STATE_ALL_OPEN


def test_overlay_falls_back_to_site_state_new_state(single_chain: object) -> None:
    site_ids = _site_ids(single_chain)
    tables = _states(site_ids, {"PLT_01"}, table="site_state", column="new_state")

    overlay = build_des_overlay(single_chain.sites, no_result_tables=tables)  # type: ignore[attr-defined]

    assert overlay.state_source == "site_state"
    assert overlay.excluded_site_ids == ("PLT_01",)


def test_overlay_rejects_unknown_state_value(single_chain: object) -> None:
    site_ids = _site_ids(single_chain)
    rows = [{"period": 1, "site_id": site_id, "status": "Open"} for site_id in site_ids]
    rows[0]["status"] = "MAYBE"

    with pytest.raises(DesBridgeError) as excinfo:
        build_des_overlay(single_chain.sites, no_result_tables={"operating_sites": pd.DataFrame(rows)})  # type: ignore[attr-defined]

    assert excinfo.value.error_code == ERR_NO_SITE_STATE_INVALID
    assert excinfo.value.detail["value"] == "MAYBE"
    assert excinfo.value.to_dict()["error"] == ERR_NO_SITE_STATE_INVALID


def test_overlay_rejects_conflicting_states_in_same_period(single_chain: object) -> None:
    rows = [
        {"period": 1, "site_id": "DC_01", "status": "Open"},
        {"period": 1, "site_id": "DC_01", "status": "Closed"},
    ]

    with pytest.raises(DesBridgeError) as excinfo:
        build_des_overlay(single_chain.sites, no_result_tables={"operating_sites": pd.DataFrame(rows)})  # type: ignore[attr-defined]

    assert excinfo.value.error_code == ERR_NO_SITE_STATE_INVALID


def test_overlay_rejects_mixed_states_across_periods(single_chain: object) -> None:
    site_ids = _site_ids(single_chain)
    rows = [
        {"period": period, "site_id": site_id, "status": "Open"}
        for period in (1, 2)
        for site_id in site_ids
    ]
    rows[0]["status"] = "Closed"  # 站点在第 1 期关、第 2 期开

    with pytest.raises(DesBridgeError) as excinfo:
        build_des_overlay(single_chain.sites, no_result_tables={"operating_sites": pd.DataFrame(rows)})  # type: ignore[attr-defined]

    assert excinfo.value.error_code == ERR_NO_SITE_STATE_MIXED
    assert excinfo.value.detail["site_id"] == site_ids[0]


def test_overlay_closes_exclude_sites_without_no_tables(single_chain: object) -> None:
    overlay = build_des_overlay(
        single_chain.sites,  # type: ignore[attr-defined]
        site_facility_options=_options(("DC_01", "EXCLUDE")),
    )

    assert overlay.excluded_site_ids == ("DC_01",)
    assert overlay.decision_map()["DC_01"].reason_code == REASON_EXCLUDE_OPTION


def test_overlay_conflict_when_exclude_site_is_open_in_no_result(single_chain: object) -> None:
    with pytest.raises(DesBridgeError) as excinfo:
        build_des_overlay(
            single_chain.sites,  # type: ignore[attr-defined]
            site_facility_options=_options(("DC_01", "EXCLUDE")),
            no_result_tables=_states(_site_ids(single_chain), set()),
        )

    assert excinfo.value.error_code == ERR_NO_SITE_STATE_CONFLICT


def test_overlay_conflict_when_include_site_is_closed_in_no_result(single_chain: object) -> None:
    with pytest.raises(DesBridgeError) as excinfo:
        build_des_overlay(
            single_chain.sites,  # type: ignore[attr-defined]
            site_facility_options=_options(("DC_01", "INCLUDE")),
            no_result_tables=_states(_site_ids(single_chain), {"DC_01"}),
        )

    assert excinfo.value.error_code == ERR_NO_SITE_STATE_CONFLICT


def test_overlay_requires_sites_frame() -> None:
    with pytest.raises(DesBridgeError) as excinfo:
        build_des_overlay(pd.DataFrame())

    assert excinfo.value.error_code == ERR_DES_OVERLAY_EMPTY


def test_overlay_as_dict_is_json_serializable(single_chain: object) -> None:
    overlay = build_des_overlay(
        single_chain.sites,  # type: ignore[attr-defined]
        no_result_tables=_states(_site_ids(single_chain), {"DC_01"}),
        iteration=2,
    )

    payload = json.loads(json.dumps(overlay.as_dict(), ensure_ascii=False))

    assert payload["overlay_version"] == DES_OVERLAY_VERSION
    assert payload["iteration"] == 2
    assert payload["excluded_site_ids"] == ["DC_01"]
    assert payload["decisions"][0]["states"]


# ---------------------------------------------------------------------------
# 2. 过滤视图
# ---------------------------------------------------------------------------


def test_apply_overlay_without_exclusion_is_noop(failover: object) -> None:
    overlay = build_des_overlay(failover.sites)  # type: ignore[attr-defined]

    view, trace = apply_des_overlay(failover, overlay)

    assert trace["excluded_site_ids"] == []
    assert trace["dropped"] == {}
    assert view.sites is failover.sites  # type: ignore[attr-defined]


def test_apply_overlay_drops_site_scoped_rows_and_keeps_demand(failover: object) -> None:
    site_ids = _site_ids(failover)
    overlay = build_des_overlay(
        failover.sites,  # type: ignore[attr-defined]
        no_result_tables=_states(site_ids, {"PLT_EAST"}),
    )

    view, trace = apply_des_overlay(failover, overlay)

    assert trace["excluded_site_ids"] == ["PLT_EAST"]
    dropped = trace["dropped_counts"]
    assert dropped["sites"] == 1
    assert dropped["transport_lanes"] >= 1
    assert dropped["distribution_edges"] >= 1
    assert dropped["supply_edges"] >= 1
    assert dropped["production_lines"] >= 1
    assert "PLT_EAST" not in set(view.sites["site_id"].astype(str))
    assert "PLT_EAST" not in set(view.transport_lanes["origin_site_id"].astype(str))
    assert "PLT_EAST" not in set(view.distribution_edges["origin_site_id"].astype(str))
    # 需求明细不剔除：客户站点被剔由可达性校验显式 fail-closed
    assert len(view.demand_orders) == len(failover.demand_orders)  # type: ignore[attr-defined]
    # 事件与寻源规则同样留痕
    assert "events" in dropped
    assert "sourcing_rules" in dropped or trace["trimmed"].get("sourcing_rules")


def test_apply_overlay_trims_sourcing_rule_sources(failover: object) -> None:
    site_ids = _site_ids(failover)
    overlay = build_des_overlay(
        failover.sites,  # type: ignore[attr-defined]
        no_result_tables=_states(site_ids, {"PLT_EAST"}),
    )

    view, _trace = apply_des_overlay(failover, overlay)

    rules = view.sourcing_rules
    assert not rules.empty
    for _, row in rules.iterrows():
        tokens = [token.strip() for token in str(row["source_ids"]).split(";") if token.strip()]
        assert "PLT_EAST" not in tokens
        assert str(row["destination_id"]) != "PLT_EAST"


# ---------------------------------------------------------------------------
# 3. 编译前校验（fail-closed）
# ---------------------------------------------------------------------------


def test_prepare_all_open_compiles_and_validates(single_chain: object) -> None:
    overlay = build_des_overlay(single_chain.sites)  # type: ignore[attr-defined]

    prepared = prepare_des_with_overlay(single_chain, overlay)

    assert prepared.validation["sites_excluded"] == []
    assert prepared.validation["sites_kept"] == _site_ids(single_chain)
    assert prepared.validation["checks"] == {
        "lane_registered": True,
        "demand_reachable": True,
        "site_connectivity": True,
    }
    assert prepared.validation["missing_lanes"] == 0
    assert prepared.validation["unreachable_demands"] == 0
    assert prepared.validation["lanes_in_network"] == prepared.validation["lanes_declared"]


def test_prepare_filters_sites_then_runs_des(failover: object) -> None:
    site_ids = _site_ids(failover)
    overlay = build_des_overlay(
        failover.sites,  # type: ignore[attr-defined]
        no_result_tables=_states(site_ids, {"PLT_EAST"}),
        iteration=1,
    )

    prepared = prepare_des_with_overlay(failover, overlay)
    result = run_des_experiment(
        prepared.view,
        config=DesConfig(n_replications=2),
        run_id="unit-test",
        network=prepared.network,
    )

    assert "PLT_EAST" not in list(prepared.network.site_ids)
    assert len(prepared.network.site_ids) == len(site_ids) - 1
    assert result.n_replications == 2
    assert result.total_cost > 0
    assert prepared.as_dict()["overlay"]["excluded_site_ids"] == ["PLT_EAST"]


def test_prepare_fail_closed_on_unreachable_demand(single_chain: object) -> None:
    overlay = build_des_overlay(
        single_chain.sites,  # type: ignore[attr-defined]
        no_result_tables=_states(_site_ids(single_chain), {"DC_01"}),
    )

    with pytest.raises(DesBridgeError) as excinfo:
        prepare_des_with_overlay(single_chain, overlay)

    error = excinfo.value
    assert error.error_code == ERR_DES_DEMAND_UNREACHABLE
    assert error.detail["unreachable_demands"]
    assert error.detail["unreachable_demands"][0]["reason"] == "NO_SOURCING_PATH"


def test_prepare_fail_closed_on_missing_lane(failover: object) -> None:
    site_ids = _site_ids(failover)
    lanes = failover.transport_lanes  # type: ignore[attr-defined]
    without_lane = lanes[
        ~((lanes["origin_site_id"] == "PLT_NORTH") & (lanes["dest_site_id"] == "DC_EAST"))
    ].reset_index(drop=True)
    view = OverlayBundleView(failover, {"transport_lanes": without_lane})
    overlay = build_des_overlay(
        view.sites,
        no_result_tables=_states(site_ids, {"PLT_EAST"}),
    )

    with pytest.raises(DesBridgeError) as excinfo:
        prepare_des_with_overlay(view, overlay)

    error = excinfo.value
    assert error.error_code == ERR_DES_LANE_MISSING
    assert error.detail["missing_lanes"] == [
        {
            "origin_site_id": "PLT_NORTH",
            "dest_site_id": "DC_EAST",
            "referenced_by": "distribution_edges",
        }
    ]
    assert "绝不自动生成车道" in error.message


def test_prepare_fail_closed_on_isolated_site(single_chain: object) -> None:
    """关闭唯一工厂后供应商失去全部关联（无需求可判不可达时）→ 网络不连通。"""
    view = OverlayBundleView(
        single_chain,
        {
            "demand_orders": single_chain.demand_orders.iloc[0:0].copy(),  # type: ignore[attr-defined]
            "supplier_catalog": single_chain.supplier_catalog.iloc[0:0].copy(),  # type: ignore[attr-defined]
        },
    )
    overlay = build_des_overlay(
        view.sites,
        no_result_tables=_states(_site_ids(single_chain), {"PLT_01"}),
    )

    with pytest.raises(DesBridgeError) as excinfo:
        prepare_des_with_overlay(view, overlay)

    assert excinfo.value.error_code == ERR_DES_NETWORK_DISCONNECTED
    assert excinfo.value.detail["disconnected_sites"]


def test_prepare_fail_closed_when_every_site_is_closed(single_chain: object) -> None:
    site_ids = _site_ids(single_chain)
    overlay = build_des_overlay(
        single_chain.sites,  # type: ignore[attr-defined]
        no_result_tables=_states(site_ids, set(site_ids)),
    )

    with pytest.raises(DesBridgeError) as excinfo:
        prepare_des_with_overlay(single_chain, overlay)

    assert excinfo.value.error_code == ERR_DES_OVERLAY_EMPTY


# ---------------------------------------------------------------------------
# 4. NO 结果表装载
# ---------------------------------------------------------------------------


def test_pool_iteration_dirname_is_zero_padded() -> None:
    assert pool_iteration_dirname(1) == "pool_iter_01"
    assert pool_iteration_dirname(12) == "pool_iter_12"


def test_load_no_result_tables_reads_main_and_pool_dirs(tmp_path: Path) -> None:
    main_dir = tmp_path / "tables"
    main_dir.mkdir()
    (main_dir / "operating_sites.csv").write_text("period,site_id,status\n1,S1,Open\n", encoding="utf-8")
    pool_dir = main_dir / pool_iteration_dirname(2)
    pool_dir.mkdir()
    (pool_dir / "operating_sites.csv").write_text("period,site_id,status\n1,S1,Closed\n", encoding="utf-8")

    main_tables = load_no_result_tables(tmp_path)
    pool_tables = load_no_result_tables(tmp_path, iteration=2)
    first_tables = load_no_result_tables(tmp_path, iteration=1)

    assert main_tables["operating_sites"].iloc[0]["status"] == "Open"
    assert first_tables["operating_sites"].iloc[0]["status"] == "Open"
    assert pool_tables["operating_sites"].iloc[0]["status"] == "Closed"


def test_load_no_result_tables_missing_or_empty_dir_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(DesBridgeError) as missing:
        load_no_result_tables(tmp_path)
    assert missing.value.error_code == ERR_NO_RESULT_TABLES_MISSING

    (tmp_path / "tables").mkdir()
    with pytest.raises(DesBridgeError) as empty:
        load_no_result_tables(tmp_path)
    assert empty.value.error_code == ERR_NO_RESULT_TABLES_MISSING
    assert "为空" in empty.value.message
