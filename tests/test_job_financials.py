"""Phase 4 切片 4.2-2 单测：job 结果 → ``PlanFinancials`` → ``evaluate_financial_gap`` 适配层。

覆盖 ``engine/no/postprocess/job_financials.py``：

* 已解 NO job 快照（主结果 / 解池候选 iteration）与未解 / 类型不符 / 产物缺失的 fail-closed；
* 附带 DES job 必须带 NO→DES 桥接 overlay 来源且 ``no_job_id`` / ``iteration`` 一致；
* 经营缺口绝不改写 ``kpi_publishable``，口径残缺只走 ``gap_publishable`` / ``gap_gate_reason``；
* 方案规格校验（未知字段 / 缺 ``no_job_id`` / 非法 ``iteration`` / DES 与 NO 同源）与审计来源。

本文件零 DB、零求解器：job 产物全部在 ``tmp_path`` 里确定性伪造。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from engine.no.postprocess.financial_gap import (
    METRIC_OTIF,
    AopTarget,
    evaluate_financial_gap,
)
from engine.no.postprocess.job_financials import (
    ERR_DES_JOB_INVALID,
    ERR_DES_JOB_NOT_BRIDGED,
    ERR_DES_JOB_NOT_SUCCEEDED,
    ERR_DES_JOB_PLAN_MISMATCH,
    ERR_NO_JOB_INVALID,
    ERR_NO_JOB_NOT_SOLVED,
    ERR_NO_RESULT_MISSING,
    ERR_PLAN_SPEC_INVALID,
    ERR_POOL_ITERATION_ARTIFACTS_MISSING,
    ERR_POOL_ITERATION_NOT_FOUND,
    GAP_ADAPTER_VERSION,
    JobFinancialsError,
    build_gap_inputs_from_jobs,
    load_des_job_snapshot,
    load_no_job_snapshot,
    plan_financials_from_job,
    plan_financials_payload,
)

NO_JOB_ID = "JOB-NO-1"
DES_JOB_ID = "JOB-DES-1"


def _revenue_frame(revenue: float = 1000.0) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "customer_id": "C1",
                "sku_id": "S1",
                "period": "M1",
                "qty": 10.0,
                "selling_price_cny": revenue / 10.0,
                "unit_cost_cny": 60.0,
                "revenue_cny": revenue,
                "gross_profit_cny": revenue - 600.0,
                "note": "",
            }
        ]
    )


def _working_capital_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "site_id": "DC1",
                "sku_id": "S1",
                "period": "M1",
                "ending_qty": 10.0,
                "unit_value_cny": 60.0,
                "wacc_annual_rate": 0.08,
                "period_days": 30,
                "working_capital_cost_cny": 3.95,
            }
        ]
    )


def _path_detail_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "path_id": 1,
                "transport_cost_cny": 30.0,
                "purchase_cost_cny": 600.0,
                "revenue_cny": 1000.0,
                "profit_cny": 370.0,
            }
        ]
    )


def _write_no_job(
    root: Path,
    *,
    job_id: str = NO_JOB_ID,
    job_type: str = "NO_SOLVE",
    status: str = "SUCCEEDED",
    solve_status: str = "OPTIMAL",
    kpi_publishable: bool | None = True,
    cost_breakdown: dict[str, float] | None = None,
    pool: list[dict[str, Any]] | None = None,
    write_pool_tables: bool = True,
    write_paths: bool = True,
    variant: dict[str, Any] | None = None,
) -> Path:
    job_dir = root / job_id
    tables_dir = job_dir / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)
    _revenue_frame().to_csv(tables_dir / "revenue.csv", index=False, encoding="utf-8")
    _working_capital_frame().to_csv(tables_dir / "working_capital.csv", index=False, encoding="utf-8")
    if write_paths:
        paths_dir = tables_dir / "paths"
        paths_dir.mkdir(exist_ok=True)
        _path_detail_frame().to_csv(paths_dir / "path_detail.csv", index=False, encoding="utf-8")
    pool_entries = (
        pool
        if pool is not None
        else [
            {
                "iteration": 1,
                "status": "OPTIMAL",
                "objective_total": 1000.0,
                "mip_gap": 0.0,
                "cost_breakdown": {"运输": 100.0},
            },
            {
                "iteration": 2,
                "status": "OPTIMAL",
                "objective_total": 1100.0,
                "mip_gap": 0.01,
                "cost_breakdown": {"运输": 150.0},
            },
        ]
    )
    if write_pool_tables:
        for entry in pool_entries:
            iteration = int(entry["iteration"])
            if iteration <= 1:
                continue
            pool_dir = tables_dir / f"pool_iter_{iteration:02d}"
            pool_dir.mkdir(exist_ok=True)
            _revenue_frame().to_csv(pool_dir / "revenue.csv", index=False, encoding="utf-8")
            _working_capital_frame().to_csv(
                pool_dir / "working_capital.csv", index=False, encoding="utf-8"
            )

    result = {
        "job_id": job_id,
        "job_type": job_type,
        "status": status,
        "solve_status": solve_status,
        "kpi_publishable": kpi_publishable,
        "kpi_gate_reason": "" if kpi_publishable else "KPI 门禁未通过",
        "variant": variant,
        "summary": {
            "status": solve_status,
            "cost_breakdown": {"运输": 100.0} if cost_breakdown is None else dict(cost_breakdown),
            "solution_pool": pool_entries,
            "paths_notes": [],
            "variant": variant,
        },
    }
    (job_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False), encoding="utf-8"
    )
    return job_dir


def _write_des_job(
    root: Path,
    *,
    job_id: str = DES_JOB_ID,
    job_type: str = "DES_STRESS",
    status: str = "SUCCEEDED",
    overlay_source: dict[str, Any] | None = None,
) -> Path:
    job_dir = root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "otif_band": {"mean": 0.94, "p10": 0.90, "p50": 0.95, "p90": 0.98},
        "ttr_band": {"mean_days": 6.0, "p50_days": 5.0, "p90_days": 12.0, "max_days": 20.0},
    }
    if overlay_source is not None:
        summary["des_overlay"] = {
            "overlay_version": "4.2-2.1",
            "source": overlay_source,
            "des_overlay": {"excluded_site_ids": []},
            "filter": {},
            "validation": {},
        }
    result = {
        "job_id": job_id,
        "job_type": job_type,
        "status": status,
        "solve_status": "COMPLETED",
        "kpi_publishable": True,
        "kpi_gate_reason": "",
        "summary": summary,
    }
    (job_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False), encoding="utf-8"
    )
    return job_dir


def _resolver(dirs: dict[str, Path]):
    def _resolve(job_id: str) -> tuple[dict[str, Any], Path]:
        if job_id not in dirs:
            raise KeyError(job_id)
        return {"job_id": job_id}, dirs[job_id]

    return _resolve


# ---------------------------------------------------------------------------
# 1. NO job 快照
# ---------------------------------------------------------------------------


def test_main_snapshot_builds_plan_financials(tmp_path: Path) -> None:
    job_dir = _write_no_job(tmp_path)

    snapshot = load_no_job_snapshot(job_dir, job_id=NO_JOB_ID)
    plan = plan_financials_from_job(snapshot, label="基准")

    assert snapshot.solve_status == "OPTIMAL"
    assert snapshot.iteration is None
    assert snapshot.pool_iterations == (1, 2)
    assert snapshot.reconstruction is not None
    assert plan.plan_id == NO_JOB_ID
    assert plan.label == "基准"
    assert plan.revenue_cny == pytest.approx(1000.0)
    # 毛利 = 收入 − 全部网络成本（cost_breakdown 优先于全路径还原）
    assert plan.gross_profit_cny == pytest.approx(900.0)
    assert plan.working_capital_cny == pytest.approx(600.0)
    assert plan.kpi_publishable is True


def test_pool_iteration_snapshot_uses_candidate_tables_and_keeps_kpi_unpublishable(
    tmp_path: Path,
) -> None:
    job_dir = _write_no_job(tmp_path)

    snapshot = load_no_job_snapshot(job_dir, iteration=2, job_id=NO_JOB_ID)
    plan = plan_financials_from_job(snapshot)

    assert snapshot.iteration == 2
    assert snapshot.kpi_publishable is None
    assert "未单独执行 KPI 发布门禁" in snapshot.kpi_gate_reason
    assert snapshot.reconstruction is None
    assert snapshot.cost_breakdown == {"运输": 150.0}
    assert plan.plan_id == f"{NO_JOB_ID}#iter02"
    assert plan.gross_profit_cny == pytest.approx(850.0)
    assert plan.kpi_publishable is None
    assert any("解池 iteration=2" in note for note in plan.notes)


def test_empty_cost_breakdown_falls_back_to_path_reconstruction(tmp_path: Path) -> None:
    job_dir = _write_no_job(tmp_path, cost_breakdown={})

    snapshot = load_no_job_snapshot(job_dir, job_id=NO_JOB_ID)
    plan = plan_financials_from_job(snapshot)

    assert plan.gross_profit_cny == pytest.approx(370.0)
    assert any("全路径还原" in note for note in plan.notes)


def test_iteration_one_equals_main_solution(tmp_path: Path) -> None:
    job_dir = _write_no_job(tmp_path)

    snapshot = load_no_job_snapshot(job_dir, iteration=1, job_id=NO_JOB_ID)
    plan = plan_financials_from_job(snapshot)

    assert snapshot.iteration == 1
    assert plan.plan_id == NO_JOB_ID
    assert plan.gross_profit_cny == pytest.approx(900.0)


def test_pool_iteration_must_exist_in_solution_pool(tmp_path: Path) -> None:
    job_dir = _write_no_job(tmp_path)

    with pytest.raises(JobFinancialsError) as missing:
        load_no_job_snapshot(job_dir, iteration=3, job_id=NO_JOB_ID)
    assert missing.value.error_code == ERR_POOL_ITERATION_NOT_FOUND
    assert missing.value.detail["pool_iterations"] == [1, 2]

    with pytest.raises(JobFinancialsError) as invalid:
        load_no_job_snapshot(job_dir, iteration=0, job_id=NO_JOB_ID)
    assert invalid.value.error_code == ERR_POOL_ITERATION_NOT_FOUND


def test_pool_iteration_artifacts_missing_fails_closed(tmp_path: Path) -> None:
    job_dir = _write_no_job(tmp_path, write_pool_tables=False)

    with pytest.raises(JobFinancialsError) as excinfo:
        load_no_job_snapshot(job_dir, iteration=2, job_id=NO_JOB_ID)

    assert excinfo.value.error_code == ERR_POOL_ITERATION_ARTIFACTS_MISSING
    assert "pool_iter_02" in excinfo.value.detail["tables_dir"]


def test_unsolved_or_foreign_jobs_fail_closed(tmp_path: Path) -> None:
    unsolved = _write_no_job(tmp_path, job_id="JOB-NO-2", status="FAILED", solve_status="INFEASIBLE")
    with pytest.raises(JobFinancialsError) as not_solved:
        load_no_job_snapshot(unsolved, job_id="JOB-NO-2")
    assert not_solved.value.error_code == ERR_NO_JOB_NOT_SOLVED

    foreign = _write_no_job(tmp_path, job_id="JOB-NO-3", job_type="DES_STRESS")
    with pytest.raises(JobFinancialsError) as wrong_type:
        load_no_job_snapshot(foreign, job_id="JOB-NO-3")
    assert wrong_type.value.error_code == ERR_NO_JOB_INVALID

    empty_dir = tmp_path / "JOB-EMPTY"
    empty_dir.mkdir()
    with pytest.raises(JobFinancialsError) as missing:
        load_no_job_snapshot(empty_dir, job_id="JOB-EMPTY")
    assert missing.value.error_code == ERR_NO_RESULT_MISSING


def test_variant_source_is_recorded_in_notes(tmp_path: Path) -> None:
    job_dir = _write_no_job(tmp_path, variant={"variant_id": "v_demand_up"})

    snapshot = load_no_job_snapshot(job_dir, job_id=NO_JOB_ID)
    plan = plan_financials_from_job(snapshot)

    assert snapshot.variant == {"variant_id": "v_demand_up"}
    assert any("批跑策略变体" in note and "v_demand_up" in note for note in plan.notes)


# ---------------------------------------------------------------------------
# 2. 附带 DES job
# ---------------------------------------------------------------------------


def test_bridged_des_job_supplies_otif_and_ttr(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    des_dir = _write_des_job(
        tmp_path, overlay_source={"no_job_id": NO_JOB_ID, "iteration": None}
    )

    no_snapshot = load_no_job_snapshot(no_dir, job_id=NO_JOB_ID)
    des_snapshot = load_des_job_snapshot(des_dir, job_id=DES_JOB_ID)
    plan = plan_financials_from_job(no_snapshot, des_snapshot=des_snapshot)

    assert des_snapshot.overlay_source == {"no_job_id": NO_JOB_ID, "iteration": None}
    assert plan.otif_p10 == pytest.approx(0.90)
    assert plan.otif_p50 == pytest.approx(0.95)
    assert plan.otif_p90 == pytest.approx(0.98)
    assert plan.ttr_p90_days == pytest.approx(12.0)
    assert any("NO→DES 显式 overlay" in note for note in plan.notes)


def test_plain_des_job_is_rejected(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    des_dir = _write_des_job(tmp_path, overlay_source=None)

    no_snapshot = load_no_job_snapshot(no_dir, job_id=NO_JOB_ID)
    des_snapshot = load_des_job_snapshot(des_dir, job_id=DES_JOB_ID)

    with pytest.raises(JobFinancialsError) as excinfo:
        plan_financials_from_job(no_snapshot, des_snapshot=des_snapshot)

    assert excinfo.value.error_code == ERR_DES_JOB_NOT_BRIDGED


def test_des_job_from_another_plan_is_rejected(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    des_dir = _write_des_job(
        tmp_path, overlay_source={"no_job_id": "JOB-NO-OTHER", "iteration": None}
    )

    no_snapshot = load_no_job_snapshot(no_dir, job_id=NO_JOB_ID)
    des_snapshot = load_des_job_snapshot(des_dir, job_id=DES_JOB_ID)

    with pytest.raises(JobFinancialsError) as excinfo:
        plan_financials_from_job(no_snapshot, des_snapshot=des_snapshot)

    assert excinfo.value.error_code == ERR_DES_JOB_PLAN_MISMATCH


def test_des_job_iteration_mismatch_is_rejected(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    des_dir = _write_des_job(tmp_path, overlay_source={"no_job_id": NO_JOB_ID, "iteration": 2})

    no_snapshot = load_no_job_snapshot(no_dir, job_id=NO_JOB_ID)
    des_snapshot = load_des_job_snapshot(des_dir, job_id=DES_JOB_ID)

    with pytest.raises(JobFinancialsError) as excinfo:
        plan_financials_from_job(no_snapshot, des_snapshot=des_snapshot)

    assert excinfo.value.error_code == ERR_DES_JOB_PLAN_MISMATCH


def test_des_job_must_be_succeeded_stress_job(tmp_path: Path) -> None:
    failed = _write_des_job(tmp_path, job_id="JOB-DES-FAILED", status="FAILED")
    with pytest.raises(JobFinancialsError) as not_succeeded:
        load_des_job_snapshot(failed, job_id="JOB-DES-FAILED")
    assert not_succeeded.value.error_code == ERR_DES_JOB_NOT_SUCCEEDED

    wrong_type = _write_des_job(tmp_path, job_id="JOB-DES-NO", job_type="NO_SOLVE")
    with pytest.raises(JobFinancialsError) as invalid:
        load_des_job_snapshot(wrong_type, job_id="JOB-DES-NO")
    assert invalid.value.error_code == ERR_DES_JOB_INVALID


# ---------------------------------------------------------------------------
# 3. 编排入口与缺口评估
# ---------------------------------------------------------------------------


def test_build_gap_inputs_reports_sources_and_warnings(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    des_dir = _write_des_job(
        tmp_path, overlay_source={"no_job_id": NO_JOB_ID, "iteration": None}
    )
    dirs = {NO_JOB_ID: no_dir, DES_JOB_ID: des_dir}

    plans, sources, warnings = build_gap_inputs_from_jobs(
        [
            {"no_job_id": NO_JOB_ID, "des_job_id": DES_JOB_ID, "label": "带 OTIF"},
            {"no_job_id": NO_JOB_ID, "iteration": 2, "plan_id": "CANDIDATE"},
        ],
        resolve_job_dir=_resolver(dirs),
    )

    assert [plan.plan_id for plan in plans] == [NO_JOB_ID, "CANDIDATE"]
    assert sources[0]["des_job_id"] == DES_JOB_ID
    assert sources[0]["no_job_id"] == NO_JOB_ID
    assert sources[0]["solve_status"] == "OPTIMAL"
    assert sources[1]["iteration"] == 2
    assert sources[1]["des_job_id"] is None
    assert len(warnings) == 1
    assert "OTIF 口径残缺" in warnings[0]
    assert plans[0].otif_p10 == pytest.approx(0.90)
    assert plans[1].otif_p10 is None


def test_build_gap_inputs_rejects_invalid_specs(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    resolver = _resolver({NO_JOB_ID: no_dir})

    cases = {
        "empty": ([], ERR_PLAN_SPEC_INVALID),
        "not-a-list": ("not-a-list", ERR_PLAN_SPEC_INVALID),
        "missing-no-job-id": ([{"des_job_id": DES_JOB_ID}], ERR_PLAN_SPEC_INVALID),
        "unknown-field": ([{"no_job_id": NO_JOB_ID, "unknown_field": 1}], ERR_PLAN_SPEC_INVALID),
        "iteration-zero": ([{"no_job_id": NO_JOB_ID, "iteration": 0}], ERR_PLAN_SPEC_INVALID),
        "iteration-not-int": ([{"no_job_id": NO_JOB_ID, "iteration": "abc"}], ERR_PLAN_SPEC_INVALID),
        "des-equals-no": (
            [{"no_job_id": NO_JOB_ID, "des_job_id": NO_JOB_ID}],
            ERR_DES_JOB_INVALID,
        ),
        "item-not-mapping": (["not-a-mapping"], ERR_PLAN_SPEC_INVALID),
    }
    for name, (spec, expected_code) in cases.items():
        with pytest.raises(JobFinancialsError) as excinfo:
            build_gap_inputs_from_jobs(spec, resolve_job_dir=resolver)
        assert excinfo.value.error_code == expected_code, name


def test_gap_evaluation_never_rewrites_kpi_publishable(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path, kpi_publishable=True)
    plans, _sources, _warnings = build_gap_inputs_from_jobs(
        [{"no_job_id": NO_JOB_ID}], resolve_job_dir=_resolver({NO_JOB_ID: no_dir})
    )

    report = evaluate_financial_gap(
        AopTarget(revenue_cny=5000.0, gross_profit_cny=5000.0),
        plans,
        assumption_set_confirmed=True,
    )
    card = report.cards[0]

    # 经营缺口严重（收入 1000 vs 目标 5000），但既有 KPI 门禁结论不被改写
    assert card.business_status == "GAP_EXCEEDED"
    assert card.kpi_publishable is True
    assert card.kpi_gate_reason == ""
    assert card.gap_publishable is True
    assert any("收入缺口" in action for action in card.actions)


def test_caliber_gap_only_blocks_gap_publishable(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    plans, _sources, warnings = build_gap_inputs_from_jobs(
        [{"no_job_id": NO_JOB_ID}], resolve_job_dir=_resolver({NO_JOB_ID: no_dir})
    )

    report = evaluate_financial_gap(AopTarget(revenue_cny=1000.0, otif_ratio=0.95), plans)
    card = report.cards[0]

    # 未附 DES job：OTIF 口径残缺，只阻断缺口发布，绝不顶替 NO service_level、也不改 KPI 门禁
    assert plans[0].caliber_gaps[  # type: ignore[index]
        METRIC_OTIF
    ].startswith("交付口径残缺")
    assert card.kpi_publishable is True
    assert card.gap_publishable is False
    assert "交付口径残缺" in card.gap_gate_reason
    assert len(warnings) == 1


def test_plan_payload_is_json_serializable(tmp_path: Path) -> None:
    no_dir = _write_no_job(tmp_path)
    plans, _sources, _warnings = build_gap_inputs_from_jobs(
        [{"no_job_id": NO_JOB_ID}], resolve_job_dir=_resolver({NO_JOB_ID: no_dir})
    )

    payload = json.loads(json.dumps(plan_financials_payload(plans[0]), ensure_ascii=False))

    assert payload["plan_id"] == NO_JOB_ID
    assert payload["revenue_cny"] == pytest.approx(1000.0)
    assert payload["kpi_publishable"] is True
    assert isinstance(payload["notes"], list)
    assert GAP_ADAPTER_VERSION == "4.2-2.1"
