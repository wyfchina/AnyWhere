"""Phase 3 / 3.1：headless 任务的**执行体**（由 ``engine.headless.worker_entry`` 在子进程内调用）。

本模块只做「读请求 → 装配输入 → 执行 → 落盘产物」，**不写 SQLite 状态表**
（状态表统一由父进程协调器 :class:`engine.headless.coordinator.HeadlessJobCoordinator` 读写），
以规避 Windows 下 SQLite 写锁冲突。

支持的任务类型（与 ``engine.storage.repository.HEADLESS_JOB_TYPES`` 一一对应）：

* ``NO_SOLVE``：按 ``level``（L0/L1/L2/L3）编译 IR 并求解，落盘结果表 CSV；
* ``NO_VALIDATE``：只编译不求解（编译期 fail-closed 校验），落盘 IR 摘要；
* ``DES_STRESS``：多 Replication 离散事件仿真压测（``engine.des``）；
* ``BATCH_SWEEP``：在同一子进程内按 ``sweep`` 配置覆盖列表逐个跑 ``NO_SOLVE`` 变体。

输入来源二选一（``request["input"]``）：

* ``{"case_dir": "...", "scenario": "baseline"}`` → :func:`engine.scenario_loader.load_case_scenario`；
* ``{"db_path": "...", "project_id": "...", "scenario_id": "..."}`` →
  :func:`engine.storage.repository.load_bundle_from_db`（L3 的 11 张 NO 规范表也从该库读取）。

诊断性钩子（仅用于取消 / 超时验收，**不参与任何业务口径**）：
``hold_seconds``（执行前阻塞秒数）与 ``hold_child``（额外派生一个同样阻塞的子进程，
用于验证「杀任务 = 杀进程树」）。

3.2 新增（均为可选、默认关闭，不影响 3.1 既有行为）：

* ``input.no_tables_path`` —— 旁路 NO 规范表（``.json`` 或 CSV 目录）；DB 来源自动补齐
  班次阶梯与 11 张 NO 规范表（``load_bundle_from_db`` 不装这些表）；
* ``variant`` —— 批跑变体 overlay（需求乘子 / 关税乘子 / 候选站点三态）；
* ``include_paths`` —— 求解后落盘 :func:`engine.no.postprocess.path_reconstructor.reconstruct_paths`
  的 4 张标准视图（``tables/paths/*.csv``）并在 ``summary.paths`` 给出行数。
"""

from __future__ import annotations

import dataclasses
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.exc import OperationalError

from engine.assumption_compiler import AssumptionCompileError, validate_assumption_block
from engine.headless.inputs import (
    BundleView,
    InputMaterializeError,
    apply_variant_overlay,
    read_no_tables,
)
from engine.headless.manifest import TABLES_DIRNAME, atomic_write_json
from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.compiler_l2 import attach_no_l2
from engine.no.compiler_l3 import compile_no_l3_model_input
from engine.no.contracts import NoRunConfig
from engine.no.des_bridge import (
    DES_OVERLAY_VERSION,
    DesBridgeError,
    build_des_overlay,
    load_no_result_tables,
    pool_iteration_dirname,
    prepare_des_with_overlay,
)
from engine.no.ir import canonical_sha256
from engine.no.kernel import run_no_plan
from engine.no.module_registry import default_modules_for
from engine.no.postprocess.path_reconstructor import reconstruct_paths
from engine.scenario_loader import load_case_scenario
from engine.sop.solver_backend import probe_available_solvers
from engine.storage.repository import (
    NO_SCENARIO_TABLE_NAMES,
    load_bundle_from_db,
    load_no_scenario_tables,
    load_production_shift_tiers,
)

#: 允许的 NO 层级
NO_LEVELS: tuple[str, ...] = ("L0", "L1", "L2", "L3")

#: 4.2-2 NO → DES 桥接产物文件名（显式 overlay + 过滤留痕 + 校验摘要）
DES_OVERLAY_FILENAME = "des_overlay.json"

#: 结果表落盘的文件名净化（仅保留字母数字与 ``_ . -``）
_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9_.-]+")


class JobExecutionError(RuntimeError):
    """任务执行期可归类的失败（携带稳定的 ``error_code``）。"""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


# ---------------------------------------------------------------------------
# 输入与配置
# ---------------------------------------------------------------------------


