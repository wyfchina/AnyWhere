"""S&OP 不可行与硬能力冲突中文业务诊断生成器（阶段 S4：定位缺口并给出可操作对策）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

from engine.sop.solver_backend import ConstraintMeta, IisRawResult

if TYPE_CHECKING:
    from engine.scenario_loader import CaseBundle


_IIS_METHOD_LABELS_ZH: dict[str, str] = {
    "GUROBI_NATIVE_IIS": "Gurobi 原生 IIS",
    "ELASTIC_DELETION_IIS": "开源 Farkas+删减 IIS",
    "BOUND_SANITY_CHECK": "变量上下界直接矛盾",
}

_CATEGORY_LABELS_ZH: dict[str, str] = {
    "LINE_CAPACITY": "产线工时上限",
    "FIRM_WORK_ORDER": "已锁定工单要求",
    "FROZEN_ZONE": "冻结期锁定计划",
    "DEMAND_FULFILLMENT": "全额履约/刚性需求",
    "SUPPLIER_SHARE": "供应商采购份额配比",
    "DIST_SHARE": "厂际分销分流份额",
    "SUPPLIER_CAPACITY": "供应商供料能力上限",
    "WAREHOUSE_CAPACITY": "仓储库容/出入库吞吐",
    "TRANSPORT_POOL": "干线/城配运力池",
    "MATERIAL_BALANCE": "物料与库存守恒",
    "SUPPLIER_MOQ": "供应商最小起订量 (MOQ)",
    "SINGLE_SOURCE_LOCK": "单目的地单源锁定",
    "SUBCONTRACT_CAPACITY": "工厂委外产能上限",
    "STRATEGY_BOUND": "策略边界限制",
    "OTHER": "其他模型约束",
}


@dataclass
class ConflictDiagnosisItem:
    """单条能力冲突、破锁或供应缺口中文诊断。"""

    severity: Literal["CRITICAL", "WARNING"]
    category: str
    period_id: str
    entity_id: str
    shortfall_value: float
    unit: str
    summary_zh: str
    suggested_actions_zh: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "period_id": self.period_id,
            "entity_id": self.entity_id,
            "shortfall_value": round(self.shortfall_value, 2),
            "unit": self.unit,
            "summary_zh": self.summary_zh,
            "suggested_actions_zh": self.suggested_actions_zh,
        }


def build_sop_diagnostics(
    cap_slack_records: list[dict[str, Any]],
    firm_slack_records: list[dict[str, Any]],
    freeze_slack_records: list[dict[str, Any]],
    wh_slack_records: list[dict[str, Any]],
    pnl_df: pd.DataFrame,
    transport_load_df: pd.DataFrame,
    bundle: CaseBundle | None = None,
) -> list[dict[str, Any]]:
    """从求解器高罚松弛与供需缺口汇总输出业务可理解的冲突诊断清单。"""
    items: list[ConflictDiagnosisItem] = []

    for rec in cap_slack_records:
        sh = float(rec["slack_hours"])
        if sh > 0.05:
            items.append(
                ConflictDiagnosisItem(
                    severity="CRITICAL",
                    category="LINE_CAPACITY_BREACH",
                    period_id=str(rec["period_id"]),
                    entity_id=str(rec["line_id"]),
                    shortfall_value=sh,
                    unit="小时",
                    summary_zh=(
                        f"{rec['period_id']} 期产线 {rec['line_id']} 遭遇硬工时冲突：已锁工单/冻结需求超出极限可用工时 {sh:.1f} 小时。"
                    ),
                    suggested_actions_zh=[
                        "将部分锁定工单调剂至同厂其他兼容产线；",
                        "启用委外加工或核准临时增开班次/加班额度；",
                        "在 ERP 中释放非紧急工单的锁定标记。",
                    ],
                )
            )

    for rec in firm_slack_records:
        sq = float(rec["slack_qty"])
        if sq > 0.5:
            items.append(
                ConflictDiagnosisItem(
                    severity="CRITICAL",
                    category="FIRM_WO_UNFULFILLED",
                    period_id=str(rec["period_id"]),
                    entity_id=f"{rec['line_id']}|{rec['sku_id']}",
                    shortfall_value=sq,
                    unit="件",
                    summary_zh=(
                        f"{rec['period_id']} 期已锁定工单（{rec['line_id']} 生产 {rec['sku_id']}）存在 {sq:,.0f} 件无法按期排入。"
                    ),
                    suggested_actions_zh=[
                        "核查该物料对应产线是否因停机或原料断供导致产能受限；",
                        "拆分工单跨月交期或调整冻结区间。",
                    ],
                )
            )

    for rec in freeze_slack_records:
        sq = float(rec["slack_qty"])
        if sq > 0.5:
            items.append(
                ConflictDiagnosisItem(
                    severity="CRITICAL",
                    category="FROZEN_ZONE_BROKEN",
                    period_id=str(rec["period_id"]),
                    entity_id=str(rec["entity_id"]),
                    shortfall_value=sq,
                    unit="件",
                    summary_zh=(
                        f"冻结期 {rec['period_id']} 被迫打破上期锁定：{rec['entity_id']} 偏离原冻结计划 {sq:,.0f} 件。"
                    ),
                    suggested_actions_zh=[
                        "核查是否因最新实态库存下降、停机事件或新锁工单挤占触发破锁；",
                        "由 S&OP 负责人人工确认是否特批变更冻结计划。",
                    ],
                )
            )

    for rec in wh_slack_records:
        sp = float(rec["slack_pallets"])
        if sp > 0.5:
            items.append(
                ConflictDiagnosisItem(
                    severity="CRITICAL",
                    category="WAREHOUSE_HARD_OVERFLOW",
                    period_id=str(rec["period_id"]),
                    entity_id=str(rec["site_id"]),
                    shortfall_value=sp,
                    unit="托",
                    summary_zh=(
                        f"{rec['period_id']} 期仓储节点 {rec['site_id']} 自有库容与外租配额均已打穿，额外溢出 {sp:,.1f} 托。"
                    ),
                    suggested_actions_zh=[
                        "提高该仓库 overflow_rental_max_pallets 外租配额；",
                        "前移下游发运或导出 GFA 评估新增分拨中心。",
                    ],
                )
            )

    # 需求缺货与运力池超限汇总为 WARNING（提示经营权衡，非模型矛盾）
    if not pnl_df.empty:
        short_rows = pnl_df[pnl_df["shortage_qty"] > 1.0]
        if not short_rows.empty:
            worst = short_rows.sort_values("shortage_qty", ascending=False).iloc[0]
            tot_short = float(short_rows["shortage_qty"].sum())
            items.append(
                ConflictDiagnosisItem(
                    severity="WARNING",
                    category="DEMAND_SHORTAGE",
                    period_id=str(worst["period_id"]),
                    entity_id="NETWORK_DEMAND",
                    shortfall_value=tot_short,
                    unit="件",
                    summary_zh=(
                        f"规划期累计存在 {tot_short:,.0f} 件订单缺口（峰值缺口在 {worst['period_id']}，缺 {float(worst['shortage_qty']):,.0f} 件），多因刚性产能/运力受限。"
                    ),
                    suggested_actions_zh=[
                        "切换至 flex_capacity 或 mip_optimal 放开增班与现货运力池测试保供收益。",
                    ],
                )
            )

    if not transport_load_df.empty:
        ov_tr = transport_load_df[transport_load_df["status_level"] == "OVERFLOW"]
        if not ov_tr.empty:
            peak_row = ov_tr.sort_values("utilization_ratio", ascending=False).iloc[0]
            items.append(
                ConflictDiagnosisItem(
                    severity="WARNING",
                    category="TRANSPORT_POOL_OVERFLOW",
                    period_id=str(peak_row["period_id"]),
                    entity_id=str(peak_row["pool_id"]),
                    shortfall_value=float(peak_row["spot_used_pallets"]),
                    unit="托",
                    summary_zh=(
                        f"全期共有 {len(ov_tr)} 个月次运力池超出长协配额（最高 {peak_row['pool_id']} 在 {peak_row['period_id']} 负荷达 "
                        f"{float(peak_row['utilization_ratio']) * 100:.1f}%，启用现货 {float(peak_row['spot_used_pallets']):.1f} 托）。"
                    ),
                    suggested_actions_zh=[
                        "针对高频溢出通道在下一轮承运商招标时提高长协基础配额。",
                    ],
                )
            )

    if bundle is not None:
        sup_df = getattr(bundle, "supply_edges", pd.DataFrame())
        mfg_df = getattr(bundle, "manufacturing_edges", pd.DataFrame())
        sole_sups: list[str] = []
        sole_rms: list[str] = []
        if not sup_df.empty and "role" in sup_df.columns:
            sole_rows = sup_df[sup_df["role"].astype(str) == "SOLE"]
            if not sole_rows.empty:
                sole_sups = sorted({str(x) for x in sole_rows["supplier_id"].tolist()})
                sole_rms = sorted({str(x) for x in sole_rows["raw_sku_id"].tolist()})
        excl_skus: list[str] = []
        if not mfg_df.empty:
            sku_facs: dict[str, set[str]] = {}
            for _, mr in mfg_df.iterrows():
                sku_facs.setdefault(str(mr["sku_id"]), set()).add(str(mr["factory_id"]))
            excl_skus = sorted(sku for sku, facs in sku_facs.items() if len(facs) == 1)

        if sole_sups or excl_skus:
            items.append(
                ConflictDiagnosisItem(
                    severity="WARNING",
                    category="SINGLE_SOURCE_EXPOSURE",
                    period_id="ALL",
                    entity_id="SINGLE_SOURCE_RISK",
                    shortfall_value=float(len(sole_sups) + len(excl_skus)),
                    unit="项",
                    summary_zh=(
                        f"网络存在单源断链敞口：{len(sole_sups)} 家独家供应商（{', '.join(sole_sups[:5]) or '无'}，"
                        f"涉及原料 {', '.join(sole_rms[:5]) or '无'}）与 {len(excl_skus)} 个单厂专属成品（{', '.join(excl_skus[:5]) or '无'}）。"
                    ),
                    suggested_actions_zh=[
                        "对独家原料提前建立安全库存缓冲并启动备选供应商技术认证；",
                        "对单厂专属成品制定错峰维保与淡季预生产预案。",
                    ],
                )
            )

    return [it.to_dict() for it in items]


def _fallback_parse_constraint(name: str, side: str) -> ConstraintMeta:
    parts = name.split("_")
    prefix = parts[0] if parts else "OTHER"
    if prefix in ("MOQLO", "MOQHI"):
        return ConstraintMeta(
            name=name,
            category="SUPPLIER_MOQ",
            period_id=parts[-1] if len(parts) > 1 else "ALL",
            entity_id="->".join(parts[1:3]) if len(parts) >= 3 else name,
            sku_id=parts[3] if len(parts) >= 4 else "",
            description_zh=f"供应商最小起订量 (MOQ) 联动约束 {name}",
            suggested_action_zh="核查起订量是否超出当期需求或供应商供料上限。",
        )
    if prefix == "SSRC":
        return ConstraintMeta(
            name=name,
            category="SINGLE_SOURCE_LOCK",
            period_id=parts[-1] if len(parts) > 1 else "ALL",
            entity_id=name,
            description_zh=f"单客单源二元选择约束 {name}",
            suggested_action_zh="放开单源锁定或允许双厂分流供货。",
        )
    if prefix == "CAP":
        return ConstraintMeta(
            name=name,
            category="LINE_CAPACITY",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id="_".join(parts[1:-1]) if len(parts) >= 3 else name,
            description_zh=f"产线可用工时上限约束 {name}",
            suggested_action_zh="启用增班/加班/委外或调整锁定工单与交期。",
        )
    if prefix == "FIRM":
        return ConstraintMeta(
            name=name,
            category="FIRM_WORK_ORDER",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=parts[1] if len(parts) >= 2 else name,
            sku_id=parts[2] if len(parts) >= 3 else "",
            description_zh=f"已锁定工单硬性履约约束 {name}",
            suggested_action_zh="释放非紧急锁单或调剂至兼容产线。",
        )
    if prefix in ("FRZP", "SFRZ"):
        return ConstraintMeta(
            name=name,
            category="FROZEN_ZONE",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=f"冻结区计划锁定约束 {name}",
            suggested_action_zh="缩短冻结期或特批调整上期冻结锁定量。",
        )
    if prefix in ("SSHRMIN", "SSHRMAX"):
        return ConstraintMeta(
            name=name,
            category="SUPPLIER_SHARE",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=f"供应商采购份额比例约束 {name}",
            suggested_action_zh="检查同工厂同物料多供应商 min_share_pct 总和是否超 100% 或 max_share_pct 过低。",
        )
    if prefix in ("DSHRMIN", "DSHRMAX"):
        return ConstraintMeta(
            name=name,
            category="DIST_SHARE",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=f"厂际分销份额比例约束 {name}",
            suggested_action_zh="检查同一 DC 成品的供应工厂配额比例上下限是否矛盾。",
        )
    if prefix == "DEM":
        return ConstraintMeta(
            name=name,
            category="DEMAND_FULFILLMENT",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=parts[1] if len(parts) >= 2 else name,
            sku_id=parts[2] if len(parts) >= 3 else "",
            description_zh=f"需求交付平衡约束 {name}（约束方向 {side}）",
            suggested_action_zh="核查是否强制全额履约与现有可用产能/库存矛盾。",
        )
    if prefix in ("STO", "INCAP", "OUTCAP"):
        return ConstraintMeta(
            name=name,
            category="WAREHOUSE_CAPACITY",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id="_".join(parts[1:-1]) if len(parts) >= 3 else name,
            description_zh=f"仓储库容或出入库吞吐约束 {name}",
            suggested_action_zh="启用外租溢流仓配额或提高仓库吞吐上限。",
        )
    if prefix in ("TPOOL", "LPOOL"):
        return ConstraintMeta(
            name=name,
            category="TRANSPORT_POOL",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=f"干线/末端运力池平衡约束 {name}",
            suggested_action_zh="开放旺季现货外协运力或提高长协运力配额。",
        )
    if prefix in ("BRM", "BFG", "BDC"):
        return ConstraintMeta(
            name=name,
            category="MATERIAL_BALANCE",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=parts[1] if len(parts) >= 2 else name,
            sku_id=parts[2] if len(parts) >= 3 else "",
            description_zh=f"节点物料/库存跨期守恒平衡 {name}",
            suggested_action_zh="核查期初库存、BOM 耗用量与上下游供给链路是否完整。",
        )
    if prefix == "SUPTOT":
        return ConstraintMeta(
            name=name,
            category="SUPPLIER_CAPACITY",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=parts[1] if len(parts) >= 2 else name,
            sku_id=parts[2] if len(parts) >= 3 else "",
            description_zh=f"供应商供料总产能上限 {name}",
            suggested_action_zh="启用备选供应商或放宽供应商月度供货上限。",
        )
    return ConstraintMeta(
        name=name,
        category="OTHER",
        period_id="ALL",
        entity_id=name,
        description_zh=f"约束 {name}（方向 {side}）参与不可行冲突",
        suggested_action_zh="核查该约束对应的边界参数与上下游连接。",
    )


def _fallback_parse_var_bound(name: str, side: Literal["LB", "UB"], bound_val: float) -> ConstraintMeta:
    parts = name.split("_")
    prefix = parts[0] if parts else "VAR"
    if prefix == "SHO" and side == "UB" and abs(bound_val) <= 1e-9:
        return ConstraintMeta(
            name=name,
            category="DEMAND_FULFILLMENT",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=parts[1] if len(parts) >= 2 else name,
            sku_id=parts[2] if len(parts) >= 3 else "",
            description_zh=f"强制 100% 履约要求（禁止缺货变量 {name} 取正值）",
            suggested_action_zh="允许适度缺货权衡或切换至 flex_capacity / mip_optimal 扩容策略。",
        )
    if prefix == "OT" and side == "UB":
        msg = "当前策略禁止加班（加班上限 = 0）" if abs(bound_val) <= 1e-9 else f"产线加班上限 ≤ {bound_val:.1f} 小时"
        return ConstraintMeta(
            name=name,
            category="STRATEGY_BOUND",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id="_".join(parts[1:-1]) if len(parts) >= 3 else name,
            description_zh=msg,
            suggested_action_zh="开放产线加班策略（allow_overtime）或增加加班额度。",
        )
    if prefix in ("ES", "ES0") and side == "UB":
        msg = "当前策略禁止增开班次（增班上限 = 0）" if abs(bound_val) <= 1e-9 else f"产线增开班次上限 ≤ {bound_val:.0f} 班"
        return ConstraintMeta(
            name=name,
            category="STRATEGY_BOUND",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id="_".join(parts[1:-1]) if len(parts) >= 3 else name,
            description_zh=msg,
            suggested_action_zh="开放增开班次策略（allow_extra_shifts）或提升 max_shifts。",
        )
    if prefix == "RNT" and side == "UB":
        msg = "当前策略禁止外租溢流仓（外租上限 = 0）" if abs(bound_val) <= 1e-9 else f"外租溢流仓上限 ≤ {bound_val:,.0f} 托"
        return ConstraintMeta(
            name=name,
            category="WAREHOUSE_CAPACITY",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id="_".join(parts[1:-1]) if len(parts) >= 3 else name,
            description_zh=msg,
            suggested_action_zh="启用外租溢流仓策略或上调 overflow_rental_max_pallets。",
        )
    if prefix in ("TS", "LS") and side == "UB":
        msg = "当前策略禁止临采现货运力（现货上限 = 0）" if abs(bound_val) <= 1e-9 else f"现货外协运力上限 ≤ {bound_val:,.0f} 托"
        return ConstraintMeta(
            name=name,
            category="TRANSPORT_POOL",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=msg,
            suggested_action_zh="开放现货外协运力池或提升长协运力配额。",
        )
    if prefix in ("TC", "LC") and side == "UB":
        return ConstraintMeta(
            name=name,
            category="TRANSPORT_POOL",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=f"长协运力池月度配额上限 ≤ {bound_val:,.1f} 托（{name}）",
            suggested_action_zh="提升长协运力配额或启用现货外协补齐。",
        )
    if prefix == "BUY" and side == "UB":
        desc = "供应商处于停供/闭园期（可采购上限 = 0）" if abs(bound_val) <= 1e-9 else f"供应商原料采购上限 ≤ {bound_val:,.0f} 件"
        return ConstraintMeta(
            name=name,
            category="SUPPLIER_CAPACITY",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=desc,
            suggested_action_zh="核查供应边 max_monthly_capacity_qty 或停供日历事件，启用备选供应商。",
        )
    if side == "LB" and abs(bound_val) <= 1e-9:
        return ConstraintMeta(
            name=name,
            category="MATERIAL_BALANCE",
            period_id=parts[-1] if len(parts) >= 2 else "ALL",
            entity_id=name,
            description_zh=f"物理非负下界 {name} ≥ 0（不允许负库存/负产量/负发运）",
            suggested_action_zh="上游可用库存/产能不足以平衡下游需求或锁定工单。",
        )
    bound_desc = f"≥ {bound_val:,.2f}" if side == "LB" else f"≤ {bound_val:,.2f}"
    return ConstraintMeta(
        name=name,
        category="STRATEGY_BOUND",
        period_id="ALL",
        entity_id=name,
        description_zh=f"变量边界限制 {name} {bound_desc}",
        suggested_action_zh="核查该变量对应的策略开关或主数据上下界设置。",
    )


def translate_iis_to_chinese(
    iis_raw: IisRawResult,
    constraint_meta: dict[str, ConstraintMeta],
    var_meta: dict[str, ConstraintMeta],
    bundle: CaseBundle | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """将求解器原生 IIS / Conflict Refiner 或开源 Farkas+删减 冲突核翻译为中文供应链业务报告。"""
    _ = bundle
    members: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for base_name, side in iis_raw.constraints:
        key = ("CONSTRAINT", base_name, side)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        meta = constraint_meta.get(base_name) or _fallback_parse_constraint(base_name, side)
        members.append(
            {
                "name": base_name,
                "kind": "CONSTRAINT",
                "side": side,
                "category": meta.category,
                "category_label_zh": _CATEGORY_LABELS_ZH.get(meta.category, meta.category),
                "period_id": meta.period_id,
                "entity_id": meta.entity_id,
                "sku_id": meta.sku_id,
                "description_zh": meta.description_zh,
                "suggested_action_zh": meta.suggested_action_zh,
            }
        )

    for var_name, bound_side, bound_val in iis_raw.var_bounds:
        kind = "VAR_LB" if bound_side == "LB" else "VAR_UB"
        key = (kind, var_name, bound_side)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        meta = var_meta.get(var_name)
        fallback_meta = _fallback_parse_var_bound(var_name, bound_side, bound_val)
        use_meta = meta if meta is not None else fallback_meta
        desc = use_meta.description_zh
        if meta is not None:
            if bound_side == "UB" and abs(bound_val) <= 1e-9:
                desc = f"{meta.description_zh}（当前边界被锁死为 0）"
            elif bound_side == "LB" and abs(bound_val) <= 1e-9:
                desc = f"{meta.description_zh}（物理非负下界 ≥ 0）"
            else:
                op = "≥" if bound_side == "LB" else "≤"
                desc = f"{meta.description_zh}（边界 {op} {bound_val:,.2f}）"

        members.append(
            {
                "name": var_name,
                "kind": kind,
                "side": bound_side,
                "category": use_meta.category,
                "category_label_zh": _CATEGORY_LABELS_ZH.get(use_meta.category, use_meta.category),
                "period_id": use_meta.period_id,
                "entity_id": use_meta.entity_id,
                "sku_id": use_meta.sku_id,
                "description_zh": desc,
                "suggested_action_zh": use_meta.suggested_action_zh or fallback_meta.suggested_action_zh,
            }
        )

    priority_order = {
        "FIRM_WORK_ORDER": 0,
        "FROZEN_ZONE": 1,
        "SUPPLIER_SHARE": 2,
        "DIST_SHARE": 3,
        "SUPPLIER_MOQ": 4,
        "SINGLE_SOURCE_LOCK": 5,
        "DEMAND_FULFILLMENT": 6,
        "LINE_CAPACITY": 7,
        "SUPPLIER_CAPACITY": 8,
        "TRANSPORT_POOL": 9,
        "WAREHOUSE_CAPACITY": 10,
        "STRATEGY_BOUND": 11,
        "MATERIAL_BALANCE": 12,
        "OTHER": 99,
    }
    members.sort(key=lambda m: (priority_order.get(m["category"], 50), m["period_id"], m["name"]))

    categories: list[str] = []
    actions_zh: list[str] = []
    for m in members:
        if m["category"] not in categories:
            categories.append(m["category"])
        act = str(m.get("suggested_action_zh") or "").strip()
        if act and act not in actions_zh:
            actions_zh.append(act)

    if not actions_zh:
        actions_zh.append("检查上述极小冲突子系统涉及的产线工时、锁定工单、采购份额及策略扩容开关。")

    method_label_zh = _IIS_METHOD_LABELS_ZH.get(iis_raw.method, iis_raw.method)
    non_balance = [m for m in members if m["category"] != "MATERIAL_BALANCE"]
    focus_items = non_balance[:3] if non_balance else members[:3]
    focus_text = "；".join(m["description_zh"] for m in focus_items) if focus_items else "未提取到具体冲突成员"
    cat_labels = "、".join(_CATEGORY_LABELS_ZH.get(c, c) for c in categories[:4])

    summary_zh = (
        f"经 {method_label_zh} 定位，模型存在不可行硬冲突（极小冲突核含 {len(members)} 条约束/边界，涉及 {cat_labels or '关键约束'}）："
        f"{focus_text}"
    )

    iis_report = {
        "has_iis": True,
        "method": iis_raw.method,
        "method_label_zh": method_label_zh,
        "solver_name": iis_raw.solver_name,
        "elapsed_seconds": iis_raw.elapsed_seconds,
        "member_count": len(members),
        "summary_zh": summary_zh,
        "root_cause_categories": categories,
        "members": members,
        "suggested_actions_zh": actions_zh[:8],
        "notes": list(iis_raw.notes),
    }

    diag_items: list[dict[str, Any]] = [
        ConflictDiagnosisItem(
            severity="CRITICAL",
            category="IIS_CONFLICT",
            period_id=focus_items[0]["period_id"] if focus_items else "ALL",
            entity_id=focus_items[0]["entity_id"] if focus_items else "MODEL_IIS",
            shortfall_value=float(len(members)),
            unit="条冲突约束",
            summary_zh=summary_zh,
            suggested_actions_zh=actions_zh[:5],
        ).to_dict()
    ]

    for m in non_balance[:5]:
        diag_items.append(
            ConflictDiagnosisItem(
                severity="CRITICAL",
                category=f"IIS_{m['category']}",
                period_id=str(m["period_id"]),
                entity_id=str(m["entity_id"] or m["name"]),
                shortfall_value=1.0,
                unit="项",
                summary_zh=m["description_zh"],
                suggested_actions_zh=[m["suggested_action_zh"]] if m["suggested_action_zh"] else [],
            ).to_dict()
        )

    return iis_report, diag_items


#: NO 侧约束类别 token → legacy IIS 词表（2.5c-S3 切流契约兼容）
_NO_TO_LEGACY_IIS_CATEGORY: dict[str, str] = {
    "FIRM_ORDER": "FIRM_WORK_ORDER",
    "FROZEN_ZONE": "FROZEN_ZONE",
    "LINE_CAPACITY": "LINE_CAPACITY",
    "SUBCONTRACT_CAPACITY": "SUBCONTRACT_CAPACITY",
    "TRANSPORT_POOL": "TRANSPORT_POOL",
    "FLOW_BALANCE": "MATERIAL_BALANCE",
    "SINK_BALANCE": "MATERIAL_BALANCE",
    "WAREHOUSE_STORAGE": "WAREHOUSE_CAPACITY",
    "WAREHOUSE_THROUGHPUT": "WAREHOUSE_CAPACITY",
    "DEMAND": "DEMAND_FULFILLMENT",
    "SERVICE_FLOOR": "DEMAND_FULFILLMENT",
    "SUPPLIER_CAPACITY": "SUPPLIER_CAPACITY",
    "SUPPLIER_SHARE": "SUPPLIER_SHARE",
    "DIST_SHARE": "DIST_SHARE",
    "STRATEGY_BOUND": "STRATEGY_BOUND",
}

#: NO ``CUSTOM_RULE`` 按约束名前缀细分（MOQ_MIN/MOQ_MAX → 采购 MOQ；SRC_FLOW/SRC_ONE → 单源锁定）
_NO_CUSTOM_RULE_PREFIX_CATEGORY: tuple[tuple[str, str], ...] = (
    ("MOQ_", "SUPPLIER_MOQ"),
    ("SRC_", "SINGLE_SOURCE_LOCK"),
)


def _legacy_iis_category(no_category: str, name: Any) -> str:
    """NO 侧类别 token → legacy 词表（未映射者归 OTHER，原值保留在 ``no_category``）。"""
    if no_category == "CUSTOM_RULE":
        for prefix, legacy in _NO_CUSTOM_RULE_PREFIX_CATEGORY:
            if str(name).startswith(prefix):
                return legacy
        return "OTHER"
    return _NO_TO_LEGACY_IIS_CATEGORY.get(no_category, "OTHER")


def build_iis_report_from_no_iis(no_iis: dict[str, Any]) -> dict[str, Any]:
    """把 NO 结构化 IIS（``engine/no/diagnostics.py::structured_iis_report``）装配为 legacy 兼容报告。

    2.5c-S3 切流：``/api/sop/diagnose-iis`` 与既有消费者读取 legacy 的 ``has_iis`` / ``method`` /
    ``member_count`` / ``members`` / ``summary_zh`` / ``root_cause_categories`` /
    ``suggested_actions_zh`` 等键，这里按同一键集合装配；NO 原生结构以 ``no_native`` 增量保留。
    类别 token 按 ``_NO_TO_LEGACY_IIS_CATEGORY`` 映射到 legacy 词表，NO 原值保留在成员 ``no_category``。
    """
    constraints = list(no_iis.get("constraints") or [])
    var_bounds = list(no_iis.get("var_bounds") or [])
    notes = [str(x) for x in (no_iis.get("notes") or [])]

    members: list[dict[str, Any]] = []
    for c in constraints:
        no_cat = str(c.get("category") or "OTHER")
        cat = _legacy_iis_category(no_cat, c.get("name"))
        members.append(
            {
                "name": c.get("name"),
                "kind": "CONSTRAINT",
                "side": c.get("side"),
                "category": cat,
                "category_label_zh": _CATEGORY_LABELS_ZH.get(cat, cat),
                "no_category": no_cat,
                "period_id": c.get("period_id") or "ALL",
                "entity_id": c.get("entity_id") or "",
                "sku_id": c.get("sku_id") or "",
                "description_zh": c.get("description_zh") or str(c.get("name")),
                "suggested_action_zh": c.get("suggested_action_zh") or "",
            }
        )
    for v in var_bounds:
        side = str(v.get("bound") or "").upper()
        members.append(
            {
                "name": v.get("name"),
                "kind": "VAR_LB" if side == "LB" else "VAR_UB",
                "side": side,
                "category": "OTHER",
                "category_label_zh": _CATEGORY_LABELS_ZH["OTHER"],
                "no_category": "VAR_BOUND",
                "period_id": "ALL",
                "entity_id": "",
                "sku_id": "",
                "description_zh": v.get("description_zh") or str(v.get("name")),
                "suggested_action_zh": "",
            }
        )
    if var_bounds:
        notes.append("NO 侧变量边界成员未携带业务类别，已按 OTHER 归类。")
    notes.append("类别 token 已由 NO 词表映射到 legacy 词表（成员 no_category 保留 NO 原值）；未映射者归 OTHER。")

    priority_order = {
        "FIRM_WORK_ORDER": 0,
        "FROZEN_ZONE": 1,
        "SUPPLIER_SHARE": 2,
        "DIST_SHARE": 3,
        "SUPPLIER_MOQ": 4,
        "SINGLE_SOURCE_LOCK": 5,
        "DEMAND_FULFILLMENT": 6,
        "LINE_CAPACITY": 7,
        "SUPPLIER_CAPACITY": 8,
        "TRANSPORT_POOL": 9,
        "WAREHOUSE_CAPACITY": 10,
        "STRATEGY_BOUND": 11,
        "MATERIAL_BALANCE": 12,
        "OTHER": 99,
    }
    members.sort(key=lambda m: (priority_order.get(m["category"], 50), m["period_id"], str(m["name"])))

    categories: list[str] = []
    actions_zh: list[str] = []
    for m in members:
        if m["category"] not in categories:
            categories.append(m["category"])
        act = str(m.get("suggested_action_zh") or "").strip()
        if act and act not in actions_zh:
            actions_zh.append(act)
    if not actions_zh:
        actions_zh.append("检查上述极小冲突子系统涉及的产线工时、锁定工单、采购份额及策略扩容开关。")

    method = no_iis.get("method")
    method_label_zh = _IIS_METHOD_LABELS_ZH.get(str(method), str(method))
    non_balance = [m for m in members if m["category"] != "MATERIAL_BALANCE"]
    focus_items = non_balance[:3] if non_balance else members[:3]
    focus_text = "；".join(str(m["description_zh"]) for m in focus_items) if focus_items else "未提取到具体冲突成员"
    cat_labels = "、".join(_CATEGORY_LABELS_ZH.get(c, c) for c in categories[:4])
    summary_zh = (
        f"经 {method_label_zh} 定位，模型存在不可行硬冲突（极小冲突核含 {len(members)} 条约束/边界，"
        f"涉及 {cat_labels or '关键约束'}）：{focus_text}"
    )

    return {
        "has_iis": True,
        "method": method,
        "method_label_zh": method_label_zh,
        "solver_name": no_iis.get("solver_name"),
        "elapsed_seconds": no_iis.get("elapsed_seconds"),
        "member_count": len(members),
        "summary_zh": summary_zh,
        "root_cause_categories": categories,
        "members": members,
        "suggested_actions_zh": actions_zh[:8],
        "notes": notes,
        # NO 侧增量披露（legacy 无对应键）
        "extracted": no_iis.get("extracted", True),
        "error": no_iis.get("error"),
        "no_native": no_iis,
    }
