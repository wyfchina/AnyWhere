"""Phase 4 / 4.2-2：已解 NO job（可选附带 DES job）→ ``PlanFinancials`` → ``evaluate_financial_gap``。

确定性适配层（零 DB、零求解）：只读 job 产物（``result.json`` + ``tables/*.csv``），复用 4.1-1
的 :func:`engine.no.postprocess.financial_gap.plan_financials_from_no_result` 与
:func:`engine.no.postprocess.financial_gap.evaluate_financial_gap`，不另立口径：

* 经营缺口是业务事实，**绝不改写** ``NoPlanResult.kpi_publishable`` / ``kpi_gate_reason``；
  口径残缺只通过 ``gap_publishable`` / ``gap_gate_reason`` 阻断发布；
* 解池候选（``iteration``）：iteration = 1 等价最优解（读主结果表）；``> 1`` 读
  ``tables/pool_iter_XX/``（由 4.2-2 起 NO_SOLVE 落盘）+ ``summary.solution_pool`` 的
  ``cost_breakdown``；未单独跑 KPI 门禁的候选 ``kpi_publishable = None`` 并显式注明；
* 附带 DES job 时**必须**是带 NO→DES 桥接 overlay 来源的压测结果，且
  ``des_overlay.source.no_job_id`` / ``iteration`` 必须与本方案一致，否则 fail-closed
  （避免把别的方案的 OTIF 张冠李戴）。
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from engine.no.des_bridge import pool_iteration_dirname
from engine.no.postprocess.financial_gap import PlanFinancials, plan_financials_from_no_result
from engine.no.postprocess.path_reconstructor import PathReconstruction

GAP_ADAPTER_VERSION = "4.2-2.1"

#: 已解 NO 状态集合（与 NO 内核一致）
SOLVED_STATUSES: tuple[str, ...] = ("OPTIMAL", "FEASIBLE")

#: 错误码
ERR_NO_JOB_INVALID = "NO_JOB_INVALID"
ERR_NO_JOB_NOT_SOLVED = "NO_JOB_NOT_SOLVED"
ERR_NO_RESULT_MISSING = "NO_JOB_RESULT_MISSING"
ERR_POOL_ITERATION_NOT_FOUND = "NO_POOL_ITERATION_NOT_FOUND"
ERR_POOL_ITERATION_ARTIFACTS_MISSING = "POOL_ITERATION_ARTIFACTS_MISSING"
ERR_DES_JOB_INVALID = "DES_JOB_INVALID"
ERR_DES_JOB_NOT_SUCCEEDED = "DES_JOB_NOT_SUCCEEDED"
ERR_DES_JOB_NOT_BRIDGED = "DES_JOB_NOT_BRIDGED"
ERR_DES_JOB_PLAN_MISMATCH = "DES_JOB_PLAN_MISMATCH"
ERR_PLAN_SPEC_INVALID = "PLAN_SPEC_INVALID"

#: 全路径还原 4 视图文件名
_PATH_VIEWS: tuple[str, ...] = (
    "path_detail",
    "gross_margin",
    "product_profitability",
    "destination_profitability",
)


class JobFinancialsError(ValueError):
    """job → 缺口评估适配的显式 fail-closed 错误（带稳定错误码与结构化明细）。"""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(f"ERROR[{error_code}]：{message}")
        self.error_code = error_code
        self.message = message
        self.detail = dict(detail or {})

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.error_code, "message": self.message, "detail": self.detail}


# ---------------------------------------------------------------------------
# 产物读取
# ---------------------------------------------------------------------------


def _read_json(path: Path, *, error_code: str, what: str) -> dict[str, Any]:
    if not path.is_file():
        raise JobFinancialsError(error_code, f"{what}不存在：{path}", detail={"path": str(path)})
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise JobFinancialsError(error_code, f"{what}读取失败：{path}（{exc}）") from exc
    if not isinstance(payload, dict):
        raise JobFinancialsError(error_code, f"{what}必须是 JSON 对象：{path}")
    return payload


def _read_tables_dir(directory: Path) -> dict[str, pd.DataFrame]:
    if not directory.is_dir():
        return {}
    frames: dict[str, pd.DataFrame] = {}
    for csv_path in sorted(directory.glob("*.csv")):
        frames[csv_path.stem] = pd.read_csv(csv_path, keep_default_na=True)
    return frames


def _load_reconstruction(job_dir: Path, summary: Mapping[str, Any]) -> PathReconstruction | None:
    paths_dir = job_dir / "tables" / "paths"
    if not (paths_dir / "path_detail.csv").is_file():
        return None
    frames = {
        name: pd.read_csv(paths_dir / f"{name}.csv", keep_default_na=True)
        if (paths_dir / f"{name}.csv").is_file()
        else pd.DataFrame()
        for name in _PATH_VIEWS
    }
    notes = tuple(str(item) for item in (summary.get("paths_notes") or ()))
    return PathReconstruction(notes=notes, **frames)


# ---------------------------------------------------------------------------
# 快照
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NoJobSnapshot:
    """已解 NO job 产物的确定性快照（只读）。"""

    job_id: str
    solve_status: str
    iteration: int | None
    summary: dict[str, Any]
    tables: dict[str, pd.DataFrame]
    cost_breakdown: dict[str, float]
    kpi_publishable: bool | None
    kpi_gate_reason: str
    reconstruction: PathReconstruction | None
    pool_iterations: tuple[int, ...]
    variant: dict[str, Any] | None


@dataclass(frozen=True)
class DesJobSnapshot:
    """DES 压测 job 产物的确定性快照（只读）。"""

    job_id: str
    summary: dict[str, Any]
    otif_band: dict[str, Any] | None
    ttr_band: dict[str, Any] | None
    kpi_publishable: bool | None
    kpi_gate_reason: str
    overlay_source: dict[str, Any] | None
    variant: dict[str, Any] | None


def _pool_entries(summary: Mapping[str, Any]) -> list[dict[str, Any]]:
    pool = summary.get("solution_pool") or []
    if not isinstance(pool, (list, tuple)):
        return []
    return [dict(item) for item in pool if isinstance(item, Mapping)]


def load_no_job_snapshot(
    job_dir: str | Path,
    *,
    iteration: int | None = None,
    job_id: str = "",
) -> NoJobSnapshot:
    """装载已解 NO job 的结果产物；未解 / 不可行 / 解池越界一律 fail-closed。"""
    root = Path(job_dir)
    result = _read_json(root / "result.json", error_code=ERR_NO_RESULT_MISSING, what="NO 结果 result.json")
    payload_job_id = str(job_id or result.get("job_id") or root.name)
    job_type = str(result.get("job_type") or "")
    if job_type and job_type != "NO_SOLVE":
        raise JobFinancialsError(
            ERR_NO_JOB_INVALID,
            f"仅支持 NO_SOLVE 任务结果，实际 job_type={job_type}（{payload_job_id}）",
            detail={"job_id": payload_job_id, "job_type": job_type},
        )
    status = str(result.get("status") or "")
    solve_status = str(result.get("solve_status") or (result.get("summary") or {}).get("status") or "")
    if status != "SUCCEEDED" or solve_status not in SOLVED_STATUSES:
        raise JobFinancialsError(
            ERR_NO_JOB_NOT_SOLVED,
            (
                f"NO 任务未产出已解方案（status={status}, solve_status={solve_status or '未知'}）："
                "缺口评估只接受 OPTIMAL / FEASIBLE 的已解结果"
            ),
            detail={
                "job_id": payload_job_id,
                "status": status,
                "solve_status": solve_status,
                "error_code": result.get("error_code"),
            },
        )
    summary = dict(result.get("summary") or {})
    pool = _pool_entries(summary)
    pool_iterations = tuple(int(item["iteration"]) for item in pool if "iteration" in item)
    variant = result.get("variant") or summary.get("variant")
    if variant is not None and not isinstance(variant, dict):
        variant = dict(variant) if isinstance(variant, Mapping) else None

    def _main_snapshot() -> NoJobSnapshot:
        tables = _read_tables_dir(root / "tables")
        if not tables:
            raise JobFinancialsError(
                ERR_NO_RESULT_MISSING,
                f"NO 结果明细表缺失（tables/*.csv）：{root}",
                detail={"job_id": payload_job_id},
            )
        kpi_publishable = result.get("kpi_publishable")
        return NoJobSnapshot(
            job_id=payload_job_id,
            solve_status=solve_status,
            iteration=None,
            summary=summary,
            tables=tables,
            cost_breakdown={str(k): float(v) for k, v in (summary.get("cost_breakdown") or {}).items()},
            kpi_publishable=None if kpi_publishable is None else bool(kpi_publishable),
            kpi_gate_reason=str(result.get("kpi_gate_reason") or ""),
            reconstruction=_load_reconstruction(root, summary),
            pool_iterations=pool_iterations,
            variant=variant,
        )

    if iteration is None:
        return _main_snapshot()
    it = int(iteration)
    if it < 1:
        raise JobFinancialsError(
            ERR_POOL_ITERATION_NOT_FOUND,
            f"解池 iteration 必须是不小于 1 的整数：{iteration}",
            detail={"job_id": payload_job_id, "iteration": iteration},
        )
    if it not in pool_iterations:
        raise JobFinancialsError(
            ERR_POOL_ITERATION_NOT_FOUND,
            (
                f"NO 任务 {payload_job_id} 的解池中没有 iteration={it}"
                f"（该任务可选解池：{list(pool_iterations) or '无（未开启 solution_pool_size>1）'}）；"
                "请省略 iteration 使用最优解，或改用已产出的候选 iteration"
            ),
            detail={"job_id": payload_job_id, "iteration": it, "pool_iterations": list(pool_iterations)},
        )
    if it == 1:
        return dataclasses.replace(_main_snapshot(), iteration=1)
    tables_dir = root / "tables" / pool_iteration_dirname(it)
    tables = _read_tables_dir(tables_dir)
    if not tables:
        raise JobFinancialsError(
            ERR_POOL_ITERATION_ARTIFACTS_MISSING,
            (
                f"候选解 iteration={it} 的结果明细表未落盘（{tables_dir}）："
                "该任务可能由旧版本产出或未开启 write_tables；请重跑 NO（4.2-2 起解池候选表随任务落盘）"
            ),
            detail={"job_id": payload_job_id, "iteration": it, "tables_dir": str(tables_dir)},
        )
    entry = next((item for item in pool if int(item.get("iteration", 0)) == it), {})
    cost_breakdown = {
        str(k): float(v) for k, v in (entry.get("cost_breakdown") or {}).items()
    } if isinstance(entry.get("cost_breakdown"), Mapping) else {}
    return NoJobSnapshot(
        job_id=payload_job_id,
        solve_status=str(entry.get("status") or solve_status),
        iteration=it,
        summary=summary,
        tables=tables,
        cost_breakdown=cost_breakdown,
        kpi_publishable=None,
        kpi_gate_reason=(
            f"候选解池 iteration={it}：未单独执行 KPI 发布门禁（仅最优解携带 kpi_publishable），"
            "不继承最优解门禁结论"
        ),
        reconstruction=None,
        pool_iterations=pool_iterations,
        variant=variant,
    )


def load_des_job_snapshot(job_dir: str | Path, *, job_id: str = "") -> DesJobSnapshot:
    """装载 DES 压测 job 的结果产物（只接受 SUCCEEDED 的 DES_STRESS）。"""
    root = Path(job_dir)
    result = _read_json(root / "result.json", error_code=ERR_NO_RESULT_MISSING, what="DES 结果 result.json")
    payload_job_id = str(job_id or result.get("job_id") or root.name)
    job_type = str(result.get("job_type") or "")
    if job_type and job_type != "DES_STRESS":
        raise JobFinancialsError(
            ERR_DES_JOB_INVALID,
            f"附带 DES job 必须是 DES_STRESS 任务结果，实际 job_type={job_type}（{payload_job_id}）",
            detail={"job_id": payload_job_id, "job_type": job_type},
        )
    status = str(result.get("status") or "")
    if status != "SUCCEEDED":
        raise JobFinancialsError(
            ERR_DES_JOB_NOT_SUCCEEDED,
            f"DES 压测任务未成功结束（status={status}, error={result.get('error_code')}）：{payload_job_id}",
            detail={"job_id": payload_job_id, "status": status, "error_code": result.get("error_code")},
        )
    summary = dict(result.get("summary") or {})
    overlay = summary.get("des_overlay")
    overlay_source = None
    if isinstance(overlay, Mapping) and isinstance(overlay.get("source"), Mapping):
        overlay_source = {
            "no_job_id": overlay["source"].get("no_job_id"),
            "iteration": overlay["source"].get("iteration"),
        }
    kpi_publishable = result.get("kpi_publishable")
    return DesJobSnapshot(
        job_id=payload_job_id,
        summary=summary,
        otif_band=summary.get("otif_band") if isinstance(summary.get("otif_band"), dict) else None,
        ttr_band=summary.get("ttr_band") if isinstance(summary.get("ttr_band"), dict) else None,
        kpi_publishable=None if kpi_publishable is None else bool(kpi_publishable),
        kpi_gate_reason=str(result.get("kpi_gate_reason") or ""),
        overlay_source=overlay_source,
        variant=summary.get("variant") if isinstance(summary.get("variant"), dict) else None,
    )


# ---------------------------------------------------------------------------
# 适配：NO job（可选 DES job）→ PlanFinancials
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _NoResultView:
    """喂给 ``plan_financials_from_no_result`` 的只读结果视图（字段名与 NoPlanResult 对齐）。"""

    tables: Mapping[str, pd.DataFrame]
    cost_breakdown: Mapping[str, float]
    kpi_publishable: bool | None
    kpi_gate_reason: str


def _norm_iteration_key(iteration: Any) -> int | None:
    if iteration in (None, ""):
        return None
    value = int(iteration)
    return None if value == 1 else value


def plan_financials_from_job(
    no_snapshot: NoJobSnapshot,
    *,
    plan_id: str | None = None,
    label: str = "",
    des_snapshot: DesJobSnapshot | None = None,
) -> PlanFinancials:
    """把已解 NO job 快照（可选附带 DES job 快照）确定性适配成 ``PlanFinancials``。"""
    resolved_plan_id = str(plan_id or "").strip()
    if not resolved_plan_id:
        resolved_plan_id = (
            no_snapshot.job_id
            if no_snapshot.iteration in (None, 1)
            else f"{no_snapshot.job_id}#iter{int(no_snapshot.iteration):02d}"
        )
    des_summary: dict[str, Any] | None = None
    if des_snapshot is not None:
        if des_snapshot.overlay_source is None:
            raise JobFinancialsError(
                ERR_DES_JOB_NOT_BRIDGED,
                (
                    f"附带 DES job {des_snapshot.job_id} 未带 NO→DES 桥接 overlay 来源（普通 DES 压测结果）"
                    "，其网络未按 NO 开闭决策过滤，不能作为该 NO 方案的 OTIF 口径；"
                    "请改用 des/from-no 针对该 NO 任务发起的压测 job"
                ),
                detail={"des_job_id": des_snapshot.job_id, "no_job_id": no_snapshot.job_id},
            )
        source = des_snapshot.overlay_source
        if str(source.get("no_job_id") or "") != no_snapshot.job_id:
            raise JobFinancialsError(
                ERR_DES_JOB_PLAN_MISMATCH,
                (
                    f"附带 DES job {des_snapshot.job_id} 来自 NO 任务 {source.get('no_job_id')}，"
                    f"与当前方案 NO 任务 {no_snapshot.job_id} 不一致"
                ),
                detail={"des_job_id": des_snapshot.job_id, "no_job_id": no_snapshot.job_id},
            )
        if _norm_iteration_key(source.get("iteration")) != _norm_iteration_key(no_snapshot.iteration):
            raise JobFinancialsError(
                ERR_DES_JOB_PLAN_MISMATCH,
                (
                    f"附带 DES job {des_snapshot.job_id} 的解池 iteration={source.get('iteration')}，"
                    f"与当前方案 iteration={no_snapshot.iteration} 不一致"
                ),
                detail={
                    "des_job_id": des_snapshot.job_id,
                    "des_iteration": source.get("iteration"),
                    "iteration": no_snapshot.iteration,
                },
            )
        des_summary = {"otif_band": des_snapshot.otif_band, "ttr_band": des_snapshot.ttr_band}

    view = _NoResultView(
        tables=no_snapshot.tables,
        cost_breakdown=no_snapshot.cost_breakdown,
        kpi_publishable=no_snapshot.kpi_publishable,
        kpi_gate_reason=no_snapshot.kpi_gate_reason,
    )
    plan = plan_financials_from_no_result(
        view,
        plan_id=resolved_plan_id,
        label=label,
        reconstruction=no_snapshot.reconstruction,
        des_summary=des_summary,
    )
    extra_notes: list[str] = []
    if no_snapshot.variant:
        extra_notes.append(
            "方案来源：批跑策略变体 "
            + str(no_snapshot.variant.get("variant_id") or no_snapshot.variant.get("label") or no_snapshot.variant)
        )
    if no_snapshot.iteration not in (None, 1):
        extra_notes.append(f"方案来源：NO 解池 iteration={no_snapshot.iteration}（成本科目取解池候选 cost_breakdown）")
    if des_snapshot is not None and des_snapshot.overlay_source is not None:
        extra_notes.append(
            f"OTIF 口径：已附带 DES 压测 job {des_snapshot.job_id}（经 NO→DES 显式 overlay 过滤站点开闭）"
        )
    if extra_notes:
        plan = dataclasses.replace(plan, notes=tuple(plan.notes) + tuple(extra_notes))
    return plan


def plan_financials_payload(plan: PlanFinancials) -> dict[str, Any]:
    """``PlanFinancials`` → JSON 可序列化载荷（字段与 4.1-2 ``/assumptions/evaluate-gap`` 的 plans 入参一致）。"""
    return {
        "plan_id": plan.plan_id,
        "label": plan.label,
        "revenue_cny": plan.revenue_cny,
        "gross_profit_cny": plan.gross_profit_cny,
        "working_capital_cny": plan.working_capital_cny,
        "working_capital_cost_cny": plan.working_capital_cost_cny,
        "otif_p10": plan.otif_p10,
        "otif_p50": plan.otif_p50,
        "otif_p90": plan.otif_p90,
        "ttr_p90_days": plan.ttr_p90_days,
        "cost_structure": dict(plan.cost_structure),
        "caliber_gaps": dict(plan.caliber_gaps),
        "kpi_publishable": plan.kpi_publishable,
        "kpi_gate_reason": plan.kpi_gate_reason,
        "notes": list(plan.notes),
    }


def _validate_plan_specs(plans: Any) -> list[dict[str, Any]]:
    if not isinstance(plans, (list, tuple)) or not plans:
        raise JobFinancialsError(
            ERR_PLAN_SPEC_INVALID,
            "需提供非空 plans（1..N 套方案，每项含 no_job_id，可选 des_job_id / iteration / plan_id / label）",
        )
    specs: list[dict[str, Any]] = []
    allowed = {"no_job_id", "des_job_id", "iteration", "plan_id", "label"}
    for index, item in enumerate(plans):
        if not isinstance(item, Mapping):
            raise JobFinancialsError(ERR_PLAN_SPEC_INVALID, f"plans[{index}] 必须是对象")
        unknown = sorted(set(item) - allowed)
        if unknown:
            raise JobFinancialsError(
                ERR_PLAN_SPEC_INVALID,
                f"plans[{index}] 含未知字段：{unknown}（可选 {sorted(allowed)}）",
            )
        no_job_id = str(item.get("no_job_id") or "").strip()
        if not no_job_id:
            raise JobFinancialsError(ERR_PLAN_SPEC_INVALID, f"plans[{index}] 缺少 no_job_id")
        iteration = item.get("iteration")
        if iteration not in (None, ""):
            if isinstance(iteration, bool):
                raise JobFinancialsError(ERR_PLAN_SPEC_INVALID, f"plans[{index}].iteration 必须是正整数")
            try:
                iteration = int(iteration)
            except (TypeError, ValueError) as exc:
                raise JobFinancialsError(
                    ERR_PLAN_SPEC_INVALID, f"plans[{index}].iteration 必须是正整数：{iteration!r}"
                ) from exc
            if iteration < 1:
                raise JobFinancialsError(
                    ERR_PLAN_SPEC_INVALID, f"plans[{index}].iteration 必须是不小于 1 的整数：{iteration}"
                )
        else:
            iteration = None
        des_job_id = str(item.get("des_job_id") or "").strip() or None
        specs.append(
            {
                "no_job_id": no_job_id,
                "des_job_id": des_job_id,
                "iteration": iteration,
                "plan_id": str(item.get("plan_id") or "").strip() or None,
                "label": str(item.get("label") or ""),
            }
        )
    return specs


def build_gap_inputs_from_jobs(
    plans: Any,
    *,
    resolve_job_dir: Any,
) -> tuple[list[PlanFinancials], list[dict[str, Any]], list[str]]:
    """按 plan 规格解析 job 产物 → ``(PlanFinancials 列表, 逐方案审计来源, 警告)``。

    ``resolve_job_dir(job_id)`` 由调用方注入：返回 ``(job_row, job_dir)``，找不到任务时抛出
    调用方自己的错误类型（路由层转 404）。
    """
    specs = _validate_plan_specs(plans)
    plans_out: list[PlanFinancials] = []
    sources: list[dict[str, Any]] = []
    warnings: list[str] = []
    for spec in specs:
        _no_row, no_dir = resolve_job_dir(spec["no_job_id"])
        no_snapshot = load_no_job_snapshot(
            no_dir, iteration=spec["iteration"], job_id=spec["no_job_id"]
        )
        des_snapshot = None
        if spec["des_job_id"]:
            if spec["des_job_id"] == spec["no_job_id"]:
                raise JobFinancialsError(
                    ERR_DES_JOB_INVALID,
                    f"plans 中 des_job_id 不能与 no_job_id 相同：{spec['des_job_id']}",
                )
            _des_row, des_dir = resolve_job_dir(spec["des_job_id"])
            des_snapshot = load_des_job_snapshot(des_dir, job_id=spec["des_job_id"])
        plan = plan_financials_from_job(
            no_snapshot,
            plan_id=spec["plan_id"],
            label=spec["label"],
            des_snapshot=des_snapshot,
        )
        plans_out.append(plan)
        sources.append(
            {
                "plan_id": plan.plan_id,
                "label": plan.label,
                "no_job_id": no_snapshot.job_id,
                "iteration": no_snapshot.iteration,
                "solve_status": no_snapshot.solve_status,
                "des_job_id": None if des_snapshot is None else des_snapshot.job_id,
                "variant": no_snapshot.variant,
                "n_tables": len(no_snapshot.tables),
            }
        )
        if des_snapshot is None:
            warnings.append(
                f"方案 {plan.plan_id} 未附带 DES job：OTIF 口径残缺（不以 NO service_level 顶替）"
            )
    return plans_out, sources, warnings


__all__ = [
    "ERR_DES_JOB_INVALID",
    "ERR_DES_JOB_NOT_BRIDGED",
    "ERR_DES_JOB_NOT_SUCCEEDED",
    "ERR_DES_JOB_PLAN_MISMATCH",
    "ERR_NO_JOB_INVALID",
    "ERR_NO_JOB_NOT_SOLVED",
    "ERR_NO_RESULT_MISSING",
    "ERR_PLAN_SPEC_INVALID",
    "ERR_POOL_ITERATION_ARTIFACTS_MISSING",
    "ERR_POOL_ITERATION_NOT_FOUND",
    "GAP_ADAPTER_VERSION",
    "DesJobSnapshot",
    "JobFinancialsError",
    "NoJobSnapshot",
    "build_gap_inputs_from_jobs",
    "load_des_job_snapshot",
    "load_no_job_snapshot",
    "plan_financials_from_job",
    "plan_financials_payload",
]
