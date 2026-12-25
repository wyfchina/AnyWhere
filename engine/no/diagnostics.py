"""NO 求解后诊断与披露装配（自 ``kernel.py`` 抽离，保持内核只做编排）。

* :func:`diagnose_unsolved`：把未取得可行解的状态翻译为中文诊断，不可行时装配 IIS 极小冲突子系统；
* :func:`output_fingerprint`：状态 + 目标值 + 明细表的规范 JSON SHA-256；
* :func:`binary_assignment`：导出全部 0-1 变量取值，供 Top-K 解池生成 No-Good Cut；
* :func:`zero_holding_notes`：没有库存策略却登记持货的 ``(site, sku)`` 的假设与警告文本。
"""

from __future__ import annotations

import pandas as pd

from engine.no.contracts import BinaryAssignment, NoRunConfig
from engine.no.ir import canonical_sha256
from engine.no.module_base import NoBuildContext
from engine.sop.solver_backend import MipModel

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


def diagnose_unsolved(model: MipModel, config: NoRunConfig, status: str) -> tuple[str, ...]:
    """把不可行状态翻译为中文诊断；不可行时提取极小冲突子系统（IIS）。"""
    if status != "INFEASIBLE":
        return (f"求解未取得可行解（状态：{status}）。",)

    lines = ["模型不可行：已提取极小冲突子系统（IIS），以下约束与界限互相冲突。"]
    try:
        iis = model.compute_iis(max_seconds=config.iis_max_seconds)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"IIS 提取失败：{exc}")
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