def _load_bundle_from_db_with_retry(
    db_path: str,
    project_id: str,
    scenario_id: str,
    *,
    attempts: int = 5,
    backoff_seconds: float = 0.5,
) -> Any:
    """从规范工程库读取案例包；遇到 SQLite 锁冲突时短退避重试。

    父进程协调器会写状态库，若输入库与状态库是同一个文件，Windows 下可能出现
    ``database is locked``；因此这里做有限次重试，并在耗尽后以 ``INPUT_DB_LOCKED`` 失败。
    """
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            return load_bundle_from_db(db_path, project_id, scenario_id)
        except (OperationalError, sqlite3.OperationalError) as exc:  # noqa: PERF203
            text = str(exc).lower()
            if "locked" not in text and "busy" not in text:
                raise
            last_error = exc
            time.sleep(backoff_seconds * (attempt + 1))
    raise JobExecutionError(
        "INPUT_DB_LOCKED",
        f"读取输入库持续被锁（{attempts} 次重试后仍失败）：{last_error}",
    )


def load_input_bundle(spec: Mapping[str, Any]) -> tuple[Any, dict[str, Any]]:
    """按 ``input`` 规格装载案例包，返回 ``(bundle, input_source)``。"""
    case_dir = spec.get("case_dir")
    if case_dir:
        path = Path(str(case_dir))
        if not path.is_dir():
            raise JobExecutionError("INPUT_NOT_FOUND", f"case_dir 不存在：{path}")
        scenario = str(spec.get("scenario") or "baseline")
        try:
            bundle = load_case_scenario(path, scenario)
        except Exception as exc:  # noqa: BLE001
            raise JobExecutionError("INPUT_INVALID", f"案例目录装载失败：{exc}") from exc
        return bundle, {
            "source": "case_dir",
            "case_dir": str(path),
            "scenario": scenario,
            "project_id": str(bundle.manifest.case_id),
            "scenario_id": str(bundle.scenario_id),
        }

    db_path = spec.get("db_path")
    project_id = spec.get("project_id")
    scenario_id = spec.get("scenario_id")
    if db_path and project_id and scenario_id:
        bundle = _load_bundle_from_db_with_retry(
            str(db_path), str(project_id), str(scenario_id)
        )
        return bundle, {
            "source": "db",
            "db_path": str(db_path),
            "project_id": str(project_id),
            "scenario_id": str(scenario_id),
        }

    raise JobExecutionError(
        "INPUT_INVALID",
        "input 需提供 case_dir（+scenario）或 db_path + project_id + scenario_id",
    )


def _load_db_extra_with_retry(
    db_path: str,
    project_id: str,
    scenario_id: str,
    *,
    attempts: int = 5,
    backoff_seconds: float = 0.5,
) -> dict[str, Any]:
    """从规范工程库读取班次阶梯与 11 张 NO 规范表（与案例包读取同样做锁冲突重试）。"""
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            extra: dict[str, Any] = {
                "production_shift_tiers": load_production_shift_tiers(
                    db_path, project_id, scenario_id
                )
            }
            tables = load_no_scenario_tables(db_path, project_id, scenario_id)
            for name in NO_SCENARIO_TABLE_NAMES:
                extra[name] = tables[name]
            return extra
        except (OperationalError, sqlite3.OperationalError) as exc:  # noqa: PERF203
            text = str(exc).lower()
            if "locked" not in text and "busy" not in text:
                raise
            last_error = exc
            time.sleep(backoff_seconds * (attempt + 1))
    raise JobExecutionError(
        "INPUT_DB_LOCKED",
        f"读取输入库 NO 规范表持续被锁（{attempts} 次重试后仍失败）：{last_error}",
    )


def resolve_extra_frames(spec: Mapping[str, Any], source: Mapping[str, Any]) -> dict[str, Any]:
    """装配覆盖帧：旁路 NO 规范表 + DB 来源的班次阶梯与 NO 规范表。

    * ``input.no_tables_path``（``.json`` 文件或 CSV 目录）优先级最高；
    * DB 来源自动补齐 ``production_shift_tiers`` 与 11 张 NO 规范表
      （``load_bundle_from_db`` 不装这些表，缺了 L1/L2/L3 会 fail-closed）；
    * 案例目录来源不补齐（缺表按既有契约处理）。
    """
    extra: dict[str, Any] = {}
    no_tables_path = spec.get("no_tables_path")
    if no_tables_path:
        try:
            extra.update(read_no_tables(no_tables_path))
        except InputMaterializeError as exc:
            raise JobExecutionError("INPUT_INVALID", str(exc)) from exc

    if source.get("source") == "db":
        db_extra = _load_db_extra_with_retry(
            str(source["db_path"]), str(source["project_id"]), str(source["scenario_id"])
        )
        for name, frame in db_extra.items():
            extra.setdefault(name, frame)
    return extra


