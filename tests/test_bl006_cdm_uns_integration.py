"""BL-006 Phase 3（ANYLO-CDM-01）：Anylo 边界适配层 R1–R6 准入门禁测试。"""

from __future__ import annotations

import ast
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from integrations.cdm_uns import (
    AnyloCdmAdapterError,
    export_anylo_simulation_bundle,
    fetch_and_import_anchor_bundle,
    import_anchor_bundle_to_anylo_case,
    pull_fdl_to_anylo_capacity_calibration,
)
from sc_cdm_core import (
    ANCHOR_BUNDLE_VERSION,
    CdmUnsReadonlyClient,
    build_hash_receipt,
    run_app_integration_gates,
    verify_anchor_bundle_local,
)

ROOT_DIR = Path(__file__).resolve().parents[1]


def _meta(kind: str, obj_id: str, *, data_origin: str = "production") -> dict[str, Any]:
    return {
        "kind": kind,
        "id": obj_id,
        "revision": "rev-001",
        "dataOrigin": data_origin,
        "authorityStatus": "approved" if data_origin == "production" else "candidate_not_approved",
        "temporalGroup": "historical_current_state",
        "sourceSystem": "VSMTool",
        "sourceRecordId": f"SRC-{obj_id}",
        "occurredAt": "2026-12-01T00:00:00Z",
        "receivedAt": "2026-12-01T00:00:00Z",
        "recordedAt": "2026-12-01T00:00:00Z",
        "standardMapping": {"sourceStandard": "ISA-95", "standardEntity": kind, "mappingType": "profile_subset"},
    }


def _sample_bundle(*, data_origin: str = "production") -> dict[str, Any]:
    anchors = {
        "Site": [
            {**_meta("Site", "site-plant", data_origin=data_origin), "siteCode": "PLT-01", "displayName": "示范厂", "siteType": "FACTORY"}
        ],
        "MaterialDefinition": [
            {**_meta("MaterialDefinition", "mat-fin", data_origin=data_origin), "materialCode": "FIN-01", "displayName": "阀体总成", "materialClass": "finished_good"}
        ],
        "OperationDefinition": [
            {**_meta("OperationDefinition", "op-p1", data_origin=data_origin), "operationCode": "OP-P1", "operationName": "粗加工", "standardCycleTimeSec": 45.0, "standardChangeoverSec": 600.0, "standardYieldRate": 0.98}
        ],
        "CalendarProfile": [
            {
                **_meta("CalendarProfile", "cal-01", data_origin=data_origin),
                "calendarCode": "CAL-01",
                "displayName": "双班制",
                "workdaysPerWeek": 5,
                "shifts": [
                    {"shiftCode": "S1", "startHHMM": "08:00", "endHHMM": "16:00", "breakMinutes": 30, "durationHours": 7.5},
                    {"shiftCode": "S2", "startHHMM": "16:00", "endHHMM": "24:00", "breakMinutes": 30, "durationHours": 7.5},
                ],
                "effectiveHoursPerDay": 15.0,
            }
        ],
        "OrderDemand": [
            {
                **_meta("OrderDemand", "dem-01", data_origin=data_origin),
                "traceId": "TR-01",
                "customerSiteRef": {"kind": "Site", "id": "site-plant", "revision": "rev-001"},
                "materialRef": {"kind": "MaterialDefinition", "id": "mat-fin", "revision": "rev-001"},
                "qty": 500.0,
                "uom": "件",
                "createdAt": "2026-12-01T00:00:00Z",
                "dueAt": "2026-12-02T00:00:00Z",
            }
        ],
    }
    domain_views = {
        "planning_scenario": {
            "viewDomain": "planning_scenario",
            "records": [
                {
                    "targetRef": {"kind": "MaterialDefinition", "id": "mat-fin", "revision": "rev-001"},
                    "planning_plannedVolumePerPeriod": 620.0,
                    "planning_periodUnit": "per_day",
                }
            ],
        },
        "network_gis_cost": {
            "viewDomain": "network_gis_cost",
            "records": [
                {
                    "targetRef": {"kind": "Site", "id": "site-plant", "revision": "rev-001"},
                    "pos_lat": 31.2304,
                    "pos_lon": 121.4737,
                }
            ],
        },
        "solver_opt": {
            "viewDomain": "solver_opt",
            "records": [
                {
                    "targetRef": {"kind": "Site", "id": "site-plant", "revision": "rev-001"},
                    "solver_objectiveValue": 12345.0,
                }
            ],
        },
    }
    assumptions = {"assumptions": [{"assumptionId": "a1", "authorityStatus": "candidate_not_approved"}]}
    bundle = {
        "bundleVersion": ANCHOR_BUNDLE_VERSION,
        "siteId": "site-plant",
        "temporalGroup": "historical_current_state",
        "asOf": "2026-12-01T08:00:00Z",
        "anchors": anchors,
        "relations": [],
        "externalIdMaps": [
            {
                "externalSystem": "VSMTool",
                "externalId": "op:p1",
                "externalVersion": "1.0",
                "mappingRef": "vsm:p1",
                "targetRef": {"kind": "OperationDefinition", "id": "op-p1", "revision": "rev-001"},
                "status": "ACTIVE",
            }
        ],
        "domainViews": domain_views,
        "assumptions": assumptions,
    }
    bundle["hashReceipt"] = build_hash_receipt(
        anchors,
        assumptions=assumptions,
        domain_views=domain_views,
        envelope=bundle,
    )
    return bundle


