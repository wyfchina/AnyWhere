"""S&OP 不可行与硬能力冲突中文业务诊断生成器（阶段 S4：定位缺口并给出可操作对策）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

if TYPE_CHECKING:
    from engine.scenario_loader import CaseBundle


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