def build_no_config(overrides: Mapping[str, Any] | None) -> NoRunConfig:
    """由请求里的 ``config`` 覆盖构造 ``NoRunConfig``（未知字段 fail-closed）。"""
    fields = dict(overrides or {})
    if isinstance(fields.get("start_date"), str):
        try:
            fields["start_date"] = date.fromisoformat(str(fields["start_date"]))
        except ValueError as exc:
            raise JobExecutionError("CONFIG_INVALID", f"start_date 不是合法 ISO 日期：{exc}") from exc
    allowed = {item.name for item in dataclasses.fields(NoRunConfig)}
    unknown = sorted(set(fields) - allowed)
    if unknown:
        raise JobExecutionError("CONFIG_INVALID", f"未知 NoRunConfig 字段：{unknown}")
    try:
        return NoRunConfig(**fields)
    except (TypeError, ValueError) as exc:
        raise JobExecutionError("CONFIG_INVALID", f"NoRunConfig 构造失败：{exc}") from exc


def compile_no_ir(
    bundle: Any,
    config: NoRunConfig,
    level: str,
    source: Mapping[str, Any],
    *,
    extra: Mapping[str, Any] | None = None,
) -> Any:
    """按层级编译 IR。

    覆盖帧（``extra``）通过 :class:`engine.headless.inputs.BundleView` 挂到 bundle 视图上，
    不改动 CaseBundle 本身；L3 统一走显式 ``no_tables=``（不再二选一读库），
    避免二次读库与变体覆盖丢失。
    """
    view: Any = BundleView(bundle, extra) if extra else bundle
    if level == "L0":
        return compile_no_model_input(view, config)
    if level == "L1":
        return attach_no_l1(compile_no_model_input(view, config), view)
    if level == "L2":
        return attach_no_l2(attach_no_l1(compile_no_model_input(view, config), view), view)
    resolved = {name: (extra or {}).get(name) for name in NO_SCENARIO_TABLE_NAMES}
    return compile_no_l3_model_input(view, config, no_tables=resolved)


def solver_version_of(solver_name: str | None) -> str | None:
    """按求解器 id 取探测到的版本号（取不到返回 ``None``）。"""
    if not solver_name:
        return None
    for item in probe_available_solvers():
        if str(item.get("id")) == str(solver_name):
            version = item.get("version")
            return str(version) if version else None
    return None


# ---------------------------------------------------------------------------
# 产物落盘
# ---------------------------------------------------------------------------


def _safe_table_name(name: str) -> str:
    cleaned = _UNSAFE_FILENAME.sub("_", str(name)).strip("_")
    return cleaned or "table"


def write_result_tables(
    tables: Mapping[str, Any],
    job_dir: Path,
    *,
    subdir: str = TABLES_DIRNAME,
) -> list[str]:
    """把结果表写成 CSV，返回相对 ``job_dir`` 的路径列表（顺序稳定）。"""
    base = Path(job_dir) / subdir
    base.mkdir(parents=True, exist_ok=True)
    rel_paths: list[str] = []
    for name in sorted(tables):
        frame = tables[name]
        target = base / f"{_safe_table_name(name)}.csv"
        frame.to_csv(target, index=False)
        rel_paths.append(f"{subdir}/{target.name}")
    return rel_paths


