"""Phase 3 / 3.1：不可变审计清单 ``run_manifest.json``。

每个 headless 任务（求解 / 校验 / 压测 / 参数扫描）在**结束**时都必须原子写出
``<job_dir>/run_manifest.json``——包括失败、不可行、超时与取消。清单写出后**不可改写**
（``write_manifest(..., overwrite=False)`` 命中已存在文件即拒绝），供审计与确定性复跑核验。

强制字段（缺一即视为清单不合格，见 :data:`REQUIRED_MANIFEST_FIELDS`）：

* 身份与时序：``manifest_version`` / ``job_id`` / ``job_type`` / ``status`` /
  ``created_at`` / ``started_at`` / ``finished_at`` / ``elapsed_seconds``；
* 环境：``git_commit``（取不到记 ``unknown``）/ ``python_version`` / ``anylo_version``；
* 口径摘要：``input_sha256`` / ``config_sha256`` / ``output_sha256``
  （NO 任务直接取 ``NoModelInput.fingerprint()`` / ``NoRunConfig.fingerprint()`` /
  ``NoPlanResult.output_fingerprint``，与 :mod:`engine.no.ir` 的规范 SHA-256 口径一致）；
* 求解器与配额：``solver_name`` / ``solver_version`` / ``is_mip`` / ``mip_gap`` / ``seed`` /
  ``timeout_seconds`` / ``max_threads``；
* 门禁与产物：``kpi_publishable`` / ``kpi_gate_reason`` / ``warnings_count`` / ``errors_count`` /
  ``artifact_files``（各产物相对 ``job_dir`` 的路径与 SHA-256）。

补充字段（非强制，用于审计与复跑核验）：``objective_total``（核心目标值）、``solve_status``、
``level``、``input_source``、``error_code`` / ``error_message``、``exit_code``、``rerun_of``。

``artifact_files`` **不包含** ``worker.log``：该日志由父进程协调器持有句柄并持续追加，
清单写出时其内容尚未定稿；日志路径固定为 ``worker.log``，可与清单同目录定位。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MANIFEST_VERSION = "1.0"

#: 任务目录内的固定文件名
REQUEST_FILENAME = "request.json"
RESULT_FILENAME = "result.json"
MANIFEST_FILENAME = "run_manifest.json"
WORKER_LOG_FILENAME = "worker.log"
TABLES_DIRNAME = "tables"

#: 清单强制字段（键必须存在；取值允许为 ``None`` 的字段见各字段语义）
REQUIRED_MANIFEST_FIELDS: tuple[str, ...] = (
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

#: 仓库根（``engine/headless/manifest.py`` → parents[2]）
REPO_ROOT = Path(__file__).resolve().parents[2]


def utc_now_iso() -> str:
    """当前 UTC 时间（ISO-8601，带时区）。"""
    return datetime.now(timezone.utc).isoformat()


def atomic_write_json(path: Path, payload: Any) -> Path:
    """原子写 JSON：同目录临时文件 + ``os.replace``，避免读到半截文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False, default=str)
    with tmp.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    return path


