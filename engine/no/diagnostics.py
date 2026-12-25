"""NO 求解后诊断与披露装配（自 ``kernel.py`` 抽离，保持内核只做编排）。

* :func:`diagnose_unsolved`：把未取得可行解的状态翻译为中文诊断，不可行时装配 IIS 极小冲突子系统；
* :func:`output_fingerprint`：状态 + 目标值 + 明细表的规范 JSON SHA-256；
* :func:`binary_assignment`：导出全部 0-1 变量取值，供 Top-K 解池生成 No-Good Cut；
* :func:`zero_holding_notes`：没有库存策略却登记持货的 ``(site, sku)`` 的假设与警告文本。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from engine.no.contracts import BinaryAssignment, NoRunConfig
from engine.no.ir import canonical_sha256
from engine.no.module_base import NoBuildContext
from engine.sop.solver_backend import IisRawResult, MipModel

_OUTPUT_ROUND_DIGITS = 9
_MAX_IIS_ITEMS = 40


def zero_holding_notes(ctx: NoBuildContext) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """没有库存策略却登记持货的 (site, sku)：返回（附加假设, 警告），在结果包中显式披露。"""
    pairs = ctx.zero_holding_pairs()
    if not pairs:
        return (), ()
    listed = "、".join(f"({site}, {sku})" for site, sku in pairs)
    return (
        (f"L1 持货：以下 (site, sku) 没有库存策略，其期末库存的持货成本按 0 计价：{listed}",),
        (
            "以下 (site, sku) 没有库存策略，持货成本按 0 计价；如需计费请补充 inventory_policies："
            f"{listed}",
        ),
    )


def binary_assignment(ctx: NoBuildContext) -> BinaryAssignment:
    """已求解时导出全部 0-1 变量的取值，供 Top-K 解池生成 No-Good Cut。"""
    return tuple(
        (key[0], tuple(key[1:]), int(round(float(var.solution_value()))))
        for key, var in ctx.binary_variables()
    )


def extract_iis(
    model: MipModel, config: NoRunConfig, status: str
) -> tuple[IisRawResult | None, str | None]:
    """不可行时提取一次 IIS 原始结果。

    返回 ``(iis, error)``：非不可行状态返回 ``(None, None)``；提取失败返回 ``(None, 原因)``。
    供 :func:`diagnose_unsolved` 与 :func:`structured_iis_report` 共用，避免重复调用求解器。
    """
    if status != "INFEASIBLE":
        return None, None
    try:
        return model.compute_iis(max_seconds=config.iis_max_seconds), None
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)


def structured_iis_report(
    model: MipModel, iis: IisRawResult | None, error: str | None
) -> dict[str, Any] | None:
    """把 IIS 原始结果装配为结构化报告（``NoPlanResult.iis``）。

    非不可行（``iis`` 与 ``error`` 均为 ``None``）时返回 ``None``；提取失败时返回
    ``extracted=False`` 且带 ``error`` 的空报告，便于调用方如实披露而不是静默丢字段。
    """
    if iis is None and error is None:
        return None
    if iis is None:
        return {
            "extracted": False,
            "error": error,
            "method": None,
            "solver_name": None,
            "elapsed_seconds": None,
            "constraints": [],
            "var_bounds": [],
            "notes": [],
        }
    constraints: list[dict[str, Any]] = []
    for name, side in iis.constraints:
        meta = model.constraint_meta.get(name)
        constraints.append(
            {
                "name": name,
                "side": side,
                "category": getattr(meta, "category", None),
                "period_id": getattr(meta, "period_id", None),
                "entity_id": getattr(meta, "entity_id", None),
                "sku_id": getattr(meta, "sku_id", None),
                "description_zh": getattr(meta, "description_zh", None),
                "suggested_action_zh": getattr(meta, "suggested_action_zh", None),
            }
        )
    var_bounds: list[dict[str, Any]] = []
    for var_name, bound, value in iis.var_bounds:
        meta = model.var_meta.get(var_name)
        var_bounds.append(
            {
                "name": var_name,
                "bound": bound,
                "value": float(value),
                "description_zh": getattr(meta, "description_zh", None),
            }
        )
    return {
        "extracted": True,
        "error": None,
        "method": iis.method,
        "solver_name": iis.solver_name,
        "elapsed_seconds": iis.elapsed_seconds,
        "constraints": constraints,
        "var_bounds": var_bounds,
        "notes": list(iis.notes),
    }


def diagnose_unsolved(
    model: MipModel,
    config: NoRunConfig,
    status: str,
    *,
    iis: IisRawResult | None = None,
    iis_error: str | None = None,
) -> tuple[str, ...]:
    """把不可行状态翻译为中文诊断；不可行时提取极小冲突子系统（IIS）。

    ``iis`` / ``iis_error`` 可由调用方预先用 :func:`extract_iis` 提取后传入，避免重复求解。
    """
    if status != "INFEASIBLE":
        return (f"求解未取得可行解（状态：{status}）。",)

    lines = ["模型不可行：已提取极小冲突子系统（IIS），以下约束与界限互相冲突。"]
    if iis is None and iis_error is None:
        iis, iis_error = extract_iis(model, config, status)
    if iis is None:
        lines.append(f"IIS 提取失败：{iis_error}")
        return tuple(lines)

    for name, side in iis.constraints[:_MAX_IIS_ITEMS]:
        meta = model.constraint_meta.get(name)
        if meta is None:
            lines.append(f"- 约束 {name}（{side}）：未登记业务元数据。")
            continue
        lines.append(
            f"- {meta.description_zh or name}"
            f"（类别 {meta.category}，期 {meta.period_id}，站点 {meta.entity_id}，"
            f"SKU {meta.sku_id}，边界 {side}）"
        )
        if meta.suggested_action_zh:
            lines.append(f"  建议：{meta.suggested_action_zh}")
    for var_name, bound, value in iis.var_bounds[:_MAX_IIS_ITEMS]:
        meta = model.var_meta.get(var_name)
        label = meta.description_zh if meta is not None else var_name
        lines.append(f"- 变量界限：{label}（{bound}={value:g}）")
    lines.extend(f"- 备注：{note}" for note in iis.notes)
    return tuple(lines)


def output_fingerprint(status: str, objective_total: float, tables: dict[str, pd.DataFrame]) -> str:
    """结果指纹：状态 + 目标值 + 全部明细表（四舍五入到 9 位小数）的规范 JSON 摘要。"""
    payload = {
        "status": status,
        "objective_total": round(objective_total, _OUTPUT_ROUND_DIGITS),
        "tables": {
            name: frame.round(_OUTPUT_ROUND_DIGITS).to_dict(orient="records")
            for name, frame in sorted(tables.items())
        },
    }
    return canonical_sha256(payload)
