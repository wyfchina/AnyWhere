"""Phase 4 / 4.3：已解 NO job（可选 DES job）→ 高管质询 / 简报所需的方案级证据。

确定性只读适配层：只读 job 产物（``result.json`` 与 DES 摘要），**不重跑求解、不改写任何
数值**，把 4.2-2 ``build_gap_inputs_from_jobs`` 已校验过的逐方案来源（``sources``）翻译成
高管证据块：

* ``des_attached``：是否附带经 NO→DES 显式桥接的随机压测（否则交付风险下界口径缺失）；
* ``otif_band`` / ``ttr_band`` / ``des_overlay``：随机压测的置信带与站点开闭过滤结果；
* ``no_service_level``：NO 确定性满足率**代理指标**（仅最优解口径，候选解不外推）；
* ``assumption``：驱动该 job 的商业假设留痕块（4.2-3 写入 ``result.json``）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from engine.no.postprocess.job_financials import (
    JobFinancialsError,
    load_des_job_snapshot,
    load_no_job_snapshot,
)

EXECUTIVE_EVIDENCE_VERSION = "4.3.0"


def _read_result_payload(job_dir: str | Path) -> dict[str, Any]:
    path = Path(job_dir) / "result.json"
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _assumption_block(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    set_id = str(payload.get("assumption_set_id") or "").strip()
    if not set_id:
        return None
    applied = payload.get("applied_assumptions")
    conflicts = payload.get("assumption_merge_conflicts")
    return {
        "assumption_set_id": set_id,
        "version_hash": str(payload.get("assumption_version_hash") or "") or None,
        "confirmed": bool(payload.get("assumption_set_confirmed")),
        "applied_assumptions": [dict(item) for item in applied if isinstance(item, Mapping)]
        if isinstance(applied, (list, tuple))
        else [],
        "merge_conflicts": [dict(item) for item in conflicts if isinstance(item, Mapping)]
        if isinstance(conflicts, (list, tuple))
        else [],
    }


def _des_overlay_block(summary: Mapping[str, Any]) -> dict[str, Any] | None:
    block = summary.get("des_overlay")
    if not isinstance(block, Mapping):
        return None
    inner = block.get("des_overlay")
    inner = inner if isinstance(inner, Mapping) else {}
    return {
        "overlay_version": block.get("overlay_version"),
        "source": block.get("source"),
        "state_source": inner.get("state_source"),
        "included_site_ids": [str(x) for x in (inner.get("included_site_ids") or [])],
        "excluded_site_ids": [str(x) for x in (inner.get("excluded_site_ids") or [])],
        "validation": block.get("validation"),
    }


def build_plan_evidence_from_jobs(
    sources: Sequence[Mapping[str, Any]],
    *,
    resolve_job_dir: Any,
) -> dict[str, dict[str, Any]]:
    """按 ``build_gap_inputs_from_jobs`` 的逐方案来源构建高管证据块（键为 ``plan_id``）。

    ``resolve_job_dir(job_id)`` 由调用方注入，返回 ``(job_row, job_dir)``；找不到任务时抛出
    调用方自己的错误类型（路由层转 404）。本函数不重新校验 plan 规格——来源列表已由 4.2-2
    适配层按同一 fail-closed 规则校验并与缺口输入保持一致。
    """
    evidence: dict[str, dict[str, Any]] = {}
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        plan_id = str(source.get("plan_id") or "")
        no_job_id = str(source.get("no_job_id") or "")
        if not plan_id or not no_job_id:
            continue
        iteration = source.get("iteration")
        _no_row, no_dir = resolve_job_dir(no_job_id)
        no_snapshot = load_no_job_snapshot(
            no_dir, iteration=None if iteration in (None, "") else int(iteration), job_id=no_job_id
        )
        payload = _read_result_payload(no_dir)
        service = no_snapshot.summary.get("service")
        service_level = None
        if isinstance(service, Mapping) and no_snapshot.iteration in (None, 1):
            # 仅最优解口径的确定性满足率代理；候选解不外推主结果的服务水平
            service_level = _num(service.get("service_level"))

        item: dict[str, Any] = {
            "plan_id": plan_id,
            "no_job_id": no_job_id,
            "des_job_id": None,
            "iteration": no_snapshot.iteration,
            "solve_status": no_snapshot.solve_status,
            "des_attached": False,
            "otif_band": None,
            "ttr_band": None,
            "des_overlay": None,
            "no_service_level": service_level,
            "variant": no_snapshot.variant,
            "assumption": _assumption_block(payload),
            "kpi_publishable": no_snapshot.kpi_publishable,
            "kpi_gate_reason": no_snapshot.kpi_gate_reason,
        }

        des_job_id = str(source.get("des_job_id") or "").strip()
        if des_job_id:
            _des_row, des_dir = resolve_job_dir(des_job_id)
            des_snapshot = load_des_job_snapshot(des_dir, job_id=des_job_id)
            item["des_job_id"] = des_job_id
            item["des_attached"] = True
            item["otif_band"] = des_snapshot.otif_band
            item["ttr_band"] = des_snapshot.ttr_band
            item["des_overlay"] = _des_overlay_block(des_snapshot.summary)
            item["des_kpi_publishable"] = des_snapshot.kpi_publishable
            item["des_kpi_gate_reason"] = des_snapshot.kpi_gate_reason
        evidence[plan_id] = item
    return evidence


def merge_assumption_evidence(
    ledger_block: Mapping[str, Any] | None,
    plan_evidence: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any] | None:
    """台账权威块 + job 留痕合并：台账为准，job 中的合并冲突作为执行侧证据补入。

    * 有状态正式口径：``ledger_block`` 来自已确认假设集（版本哈希以门禁判定为准）；
    * job 侧 ``merge_conflicts`` 反映「台账底座 + 变体矩阵」实际合并结果，只作为证据附加，
      **不覆盖**台账登记的 ``applied_assumptions``。
    """
    if ledger_block is None and not plan_evidence:
        return None
    base: dict[str, Any] = {
        "assumption_set_id": None,
        "name": "",
        "version_hash": None,
        "confirmed": False,
        "applied_assumptions": [],
        "merge_conflicts": [],
    }
    if isinstance(ledger_block, Mapping):
        base["assumption_set_id"] = ledger_block.get("assumption_set_id")
        base["name"] = str(ledger_block.get("name") or "")
        base["version_hash"] = ledger_block.get("version_hash")
        base["confirmed"] = bool(ledger_block.get("confirmed"))
        applied = ledger_block.get("applied_assumptions")
        if isinstance(applied, (list, tuple)):
            base["applied_assumptions"] = [dict(item) for item in applied if isinstance(item, Mapping)]
        conflicts = ledger_block.get("merge_conflicts")
        if isinstance(conflicts, (list, tuple)):
            base["merge_conflicts"] = [dict(item) for item in conflicts if isinstance(item, Mapping)]

    seen = {json.dumps(item, ensure_ascii=False, sort_keys=True, default=str) for item in base["merge_conflicts"]}
    for item in (plan_evidence or {}).values():
        if not isinstance(item, Mapping):
            continue
        job_block = item.get("assumption")
        if not isinstance(job_block, Mapping):
            continue
        for conflict in job_block.get("merge_conflicts") or []:
            if not isinstance(conflict, Mapping):
                continue
            key = json.dumps(dict(conflict), ensure_ascii=False, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                base["merge_conflicts"].append(dict(conflict))
        if base["assumption_set_id"] is None:
            base["assumption_set_id"] = job_block.get("assumption_set_id")
        if base["version_hash"] is None:
            base["version_hash"] = job_block.get("version_hash")
    return base


__all__ = [
    "EXECUTIVE_EVIDENCE_VERSION",
    "JobFinancialsError",
    "build_plan_evidence_from_jobs",
    "merge_assumption_evidence",
]
