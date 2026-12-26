"""4.2-3：商业假设台账真实驱动求解的正面闭环端到端。

覆盖「台账 → overlay / config → NO L3 求解 → 真实关站 → DES 压测 → AOP 缺口评估」全链路：

1. 台账真实驱动 ``/batches``：需求乘子 + 候选站点 ``EXCLUDE`` + ``MAX_PROFIT`` + 收入 + ``WACC``
   改变目标值，并在 ``result.json`` 留下 ``assumption_set_id`` / ``assumption_version_hash`` /
   ``applied_assumptions``；未传 ``assumption_set_id`` 时与既有行为完全一致（不产生任何 assumption 键）；
2. 真实关站：NO→DES 显式 overlay 的 ``excluded_site_ids`` 包含台账关停站点（绝不静默保留为可用）；
3. 一键 DES 压测（OTIF P10/P50/P90 + TTR）与 job → ``PlanFinancials`` → ``evaluate_financial_gap``
   的有状态正式缺口评估（经营缺口绝不改写 ``kpi_publishable``）。

夹具说明：

* 真实案例 ``cases/benchmarks/bm_t2_multi_route_failover`` 的**临时副本**（``cases/`` 只读目录本身
  不被改动）；为使「强制关站」在数学上可行，临时副本去掉拟关停站点 ``PLT_NORTH`` 的期初库存行
  （引擎口径：已关闭站点禁止期末持货，期初库存非 0 时强制关站必然不可行）；
* L3 所需的 ``site_facility_options`` / ``no_revenue_rates`` / ``production_shift_tiers`` 一律走既有
  强校验写库入口（存在 ``ERROR`` 即不写库）；工程库为临时库，**绝不指向** ``output/project.sqlite``。
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from engine.run_gate import confirm_scenario_inputs
from engine.storage.repository import (
    update_no_scenario_table_in_db,
    update_production_shift_tiers_in_db,
)
from web.api.bootstrap import sync_workspace_to_db
from web.api.config import AppConfig
from web.api.main import create_app

ROOT = Path(__file__).resolve().parents[1]
CASE_SOURCE = ROOT / "cases" / "benchmarks" / "bm_t2_multi_route_failover"
HEADLESS_PREFIX = "/api/v1/headless"
TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"}
ASSUMPTION_SET_ID = "AS-423"
CLOSED_SITE_ID = "PLT_NORTH"
DES_CONFIG = {"enable_disruptions": False, "record_traces": False}
NO_CONFIG = {"period_days": 30, "num_periods": 3, "time_limit_seconds": 60.0}


@dataclass
class _Run:
    """已跑完基线 / 台账驱动两次 L3 批跑的应用上下文。"""

    client: TestClient
    cfg: AppConfig
    project_id: str
    scenario_id: str
    baseline_job_id: str
    baseline_result: dict[str, Any]
    driven_job_id: str
    driven_result: dict[str, Any]
    version_hash: str


def _wait_job_terminal(client: TestClient, job_id: str, *, timeout: float = 600.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()["job"]
        if str(last["status"]) in TERMINAL_STATUSES:
            return last
        time.sleep(0.5)
    raise AssertionError(f"任务未在 {timeout}s 内进入终态：{last}")


def _batch(client: TestClient, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    created = client.post(f"{HEADLESS_PREFIX}/batches", json=body)
    assert created.status_code == 202, created.text
    job_id = str(created.json()["jobs"][0])
    job = _wait_job_terminal(client, job_id)
    assert job["status"] == "SUCCEEDED", job
    result = client.get(f"{HEADLESS_PREFIX}/jobs/{job_id}/result").json()["result"]
    return job_id, result


def _ledger_payload(project_id: str, scenario_id: str) -> dict[str, Any]:
    """4.2-3 全类型台账：需求增减 + 候选站点取舍 + WACC / 目标模式 + AOP 目标。"""
    return {
        "assumption_set": {
            "project_id": project_id,
            "scenario_id": scenario_id,
            "assumption_set_id": ASSUMPTION_SET_ID,
            "name": "4.2-3 L3 正面闭环假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": ASSUMPTION_SET_ID,
                "assumption_type": "DEMAND_CHANGE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.1,
            }
        ],
        "site_states": [
            {
                "assumption_set_id": ASSUMPTION_SET_ID,
                "site_id": CLOSED_SITE_ID,
                "inclusion_type": "EXCLUDE",
            }
        ],
        "run_params": [
            {
                "assumption_set_id": ASSUMPTION_SET_ID,
                "wacc_annual_rate": 0.08,
                "objective_mode": "MAX_PROFIT",
            }
        ],
        "aop_targets": [
            {
                "assumption_set_id": ASSUMPTION_SET_ID,
                "metric": "revenue_cny",
                "target_value": 100000.0,
            }
        ],
    }


@pytest.fixture(scope="module")
def ledger_run(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """临时案例副本 + 临时工程库 + 基线 / 台账驱动两次真实 L3 批跑。"""
    tmp_path = tmp_path_factory.mktemp("assumption_drive")
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    case_dir = cases_dir / CASE_SOURCE.name
    shutil.copytree(CASE_SOURCE, case_dir)

    # 夹具准备：去掉拟关停站点的期初库存行（否则强制关站在引擎口径下必然不可行）
    inventory_csv = case_dir / "base" / "inventory_policies.csv"
    lines = inventory_csv.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if not line.startswith(f"{CLOSED_SITE_ID},")]
    inventory_csv.write_text("\n".join(kept) + "\n", encoding="utf-8")

    cfg = AppConfig(
        root_dir=ROOT,
        project_db=tmp_path / "project.sqlite",
        cases_dir=cases_dir,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist",
        auto_bootstrap=True,
        routing_cache_db=tmp_path / "routing_cache.sqlite",
        headless_state_db=tmp_path / "headless_state.sqlite",
        headless_max_concurrency=2,
        headless_enabled=True,
    )
    app = create_app(cfg)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        synced = sync_workspace_to_db(cfg)
        assert synced["synced_projects"], "临时案例未导入工程库"
        project = synced["synced_projects"][0]
        project_id = str(project["project_id"])
        scenario_id = str(project["scenarios"][0])

        written = update_no_scenario_table_in_db(
            cfg.project_db,
            project_id,
            scenario_id,
            "site_facility_options",
            [
                {
                    "site_id": site_id,
                    "inclusion_type": "CONSIDER",
                    "initially_open": True,
                    "initial_cost": 0.0,
                    "closing_cost": 0.0,
                    "other_cost_per_day": 0.0,
                }
                for site_id in ("PLT_EAST", "PLT_NORTH")
            ],
        )
        assert written["valid"] and written["saved"], written["errors"]

        revenue = update_no_scenario_table_in_db(
            cfg.project_db,
            project_id,
            scenario_id,
            "no_revenue_rates",
            [
                {"rate_id": "REV_FG_A", "sku_id": "FG_A", "selling_price": 260.0},
                {"rate_id": "REV_FG_B", "sku_id": "FG_B", "selling_price": 300.0},
            ],
        )
        assert revenue["valid"] and revenue["saved"], revenue["errors"]

        line_ids = [
            row.split(",")[0].strip()
            for row in (case_dir / "base" / "production_lines.csv")
            .read_text(encoding="utf-8")
            .splitlines()[1:]
            if row.strip()
        ]
        tiers = update_production_shift_tiers_in_db(
            cfg.project_db,
            project_id,
            scenario_id,
            [
                {
                    "line_id": line_id,
                    "base_shifts": 1,
                    "max_shifts": 3,
                    "hours_per_shift_month": 160.0,
                    "calibrated_effective_cap_ratio": 1.0,
                    "extra_shift_fixed_cost_cny_per_month": 1000.0,
                    "max_overtime_hours_per_month": 40.0,
                    "overtime_cost_cny_per_hour": 50.0,
                    "subcontract_allowed": True,
                    "subcontract_max_units_per_month": 0.0,
                    "subcontract_premium_cny_per_unit": 0.0,
                }
                for line_id in line_ids
            ],
        )
        assert tiers["valid"] and tiers["saved"], tiers["errors"]

        decision = confirm_scenario_inputs(cfg.project_db, project_id, scenario_id)
        assert decision.passed, f"夹具输入版本确认失败：{decision.to_dict()}"

        scope = {"project_id": project_id, "scenario_id": scenario_id}
        base_body = {**scope, "level": "L3", "config": NO_CONFIG, "include_paths": False}

        baseline_job_id, baseline_result = _batch(
            client, {**base_body, "variants": [{"variant_id": "baseline"}]}
        )

        ledger = _ledger_payload(project_id, scenario_id)
        put = client.put(f"{HEADLESS_PREFIX}/assumptions/{ASSUMPTION_SET_ID}", json={**ledger, **scope})
        assert put.status_code == 200, put.text
        assert put.json()["saved"]["site_states"] == 1
        assert put.json()["saved"]["run_params"] == 1

        # 未确认的假设集不得驱动正式批跑（零绕过）
        blocked = client.post(
            f"{HEADLESS_PREFIX}/batches",
            json={
                **base_body,
                "variants": [{"variant_id": "driven"}],
                "assumption_set_id": ASSUMPTION_SET_ID,
            },
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["detail"]["reason_code"] == "NOT_CONFIRMED"

        confirm = client.post(f"{HEADLESS_PREFIX}/assumptions/{ASSUMPTION_SET_ID}/confirm", json=scope)
        assert confirm.status_code == 200, confirm.text
        version_hash = str(confirm.json()["gate"]["version_hash"])

        driven_job_id, driven_result = _batch(
            client,
            {
                **base_body,
                "variants": [{"variant_id": "driven"}],
                "assumption_set_id": ASSUMPTION_SET_ID,
            },
        )

        yield _Run(
            client=client,
            cfg=cfg,
            project_id=project_id,
            scenario_id=scenario_id,
            baseline_job_id=baseline_job_id,
            baseline_result=baseline_result,
            driven_job_id=driven_job_id,
            driven_result=driven_result,
            version_hash=version_hash,
        )


def test_ledger_drives_l3_with_real_closure_and_version_hash_trail(ledger_run: _Run) -> None:
    """台账真实改变 L3 求解输入与目标值，并在 ``result.json`` 留下版本哈希与逐条留痕。"""
    baseline = ledger_run.baseline_result
    driven = ledger_run.driven_result

    # 未传 assumption_set_id → 与既有行为完全一致（不产生任何 assumption 键）
    assert "assumption_set_id" not in baseline
    assert "applied_assumptions" not in baseline
    assert baseline["solve_status"] == "OPTIMAL"

    assert driven["solve_status"] == "OPTIMAL"
    assert driven["assumption_set_id"] == ASSUMPTION_SET_ID
    assert driven["assumption_version_hash"] == ledger_run.version_hash
    assert driven["assumption_set_confirmed"] is True
    assert driven["assumption_merge_conflicts"] == []

    applied = {item["field"]: item for item in driven["applied_assumptions"]}
    assert applied["demand_multiplier"]["value"] == 1.1
    assert applied["candidate_site_states"]["value"] == "EXCLUDE"
    assert applied["objective_mode"]["value"] == "MAX_PROFIT"
    assert applied["wacc_annual_rate"]["value"] == 0.08
    assert driven["variant"]["candidate_site_states"] == {CLOSED_SITE_ID: "EXCLUDE"}
    assert driven["variant"]["demand_multiplier"] == 1.1

    # 台账真实改变目标值：MAX_PROFIT 口径下收入进入目标，营运资金表随 WACC 产出
    assert driven["objective_total"] != baseline["objective_total"]
    cost_breakdown = driven["summary"]["cost_breakdown"]
    assert "收入" in cost_breakdown
    assert "working_capital" in driven["summary"]["tables"]

    # 真实关站：NO→DES 显式 overlay 剔除台账关停站点（绝不静默保留为可用）
    dry = ledger_run.client.post(
        f"{HEADLESS_PREFIX}/des/from-no",
        json={"no_job_id": ledger_run.driven_job_id, "dry_run": True},
    )
    assert dry.status_code == 200, dry.text
    body = dry.json()
    overlay = body["overlay"]
    assert overlay["excluded_site_ids"] == [CLOSED_SITE_ID]
    assert CLOSED_SITE_ID not in overlay["included_site_ids"]
    assert body["validation"]["sites_excluded"] == [CLOSED_SITE_ID]
    assert body["validation"]["checks"] == {
        "lane_registered": True,
        "demand_reachable": True,
        "site_connectivity": True,
    }

    # 基线方案不做关站：同一桥接口径下显式标注「无剔除」
    baseline_dry = ledger_run.client.post(
        f"{HEADLESS_PREFIX}/des/from-no",
        json={"no_job_id": ledger_run.baseline_job_id, "dry_run": True},
    )
    assert baseline_dry.status_code == 200, baseline_dry.text
    assert baseline_dry.json()["overlay"]["excluded_site_ids"] == []


def test_ledger_driven_plan_flows_into_des_stress_and_gap_evaluation(ledger_run: _Run) -> None:
    """台账驱动方案 → 一键 DES 压测 → job 结果转 AOP 缺口评估（经营缺口不改写 KPI 门禁）。"""
    stressed = ledger_run.client.post(
        f"{HEADLESS_PREFIX}/des/from-no",
        json={
            "no_job_id": ledger_run.driven_job_id,
            "replications": 2,
            "seed": 42,
            "des_config": DES_CONFIG,
            "sync": True,
        },
    )
    assert stressed.status_code == 200, stressed.text
    body = stressed.json()
    assert body["job"]["status"] == "SUCCEEDED", body["job"]
    des_job_id = str(body["job"]["job_id"])
    summary = body["result"]["summary"]
    assert set(summary["otif_band"]) == {"mean", "p10", "p50", "p90"}
    assert summary["des_overlay"]["source"]["no_job_id"] == ledger_run.driven_job_id
    assert summary["des_overlay"]["validation"]["sites_excluded"] == [CLOSED_SITE_ID]

    scope = {"project_id": ledger_run.project_id, "scenario_id": ledger_run.scenario_id}
    gap = ledger_run.client.post(
        f"{HEADLESS_PREFIX}/assumptions/{ASSUMPTION_SET_ID}/evaluate-gap-from-jobs",
        json={**scope, "plans": [{"no_job_id": ledger_run.driven_job_id, "des_job_id": des_job_id}]},
    )
    assert gap.status_code == 200, gap.text
    gap_body = gap.json()
    assert gap_body["assumption_set_confirmed"] is True
    assert gap_body["version_hash"] == ledger_run.version_hash
    assert gap_body["plan_sources"][0]["no_job_id"] == ledger_run.driven_job_id
    assert gap_body["plan_sources"][0]["des_job_id"] == des_job_id

    plan = gap_body["plans"][0]
    assert plan["otif_p50"] is not None
    assert plan["ttr_p90_days"] is not None
    assert plan["revenue_cny"] is not None

    card = gap_body["cards"][0]
    # 经营缺口绝不改写 KPI 门禁
    assert card["kpi_publishable"] is True
    assert card["gap_publishable"] is True
    assert json.dumps(card, ensure_ascii=False)