def _ir_summary(ir: Any) -> dict[str, Any]:
    return {
        "periods": len(ir.periods),
        "nodes": len(ir.nodes),
        "arcs": len(ir.arcs),
        "skus": len(ir.skus),
        "demands": len(ir.demands),
        "inventories": len(ir.inventories),
        "sku_specs": len(ir.sku_specs),
        "bom_links": len(ir.bom_links),
        "manufacturing_edges": len(ir.manufacturing_edges),
        "supply_edges": len(ir.supply_edges),
        "lines": len(ir.lines),
        "warehouses": len(ir.warehouses),
        "transport_pools": len(ir.transport_pools),
        "firm_orders": len(ir.firm_orders),
        "facilities": len(ir.facilities),
        "assets_constraints": len(ir.assets_constraints),
        "capacity_tiers": len(ir.capacity_tiers),
        "business_rules": len(ir.business_rules),
        "tariffs": len(ir.tariffs),
        "piecewise_rates": len(ir.piecewise_rates),
        "revenue_rates": len(ir.revenue_rates),
        "safety_stock_targets": len(ir.safety_stock_targets),
        "outage_windows": len(ir.outage_windows),
        "planning_buckets": len(ir.planning_buckets),
        "carbon_factors": len(ir.carbon_factors),
        "share_bounds": len(ir.share_bounds),
        "assumptions": list(ir.assumptions),
        "warnings": list(ir.warnings),
    }


# ---------------------------------------------------------------------------
# 各类任务
# ---------------------------------------------------------------------------


def _base_payload(job_type: str, level: str | None, source: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        "job_type": job_type,
        "level": level,
        "input_source": dict(source) if source is not None else None,
        "status": "SUCCEEDED",
        "solve_status": None,
        "input_sha256": None,
        "config_sha256": None,
        "output_sha256": None,
        "objective_total": None,
        "solver_name": None,
        "solver_version": None,
        "is_mip": None,
        "mip_gap": None,
        "seed": None,
        "kpi_publishable": None,
        "kpi_gate_reason": None,
        "warnings": [],
        "errors": [],
        "summary": {},
        "artifact_rel_paths": [],
        "error_code": None,
        "error_message": None,
    }


def _assumption_payload_fields(request: Mapping[str, Any]) -> dict[str, Any]:
    """把请求里的假设集留痕块校验后转成 ``result.json`` 字段（缺省不写任何键，行为不变）。"""
    raw = request.get("assumption")
    if raw in (None, {}):
        return {}
    try:
        block = validate_assumption_block(raw)
    except AssumptionCompileError as exc:
        raise JobExecutionError("ASSUMPTION_INVALID", exc.message) from exc
    return {
        "assumption_set_id": block["assumption_set_id"],
        "assumption_version_hash": block["assumption_version_hash"],
        "assumption_set_confirmed": block["assumption_set_confirmed"],
        "applied_assumptions": block["applied_assumptions"],
        "assumption_merge_conflicts": block["merge_conflicts"],
    }


