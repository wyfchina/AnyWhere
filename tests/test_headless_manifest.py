"""Phase 3 / 3.1：``run_manifest.json`` 审计底座与 3.2 鉴权预留的单元验收。

覆盖：

* 清单强制字段与规格逐项对齐（含 :data:`REQUIRED_MANIFEST_FIELDS` 与规格清单一致）；
* 清单**不可改写**（``write_manifest`` 命中已存在文件即拒绝）；
* 原子写（临时文件 + ``os.replace``，不留残余临时文件）；
* 产物摘要核验（篡改 / 缺失即报问题）；
* 环境采集（``git_commit`` / ``python_version`` / ``anylo_version``）；
* ``ANYLO_API_TOKENS`` 鉴权策略（未配置仅放行本机回环；配置后强制 Bearer Token）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.headless.auth import ApiTokenPolicy, extract_bearer_token
from engine.headless.manifest import (
    MANIFEST_FILENAME,
    MANIFEST_VERSION,
    REQUIRED_MANIFEST_FIELDS,
    artifact_entry,
    atomic_write_json,
    build_manifest,
    collect_environment,
    missing_manifest_fields,
    read_manifest,
    verify_artifact_digests,
    write_manifest,
)

#: 用户规格中列出的强制字段（逐项对齐，防止实现漏项）
SPEC_REQUIRED_FIELDS = (
    "manifest_version",
    "job_id",
    "job_type",
    "status",
    "created_at",
    "started_at",
    "finished_at",
    "elapsed_seconds",
    "git_commit",
    "python_version",
    "anylo_version",
    "input_sha256",
    "config_sha256",
    "output_sha256",
    "solver_name",
    "solver_version",
    "is_mip",
    "mip_gap",
    "seed",
    "timeout_seconds",
    "max_threads",
    "kpi_publishable",
    "kpi_gate_reason",
    "warnings_count",
    "errors_count",
    "artifact_files",
)


def _manifest(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "job_id": "JOB_UNIT_1",
        "job_type": "NO_SOLVE",
        "status": "SUCCEEDED",
        "created_at": "2026-12-26T00:00:00+00:00",
        "started_at": "2026-12-26T00:00:01+00:00",
        "finished_at": "2026-12-26T00:00:02+00:00",
        "elapsed_seconds": 1.0,
        "input_sha256": "a" * 64,
        "config_sha256": "b" * 64,
        "output_sha256": "c" * 64,
        "solver_name": "GUROBI",
        "solver_version": "12.0.0",
        "is_mip": False,
        "mip_gap": None,
        "seed": None,
        "timeout_seconds": 60.0,
        "max_threads": 2,
        "kpi_publishable": True,
        "kpi_gate_reason": "通过",
        "warnings_count": 0,
        "errors_count": 0,
        "artifact_files": [],
    }
    payload.update(overrides)
    return build_manifest(**payload)  # type: ignore[arg-type]


def test_required_fields_match_spec() -> None:
    assert set(SPEC_REQUIRED_FIELDS) == set(REQUIRED_MANIFEST_FIELDS)
    assert len(REQUIRED_MANIFEST_FIELDS) == len(SPEC_REQUIRED_FIELDS)


def test_build_manifest_contains_all_required_fields() -> None:
    manifest = _manifest()
    assert missing_manifest_fields(manifest) == []
    assert manifest["manifest_version"] == MANIFEST_VERSION
    assert manifest["git_commit"]  # 环境采集非空
    assert manifest["python_version"]
    assert manifest["anylo_version"]
    assert manifest["objective_total"] is None  # 补充字段存在


def test_missing_required_field_is_detected(tmp_path: Path) -> None:
    manifest = _manifest()
    manifest.pop("input_sha256")
    assert missing_manifest_fields(manifest) == ["input_sha256"]
    with pytest.raises(ValueError, match="input_sha256"):
        write_manifest(tmp_path, manifest)
    assert not (tmp_path / MANIFEST_FILENAME).exists()


def test_write_manifest_is_immutable(tmp_path: Path) -> None:
    manifest = _manifest()
    written = write_manifest(tmp_path, manifest)
    assert written == tmp_path / MANIFEST_FILENAME
    assert read_manifest(written)["job_id"] == "JOB_UNIT_1"
    with pytest.raises(FileExistsError):
        write_manifest(tmp_path, _manifest(status="FAILED"))
    # 覆盖必须显式授权
    write_manifest(tmp_path, _manifest(status="FAILED"), overwrite=True)
    assert read_manifest(written)["status"] == "FAILED"


def test_atomic_write_json_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "payload.json"
    atomic_write_json(target, {"中文": 1, "nested": {"b": 2, "a": 3}})
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "中文": 1,
        "nested": {"b": 2, "a": 3},
    }
    assert [item.name for item in tmp_path.iterdir()] == ["payload.json"]


def test_verify_artifact_digests_detects_tampering(tmp_path: Path) -> None:
    (tmp_path / "result.json").write_text('{"ok": true}', encoding="utf-8")
    manifest = _manifest(artifact_files=[artifact_entry(tmp_path, "result.json")])
    assert verify_artifact_digests(tmp_path, manifest) == []

    (tmp_path / "result.json").write_text('{"ok": false}', encoding="utf-8")
    problems = verify_artifact_digests(tmp_path, manifest)
    assert problems and "摘要不一致" in problems[0]

    (tmp_path / "result.json").unlink()
    problems = verify_artifact_digests(tmp_path, manifest)
    assert problems and "产物缺失" in problems[0]


def test_collect_environment_reports_versions() -> None:
    env = collect_environment()
    assert env["python_version"]
    assert env["anylo_version"]
    assert isinstance(env["git_commit"], str) and env["git_commit"]


# ---------------------------------------------------------------------------
# 3.2 鉴权预留
# ---------------------------------------------------------------------------


def test_extract_bearer_token() -> None:
    assert extract_bearer_token("Bearer abc123") == "abc123"
    assert extract_bearer_token("bearer abc123") == "abc123"
    assert extract_bearer_token("Basic abc123") is None
    assert extract_bearer_token("Bearer ") is None
    assert extract_bearer_token(None) is None


def test_policy_without_tokens_allows_loopback_only() -> None:
    policy = ApiTokenPolicy.from_env({})
    assert policy.configured is False
    assert policy.authorize(client_host="127.0.0.1").allowed is True
    assert policy.authorize(client_host="::1").allowed is True
    denied = policy.authorize(client_host="10.1.2.3")
    assert denied.allowed is False
    assert denied.reason == "token_required_non_loopback"


def test_policy_with_tokens_requires_bearer() -> None:
    policy = ApiTokenPolicy.from_env({"ANYLO_API_TOKENS": "tok-a, tok-b"})
    assert policy.configured is True
    # 即使本机回环也必须带 token
    assert policy.authorize(client_host="127.0.0.1").allowed is False
    assert policy.authorize(client_host="127.0.0.1").reason == "missing_bearer_token"
    assert policy.authorize(client_host="127.0.0.1", authorization_header="Bearer tok-a").allowed
    assert policy.authorize(client_host="10.0.0.9", authorization_header="Bearer tok-b").allowed
    wrong = policy.authorize(client_host="127.0.0.1", authorization_header="Bearer nope")
    assert wrong.allowed is False
    assert wrong.reason == "token_not_in_allowlist"


def test_policy_requires_token_flag() -> None:
    assert ApiTokenPolicy.from_env({}).requires_token("127.0.0.1") is False
    assert ApiTokenPolicy.from_env({}).requires_token("192.168.0.5") is True
    assert ApiTokenPolicy.from_env({"ANYLO_API_TOKENS": "t"}).requires_token("127.0.0.1") is True