def test_g1_ast_isolation() -> None:
    forbidden = {"core", "ledger", "control_plane", "adapters", "httpx", "requests", "fastapi"}
    violations: list[str] = []
    for py_file in (ROOT_DIR / "integrations" / "cdm_uns").glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in forbidden:
                        violations.append(f"{py_file.name}: {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module.split(".")[0] in forbidden:
                    violations.append(f"{py_file.name}: {node.module}")
    assert not violations, violations


def test_g2_to_g6_and_mode_a_b_d_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _sample_bundle()

    # G2–G5
    mutated_solver = copy.deepcopy(bundle["domainViews"]["solver_opt"])
    mutated_solver["records"][0]["solver_objectiveValue"] = 9999.0
    gates = run_app_integration_gates(
        bundle=bundle,
        mutated_view_domain="solver_opt",
        mutated_view_doc=mutated_solver,
    )
    assert gates["overallPassed"] is True, gates

    # G2 篡改包拒绝写盘
    tampered = copy.deepcopy(bundle)
    tampered["hashReceipt"]["inputHashes"]["anchorSha256"] = "0" * 64
    out_dir = tmp_path / "anylo_cases"
    with pytest.raises(AnyloCdmAdapterError) as exc_hash:
        import_anchor_bundle_to_anylo_case(tampered, out_dir, case_id="bad")
    assert exc_hash.value.code == "E_ANCHOR_BUNDLE_HASH_MISMATCH"
    assert not (out_dir / "bad").exists()

    # G6 非生产默认拒绝
    with pytest.raises(AnyloCdmAdapterError) as exc_sim:
        import_anchor_bundle_to_anylo_case(_sample_bundle(data_origin="simulation"), out_dir, case_id="sim")
    assert exc_sim.value.code == "E_NON_PRODUCTION_FORBIDDEN"

    fdl_payload = {
        "calibrationFeedVersion": "fdl-calibration/v1",
        "isProductionCalibration": True,
        "buckets": [
            {
                "roleId": "role-p1",
                "operationDefId": "op-p1",
                "unitMode": "Production",
                "cycleTimeSec": {"sampleCount": 2, "mean": 20.0},
                "changeoverTimeSec": {"sampleCount": 1, "mean": 620.0},
                "yieldMetrics": {"passCount": 1, "failCount": 1, "evaluatedCount": 2, "firstPassYield": 0.5},
            },
            {
                "roleId": "role-p1",
                "operationDefId": None,
                "unitMode": "Changeover",
                "changeoverTimeSec": {"sampleCount": 2, "mean": 900.0},
            },
            {
                "roleId": "role-p1",
                "operationDefId": None,
                "unitMode": "UNKNOWN",
                "changeoverTimeSec": {"sampleCount": 0, "mean": None},
                "yieldMetrics": {"passCount": 1, "failCount": 1, "evaluatedCount": 2, "firstPassYield": 0.5},
            },
        ],
    }

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            data = fdl_payload if "/fdl/calibration" in self.path else bundle
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    try:
        client = CdmUnsReadonlyClient(f"http://127.0.0.1:{port}")
        receipt = fetch_and_import_anchor_bundle(
            client,
            site_id="site-plant",
            output_dir=out_dir,
            case_id="anylo-demo",
        )
        cal = pull_fdl_to_anylo_capacity_calibration(
            client,
            external_id_maps=bundle["externalIdMaps"],
            window_start="2026-12-01T00:00:00Z",
            window_end="2026-12-02T00:00:00Z",
        )
    finally:
        server.shutdown()
        server.server_close()

    assert receipt["rowCounts"]["sites"] == 1
    assert receipt["rowCounts"]["customer_demand_orders"] == 1
    assert cal["readOnly"] is True
    assert cal["rawFeedSummary"]["calibrationFeedVersion"] == "fdl-calibration/v1"
    assert len(cal["capacityFeedbackRows"]) == 1
    row0 = cal["capacityFeedbackRows"][0]
    assert row0["cycleTimeAvgSec"] == 20.0
    assert row0["yieldRate"] == 0.5
    assert row0["yieldBasis"] == "firstPassYield"
    assert row0["yieldCalibrated"] is True
    assert row0["effectiveCapRatio"] == 0.5
    assert len(cal["deviceLevelChangeovers"]) == 1
    assert len(cal["roleLevelUnassignedBuckets"]) == 1

    # 模式 D 回流包保持 anchorSha256 不变且标 simulation + candidate_not_approved
    sim_out = export_anylo_simulation_bundle(
        bundle,
        solver_records=[
            {
                "targetRef": {"kind": "Site", "id": "site-plant", "revision": "rev-001"},
                "solver_objectiveValue": 8888.0,
            }
        ],
        evaluation_summary={"totalCost": 8888.0},
    )
    assert verify_anchor_bundle_local(sim_out).passed is True
    assert (
        sim_out["hashReceipt"]["inputHashes"]["anchorSha256"]
        == bundle["hashReceipt"]["inputHashes"]["anchorSha256"]
    )
    last_asm = sim_out["assumptions"]["assumptions"][-1]
    assert last_asm["dataOrigin"] == "simulation"
    assert last_asm["authorityStatus"] == "candidate_not_approved"
