"""Phase 3 / 3.3：Headless CLI 真实子进程端到端验收。

每个用例都用 ``subprocess.run([sys.executable, "-m", "engine.headless.cli", ...])`` 真实拉起
CLI 子进程（本地直连模式：进程内协调器 + 与 API 端点同一套硬门禁），覆盖：

1. ``validate``：合法输入退出码 ``0``；含 ``ERROR`` 输入非零退出码（``3``）并输出单元格级定位；
2. ``solve no``：全路径 4 视图 + ``run_manifest.json`` 落盘，且 ``job`` 子命令可回读同一任务；
3. ``batch``：情景参数矩阵批跑 + 横向对比与帕累托推荐；
4. ``stress-test des``：OTIF P10/P50/P90 置信带与 TTR 分布；
5. ``pyproject.toml`` 的 ``[project.scripts]`` 入口声明；
6. 4.1-2 ``assumptions`` 台账与缺口评估；4.2-1 ``gfa apply``；
7. 4.2-2 ``stress-test from-no`` 一键压测 + ``assumptions evaluate-gap-from-jobs`` 缺口闭环；
8. 4.2-3 ``assumptions compile`` / ``tradeoff-presets`` 台账编译与三向预设 + ``solve no --assumption-ledger``；
9. 4.3 ``governance executive-review`` 分权式 AI 质询 + ``briefs executive`` 高管决策简报导出。

夹具见 :mod:`headless_support`（真实案例临时副本；``cases/`` 与 ``output/project.sqlite`` 均不被改动）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from headless_support import (  # noqa: E402 - 需先注入 tests 目录
    CASE_NAME,
    ROOT,
    SOLVE_CONFIG,
    make_case_copy,
    make_error_case,
    prepare_project,
)

DES_CONFIG = {"enable_disruptions": False, "record_traces": False}
CLI_TIMEOUT = 900.0


@pytest.fixture(scope="module")
def case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_case_copy(tmp_path_factory.mktemp("cli_case") / CASE_NAME)


@pytest.fixture(scope="module")
def error_case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_error_case(tmp_path_factory.mktemp("cli_bad_case") / CASE_NAME)


@pytest.fixture()
def runs_dir(tmp_path: Path) -> Path:
    path = tmp_path / "runs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _run_cli(
    args: list[str],
    *,
    runs_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: float = CLI_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    """真实拉起 CLI 子进程（``python -m engine.headless.cli``）。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["ANYLO_RUNS_DIR"] = str(runs_dir)
    env["ANYLO_PROJECT_DB"] = str(runs_dir.parent / "project.sqlite")
    env["ANYLO_CASES_DIR"] = str(runs_dir.parent / "cases")
    for key in ("ANYLO_SERVER_URL", "ANYLO_API_TOKEN", "ANYLO_API_TOKENS"):
        env.pop(key, None)
    env.update(extra_env or {})
    return subprocess.run(  # noqa: S603 - 固定解释器 + 仓库内模块
        [sys.executable, "-m", "engine.headless.cli", *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )


def _json_stdout(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert proc.returncode == 0, f"CLI 失败（{proc.returncode}）：{proc.stderr}"
    return json.loads(proc.stdout)


# ---------------------------------------------------------------- 1 validate


def test_cli_validate_ok_and_error_exit_codes(
    case_dir: Path, error_case_dir: Path, runs_dir: Path
) -> None:
    """合法输入 ``0``；含 ``ERROR`` 输入非零（``3``）并给出单元格级定位。"""
    ok = _run_cli(["validate", str(case_dir), "--json"], runs_dir=runs_dir)
    payload = _json_stdout(ok)
    assert payload["ok"] is True
    assert payload["report"]["counts"]["ERROR"] == 0

    blocked = _run_cli(["validate", str(error_case_dir)], runs_dir=runs_dir)
    assert blocked.returncode == 3, blocked.stdout + blocked.stderr
    assert "E_RANGE" in blocked.stderr
    assert "demand_orders" in blocked.stderr
    assert "order_qty" in blocked.stderr

    blocked_json = _run_cli(["validate", str(error_case_dir), "--json"], runs_dir=runs_dir)
    assert blocked_json.returncode == 3
    error_payload = json.loads(blocked_json.stderr)
    assert error_payload["ok"] is False
    issue = error_payload["report"]["issues"][0]
    assert issue["table"] == "demand_orders"
    assert issue["field"] == "order_qty"
    assert issue["severity"] == "ERROR"


# ---------------------------------------------------------------- 2 solve no


def test_cli_solve_no_with_paths_manifest_and_job_subcommands(
    case_dir: Path, runs_dir: Path, tmp_path: Path
) -> None:
    """``solve no`` 产出全路径 4 视图与 ``run_manifest.json``，且 ``job`` 子命令可回读。"""
    out_dir = tmp_path / "out"
    proc = _run_cli(
        [
            "solve",
            "no",
            str(case_dir),
            "--level",
            "L0",
            "--include-paths",
            "--config",
            json.dumps(SOLVE_CONFIG),
            "--out-dir",
            str(out_dir),
            "--json",
        ],
        runs_dir=runs_dir,
    )
    body = _json_stdout(proc)
    result = body["result"]
    job_id = str(body["job"]["job_id"])
    assert body["job"]["status"] == "SUCCEEDED"
    assert result["solve_status"] == "OPTIMAL"
    assert set(result["summary"]["paths"]) == {
        "path_detail",
        "gross_margin",
        "product_profitability",
        "destination_profitability",
    }

    manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["job_id"] == job_id
    assert manifest["job_type"] == "NO_SOLVE"
    assert manifest["output_sha256"] == result["output_sha256"]
    assert (out_dir / "result.json").is_file()
    assert (out_dir / "tables" / "paths" / "path_detail.csv").is_file()

    status = _json_stdout(_run_cli(["job", "status", job_id, "--json"], runs_dir=runs_dir))
    assert status["job"]["status"] == "SUCCEEDED"

    manifest_cli = _json_stdout(_run_cli(["job", "manifest", job_id, "--json"], runs_dir=runs_dir))
    assert manifest_cli["job_id"] == job_id

    result_cli = _json_stdout(
        _run_cli(["job", "result", job_id, "--include-paths", "--json"], runs_dir=runs_dir)
    )
    assert result_cli["result"]["solve_status"] == "OPTIMAL"
    assert "tables/paths/path_detail.csv" in result_cli["tables"]


# ---------------------------------------------------------------- 3 batch


def test_cli_batch_sweep_with_pareto(case_dir: Path, tmp_path: Path) -> None:
    """情景矩阵批跑：2 个变体全部终态、横向对比表与帕累托推荐。"""
    cfg, project_id, scenario_id = prepare_project(case_dir, tmp_path)
    sweep = {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "level": "L0",
        "config": SOLVE_CONFIG,
        "matrix": {"demand_multiplier": [1.0, 1.2]},
    }
    sweep_path = tmp_path / "sweep.json"
    sweep_path.write_text(json.dumps(sweep, ensure_ascii=False), encoding="utf-8")

    out_dir = tmp_path / "batch_out"
    proc = _run_cli(
        ["batch", str(sweep_path), "--out-dir", str(out_dir), "--json"],
        runs_dir=Path(cfg.runs_dir),
        extra_env={
            "ANYLO_PROJECT_DB": str(cfg.project_db),
            "ANYLO_CASES_DIR": str(cfg.cases_dir),
        },
    )
    body = _json_stdout(proc)
    assert body["progress"]["total"] == 2
    assert body["progress"]["by_status"].get("SUCCEEDED") == 2
    assert len(body["comparison"]) == 2
    for row in body["comparison"]:
        assert row["solve_status"]
        assert row["objective_total"] is not None
        assert row["service_level"] is not None
    assert body["pareto"]["recommended_job_id"] in {row["job_id"] for row in body["comparison"]}
    assert any(row["recommended"] for row in body["comparison"])
    assert (out_dir / "comparison.csv").is_file()


# ---------------------------------------------------------------- 4 DES 压测


def test_cli_stress_test_des(case_dir: Path, runs_dir: Path, tmp_path: Path) -> None:
    """DES 压测：OTIF P10/P50/P90 置信带、TTR 分布与 ``run_manifest.json``。"""
    out_dir = tmp_path / "des_out"
    proc = _run_cli(
        [
            "stress-test",
            "des",
            str(case_dir),
            "--replications",
            "2",
            "--seed",
            "42",
            "--des-config",
            json.dumps(DES_CONFIG),
            "--out-dir",
            str(out_dir),
            "--json",
        ],
        runs_dir=runs_dir,
    )
    body = _json_stdout(proc)
    assert body["job"]["status"] == "SUCCEEDED"
    summary = body["result"]["summary"]
    assert body["result"]["solve_status"] == "COMPLETED"
    assert set(summary["otif_band"]) == {"mean", "p10", "p50", "p90"}
    assert {"mean_days", "p50_days", "p90_days", "max_days", "trigger_rate"} <= set(
        summary["ttr_band"]
    )
    assert summary["n_replications"] == 2
    manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["job_type"] == "DES_STRESS"
    assert manifest["status"] == "SUCCEEDED"


# ---------------------------------------------------------------- 5 入口声明


def test_cli_console_script_declared() -> None:
    """``pyproject.toml`` 必须声明 ``anylo`` 控制台入口（等价 ``python -m``）。"""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.scripts]" in text
    assert 'anylo = "engine.headless.cli:main"' in text


# ---------------------------------------------------------------- 6 4.1-2 假设台账

_CLI_PLANS: list[dict[str, Any]] = [
    {
        "plan_id": "P1",
        "label": "基准方案",
        "revenue_cny": 1000.0,
        "gross_profit_cny": 180.0,
        "working_capital_cny": 300.0,
        "otif_p10": 0.82,
        "kpi_publishable": True,
    },
    {
        "plan_id": "P2",
        "label": "方案二",
        "revenue_cny": 1000.0,
        "gross_profit_cny": 150.0,
        "working_capital_cny": 240.0,
        "otif_p10": 0.88,
        "kpi_publishable": True,
    },
]


def _cli_assumption_payload(project_id: str, scenario_id: str) -> dict[str, Any]:
    return {
        "assumption_set": {
            "project_id": project_id,
            "scenario_id": scenario_id,
            "assumption_set_id": "AS-1",
            "name": "CLI 假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": "AS-1",
                "assumption_type": "RAW_MATERIAL_PRICE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.15,
            }
        ],
        "aop_targets": [
            {"assumption_set_id": "AS-1", "metric": "revenue_cny", "target_value": 1000.0},
            {"assumption_set_id": "AS-1", "metric": "gross_profit_cny", "target_value": 200.0},
        ],
    }


