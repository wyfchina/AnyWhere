"""4.2-1 真实路网（GraphHopper）GFA → NO 端到端实测脚本。

链路：临时工程库（真实案例副本）→ 真实路网 GFA → ``/gfa/apply`` 落库候选站点与选址属性
→ **人工补齐车道**（脚本代劳，但费率/车型为显式常量、距离/时长取路网实测或清单参考值）
→ 重新确认输入版本 → Headless CLI 批跑 NO-L2。

红线：本脚本只在**临时工程库**上操作，绝不触碰 ``output/project.sqlite`` 与 ``cases/``；
产品代码不生成车道，此处的车道登记是「人工补齐」步骤的脚本化替身。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from headless_support import SOLVE_CONFIG, make_case_copy, prepare_project  # noqa: E402

from engine.run_gate import confirm_scenario_inputs, evaluate_run_gate  # noqa: E402
from engine.storage.repository import (  # noqa: E402
    load_bundle_from_db,
    update_production_shift_tiers_in_db,
    update_scenario_table_in_db,
)
from web.api.routers.headless import gfa_apply_body  # noqa: E402

#: 人工补齐车道时使用的显式费率口径（不推导、不取默认值）
EXPLICIT_LANE = {
    "transport_mode": "LTL",
    "vehicle_type": "TRUCK_5T_LTL",
    "rate_type": "PER_KG_WITH_MIN",
    "capacity_weight_kg": 10000.0,
    "capacity_volume_m3": 40.0,
    "capacity_pallets": 20.0,
    "min_charge_cny": 0.0,
    "fixed_trip_cost_cny": 0.0,
    "rate_per_km_cny": 0.0,
    "rate_per_kg_cny": 0.12618,
    "cutoff_time_hhmm": "23:59",
}


def _lane_row(origin: str, dest: str, distance_km: float, transit_hours: float) -> dict[str, Any]:
    return {
        "lane_id": f"LANE_{origin}_{dest}",
        "origin_site_id": origin,
        "dest_site_id": dest,
        "distance_km": round(float(distance_km), 2),
        "transit_hours": round(max(0.1, float(transit_hours)), 2),
        **EXPLICIT_LANE,
    }


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="anylo_gfa421_"))
    case_dir = make_case_copy(base / "case_src")
    cfg, project_id, scenario_id = prepare_project(case_dir, base)
    summary: dict[str, Any] = {"base": str(base), "project_id": project_id, "scenario_id": scenario_id}

    body = gfa_apply_body(
        cfg,
        {"gfa": {"k_facilities": 1, "routing_mode": "auto"}},
        project_id=project_id,
        scenario_id=scenario_id,
    )
    summary["routing_provider"] = body["gfa"]["routing_provider"]
    summary["gfa_summary"] = body["gfa"]["summary"]
    summary["new_sites"] = [row["site_id"] for row in body["plan"]["new_sites"]]
    summary["lane_gap"] = {
        "error_code": body["lane_gap"]["error_code"],
        "missing_lane_count": body["lane_gap"]["missing_lane_count"],
        "missing_lanes": body["lane_gap"]["missing_lanes"],
    }
    summary["requires_reconfirm"] = body["requires_reconfirm"]
    summary["run_gate_after_apply"] = body["run_gate_after"]["reason_code"]

    # ---- 人工补齐车道（脚本替身）：候选仓 → 客户（清单参考值）+ 工厂 → 候选仓（路网实测）
    bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    rows = bundle.transport_lanes.to_dict("records")
    existing = {(str(r["origin_site_id"]), str(r["dest_site_id"])) for r in rows}
    for item in body["lane_gap"]["missing_lanes"]:
        pair = (item["origin_site_id"], item["dest_site_id"])
        if pair in existing:
            continue
        rows.append(
            _lane_row(
                pair[0],
                pair[1],
                item["reference_distance_km"] or 1.0,
                item["reference_transit_hours"] or 0.1,
            )
        )
        existing.add(pair)

    from web.api.routers.routing import _make_routing_service

    rsvc = _make_routing_service(cfg)
    coords = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in bundle.sites.iterrows()
    }
    factories = [sid for sid in coords if sid.startswith("PLT_")]
    new_ids = summary["new_sites"]
    pairs = [(f, n) for f in factories for n in new_ids if (f, n) not in existing]
    for origin, dest in pairs:
        mat = rsvc.get_matrix([coords[origin]], [coords[dest]], profile="truck", mode="auto")
        rows.append(_lane_row(origin, dest, mat.distances_km[0][0], mat.durations_hours[0][0]))
        existing.add((origin, dest))
        summary.setdefault("upstream_lane_details", []).append(
            {
                "origin_site_id": origin,
                "dest_site_id": dest,
                "distance_km": mat.distances_km[0][0],
                "transit_hours": mat.durations_hours[0][0],
                "routing_provider": mat.provider,
            }
        )
    summary["upstream_lanes_registered"] = len(pairs)
    summary["routing_status"] = rsvc.get_status()

    saved = update_scenario_table_in_db(
        cfg.project_db, project_id, scenario_id, "transport_lanes", rows, dry_run=False, write_back_csv=False
    )
    summary["lanes_saved"] = {"valid": saved.get("valid"), "row_count": saved.get("row_count")}

    # ---- 人工补齐产线班次阶梯（L2 必需输入；本案例缺该表）：显式登记「未标定缺省」行
    line_ids = [str(v) for v in bundle.production_lines["line_id"].tolist()]
    tier_rows = [
        {"line_id": line_id, "period_id": "DEFAULT", "calibration_source": "DEFAULT"}
        for line_id in line_ids
    ]
    tiers = update_production_shift_tiers_in_db(
        cfg.project_db, project_id, scenario_id, tier_rows, dry_run=False
    )
    summary["shift_tiers"] = {"valid": tiers.get("valid"), "rows": len(tier_rows)}

    decision = confirm_scenario_inputs(cfg.project_db, project_id, scenario_id)
    summary["confirm_after_lanes"] = {"passed": decision.passed, "reason": decision.reason_code}

    # ---- NO-L2 批跑（真实子进程 CLI）
    spec = {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "level": "L2",
        "config": SOLVE_CONFIG,
        "matrix": {"demand_multiplier": [1.0]},
    }
    spec_path = base / "sweep.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["ANYLO_PROJECT_DB"] = str(cfg.project_db)
    env["ANYLO_CASES_DIR"] = str(cfg.cases_dir)
    env["ANYLO_RUNS_DIR"] = str(cfg.runs_dir)
    env["ANYLO_ROUTING_CACHE_DB"] = str(base / "routing_cache.sqlite")
    for key in ("ANYLO_SERVER_URL", "ANYLO_API_TOKEN", "ANYLO_API_TOKENS"):
        env.pop(key, None)

    proc = subprocess.run(  # noqa: S603 - 固定解释器 + 仓库内模块
        [sys.executable, "-m", "engine.headless.cli", "batch", str(spec_path), "--json"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=1800,
        check=False,
    )
    summary["cli_returncode"] = proc.returncode
    if proc.returncode == 0:
        batch = json.loads(proc.stdout)
        summary["batch_progress"] = batch.get("progress")
        summary["items"] = [
            {
                "job_id": item.get("job_id"),
                "status": item.get("status"),
                "error_code": item.get("error_code"),
                "error_message": item.get("error_message"),
            }
            for item in batch.get("items") or []
        ]
        summary["comparison"] = [
            {
                "job_id": row.get("job_id"),
                "solve_status": row.get("solve_status"),
                "objective_total": row.get("objective_total"),
                "service_level": row.get("service_level"),
            }
            for row in batch.get("comparison") or []
        ]
        job_id = next(
            (item.get("job_id") for item in (batch.get("items") or []) if item.get("status") == "SUCCEEDED"),
            None,
        )
        if job_id:
            res = subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    "engine.headless.cli",
                    "job",
                    "result",
                    str(job_id),
                    "--include-paths",
                    "--json",
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=600,
                check=False,
            )
            if res.returncode == 0:
                payload = json.loads(res.stdout)
                tables = payload.get("tables") or {}
                hit = [
                    name
                    for name, text in tables.items()
                    if any(str(site_id) in str(text) for site_id in new_ids)
                ]
                summary["candidate_site_appears_in_tables"] = sorted(hit)[:10]
                summary["result_tables"] = sorted(tables)[:20]
    else:
        summary["cli_stderr_tail"] = proc.stderr[-2000:]

    summary["final_gate"] = evaluate_run_gate(cfg.project_db, project_id, scenario_id).reason_code

    out = Path(__file__).resolve().parent / "real-gfa-apply-e2e.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