def run_no_job(
    request: Mapping[str, Any],
    job_dir: Path,
    *,
    solve: bool,
    tables_subdir: str = TABLES_DIRNAME,
) -> dict[str, Any]:
    """``NO_SOLVE`` / ``NO_VALIDATE`` 执行体。"""
    level = str(request.get("level") or "L0").upper()
    if level not in NO_LEVELS:
        raise JobExecutionError("UNSUPPORTED_LEVEL", f"不支持的 NO 层级：{level}（可选 {NO_LEVELS}）")

    bundle, source = load_input_bundle(request.get("input") or {})
    config = build_no_config(request.get("config"))
    extra = resolve_extra_frames(request.get("input") or {}, source)
    try:
        extra, applied = apply_variant_overlay(bundle, extra, request.get("variant"), config=config)
    except InputMaterializeError as exc:
        raise JobExecutionError("VARIANT_INVALID", str(exc)) from exc
    payload = _base_payload("NO_SOLVE" if solve else "NO_VALIDATE", level, source)
    payload["variant"] = applied or None
    # 4.2-3：台账驱动求解的版本哈希与逐条留痕（未传 assumption 时不写任何键）
    payload.update(_assumption_payload_fields(request))

    ir = compile_no_ir(bundle, config, level, source, extra=extra)
    payload["input_sha256"] = ir.fingerprint()
    payload["config_sha256"] = config.fingerprint()

    if not solve:
        summary = _ir_summary(ir)
        payload["summary"] = summary
        payload["output_sha256"] = canonical_sha256(summary)
        payload["warnings"] = list(ir.warnings)
        payload["kpi_publishable"] = False
        payload["kpi_gate_reason"] = "仅编译校验（NO_VALIDATE），未求解，KPI 不可发布"
        return payload

    max_threads = int(request.get("max_threads") or 0)
    modules = default_modules_for(ir, config)
    result = run_no_plan(ir, config, modules, max_threads=max_threads)

    rel_paths: list[str] = []
    if bool(request.get("write_tables", True)):
        rel_paths = write_result_tables(result.tables, job_dir, subdir=tables_subdir)
        # 4.2-2：Top-K 解池候选表落盘（iteration=1 等价主结果，>1 写到独立子目录），
        # 供「NO→DES 桥接指定 iteration」与「job→缺口评估指定 iteration」读取
        for candidate in result.solution_pool:
            iteration = int(candidate.iteration)
            if iteration <= 1:
                continue
            rel_paths.extend(
                write_result_tables(
                    candidate.tables,
                    job_dir,
                    subdir=f"{tables_subdir}/{pool_iteration_dirname(iteration)}",
                )
            )

    paths_summary: dict[str, Any] | None = None
    paths_notes: list[str] = []
    if bool(request.get("include_paths")):
        try:
            reconstruction = reconstruct_paths(ir, result)
        except Exception as exc:  # noqa: BLE001 - 还原失败按可归类错误上报
            raise JobExecutionError("PATH_RECONSTRUCT_FAILED", f"全路径还原失败：{exc}") from exc
        path_tables = {
            "path_detail": reconstruction.path_detail,
            "gross_margin": reconstruction.gross_margin,
            "product_profitability": reconstruction.product_profitability,
            "destination_profitability": reconstruction.destination_profitability,
        }
        if bool(request.get("write_tables", True)):
            rel_paths.extend(
                write_result_tables(path_tables, job_dir, subdir=f"{tables_subdir}/paths")
            )
        paths_summary = {name: int(len(frame)) for name, frame in sorted(path_tables.items())}
        paths_notes = [str(item) for item in reconstruction.notes]

    service_summary: dict[str, Any] | None = None
    demand_table = result.tables.get("demand")
    if isinstance(demand_table, pd.DataFrame) and not demand_table.empty:
        demand_qty = float(demand_table["demand_qty"].sum())
        delivered_qty = float(demand_table["delivered_qty"].sum())
        unmet_qty = (
            float(demand_table["unmet_qty"].sum())
            if "unmet_qty" in demand_table.columns
            else max(0.0, demand_qty - delivered_qty)
        )
        service_summary = {
            "demand_qty": demand_qty,
            "delivered_qty": delivered_qty,
            "unmet_qty": unmet_qty,
            "service_level": (delivered_qty / demand_qty) if demand_qty > 0 else 1.0,
        }

    payload.update(
        {
            "solve_status": str(result.status),
            "output_sha256": result.output_fingerprint,
            "objective_total": float(result.objective_total),
            "solver_name": str(result.solver),
            "solver_version": solver_version_of(result.solver),
            "is_mip": bool(result.is_mip),
            "mip_gap": None if result.mip_gap is None else float(result.mip_gap),
            "kpi_publishable": bool(result.kpi_publishable),
            "kpi_gate_reason": str(result.kpi_gate_reason),
            "warnings": list(result.warnings),
            "errors": list(result.diagnostics),
            "artifact_rel_paths": rel_paths,
            "summary": {
                "status": str(result.status),
                "solver": str(result.solver),
                "is_mip": bool(result.is_mip),
                "elapsed_seconds": float(result.elapsed_seconds),
                "mip_gap": None if result.mip_gap is None else float(result.mip_gap),
                "objective_total": float(result.objective_total),
                "objective_check_delta": float(result.objective_check_delta),
                "cost_breakdown": {str(k): float(v) for k, v in result.cost_breakdown.items()},
                "modules": list(result.modules),
                "tables": {
                    name: int(len(frame)) for name, frame in sorted(result.tables.items())
                },
                "diagnostics": list(result.diagnostics),
                "assumptions": list(result.assumptions),
                "warnings": list(result.warnings),
                "input_fingerprint": result.input_fingerprint,
                "config_fingerprint": result.config_fingerprint,
                "output_fingerprint": result.output_fingerprint,
                "kpi_publishable": bool(result.kpi_publishable),
                "kpi_gate_reason": str(result.kpi_gate_reason),
                "iis": result.iis,
                "max_threads": max_threads,
                "paths": paths_summary,
                "paths_notes": paths_notes,
                "service": service_summary,
                "solution_pool": [
                    {
                        "iteration": int(candidate.iteration),
                        "status": str(candidate.status),
                        "objective_total": float(candidate.objective_total),
                        "mip_gap": None if candidate.mip_gap is None else float(candidate.mip_gap),
                        "cost_breakdown": {
                            str(k): float(v) for k, v in candidate.cost_breakdown.items()
                        },
                    }
                    for candidate in result.solution_pool
                ],
                "variant": applied or None,
            },
        }
    )
    return payload