def test_cli_assumptions_validate_put_confirm_and_gap(case_dir: Path, tmp_path: Path) -> None:
    """``assumptions`` 子命令：无状态校验 → 落库（未确认）→ 门禁阻断 → 确认 → 正式缺口评估。"""
    cfg, project_id, scenario_id = prepare_project(case_dir, tmp_path)
    runs = Path(cfg.runs_dir)
    env = {
        "ANYLO_PROJECT_DB": str(cfg.project_db),
        "ANYLO_CASES_DIR": str(cfg.cases_dir),
    }
    payload = _cli_assumption_payload(project_id, scenario_id)
    payload_path = tmp_path / "assumption.json"
    payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    validated = _json_stdout(
        _run_cli(
            ["assumptions", "validate", "--payload", str(payload_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert validated["assumption_set_confirmed"] is False
    assert validated["version_hash"]

    scope = [
        "--project-id",
        project_id,
        "--scenario-id",
        scenario_id,
        "--assumption-set-id",
        "AS-1",
    ]
    put = _json_stdout(
        _run_cli(
            ["assumptions", "put", "--payload", str(payload_path), *scope, "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert put["gate"]["reason_code"] == "NOT_CONFIRMED"

    gap_payload = {"plans": _CLI_PLANS, "baseline_plan_id": "P1"}
    gap_path = tmp_path / "gap.json"
    gap_path.write_text(json.dumps(gap_payload, ensure_ascii=False), encoding="utf-8")

    blocked = _run_cli(
        ["assumptions", "evaluate-gap", "--payload", str(gap_path), *scope, "--json"],
        runs_dir=runs,
        extra_env=env,
    )
    assert blocked.returncode == 3, blocked.stdout + blocked.stderr
    assert json.loads(blocked.stderr)["detail"]["reason_code"] == "NOT_CONFIRMED"

    confirmed = _json_stdout(
        _run_cli(["assumptions", "confirm", *scope, "--json"], runs_dir=runs, extra_env=env)
    )
    assert confirmed["gate"]["passed"] is True

    gap = _json_stdout(
        _run_cli(
            ["assumptions", "evaluate-gap", "--payload", str(gap_path), *scope, "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert gap["assumption_set_confirmed"] is True
    cards = {card["plan_id"]: card for card in gap["cards"]}
    assert cards["P1"]["kpi_publishable"] is True

    detail = _json_stdout(_run_cli(["assumptions", "get", *scope, "--json"], runs_dir=runs, extra_env=env))
    assert detail["frames"]["aop_targets"]

    stateless_path = tmp_path / "gap_stateless.json"
    stateless_path.write_text(
        json.dumps({**payload, **gap_payload}, ensure_ascii=False), encoding="utf-8"
    )
    stateless = _json_stdout(
        _run_cli(
            ["assumptions", "evaluate-gap", "--payload", str(stateless_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert stateless["assumption_set_confirmed"] is False

    changed = _cli_assumption_payload(project_id, scenario_id)
    changed["assumptions"][0]["multiplier"] = 1.4
    changed_path = tmp_path / "assumption_changed.json"
    changed_path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    assert (
        _run_cli(
            ["assumptions", "put", "--payload", str(changed_path), *scope, "--json"],
            runs_dir=runs,
            extra_env=env,
        ).returncode
        == 0
    )

    stale = _run_cli(
        ["assumptions", "evaluate-gap", "--payload", str(gap_path), *scope, "--json"],
        runs_dir=runs,
        extra_env=env,
    )
    assert stale.returncode == 3, stale.stdout + stale.stderr
    assert json.loads(stale.stderr)["detail"]["reason_code"] == "DATA_CHANGED"


# ---------------------------------------------------------------- 7 4.2-1 GFA 一键入口


def test_cli_gfa_apply_dry_run_then_write(case_dir: Path, tmp_path: Path) -> None:
    """``gfa apply``：dry_run 只出计划；正式落库写两张表、车道缺失显式报错到 stderr。"""
    cfg, project_id, scenario_id = prepare_project(case_dir, tmp_path)
    runs = Path(cfg.runs_dir)
    env = {
        "ANYLO_PROJECT_DB": str(cfg.project_db),
        "ANYLO_CASES_DIR": str(cfg.cases_dir),
        "ANYLO_ROUTING_CACHE_DB": str(tmp_path / "routing_cache.sqlite"),
    }
    scope = [
        "--project-id",
        project_id,
        "--scenario-id",
        scenario_id,
        "--routing-mode",
        "haversine",
    ]

    dry = _run_cli(["gfa", "apply", *scope, "--dry-run", "--json"], runs_dir=runs, extra_env=env)
    body = _json_stdout(dry)
    assert body["applied"] is False
    assert body["plan"]["new_site_count"] >= 1
    assert body["lane_gap"]["error_code"] == "GFA_LANES_MISSING"

    applied_proc = _run_cli(["gfa", "apply", *scope, "--json"], runs_dir=runs, extra_env=env)
    body = _json_stdout(applied_proc)
    assert body["applied"] is True
    assert set(body["writes"]) == {"sites", "site_facility_options"}
    assert body["requires_reconfirm"] is True
    # 车道缺失：显式报错到 stderr（绝不自动生成车道）
    assert "GFA_LANES_MISSING" in applied_proc.stderr

    # 落库后输入版本变化 → 再次写入被运行门禁阻断
    blocked = _run_cli(["gfa", "apply", *scope, "--json"], runs_dir=runs, extra_env=env)
    assert blocked.returncode == 3, blocked.stdout + blocked.stderr


# ---------------------------------------------------------------- 8 4.2-2 NO→DES 桥接与 job→缺口闭环


def test_cli_stress_test_from_no_and_gap_from_jobs(case_dir: Path, tmp_path: Path) -> None:
    """``stress-test from-no`` 一键压测 + ``assumptions evaluate-gap-from-jobs`` 缺口闭环。"""
    cfg, project_id, scenario_id = prepare_project(case_dir, tmp_path)
    runs = Path(cfg.runs_dir)
    env = {
        "ANYLO_PROJECT_DB": str(cfg.project_db),
        "ANYLO_CASES_DIR": str(cfg.cases_dir),
    }

    solved = _json_stdout(
        _run_cli(
            [
                "solve",
                "no",
                str(case_dir),
                "--level",
                "L0",
                "--include-paths",
                "--config",
                json.dumps(SOLVE_CONFIG),
                "--json",
            ],
            runs_dir=runs,
            extra_env=env,
        )
    )
    no_job_id = str(solved["job"]["job_id"])
    assert solved["job"]["status"] == "SUCCEEDED"

    dry = _json_stdout(
        _run_cli(
            ["stress-test", "from-no", no_job_id, "--dry-run", "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert dry["dry_run"] is True
    assert dry["overlay"]["state_source"] == "none"
    assert dry["validation"]["checks"]["lane_registered"] is True
    assert dry["validation"]["missing_lanes"] == 0

    out_dir = tmp_path / "des_from_no"
    stressed = _json_stdout(
        _run_cli(
            [
                "stress-test",
                "from-no",
                no_job_id,
                "--replications",
                "2",
                "--seed",
                "42",
                "--des-config",
                json.dumps(DES_CONFIG),
                "--out-dir",
                str(out_dir),
                "--json",
            ],
            runs_dir=runs,
            extra_env=env,
        )
    )
    des_job_id = str(stressed["job"]["job_id"])
    summary = stressed["result"]["summary"]
    assert set(summary["otif_band"]) == {"mean", "p10", "p50", "p90"}
    assert summary["des_overlay"]["source"]["no_job_id"] == no_job_id
    assert (out_dir / "run_manifest.json").is_file()

    gap_payload = {
        **_cli_assumption_payload(project_id, scenario_id),
        "plans": [{"no_job_id": no_job_id, "des_job_id": des_job_id}],
    }
    gap_path = tmp_path / "gap_from_jobs.json"
    gap_path.write_text(json.dumps(gap_payload, ensure_ascii=False), encoding="utf-8")

    gap = _json_stdout(
        _run_cli(
            ["assumptions", "evaluate-gap-from-jobs", "--payload", str(gap_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert gap["assumption_set_confirmed"] is False
    assert gap["plan_sources"][0]["no_job_id"] == no_job_id
    assert gap["plan_sources"][0]["des_job_id"] == des_job_id
    assert gap["plans"][0]["otif_p50"] is not None
    card = gap["cards"][0]
    assert card["kpi_publishable"] is True
    # bm_t1 无 revenue 明细：口径残缺只阻断缺口发布
    assert card["gap_publishable"] is False
    assert "口径残缺" in card["gap_gate_reason"]

    bad_path = tmp_path / "gap_from_jobs_bad.json"
    bad_path.write_text(
        json.dumps(
            {**gap_payload, "plans": [{"no_job_id": "JOB-NOT-EXIST"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    blocked = _run_cli(
        ["assumptions", "evaluate-gap-from-jobs", "--payload", str(bad_path), "--json"],
        runs_dir=runs,
        extra_env=env,
    )
    assert blocked.returncode != 0, blocked.stdout + blocked.stderr
    assert "JOB_NOT_FOUND" in blocked.stderr + blocked.stdout


# ---------------------------------------------------------------- 9 4.2-3 台账编译与内联台账驱动


def _cli_ledger_payload(project_id: str, scenario_id: str) -> dict[str, Any]:
    """4.2-3 全类型台账载荷（需求增减 + 候选站点取舍 + WACC / 目标模式 + AOP 目标）。"""
    return {
        "assumption_set": {
            "project_id": project_id,
            "scenario_id": scenario_id,
            "assumption_set_id": "AS-423",
            "name": "4.2-3 高管假设集",
        },
        "assumptions": [
            {
                "assumption_set_id": "AS-423",
                "assumption_type": "DEMAND_CHANGE",
                "scope": "GLOBAL",
                "target_id": "*",
                "multiplier": 1.5,
            }
        ],
        "site_states": [
            {"assumption_set_id": "AS-423", "site_id": "DC_01", "inclusion_type": "EXCLUDE"}
        ],
        "run_params": [
            {
                "assumption_set_id": "AS-423",
                "wacc_annual_rate": 0.08,
                "objective_mode": "MAX_PROFIT",
            }
        ],
        "aop_targets": [
            {"assumption_set_id": "AS-423", "metric": "revenue_cny", "target_value": 1000.0}
        ],
    }


def test_cli_assumptions_compile_and_tradeoff_presets(case_dir: Path, tmp_path: Path) -> None:
    """``assumptions compile`` 无状态编译预览（零 DB / 零求解）+ ``tradeoff-presets`` 三向预设。"""
    cfg, project_id, scenario_id = prepare_project(case_dir, tmp_path)
    runs = Path(cfg.runs_dir)
    env = {
        "ANYLO_PROJECT_DB": str(cfg.project_db),
        "ANYLO_CASES_DIR": str(cfg.cases_dir),
    }

    payload = _cli_ledger_payload(project_id, scenario_id)
    payload_path = tmp_path / "ledger_423.json"
    payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    compiled = _json_stdout(
        _run_cli(
            ["assumptions", "compile", "--payload", str(payload_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert compiled["assumption_set_confirmed"] is False
    assert compiled["assumption_version_hash"]
    assert compiled["variant"] == {
        "demand_multiplier": 1.5,
        "candidate_site_states": {"DC_01": "EXCLUDE"},
    }
    assert compiled["config"] == {"objective_mode": "MAX_PROFIT", "wacc_annual_rate": 0.08}
    assert {item["effect"] for item in compiled["applied_assumptions"]} == {"APPLIED"}

    # 同一站点既 INCLUDE 又 EXCLUDE → fail-closed（不静默按顺序覆盖）
    conflict = json.loads(json.dumps(payload))
    conflict["site_states"] = [
        {"assumption_set_id": "AS-423", "site_id": "DC_01", "inclusion_type": "INCLUDE"},
        {"assumption_set_id": "AS-423", "site_id": "DC_01", "inclusion_type": "EXCLUDE"},
    ]
    conflict_path = tmp_path / "ledger_423_conflict.json"
    conflict_path.write_text(json.dumps(conflict, ensure_ascii=False), encoding="utf-8")
    blocked = _run_cli(
        ["assumptions", "compile", "--payload", str(conflict_path), "--json"],
        runs_dir=runs,
        extra_env=env,
    )
    assert blocked.returncode != 0, blocked.stdout + blocked.stderr
    # 统一校验先拦重复主键（E_DUPLICATE_KEY）；编译器另有第二道 ASSUMPTION_CONFLICT 兜底
    blocked_text = blocked.stderr + blocked.stdout
    assert "ASSUMPTION" in blocked_text or "E_DUPLICATE_KEY" in blocked_text

    described = _json_stdout(
        _run_cli(["assumptions", "tradeoff-presets", "--json"], runs_dir=runs, extra_env=env)
    )
    presets = {item["preset_id"]: item for item in described["presets"]}
    assert set(presets) == {"PROFIT_FIRST", "CASH_FIRST", "DELIVERY_RESILIENCE"}
    assert presets["CASH_FIRST"]["pending_params"] == ["wacc_annual_rate"]
    assert described["variants"] == []

    params_path = tmp_path / "tradeoff_params.json"
    params_path.write_text(
        json.dumps({"params": {"wacc_annual_rate": 0.08, "min_service_level": 0.95}}),
        encoding="utf-8",
    )
    materialized = _json_stdout(
        _run_cli(
            ["assumptions", "tradeoff-presets", "--payload", str(params_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert [item["variant_id"] for item in materialized["variants"]] == [
        "tradeoff_profit_first",
        "tradeoff_cash_first",
        "tradeoff_delivery_resilience",
    ]
    assert materialized["variants"][1]["config"]["wacc_annual_rate"] == 0.08


def test_cli_solve_no_with_inline_assumption_ledger(case_dir: Path, tmp_path: Path) -> None:
    """``solve no --assumption-ledger``：无状态沙盘内联台账改变目标值并显式标注未确认。"""
    cfg, project_id, scenario_id = prepare_project(case_dir, tmp_path)
    runs = Path(cfg.runs_dir)
    env = {
        "ANYLO_PROJECT_DB": str(cfg.project_db),
        "ANYLO_CASES_DIR": str(cfg.cases_dir),
    }

    base_args = [
        "solve",
        "no",
        str(case_dir),
        "--level",
        "L0",
        "--config",
        json.dumps(SOLVE_CONFIG),
        "--json",
    ]
    plain = _json_stdout(_run_cli(base_args, runs_dir=runs, extra_env=env))
    assert "assumption_set_id" not in plain["result"]

    ledger = _cli_ledger_payload(project_id, scenario_id)
    ledger["site_states"] = []
    ledger["run_params"] = []
    ledger_path = tmp_path / "inline_ledger.json"
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")

    driven = _json_stdout(
        _run_cli(
            [*base_args[:-1], "--assumption-ledger", str(ledger_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    result = driven["result"]
    assert result["assumption_set_id"] == "AS-423"
    assert result["assumption_set_confirmed"] is False
    assert result["assumption_version_hash"]
    assert result["variant"]["demand_multiplier"] == 1.5
    assert result["objective_total"] != plain["result"]["objective_total"]


# ---------------------------------------------------------------- 10 4.3 分权质询与高管决策简报


def test_cli_governance_executive_review_and_briefs(case_dir: Path, tmp_path: Path) -> None:
    """``governance executive-review`` + ``briefs executive``：无状态沙盘草稿态 + 双门禁醒目呈现。"""
    cfg, project_id, scenario_id = prepare_project(case_dir, tmp_path)
    runs = Path(cfg.runs_dir)
    env = {
        "ANYLO_PROJECT_DB": str(cfg.project_db),
        "ANYLO_CASES_DIR": str(cfg.cases_dir),
        "ANYLO_EXPORTS_DIR": str(tmp_path / "exports"),
    }

    solved = _json_stdout(
        _run_cli(
            [
                "solve",
                "no",
                str(case_dir),
                "--level",
                "L0",
                "--config",
                json.dumps(SOLVE_CONFIG),
                "--json",
            ],
            runs_dir=runs,
            extra_env=env,
        )
    )
    no_job_id = str(solved["job"]["job_id"])

    out_dir = tmp_path / "des_from_no_43"
    stressed = _json_stdout(
        _run_cli(
            [
                "stress-test",
                "from-no",
                no_job_id,
                "--replications",
                "2",
                "--seed",
                "42",
                "--des-config",
                json.dumps(DES_CONFIG),
                "--out-dir",
                str(out_dir),
                "--json",
            ],
            runs_dir=runs,
            extra_env=env,
        )
    )
    des_job_id = str(stressed["job"]["job_id"])

    gap_payload = {
        **_cli_assumption_payload(project_id, scenario_id),
        "plans": [{"no_job_id": no_job_id, "des_job_id": des_job_id}],
    }
    gap_path = tmp_path / "gap_from_jobs_43.json"
    gap_path.write_text(json.dumps(gap_payload, ensure_ascii=False), encoding="utf-8")
    gap = _json_stdout(
        _run_cli(
            ["assumptions", "evaluate-gap-from-jobs", "--payload", str(gap_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )

    review_payload = {"gap_report": gap, "plans": gap["plans"]}
    review_path = tmp_path / "executive_review.json"
    review_path.write_text(json.dumps(review_payload, ensure_ascii=False), encoding="utf-8")

    review = _json_stdout(
        _run_cli(
            ["governance", "executive-review", "--payload", str(review_path), "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert review["draft"] is True
    assert review["assumption_set_confirmed"] is False
    assert review["gate_summary"]["gate_status"] == "CHALLENGE_REQUIRED"
    assert len(review["isolation_audits"]) == 4
    rule_ids = {item["rule_id"] for item in review["compliance_checks"]}
    assert {"COMP_ASSUMPTION_CONFIRMED", "COMP_GAP_PUBLISHABLE"} <= rule_ids
    assert "硬否决" in review["gate_summary"]["non_veto_statement"]

    brief = _json_stdout(
        _run_cli(
            ["briefs", "executive", "--payload", str(review_path), "--fmt", "html", "--json"],
            runs_dir=runs,
            extra_env=env,
        )
    )
    assert brief["draft"] is True
    assert brief["assumption_set_confirmed"] is False
    assert brief["html"].startswith("<!DOCTYPE html>")
    assert "双门禁" in brief["html"]
    artifact = brief["artifacts"][0]
    assert artifact["format"] == "html"
    assert Path(artifact["path"]).is_file()

    bad_path = tmp_path / "executive_review_bad.json"
    bad_path.write_text(json.dumps({"plans": []}, ensure_ascii=False), encoding="utf-8")
    blocked = _run_cli(
        ["governance", "executive-review", "--payload", str(bad_path), "--json"],
        runs_dir=runs,
        extra_env=env,
    )
    assert blocked.returncode != 0, blocked.stdout + blocked.stderr
    assert "EXECUTIVE_GAP_REPORT_REQUIRED" in blocked.stderr + blocked.stdout

