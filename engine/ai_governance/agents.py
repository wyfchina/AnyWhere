"""四分权独立审查代理：知识拓展、异常诊断、规则合规与对抗式前提证伪。

四个函数彼此无共享记忆、互不调用，各自仅消费只读证据切片并由确定性逻辑驱动判定。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.ai_governance.contracts import (
    AnomalyEvidenceReference,
    AnomalyFinding,
    ComplianceCheckItem,
    GovernanceThresholds,
    KnowledgeInsight,
    PremiseChallenge,
)


def run_knowledge_expander(slice_data: Mapping[str, Any]) -> list[KnowledgeInsight]:
    """模块一（知识拓展）：依据网络拓扑轮廓识别适用的跨层治理模式与改善抓手。"""
    insights: list[KnowledgeInsight] = []
    site_counts = dict(slice_data.get("site_counts") or {})
    fac_cnt = int(site_counts.get("FACTORY", 0))
    dc_cnt = int(site_counts.get("DC", 0))
    sup_cnt = int(site_counts.get("SUPPLIER", 0))
    cust_cnt = int(site_counts.get("CUSTOMER", 0))

    if slice_data.get("has_changeover_matrix") and slice_data.get("has_multi_plant_fg"):
        insights.append(
            KnowledgeInsight(
                insight_id="KN_MFG_CO_GAME",
                title="厂际经济分工与车间换型损耗博弈",
                domain_tag="车间 ↔ 厂际协同",
                mechanism_explanation=(
                    f"网络含 {fac_cnt} 座工厂且存在显式产线换型成本；若按静态单价将订单集中分配至单一基地，"
                    "容易诱发高频切换吞噬有效工时，实际有效产能将显著低于名义班次工时。"
                ),
                candidate_levers=[
                    "引入多工厂均衡分工约束或扩大同家族连续生产批量",
                    "将实测换型损耗折减系数回灌中长期 S&OP 产能上限",
                    "评估最小换型优先排产规则与成品安全库存配合效果",
                ],
                applicable_evidence=(
                    f"网络包含 {fac_cnt} 家工厂、{slice_data.get('finished_skus_count', 0)} 个成品品规且已启用换型矩阵"
                ),
            )
        )

    if slice_data.get("has_bom"):
        insights.append(
            KnowledgeInsight(
                insight_id="KN_BOM_KITTING",
                title="多级装配齐套制约与长交期物料错配效应",
                domain_tag="供应 ↔ 生产齐套",
                mechanism_explanation=(
                    f"当前涉及 {slice_data.get('raw_skus_count', 0)} 种原料参与结构化 BOM 装配。"
                    "哪怕仅有单一长交期辅助原料缺货，也会锁死整张成品工单，使本地低值快料同步积压。"
                ),
                candidate_levers=[
                    "在工厂端建立按装配件反推净需求的齐套约束与预留台账",
                    "对长交期关键件单独设置更高安全库存缓冲或备份供应商",
                ],
                applicable_evidence=(
                    f"网络配置 {sup_cnt} 家供应商，含多物料装配结构"
                ),
            )
        )

    if not slice_data.get("has_multi_source_raw") or not slice_data.get("has_multi_plant_fg"):
        single_desc = (
            "网络局部仍存在单一供货源或单厂专产成品；当遭遇停产或干线中断时，系统缺乏即时可切换的物理备用通道。"
            if fac_cnt > 0
            else "网络仍存在单源货源直供成品或单一分拨节点依赖；当遭遇上游断供或干线中断时，系统缺乏即时可切换的物理备用通道。"
        )
        insights.append(
            KnowledgeInsight(
                insight_id="KN_SINGLE_POINT_RESILIENCE",
                title="单源依赖下的韧性边界与切换预案",
                domain_tag="供应链抗毁性",
                mechanism_explanation=single_desc,
                candidate_levers=[
                    "为高毛利核心物料/品规补建认证备份来源（哪怕单位成本略高）",
                    "在核心仓节点针对不可替代品规核算停机天数对应的安全缓冲",
                ],
                applicable_evidence=(
                    "部分原料或成品在网络图中仅挂接唯一上游供给节点"
                    if fac_cnt > 0
                    else "部分成品或分拨仓仅挂接唯一上游直供货源"
                ),
            )
        )

    if slice_data.get("has_ftl_lanes") or slice_data.get("has_lastmile_fleet"):
        insights.append(
            KnowledgeInsight(
                insight_id="KN_LMO_CONSOLIDATION",
                title="干线拼车等车与末端时间窗的反向节拍传导",
                domain_tag="仓网 ↔ 末端配送",
                mechanism_explanation=(
                    f"覆盖 {dc_cnt} 座分拨仓与 {cust_cnt} 家客户且含整车合运或末端车队约束。"
                    "若仓库截单过晚或干线过度等待拼满整车，将导致货物错过当天收货窗口而顺延整夜滞留。"
                ),
                candidate_levers=[
                    "对齐干线最大等车等待时间与分拨仓装卸截单时刻",
                    "对高密度客户群采用多点串点配送替代单票专车直发",
                ],
                applicable_evidence=(
                    f"启用{'干线整车合运规则' if slice_data.get('has_ftl_lanes') else '末端车队配置'}，服务 {cust_cnt} 个客户节点"
                ),
            )
        )

    if not insights:
        insights.append(
            KnowledgeInsight(
                insight_id="KN_BASELINE_SAFETY",
                title="基线多级库存与服务水平权衡",
                domain_tag="库存策略",
                mechanism_explanation="当前网络结构较为精简，核心关注点在于持有成本、缺货罚金与履约准时率之间的帕累托权衡。",
                candidate_levers=[
                    "通过参数变化扫描定位不同安全库存倍率下的成本拐点",
                    "开启蒙特卡洛随机波动校验服务水平下界稳定性",
                ],
                applicable_evidence=f"仿真规划周期 {slice_data.get('horizon_weeks', 12)} 周",
            )
        )

    return insights


def run_anomaly_diagnoser(slice_data: Mapping[str, Any]) -> list[AnomalyFinding]:
    """模块二（异常诊断）：基于确定性实跑证据链识别运行异常，区分事实与待查假设。"""
    findings: list[AnomalyFinding] = []
    otif = float(slice_data.get("otif", 1.0))
    dropped_qty = float(slice_data.get("dropped_qty", 0.0))
    late_qty = float(slice_data.get("late_qty", 0.0))
    max_util = float(slice_data.get("max_line_utilization", 0.0))
    overloaded = list(slice_data.get("overloaded_lines") or [])
    co_hours = float(slice_data.get("changeover_total_hours", 0.0))
    avg_load = float(slice_data.get("avg_load_factor", 1.0))
    bullwhip = float(slice_data.get("bullwhip_ratio", 1.0))
    dock_wait = float(slice_data.get("avg_dock_wait_minutes", 0.0))
    traces = dict(slice_data.get("trace_root_causes") or {})
    deltas = dict(slice_data.get("benchmark_deltas") or {})
    pnl = dict(slice_data.get("pnl_cny") or {})
    net_margin = float(slice_data.get("net_margin_ratio", 0.0))
    profit_cny = float(slice_data.get("profit_cny", 0.0))

    # 1. 履约失守与四段归因定位
    if otif < 0.95 or dropped_qty > 0 or late_qty > 0:
        sev: Any = "CRITICAL" if otif < 0.85 or dropped_qty > 0 else "HIGH"
        bad_tags = {k: v for k, v in traces.items() if k != "ON_TIME" and v > 0}
        top_tag_desc = (
            "、".join(f"{k}({v}笔)" for k, v in sorted(bad_tags.items(), key=lambda x: -x[1])[:3])
            if bad_tags
            else "暂无明细归因记录"
        )
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_OTIF_LOSS",
                title="订单履约出现延迟或丢单缺口",
                severity=sev,
                impact_summary=f"当前准时履约率为 {otif * 100:.2f}%，延迟交付 {late_qty:,.0f} 件，丢单流失 {dropped_qty:,.0f} 件。",
                verified_facts=[
                    f"全网准时履约率 {otif * 100:.2f}%，货量服务水平 {float(slice_data.get('product_service_level', otif)) * 100:.2f}%",
                    f"延误与丢单溯源分布：{top_tag_desc}",
                ],
                hypotheses_to_verify=[
                    "需核对是受车间换型排队挤压，还是上游原料交期滞后导致未能及时齐套",
                    "如存在高丢单，需复核当前安全库存是否覆盖补货提前期内的需求峰值",
                ],
                recommended_action="先查看四段归因占比最大的环节：若属车间拥堵则核查换型批量；若属分拨仓断货则重跑安全库存自动寻优。",
                technical_detail=f"otif={otif:.4f}, late_qty={late_qty}, dropped_qty={dropped_qty}, trace_tags={bad_tags}",
            )
        )

    # 2. 产线瓶颈与换型工时吞噬
    if max_util >= 0.85 or co_hours >= 15.0:
        line_desc = (
            "、".join(f"{it['line_id']}({it['utilization'] * 100:.1f}%)" for it in overloaded[:3])
            if overloaded
            else f"峰值负荷 {max_util * 100:.1f}%"
        )
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_LINE_BOTTLENECK",
                title="车间核心产线逼近满负荷或换型损耗偏高",
                severity="HIGH" if max_util >= 0.92 else "MEDIUM",
                impact_summary=f"产线最高利用率达 {max_util * 100:.1f}%，累计换型耗损 {co_hours:.1f} 小时，缓冲余量收窄。",
                verified_facts=[
                    f"高负荷产线清单：{line_desc}",
                    f"周期累计换型时长 {co_hours:.1f} 小时，换型成本 ¥{float(pnl.get('Changeover Cost', 0.0)):,.0f}",
                ],
                hypotheses_to_verify=[
                    "需与现场车间确认名义班次工时是否计入常规点检与非计划微停时间",
                    "若多品类混线切换频繁，需评估是否具备合批连产的物理可行性",
                ],
                recommended_action="在自主仿真中尝试切换为最小换型排产规则或扩大单次生产批量，验证对吞吐的缓解幅度。",
                technical_detail=f"max_line_utilization={max_util}, co_hours={co_hours}, overloaded={overloaded}",
            )
        )

    # 3. 成本结构与相对基准异动
    if deltas and (
        float(deltas.get("total_cost_delta_pct", 0.0)) >= 0.05
        or float(deltas.get("profit_delta_cny", 0.0)) <= -50_000.0
    ):
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_BENCHMARK_DIVERGENCE",
                title="相对基准方案出现成本显著抬升或利润收缩",
                severity="HIGH" if float(deltas.get("profit_delta_cny", 0.0)) < -100_000 else "MEDIUM",
                impact_summary=(
                    f"较对比基准总成本变化 {float(deltas.get('total_cost_delta_pct', 0.0)) * 100:+.2f}%"
                    f"（¥{float(deltas.get('total_cost_delta_cny', 0.0)):+,.0f}），"
                    f"净利润变化 ¥{float(deltas.get('profit_delta_cny', 0.0)):+,.0f}。"
                ),
                verified_facts=[
                    f"当前总成本 ¥{float(slice_data.get('total_cost_cny', 0.0)):,.0f}，净利润 ¥{profit_cny:,.0f}",
                    f"较基准 OTIF 变动 {float(deltas.get('otif_delta', 0.0)) * 100:+.2f}%",
                ],
                hypotheses_to_verify=[
                    "需确认新增成本是来自高水位场地峰值计费、长距备选调拨运费，还是冗余库存积压",
                ],
                recommended_action="核查财务成本拆解中增幅最大的科目，评估溢价换取的履约提升是否符合商业目标。",
                technical_detail=f"benchmark_deltas={deltas}",
            )
        )
    elif (
        "profit_cny" in slice_data
        and "net_margin_ratio" in slice_data
        and (profit_cny < 0 or net_margin < 0.03)
    ):
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_THIN_MARGIN",
                title="方案整体净利率处于脆弱边缘或发生亏损",
                severity="CRITICAL" if profit_cny < 0 else "HIGH",
                impact_summary=f"方案净利润 ¥{profit_cny:,.0f}（净利率 {net_margin * 100:.2f}%），抗成本波动空间极窄。",
                verified_facts=[
                    f"净利润 ¥{profit_cny:,.0f}，总成本 ¥{float(slice_data.get('total_cost_cny', 0.0)):,.0f}",
                    f"运输费 ¥{float(pnl.get('Transportation Cost', 0.0)):,.0f}，库存持有 ¥{float(pnl.get('Inventory Carrying Cost', 0.0)):,.0f}，场地固定 ¥{float(pnl.get('Facility Cost', 0.0)):,.0f}",
                ],
                hypotheses_to_verify=[
                    "需核实运费高企或场地峰值费用是否存在参数配置过松（如高水位峰值仓租计费）",
                ],
                recommended_action="逐项审视高占比成本项，优化调拨结构与库存上限。",
                technical_detail=f"profit_cny={profit_cny}, net_margin_ratio={net_margin}",
            )
        )

    # 4. 运力低满载与牛鞭效应 / 月台排队
    if 0.0 < avg_load < 0.65:
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_LOW_LOAD_FACTOR",
                title="干线或末端发运装载率偏低，存在空驶浪费",
                severity="MEDIUM",
                impact_summary=f"平均装载率仅 {avg_load * 100:.1f}%，运输费用效率偏低。",
                verified_facts=[
                    f"实跑平均车载满载率 {avg_load * 100:.1f}%",
                    f"运输总费用 ¥{float(pnl.get('Transportation Cost', 0.0)):,.0f}",
                ],
                hypotheses_to_verify=[
                    "需核查是否因小批量高频补货触发了未凑整的零担/专线直发",
                ],
                recommended_action="在参数变化实验中扫描“整车最低满载率”与“凑车等待时长”，评估拼车降本与交期之间的平衡。",
                technical_detail=f"avg_load_factor={avg_load}",
            )
        )

    if bullwhip >= 1.35:
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_BULLWHIP",
                title="上游补货波动显著大于终端需求波动（牛鞭放大）",
                severity="MEDIUM",
                impact_summary=f"全链牛鞭效应系数达 {bullwhip:.2f}，上游工厂与供应商将承受间歇性波峰冲击。",
                verified_facts=[
                    f"测算上游订货/终端需求波动比 = {bullwhip:.2f}",
                    f"全网时均库存 {float(slice_data.get('total_network_inv_pcs', 0.0)):,.0f} 件",
                ],
                hypotheses_to_verify=[
                    "需确认过大的补货上限倍率或长盘点周期是否制造了集中大单冲峰",
                ],
                recommended_action="收窄补货上限差距或缩短盘点补货周期以平滑上游排产节奏。",
                technical_detail=f"bullwhip_ratio={bullwhip}",
            )
        )

    if dock_wait >= 35.0:
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_DOCK_CONGESTION",
                title="分拨仓月台装卸排队等待偏长",
                severity="MEDIUM",
                impact_summary=f"平均月台等待达 {dock_wait:.1f} 分钟，增加车辆周转压力并压缩末端配送窗口。",
                verified_facts=[f"末端调度实测平均月台等待 {dock_wait:.1f} 分钟"],
                hypotheses_to_verify=["需核对集中波次出库与现有月台门数量是否匹配"],
                recommended_action="增加高峰时段装卸门资源或错峰设置截单波次。",
                technical_detail=f"avg_dock_wait_minutes={dock_wait}",
            )
        )

    if not findings:
        findings.append(
            AnomalyFinding(
                anomaly_id="ANOM_HEALTHY",
                title="当前运行指标未发现显著异常波动",
                severity="LOW",
                impact_summary=f"准时履约率 {otif * 100:.2f}%，净利润 ¥{profit_cny:,.0f}，产线负荷与满载率均处于平稳区间。",
                verified_facts=[
                    f"OTIF {otif * 100:.2f}%，丢单 {dropped_qty:.0f} 件",
                    f"产线峰值利用率 {max_util * 100:.1f}%，平均满载率 {avg_load * 100:.1f}%",
                ],
                hypotheses_to_verify=["仍需结合前提证伪模块核验当前高表现是否建立在过度乐观的边界假设之上"],
                recommended_action="建议配合查看前提证伪清单与合规门控后再定稿发布。",
                technical_detail=f"otif={otif}, profit={profit_cny}, max_util={max_util}, avg_load={avg_load}",
            )
        )

    evidence_fields: dict[str, tuple[str, ...]] = {
        "ANOM_OTIF_LOSS": ("otif", "late_qty", "dropped_qty", "trace_root_causes"),
        "ANOM_LINE_BOTTLENECK": ("max_line_utilization", "overloaded_lines", "changeover_total_hours"),
        "ANOM_BENCHMARK_DIVERGENCE": ("benchmark_deltas", "total_cost_cny", "profit_cny"),
        "ANOM_THIN_MARGIN": ("profit_cny", "net_margin_ratio", "total_cost_cny"),
        "ANOM_LOW_LOAD_FACTOR": ("avg_load_factor",),
        "ANOM_BULLWHIP": ("bullwhip_ratio",),
        "ANOM_DOCK_CONGESTION": ("avg_dock_wait_minutes",),
        "ANOM_HEALTHY": ("otif", "max_line_utilization", "avg_load_factor"),
    }
    for finding in findings:
        finding.evidence_refs = [
            AnomalyEvidenceReference(
                evidence_id=f"EV_{field.upper()}",
                source_field=f"anomaly_diagnoser.{field}",
                observed_value=slice_data[field],
                interpretation="该只读指标作为异常规则触发或未触发的直接证据；不是因果证明。",
            )
            for field in evidence_fields.get(finding.anomaly_id, ())
            if field in slice_data
        ]
        finding.signal_assessment = (
            "NO_RULE_MATCH" if finding.anomaly_id == "ANOM_HEALTHY" else "DIRECT_RULE_MATCH"
        )
        finding.causal_status = "NOT_ESTABLISHED"
        finding.uncertainty_note = (
            "这是规则对当前观测值的分类，不代表没有潜在风险；仍需结合前提质询与现场证据。"
            if finding.anomaly_id == "ANOM_HEALTHY"
            else "已确认的是所列指标及规则触发；候选原因尚未通过因果实验或现场证据验证。"
        )
    return findings


def run_compliance_auditor(
    slice_data: Mapping[str, Any],
    thresholds: GovernanceThresholds,
) -> list[ComplianceCheckItem]:
    """模块三（规则合规）：对照企业制度红线逐项核查（严格按三段式业务语言输出）。"""
    checks: list[ComplianceCheckItem] = []

    # 1. 物料守恒与财务勾稽硬一致性
    cons_ok = bool(slice_data.get("conservation_passed", True))
    pnl_ok = bool(slice_data.get("pnl_balanced", True))
    cons_err = float(slice_data.get("conservation_max_abs_error", 0.0))
    c1_status = "PASS" if (cons_ok and pnl_ok) else "CHALLENGE"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_CONSERVATION_PNL",
            rule_name="账实物料守恒与财务收支勾稽",
            status=c1_status,
            when_triggered="当任一仓库/工厂的期初+入库-出库与期末库存不相等，或出现负库存、收入成本差与利润不平账时触发。",
            system_action="标记本次仿真账本存在数据失真风险，将本项设为放行前必答质询项并提示冻结直接对外引用。",
            field_guidance="检查基础台账期初库存、负库存配置或重新执行全量仿真；确认无异常后再做财务核算。",
            observed_value_text="守恒与勾稽全部平账" if c1_status == "PASS" else f"最大误差 {cons_err:.6f}",
            threshold_text="误差严格为 0 且利润完全勾稽",
            mandatory_challenge=(c1_status == "CHALLENGE"),
            technical_detail=f"conservation_passed={cons_ok}, max_abs_error={cons_err}, pnl_balanced={pnl_ok}",
        )
    )

    # 2. 客户准时履约底线
    otif = float(slice_data.get("otif", 1.0))
    min_otif = float(thresholds.min_otif)
    c2_status = "PASS" if otif >= min_otif else ("WARN" if otif >= min_otif - 0.05 else "CHALLENGE")
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_SERVICE_FLOOR",
            rule_name="客户准时履约率合同底线",
            status=c2_status,
            when_triggered=f"当方案预测全网准时履约率低于企业服务底线（{min_otif * 100:.0f}%）时触发，低于 {max(0.0, (min_otif - 0.05) * 100):.0f}% 升级为必答质询。",
            system_action="对未达标方案发出履约违约与客户流失预警；若触及强质询线，则要求决策人在放行前签署风险接收说明。",
            field_guidance="核查缺货重点客户与对应分拨仓安全库存水位；必要时运行安全库存自动寻优或增加备份调拨路径。",
            observed_value_text=f"{otif * 100:.2f}%",
            threshold_text=f"≥ {min_otif * 100:.1f}%",
            mandatory_challenge=(c2_status == "CHALLENGE"),
            technical_detail=f"observed_otif={otif}, min_otif={min_otif}",
        )
    )

    # 3. 独家供应商/单源供货集中度红线
    ss_share = float(slice_data.get("single_source_cost_share", 0.0))
    ss_items = list(slice_data.get("single_source_raw_items") or [])
    max_ss = float(thresholds.max_single_source_cost_share)
    c3_status = "PASS" if ss_share <= max_ss else ("CHALLENGE" if ss_share >= max_ss + 0.15 else "WARN")
    sample_ss = "、".join(f"{x['raw_sku_id']}({x['supplier_id']})" for x in ss_items[:3])
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_SINGLE_SOURCE_SUPPLY",
            rule_name="上游原料单源供货集中度红线",
            status=c3_status,
            when_triggered=f"当仅绑定单一供应商的原料品规占比超过红线（{max_ss * 100:.0f}%）时触发提醒；高出红线 15 个百分点以上升级为必答质询。",
            system_action="揭示断供单点失效暴露面，要求采购与计划确认是否已签署长期锁能协议或备有替代资质供应商。",
            field_guidance=(
                f"优先针对单源物料（如 {sample_ss}）在网络主数据中补充二供认证及阶梯分配比例。"
                if ss_items
                else "当前上游原料已具备多源备份结构，维持定期核查即可。"
            ),
            observed_value_text=f"{ss_share * 100:.1f}%（{len(ss_items)} 种单源原料）",
            threshold_text=f"≤ {max_ss * 100:.1f}%",
            mandatory_challenge=(c3_status == "CHALLENGE"),
            technical_detail=f"single_source_share={ss_share}, items={ss_items[:5]}",
        )
    )

    # 4. 单厂独产成品约束核查
    single_fg = list(slice_data.get("single_plant_finished_skus") or [])
    c4_status = "PASS" if not single_fg else "WARN"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_SINGLE_PLANT_FG",
            rule_name="成品跨工厂备份生产覆盖度",
            status=c4_status,
            when_triggered="当存在仅能由唯一一家工厂生产的成品时触发提醒。",
            system_action="标出无备用产能托底的成品清单，提醒工艺与设备部门关注对应工厂核心产线的预防性维护。",
            field_guidance=(
                f"核对成品 {', '.join(single_fg[:4])} 的工艺切换可行性；若确属独家专用设备，需拉高成品安全库存储备。"
                if single_fg
                else "所有成品均具备两座及以上工厂备份能力，保持现状。"
            ),
            observed_value_text=f"{len(single_fg)} 个成品仅单厂可产" if single_fg else "全部成品已实现多厂备份",
            threshold_text="关键成品建议 ≥ 2 家工厂可生产",
            mandatory_challenge=False,
            technical_detail=f"single_plant_finished_skus={single_fg}",
        )
    )

    # 5. 零安全库存裸奔品规核查
    zero_ss = list(slice_data.get("zero_safety_stock_items") or [])
    tot_pairs = int(slice_data.get("total_policy_pairs", 0))
    c5_status = "PASS" if not zero_ss else ("CHALLENGE" if len(zero_ss) >= max(2, tot_pairs // 3) else "WARN")
    ss_preview = ", ".join(f"{x['facility_id']}/{x['sku_id']}" for x in zero_ss[:4])
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_SAFETY_STOCK_FLOOR",
            rule_name="仓储与厂区安全库存底线核查",
            status=c5_status,
            when_triggered="当仓库或工厂库存策略中存在安全库存设置为 0 的品规时触发，大面积零缓冲升级为必答质询。",
            system_action="警示对应品规毫无缓冲余地，任何交期延迟或急单都将直接转化为缺货断供。",
            field_guidance=(
                f"核查 {ss_preview} 是否属于按单生产；若为常备品，请通过寻参补设安全库存。"
                if zero_ss
                else "全部库存策略节点均已配置非零安全库存缓冲。"
            ),
            observed_value_text=f"{len(zero_ss)} / {tot_pairs} 组库存策略为 0",
            threshold_text="常备品规安全库存 > 0",
            mandatory_challenge=(c5_status == "CHALLENGE"),
            technical_detail=f"zero_safety_stock_items={zero_ss[:8]}, total_pairs={tot_pairs}",
        )
    )

    # 6. 计入隐性缺货罚金后的实际盈利底线
    adj_profit = float(slice_data.get("adjusted_profit_cny", 0.0))
    pen_cny = float(slice_data.get("stockout_penalty_cny", 0.0))
    include_pen = bool(slice_data.get("include_stockout_penalty_in_pnl", False))
    c6_status = "PASS" if adj_profit > 0 else "CHALLENGE"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_TRUE_PROFIT_FLOOR",
            rule_name="扣减隐性缺货罚金后真实盈利底线",
            status=c6_status,
            when_triggered="当将未入账的客户缺货违约罚金一并扣减后，方案真实净利润转为零或亏损时触发必答质询。",
            system_action="防止账面财务利润掩盖了隐性客户违约与商誉损失，强制要求管理层明确接受亏损或调整排产配额。",
            field_guidance="复核缺货罚金单价设定及大额丢单来源；优先提升高罚金产品履约保障或核验产能投资回报。",
            observed_value_text=f"还原后净利 ¥{adj_profit:,.0f}" + (f"（含账外罚金 ¥{pen_cny:,.0f}）" if not include_pen and pen_cny > 0 else ""),
            threshold_text="还原隐性罚金后净利润 > 0",
            mandatory_challenge=(c6_status == "CHALLENGE"),
            technical_detail=f"adjusted_profit_cny={adj_profit}, stockout_penalty_cny={pen_cny}, included={include_pen}",
        )
    )

    # 7. 在线主数据改动与本地文本文件同步一致性
    edited = list(slice_data.get("locally_edited_tables") or [])
    c7_status = "PASS" if not edited else "WARN"
    checks.append(
        ComplianceCheckItem(
            rule_id="COMP_DATA_SYNC",
            rule_name="工程库在线修订与本地基准文件一致性",
            status=c7_status,
            when_triggered="当用户在工作台在线修改了站点、费率或库存参数但尚未写回工程基准包时触发提醒。",
            system_action="提示当前仿真依据的是平台工作台修订版数据，如团队成员只查看本地文件夹将看到旧版数值。",
            field_guidance=(
                f"当前有 {len(edited)} 张表存在在线修订，正式交付前请在数据工坊导出或同步写回基线文件。"
                if edited
                else "工程数据库与本地基线文件完全同步一致。"
            ),
            observed_value_text=f"{len(edited)} 张表待回写" if edited else "完全同步一致",
            threshold_text="正式归档前在线改动全部落盘一致",
            mandatory_challenge=False,
            technical_detail=f"locally_edited_tables={edited}",
        )
    )

    return checks


def run_premise_falsifier(slice_data: Mapping[str, Any]) -> list[PremiseChallenge]:
    """模块四（对抗式前提证伪 / 红军）：专职攻击当前结果依赖的脆弱前提。"""
    challenges: list[PremiseChallenge] = []
    demand_cv = float(slice_data.get("demand_cv", 0.0))
    lt_cv = float(slice_data.get("lead_time_cv", 0.0))
    n_reps = int(slice_data.get("n_replications", 1))
    enable_dis = bool(slice_data.get("enable_disruptions", True))
    ev_cnt = int(slice_data.get("events_triggered_count", 0))
    bo_mode = str(slice_data.get("backorder_mode", "unlimited_backorder"))
    include_pen = bool(slice_data.get("include_stockout_penalty_in_pnl", False))
    pen_cny = float(slice_data.get("stockout_penalty_cny", 0.0))
    max_util = float(slice_data.get("max_line_utilization", 0.0))
    overloaded = list(slice_data.get("overloaded_lines") or [])
    max_ss_lt = float(slice_data.get("max_single_source_lt_hours", 0.0))
    ss_cnt = int(slice_data.get("single_source_raw_count", 0))
    net_margin = float(slice_data.get("net_margin_ratio", 0.0))
    routing_approx = bool(slice_data.get("routing_uses_straight_detour", True))

    # 1. 攻击“无波动 / 确定性均值世界”前提
    if demand_cv <= 1e-6 or lt_cv <= 1e-6 or n_reps < 3:
        challenges.append(
            PremiseChallenge(
                challenge_id="FAL_DETERMINISTIC_ILLUSION",
                title="方案优良表现依赖「零波动确定性均值」脆弱前提",
                severity="CRITICAL",
                implicit_assumption="隐含假定客户日需求、供应商到货周期与生产节拍完全按固定值准确兑现，不发生任何随机抖动。",
                falsification_evidence=(
                    f"本次评估需求波动系数={demand_cv:.2f}、交期波动系数={lt_cv:.2f}、随机复制次数={n_reps}；"
                    "一旦引入现实常见 ±10%–15% 波动，当前库存余量极可能出现尾部断档。"
                ),
                failure_consequence="均值仿真下看似 100% 履约的紧凑库存策略，在实际波动季度可能触发连续多周缺货与紧急加急空运。",
                suggested_experiment="建议前往「自主 DES 仿真 → 参数变化实验」，以需求波动系数 0.00–0.25 扫描验证 P10 最坏履约下界。",
                suggested_nav_target="des",
                question_for_owner="若下季度现实需求与交期发生 ±10% 波动，现有安全库存能否兜住底线？是否已执行随机多次模拟验证？",
                mandatory_challenge=True,
                technical_detail=f"demand_cv={demand_cv}, lead_time_cv={lt_cv}, n_replications={n_reps}",
            )
        )

    # 2. 攻击“永不发生黑天鹅断供”前提
    if not enable_dis or ev_cnt == 0:
        challenges.append(
            PremiseChallenge(
                challenge_id="FAL_ZERO_DISRUPTION",
                title="方案假设全程零停机与零断供冲击（未经过抗压测试）",
                severity="HIGH",
                implicit_assumption="隐含假定全周期内所有核心工厂、供应商与干线通道 100% 保持正常通畅，不发生设备故障或封控断链。",
                falsification_evidence=(
                    f"本次运行停机冲击={'已关闭' if not enable_dis else '未命中任何停机事件'}，实际触发断供事件 0 次"
                    + (f"（网络中存在 {ss_cnt} 种单源原料，最长单源交期 {max_ss_lt:.0f} 小时）" if ss_cnt > 0 else "")
                    + "。"
                ),
                failure_consequence="在未测试断供恢复时长（TTR）的情况下上线紧平衡排程，一旦发生 7 天以上停产，单日停线损失即会击穿全年优化收益。",
                suggested_experiment="建议前往「自主 DES 仿真 → 风险分析实验」，对主力工厂及单源供应商加载 50%–65% 概率、7–14 天随机停机测试 VaR90 利润损失。",
                suggested_nav_target="des",
                question_for_owner="如果主力工厂或关键供应商发生 7–14 天突发停摆，现有成品安全库存能扛多少天不失约？是否接受不测风险直接推进？",
                mandatory_challenge=True,
                technical_detail=f"enable_disruptions={enable_dis}, events_triggered_count={ev_cnt}, ss_cnt={ss_cnt}",
            )
        )

    # 3. 攻击“客户无限耐心永远等货不丢单”前提
    if bo_mode == "unlimited_backorder":
        challenges.append(
            PremiseChallenge(
                challenge_id="FAL_INFINITE_PATIENCE",
                title="账面营收建立在「客户无限等待绝不退单」乐观假设上",
                severity="HIGH" if not include_pen or pen_cny > 0 else "MEDIUM",
                implicit_assumption="隐含假定所有缺货订单只要晚几天或晚几周补送，客户都 100% 照单全收且不取消订单、不索赔违约金。",
                falsification_evidence=(
                    "本次仿真采用无限期欠单待补机制；"
                    + (
                        f"且已累积测算缺货隐性罚金 ¥{pen_cny:,.0f} 未从账面净利润扣除。"
                        if not include_pen and pen_cny > 0
                        else "若客户合同约定超 72 小时即撤单或转购竞品，本方案预测营收将被高估。"
                    )
                ),
                failure_consequence="在旺季或产能爬坡期高估可实现销售额与客户满意度，误导产线备货决策。",
                suggested_experiment="建议在「自主 DES 仿真 → 参数变化实验」中切换“缺货履约策略”（对比无限待补 / 超时丢单 / 立即丢单）观测真实营收回落。",
                suggested_nav_target="des",
                question_for_owner="目标客户在现实商业合同中是否真的允许无限期欠单待补？实际超时撤单窗口是多少小时？",
                mandatory_challenge=True,
                technical_detail=f"backorder_mode={bo_mode}, stockout_penalty_cny={pen_cny}, included={include_pen}",
            )
        )

    # 4. 攻击“瓶颈产线 100% 满转零意外故障”前提
    if max_util >= 0.85:
        top_line = overloaded[0]["line_id"] if overloaded else "瓶颈产线"
        challenges.append(
            PremiseChallenge(
                challenge_id="FAL_NO_CAPACITY_HEADROOM",
                title=f"关键产线（{top_line}）几乎没有维保与急单缓冲余量",
                severity="HIGH" if max_util >= 0.92 else "MEDIUM",
                implicit_assumption="隐含假定高负荷产线在整个周期内零故障微停、零质量返工且员工排班出勤 100% 兑现。",
                falsification_evidence=(
                    f"{top_line} 利用率已达 {max_util * 100:.1f}%，可用缓冲窗口不足 {(1.0 - max_util) * 100:.1f}%。"
                ),
                failure_consequence="缺乏追产追赶能力（Catch-up Capacity），一旦出现一次微停或插单，积压工单将在后续数周滚雪球式蔓延。",
                suggested_experiment="建议进入「车间瓶颈与四段归因」核对各周有效产能折减系数，或验证外协分流方案。",
                suggested_nav_target="shopfloor",
                question_for_owner=f"对利用率已达 {max_util * 100:.1f}% 的 {top_line}，现场是否有夜班加班、周末加开或外部代工应急机制？",
                mandatory_challenge=(max_util >= 0.90),
                technical_detail=f"max_line_utilization={max_util}, overloaded={overloaded[:2]}",
            )
        )

    # 5. 攻击“直线距离代替真实路网拥堵”前提
    if routing_approx:
        challenges.append(
            PremiseChallenge(
                challenge_id="FAL_STRAIGHT_DISTANCE_ROUTING",
                title="运输时效与费用采用经纬度近似系数而非真实路网实测",
                severity="MEDIUM",
                implicit_assumption="隐含假定全国跨区及末端干线行驶里程与时长严格等同于直线距离乘以固定绕行系数，无限行、渡口或高峰堵车差异。",
                falsification_evidence="当前仿真底座未挂载真实街道级路网引擎实测 OD 矩阵，城配复杂路况或桥梁跨江路段里程误差可能达 10%–25%。",
                failure_consequence="若末端配送时间窗卡边（如 30 分钟内裕度），实际道路绕行可能导致错过客户收货门禁。",
                suggested_experiment="建议前往「GIS 网络与服务区」执行真实路网 OD 矩阵刷新并回写线路数据后复算。",
                suggested_nav_target="network",
                question_for_owner="对核心城配及干线高费用通道，是否需要采用真实公路路网距离覆盖默认直线折算后再做预算锁死？",
                mandatory_challenge=False,
                technical_detail=f"routing_uses_straight_detour={routing_approx}",
            )
        )

    # 6. 攻击“薄利安全垫极薄”前提
    if 0.0 < net_margin < 0.06:
        challenges.append(
            PremiseChallenge(
                challenge_id="FAL_FRAGILE_MARGIN",
                title="方案利润安全垫不足 6%，对运价或原料小幅涨价高度敏感",
                severity="HIGH",
                implicit_assumption="隐含假定执行期间运输费率、原料采购单价与成品售价完全锁定不变。",
                falsification_evidence=f"当前测算净利率仅 {net_margin * 100:.2f}%，一旦旺季运价上浮 10% 或单源原料涨价 5%，利润将迅速趋零。",
                failure_consequence="账面最优调度方案在实际采购执行后发生净亏损。",
                suggested_experiment="建议前往「18月 S&OP 匹配」执行最坏情景压力复核或重新谈判长协锁价。",
                suggested_nav_target="sop",
                question_for_owner="在净利率仅剩单位数百分比的前提下，关键原料价格与旺季承运商运价是否已签署锁价长协？",
                mandatory_challenge=True,
                technical_detail=f"net_margin_ratio={net_margin}",
            )
        )

    return challenges