def run_des_stress_job(request: Mapping[str, Any], job_dir: Path) -> dict[str, Any]:
    """``DES_STRESS`` 执行体：多 Replication 离散事件仿真压测。"""
    from engine.des.contracts import DesConfig
    from engine.des.runner import run_des_experiment

    bundle, source = load_input_bundle(request.get("input") or {})
    payload = _base_payload("DES_STRESS", None, source)
    input_spec = request.get("input") or {}

    des_overrides = dict(request.get("des_config") or {})
    max_threads = int(request.get("max_threads") or 0)
    if max_threads > 0:
        des_overrides.setdefault("max_workers", max_threads)
    try:
        config = DesConfig(**des_overrides)
    except Exception as exc:  # noqa: BLE001
        raise JobExecutionError("CONFIG_INVALID", f"DesConfig 构造失败：{exc}") from exc

    # 4.2-2：批跑策略变体（需求乘子 / 候选站点三态等）同样作用于 DES 输入视图
    applied_variant: dict[str, Any] | None = None
    view: Any = bundle
    if request.get("variant"):
        try:
            no_config = build_no_config(request.get("config"))
            extra = resolve_extra_frames(input_spec, source)
            extra, applied_variant = apply_variant_overlay(
                bundle, extra, request.get("variant"), config=no_config
            )
        except JobExecutionError:
            raise
        except InputMaterializeError as exc:
            raise JobExecutionError("VARIANT_INVALID", str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 变体 overlay 失败一律 fail-closed
            raise JobExecutionError("VARIANT_INVALID", f"变体 overlay 失败：{exc}") from exc
        view = BundleView(bundle, extra)

    # 4.2-2：NO → DES 显式桥接 overlay（按 NO 开闭决策过滤站点后再编译 DES 网络）
    rel_paths: list[str] = []
    network: Any = None
    overlay_block: dict[str, Any] | None = None
    overlay_source = request.get("des_overlay_source")
    if overlay_source:
        source_map = dict(overlay_source) if isinstance(overlay_source, Mapping) else {}
        no_job_id = str(source_map.get("no_job_id") or "")
        no_job_dir = source_map.get("no_job_dir")
        raw_iteration = source_map.get("iteration")
        iteration = None if raw_iteration in (None, "") else int(raw_iteration)
        if not no_job_id or not no_job_dir:
            raise JobExecutionError(
                "DES_OVERLAY_INVALID", "des_overlay_source 需提供 no_job_id 与 no_job_dir"
            )
        try:
            no_tables = load_no_result_tables(str(no_job_dir), iteration=iteration)
            overlay = build_des_overlay(
                view.sites,
                site_facility_options=getattr(view, "site_facility_options", None),
                no_result_tables=no_tables,
                iteration=iteration,
            )
            prepared = prepare_des_with_overlay(view, overlay)
        except DesBridgeError as exc:
            raise JobExecutionError(exc.error_code, exc.message) from exc
        view = prepared.view
        network = prepared.network
        overlay_block = {
            "overlay_version": DES_OVERLAY_VERSION,
            "source": {"no_job_id": no_job_id, "no_job_dir": str(no_job_dir), "iteration": iteration},
            "des_overlay": prepared.overlay.as_dict(),
            "filter": prepared.filter_trace,
            "validation": prepared.validation,
        }
        atomic_write_json(Path(job_dir) / DES_OVERLAY_FILENAME, overlay_block)
        rel_paths.append(DES_OVERLAY_FILENAME)

    result = run_des_experiment(
        view, config=config, run_id=str(request.get("job_id") or ""), network=network
    )

    otif_values = [float(item.get("otif_ratio") or 0.0) for item in result.replications_summary]
    ttr_values = [float(item.get("alx_ttr_days") or 0.0) for item in result.replications_summary]
    triggered_ttr = [
        float(item.get("alx_ttr_days") or 0.0)
        for item in result.replications_summary
        if int(item.get("events_triggered_count") or 0) > 0
    ]
    otif_band = (
        {
            "mean": round(float(np.mean(otif_values)), 4),
            "p10": round(float(np.percentile(otif_values, 10)), 4),
            "p50": round(float(np.percentile(otif_values, 50)), 4),
            "p90": round(float(np.percentile(otif_values, 90)), 4),
        }
        if otif_values
        else None
    )
    ttr_band = (
        {
            "mean_days": round(float(np.mean(ttr_values)), 3),
            "p50_days": round(float(np.percentile(ttr_values, 50)), 3),
            "p90_days": round(float(np.percentile(ttr_values, 90)), 3),
            "max_days": round(float(np.max(ttr_values)), 3),
            "triggered_mean_days": round(float(np.mean(triggered_ttr)), 3) if triggered_ttr else 0.0,
            "trigger_rate": round(len(triggered_ttr) / max(1, len(ttr_values)), 4),
        }
        if ttr_values
        else None
    )

    summary = {
        "run_id": str(result.run_id),
        "scenario_id": str(result.scenario_id),
        "n_replications": int(result.n_replications),
        "elapsed_seconds": float(result.elapsed_seconds),
        "orders_per_second": float(result.orders_per_second),
        "total_cost": float(result.total_cost),
        "pnl_balanced": bool(result.pnl_balanced),
        "pnl": {str(k): float(v) for k, v in result.pnl.items()},
        "service_level_summary": {
            str(k): float(v) for k, v in result.service_level_summary.items()
        },
        "inventory_summary": {str(k): float(v) for k, v in result.inventory_summary.items()},
        "lead_time_summary": {str(k): float(v) for k, v in result.lead_time_summary.items()},
        "fulfillment_summary": {
            str(k): float(v) for k, v in result.fulfillment_summary.items()
        },
        "co2_total": float(result.co2_total),
        "backlog_orders_count": int(result.backlog_orders_count),
        "max_backlog_hours": float(result.max_backlog_hours),
        "production_orders_total": int(result.production_orders_total),
        "production_orders_completed": int(result.production_orders_completed),
        "total_produced_qty": float(result.total_produced_qty),
        "events_triggered_count": int(result.events_triggered_count),
        "base_seed": int(config.base_seed),
        "parallel_mode": str(config.parallel_mode),
        "max_workers": int(config.max_workers),
        "otif_band": otif_band,
        "ttr_band": ttr_band,
    }
    if applied_variant:
        summary["variant"] = applied_variant
    if overlay_block is not None:
        summary["des_overlay"] = overlay_block
    payload_update: dict[str, Any] = {
        "solve_status": "COMPLETED",
        "output_sha256": canonical_sha256(summary),
        "objective_total": float(result.total_cost),
        "solver_name": "DES_KERNEL",
        "solver_version": _engine_version(),
        "is_mip": False,
        "mip_gap": None,
        "seed": int(config.base_seed),
        "kpi_publishable": bool(result.pnl_balanced),
        "kpi_gate_reason": (
            "DES 压测完成，P&L 自洽"
            if result.pnl_balanced
            else "DES 压测完成，但 P&L 未自洽，KPI 不可发布"
        ),
        "warnings": [],
        "errors": [],
        "summary": summary,
    }
    if applied_variant:
        payload_update["variant"] = applied_variant
    if overlay_block is not None:
        payload_update["artifact_rel_paths"] = rel_paths
        payload_update["input_sha256"] = canonical_sha256(
            {
                "source": overlay_block["source"],
                "des_overlay": overlay_block["des_overlay"],
                "sites_kept": overlay_block["validation"].get("sites_kept") or [],
            }
        )
        payload_update["config_sha256"] = canonical_sha256({"des_config": des_overrides})
    payload.update(payload_update)
    return payload


def _engine_version() -> str:
    try:
        from engine import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return "unknown"


def run_batch_sweep_job(request: Mapping[str, Any], job_dir: Path) -> dict[str, Any]:
    """``BATCH_SWEEP`` 执行体：在同一子进程内按 ``sweep`` 逐个跑 ``NO_SOLVE`` 变体。"""
    base = dict(request.get("base") or {})
    sweep: Sequence[Mapping[str, Any]] = list(request.get("sweep") or ())
    if not sweep:
        raise JobExecutionError("CONFIG_INVALID", "BATCH_SWEEP 需要非空 sweep 列表")

    first_source: Mapping[str, Any] | None = None
    variants: list[dict[str, Any]] = []
    warnings: list[str] = []
    errors: list[str] = []
    artifact_rel_paths: list[str] = []

    for index, overrides in enumerate(sweep):
        variant_request = dict(base)
        merged_config = dict(base.get("config") or {})
        merged_config.update(dict((overrides or {}).get("config") or {}))
        variant_request["config"] = merged_config
        if (overrides or {}).get("level"):
            variant_request["level"] = overrides["level"]
        if (overrides or {}).get("input"):
            variant_request["input"] = overrides["input"]
        variant_request["max_threads"] = request.get("max_threads")
        variant_request["job_id"] = request.get("job_id")

        subdir = f"{TABLES_DIRNAME}/variant_{index:02d}"
        variant = run_no_job(variant_request, job_dir, solve=True, tables_subdir=subdir)
        if first_source is None:
            first_source = variant.get("input_source")
        variants.append(
            {
                "index": index,
                "overrides": dict(overrides or {}),
                "level": variant.get("level"),
                "solve_status": variant.get("solve_status"),
                "objective_total": variant.get("objective_total"),
                "input_sha256": variant.get("input_sha256"),
                "config_sha256": variant.get("config_sha256"),
                "output_sha256": variant.get("output_sha256"),
                "solver_name": variant.get("solver_name"),
                "is_mip": variant.get("is_mip"),
                "mip_gap": variant.get("mip_gap"),
                "kpi_publishable": variant.get("kpi_publishable"),
                "kpi_gate_reason": variant.get("kpi_gate_reason"),
                "artifact_rel_paths": list(variant.get("artifact_rel_paths") or ()),
            }
        )
        warnings.extend(str(item) for item in variant.get("warnings") or ())
        errors.extend(str(item) for item in variant.get("errors") or ())
        artifact_rel_paths.extend(variant.get("artifact_rel_paths") or ())

    digest_payload = [
        {
            "index": item["index"],
            "input_sha256": item["input_sha256"],
            "config_sha256": item["config_sha256"],
            "output_sha256": item["output_sha256"],
            "objective_total": item["objective_total"],
        }
        for item in variants
    ]
    first = variants[0]
    payload = _base_payload("BATCH_SWEEP", first.get("level"), first_source)
    payload.update(
        {
            "solve_status": "COMPLETED",
            "output_sha256": canonical_sha256(digest_payload),
            "objective_total": first.get("objective_total"),
            "solver_name": first.get("solver_name"),
            "solver_version": solver_version_of(first.get("solver_name")),
            "is_mip": first.get("is_mip"),
            "mip_gap": first.get("mip_gap"),
            "kpi_publishable": all(bool(item["kpi_publishable"]) for item in variants),
            "kpi_gate_reason": (
                "全部变体 KPI 可发布"
                if all(bool(item["kpi_publishable"]) for item in variants)
                else "存在 KPI 不可发布的变体（详见 result.json 的 variants）"
            ),
            "warnings": warnings,
            "errors": errors,
            "artifact_rel_paths": artifact_rel_paths,
            "summary": {"variants": variants, "variant_count": len(variants)},
        }
    )
    return payload


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def apply_diagnostic_hold(request: Mapping[str, Any]) -> None:
    """诊断性阻塞钩子（``hold_seconds`` / ``hold_child``），仅用于取消与超时验收。"""
    hold_seconds = float(request.get("hold_seconds") or 0.0)
    if hold_seconds <= 0:
        return
    if bool(request.get("hold_child")):
        child = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", f"import time; time.sleep({hold_seconds})"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print(f"[headless] hold_child_pid={child.pid}", flush=True)
    print(f"[headless] hold_seconds={hold_seconds}", flush=True)
    time.sleep(hold_seconds)
    print("[headless] hold released", flush=True)


def execute_request(request: Mapping[str, Any], *, job_dir: Path) -> dict[str, Any]:
    """按 ``job_type`` 执行一次任务，返回结果载荷（供 worker 写 ``result.json`` 与清单）。"""
    apply_diagnostic_hold(request)
    job_type = str(request.get("job_type") or "")
    if job_type == "NO_SOLVE":
        return run_no_job(request, Path(job_dir), solve=True)
    if job_type == "NO_VALIDATE":
        return run_no_job(request, Path(job_dir), solve=False)
    if job_type == "DES_STRESS":
        return run_des_stress_job(request, Path(job_dir))
    if job_type == "BATCH_SWEEP":
        return run_batch_sweep_job(request, Path(job_dir))
    raise JobExecutionError("UNSUPPORTED_JOB_TYPE", f"不支持的 headless 任务类型：{job_type}")