def sha256_file(path: Path) -> str:
    """文件内容 SHA-256（十六进制）。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def artifact_entry(job_dir: Path, rel_path: str) -> dict[str, Any]:
    """单个产物的清单条目（相对路径 + SHA-256 + 字节数）。"""
    target = Path(job_dir) / rel_path
    return {
        "path": rel_path,
        "sha256": sha256_file(target),
        "bytes": int(target.stat().st_size),
    }


def collect_environment(repo_root: Path | None = None) -> dict[str, str]:
    """采集 ``git_commit`` / ``python_version`` / ``anylo_version``。

    ``git`` 不可用或不在仓库内时 ``git_commit`` 记 ``unknown``（不抛异常）。
    """
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    git_commit = "unknown"
    try:
        completed = subprocess.run(  # noqa: S603
            ["git", "rev-parse", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        candidate = (completed.stdout or "").strip()
        if completed.returncode == 0 and candidate:
            git_commit = candidate
    except Exception:  # noqa: BLE001 - 环境采集失败不得影响任务
        git_commit = "unknown"

    try:
        from engine import __version__ as anylo_version
    except Exception:  # noqa: BLE001
        anylo_version = "unknown"

    return {
        "git_commit": git_commit,
        "python_version": platform.python_version(),
        "anylo_version": str(anylo_version),
    }


def build_manifest(
    *,
    job_id: str,
    job_type: str,
    status: str,
    created_at: str,
    started_at: str | None,
    finished_at: str,
    elapsed_seconds: float,
    input_sha256: str | None,
    config_sha256: str | None,
    output_sha256: str | None,
    solver_name: str | None = None,
    solver_version: str | None = None,
    is_mip: bool | None = None,
    mip_gap: float | None = None,
    seed: int | None = None,
    timeout_seconds: float | None = None,
    max_threads: int | None = None,
    kpi_publishable: bool | None = None,
    kpi_gate_reason: str | None = None,
    warnings_count: int = 0,
    errors_count: int = 0,
    artifact_files: Sequence[Mapping[str, Any]] = (),
    environment: Mapping[str, str] | None = None,
    objective_total: float | None = None,
    solve_status: str | None = None,
    level: str | None = None,
    input_source: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    exit_code: int | None = None,
    rerun_of: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """装配清单字典（键顺序稳定；强制字段全部显式落键）。"""
    env = dict(environment) if environment is not None else collect_environment()
    manifest: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "job_id": job_id,
        "job_type": job_type,
        "status": status,
        "created_at": created_at,
        "started_at": started_at,
        "finished_at": finished_at,
        "elapsed_seconds": float(elapsed_seconds),
        "git_commit": str(env.get("git_commit") or "unknown"),
        "python_version": str(env.get("python_version") or platform.python_version()),
        "anylo_version": str(env.get("anylo_version") or "unknown"),
        "input_sha256": input_sha256,
        "config_sha256": config_sha256,
        "output_sha256": output_sha256,
        "solver_name": solver_name,
        "solver_version": solver_version,
        "is_mip": is_mip,
        "mip_gap": mip_gap,
        "seed": seed,
        "timeout_seconds": timeout_seconds,
        "max_threads": max_threads,
        "kpi_publishable": kpi_publishable,
        "kpi_gate_reason": kpi_gate_reason,
        "warnings_count": int(warnings_count),
        "errors_count": int(errors_count),
        "artifact_files": [dict(item) for item in artifact_files],
        # ---- 补充字段（审计与复跑核验用）----
        "objective_total": objective_total,
        "solve_status": solve_status,
        "level": level,
        "input_source": dict(input_source) if input_source is not None else None,
        "error_code": error_code,
        "error_message": error_message,
        "exit_code": exit_code,
        "rerun_of": rerun_of,
    }
    if extra:
        for key, value in extra.items():
            manifest.setdefault(key, value)
    missing = missing_manifest_fields(manifest)
    if missing:
        raise ValueError(f"run_manifest 缺少强制字段：{missing}")
    return manifest


def missing_manifest_fields(manifest: Mapping[str, Any]) -> list[str]:
    """返回缺失的强制字段名（键不存在即缺失；取值为 ``None`` 不算缺失）。"""
    return [name for name in REQUIRED_MANIFEST_FIELDS if name not in manifest]


def read_manifest(path: Path) -> dict[str, Any]:
    """读取清单 JSON。"""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_manifest(job_dir: Path, manifest: Mapping[str, Any], *, overwrite: bool = False) -> Path:
    """原子写出清单；默认**不可改写**（已存在即拒绝）。"""
    missing = missing_manifest_fields(manifest)
    if missing:
        raise ValueError(f"run_manifest 缺少强制字段：{missing}")
    target = Path(job_dir) / MANIFEST_FILENAME
    if target.exists() and not overwrite:
        raise FileExistsError(f"run_manifest 已存在，禁止改写：{target}")
    return atomic_write_json(target, dict(manifest))


def verify_artifact_digests(job_dir: Path, manifest: Mapping[str, Any]) -> list[str]:
    """核验清单登记的产物是否齐全且摘要一致，返回问题列表（空 = 通过）。"""
    problems: list[str] = []
    base = Path(job_dir)
    for item in manifest.get("artifact_files") or ():
        rel = str(item.get("path") or "")
        if not rel:
            problems.append("artifact_files 存在空 path 条目")
            continue
        target = base / rel
        if not target.is_file():
            problems.append(f"产物缺失：{rel}")
            continue
        expected = str(item.get("sha256") or "")
        actual = sha256_file(target)
        if expected and expected != actual:
            problems.append(f"产物摘要不一致：{rel}（清单 {expected[:12]}… / 实际 {actual[:12]}…）")
    return problems


def verify_deterministic_rerun(
    manifest_path: Path,
    *,
    work_dir: Path | None = None,
    python_executable: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = 1800.0,
) -> dict[str, Any]:
    """读入既有 ``run_manifest.json`` 与同目录 ``request.json``，在**新子进程**中重跑一次。

    核验 ``input_sha256`` / ``output_sha256`` 与核心目标值（``objective_total``）是否与原清单
    逐位一致。返回结构化对比结果（``identical`` 为总判定）。
    """
    import tempfile

    source_manifest_path = Path(manifest_path)
    job_dir = source_manifest_path.parent
    original = read_manifest(source_manifest_path)
    request_path = job_dir / REQUEST_FILENAME
    if not request_path.is_file():
        raise FileNotFoundError(f"缺少 {REQUEST_FILENAME}，无法复跑：{request_path}")

    target_dir = Path(work_dir) if work_dir is not None else Path(
        tempfile.mkdtemp(prefix="headless-rerun-")
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    request = json.loads(request_path.read_text(encoding="utf-8"))
    atomic_write_json(target_dir / REQUEST_FILENAME, request)

    command = [
        python_executable or sys.executable,
        "-m",
        "engine.headless.worker_entry",
        "--job-dir",
        str(target_dir),
        "--rerun-of",
        str(original.get("job_id") or ""),
    ]
    child_env = dict(os.environ)
    if env:
        child_env.update({str(k): str(v) for k, v in env.items()})
    existing_pp = child_env.get("PYTHONPATH") or ""
    child_env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)
    )

    log_path = target_dir / WORKER_LOG_FILENAME
    with log_path.open("ab") as log_handle:
        completed = subprocess.run(  # noqa: S603
            command,
            cwd=str(REPO_ROOT),
            env=child_env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout_seconds,
            check=False,
        )

    rerun_manifest_path = target_dir / MANIFEST_FILENAME
    rerun = read_manifest(rerun_manifest_path) if rerun_manifest_path.is_file() else None

    def _same(key: str) -> bool:
        if rerun is None:
            return False
        return original.get(key) == rerun.get(key)

    comparison = {
        "original_manifest": str(source_manifest_path),
        "rerun_dir": str(target_dir),
        "exit_code": int(completed.returncode),
        "rerun_manifest_present": rerun is not None,
        "input_sha256_identical": _same("input_sha256"),
        "config_sha256_identical": _same("config_sha256"),
        "output_sha256_identical": _same("output_sha256"),
        "objective_total_identical": _same("objective_total"),
        "original": {
            "status": original.get("status"),
            "solve_status": original.get("solve_status"),
            "input_sha256": original.get("input_sha256"),
            "config_sha256": original.get("config_sha256"),
            "output_sha256": original.get("output_sha256"),
            "objective_total": original.get("objective_total"),
        },
        "rerun": (
            {
                "status": rerun.get("status"),
                "solve_status": rerun.get("solve_status"),
                "input_sha256": rerun.get("input_sha256"),
                "config_sha256": rerun.get("config_sha256"),
                "output_sha256": rerun.get("output_sha256"),
                "objective_total": rerun.get("objective_total"),
            }
            if rerun is not None
            else None
        ),
    }
    comparison["identical"] = bool(
        comparison["rerun_manifest_present"]
        and comparison["input_sha256_identical"]
        and comparison["output_sha256_identical"]
        and comparison["objective_total_identical"]
    )
    return comparison
