"""ERP 脏数据阻断与业务一致性门禁（阶段 S4：在进入求解前拦截致命坏数）。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

from engine.scenario_loader import CaseBundle
from engine.sop.contracts import SopDataPackage, build_sop_data_package

if TYPE_CHECKING:
    from engine.sop.contracts import OperationalSnapshot


@dataclass
class GateViolation:
    """单条 ERP 数据质量熔断或预警条目。"""

    severity: Literal["HARD_BLOCK", "WARN"]
    rule_id: str
    table_name: str
    row_key: str
    message_zh: str
    suggested_fix_zh: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "rule_id": self.rule_id,
            "table_name": self.table_name,
            "row_key": self.row_key,
            "message_zh": self.message_zh,
            "suggested_fix_zh": self.suggested_fix_zh,
        }


@dataclass
class CircuitBreakerReport:
    """ERP 同步数据熔断体检汇总报告。"""

    passed: bool
    hard_block_count: int
    warn_count: int
    violations: list[GateViolation] = field(default_factory=list)
    summary_zh: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "hard_block_count": self.hard_block_count,
            "warn_count": self.warn_count,
            "summary_zh": self.summary_zh,
            "violations": [v.to_dict() for v in self.violations],
        }

    def to_markdown(self) -> str:
        lines = [
            "# ERP 脏数据熔断门禁报告",
            "",
            f"- 放行状态：{'通过（无 HARD_BLOCK）' if self.passed else '已熔断阻断'}",
            f"- 严重阻断（HARD_BLOCK）：{self.hard_block_count} 项 | 预警（WARN）：{self.warn_count} 项",
            f"- 总结：{self.summary_zh}",
            "",
        ]
        if self.violations:
            lines.extend(
                [
                    "| 级别 | 规则编号 | 来源表 | 定位键 | 问题描述 | 建议处置 |",
                    "| :---: | :--- | :--- | :--- | :--- | :--- |",
                ]
            )
            for v in self.violations:
                lines.append(
                    f"| {v.severity} | `{v.rule_id}` | `{v.table_name}` | `{v.row_key}` | {v.message_zh} | {v.suggested_fix_zh} |"
                )
        return "\n".join(lines) + "\n"


def _is_bad_num(val: Any) -> bool:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return True
    try:
        return not math.isfinite(float(val))
    except (TypeError, ValueError):
        return True


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def run_erp_circuit_breaker(
    bundle: CaseBundle,
    snapshot: OperationalSnapshot | dict[str, Any] | None = None,
    firm_work_orders: list[Any] | None = None,
    monthly_demand_df: pd.DataFrame | None = None,
    sop_package: SopDataPackage | None = None,
    price_deviation_ratio: float = 10.0,
) -> CircuitBreakerReport:
    """对 ERP 快照、锁定工单与滚动需求执行 6 项硬门禁/预警检查。"""
    violations: list[GateViolation] = []

    known_sites = {str(x) for x in bundle.sites["site_id"].tolist()} if not bundle.sites.empty else set()
    known_skus = {str(x) for x in bundle.products["sku_id"].tolist()} if not bundle.products.empty else set()
    known_lines = (
        {str(x) for x in bundle.production_lines["line_id"].tolist()}
        if not bundle.production_lines.empty
        else set()
    )
    sku_unit_value: dict[str, float] = (
        {str(r["sku_id"]): float(r["unit_value"]) for _, r in bundle.products.iterrows()}
        if not bundle.products.empty and "unit_value" in bundle.products.columns
        else {}
    )

    pkg = sop_package or build_sop_data_package(bundle)
    dem_df = monthly_demand_df if monthly_demand_df is not None else pkg.monthly_demand_plan

    # 1~3. 检查 OperationalSnapshot（允许传 dict 或 Pydantic 模型）
    if snapshot is not None:
        inv_list = list(_extract_attr(snapshot, "inventory", []) or [])
        if len(inv_list) == 0:
            violations.append(
                GateViolation(
                    severity="HARD_BLOCK",
                    rule_id="ERP_EMPTY_INVENTORY_SNAPSHOT",
                    table_name="inventory_snapshot",
                    row_key=str(_extract_attr(snapshot, "snapshot_id", "snapshot")),
                    message_zh="ERP 库存快照为空，继续运行将把全网现存库存视为 0，导致假缺货与过度排产。",
                    suggested_fix_zh="核对 ERP/WMS 库存抽数接口或 SQL 查询条件，确保有效仓位库存已导出。",
                )
            )
        for idx_i, rec in enumerate(inv_list):
            sid = str(_extract_attr(rec, "site_id", "")).strip()
            sku = str(_extract_attr(rec, "sku_id", "")).strip()
            oh = _extract_attr(rec, "on_hand_qty", None)
            res = _extract_attr(rec, "reserved_qty", 0.0)
            rk = f"{sid}|{sku}" if (sid or sku) else f"row_{idx_i + 1}"
            if sid not in known_sites or sku not in known_skus:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_ORPHAN_FK",
                        table_name="inventory_snapshot",
                        row_key=rk,
                        message_zh=f"存在未在主数据注册的站点 '{sid}' 或物料 '{sku}'。",
                        suggested_fix_zh="先补全 sites.csv / products.csv 主数据或修正 ERP 映射别名。",
                    )
                )
            if _is_bad_num(oh) or float(oh) < 0.0 or _is_bad_num(res) or float(res) < 0.0:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_NEGATIVE_OR_NAN",
                        table_name="inventory_snapshot",
                        row_key=rk,
                        message_zh=f"现存量 ({oh}) 或预留量 ({res}) 为负数或非数值。",
                        suggested_fix_zh="在 ERP 账面平账后再同步，或清洗负库存异常行。",
                    )
                )

        tr_list = list(_extract_attr(snapshot, "in_transit", []) or [])
        for idx_t, tr in enumerate(tr_list):
            orig = str(_extract_attr(tr, "origin_site_id", "")).strip()
            dest = str(_extract_attr(tr, "dest_site_id", "")).strip()
            sku = str(_extract_attr(tr, "sku_id", "")).strip()
            qty = _extract_attr(tr, "qty", None)
            rk = str(_extract_attr(tr, "shipment_id", f"tr_{idx_t + 1}"))
            if orig not in known_sites or dest not in known_sites or sku not in known_skus:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_ORPHAN_FK",
                        table_name="in_transit",
                        row_key=rk,
                        message_zh=f"在途运单引用了未注册节点 ({orig} -> {dest}) 或物料 '{sku}'。",
                        suggested_fix_zh="补全站点与 SKU 主数据或过滤无效调拨单。",
                    )
                )
            if _is_bad_num(qty) or float(qty) <= 0.0:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_NEGATIVE_OR_NAN",
                        table_name="in_transit",
                        row_key=rk,
                        message_zh=f"在途运单数量 ({qty}) 非法（须大于 0）。",
                        suggested_fix_zh="过滤已关闭/零数量在途单或修正源单数量。",
                    )
                )

    # 4. 已锁定工单外键、非负性与产线极限工时核验
    mfg_line_skus: set[tuple[str, str]] = set()
    mfg_line_rates: dict[tuple[str, str], float] = {}
    if not bundle.manufacturing_edges.empty:
        for _, mr in bundle.manufacturing_edges.iterrows():
            key_ls = (str(mr["line_id"]), str(mr["sku_id"]))
            mfg_line_skus.add(key_ls)
            mfg_line_rates[key_ls] = max(1e-6, float(mr.get("rate_units_per_hour", 100.0) or 100.0))

    if firm_work_orders:
        line_rates = (
            {str(r["line_id"]): float(r["rate_units_per_hour"]) for _, r in bundle.production_lines.iterrows()}
            if not bundle.production_lines.empty and "rate_units_per_hour" in bundle.production_lines.columns
            else {}
        )
        line_families = (
            {
                str(r["line_id"]): {x.strip() for x in str(r["supported_families"]).split(";") if x.strip()}
                for _, r in bundle.production_lines.iterrows()
            }
            if not bundle.production_lines.empty and "supported_families" in bundle.production_lines.columns
            else {}
        )
        sku_family = (
            {str(r["sku_id"]): str(r["product_family"]) for _, r in bundle.products.iterrows()}
            if not bundle.products.empty
            else {}
        )
        shift_df = pkg.production_shift_tiers
        shift_info = {}
        if not shift_df.empty:
            for _, r in shift_df.iterrows():
                lid_k = str(r["line_id"])
                pid_k = str(r.get("period_id", "") or "").strip()
                if lid_k not in shift_info or pid_k in ("", "DEFAULT"):
                    shift_info[lid_k] = r

        # 按 (line_id, period_id) 聚合已锁工单工时
        agg_hours: dict[tuple[str, str], float] = {}
        for idx_f, fw in enumerate(firm_work_orders):
            lid = str(_extract_attr(fw, "line_id", "")).strip()
            sku = str(_extract_attr(fw, "sku_id", "")).strip()
            pid = str(_extract_attr(fw, "period_id", "")).strip()
            qty = _extract_attr(fw, "firm_qty", None)
            rk = f"{lid}|{sku}|{pid}" if (lid or sku) else f"fw_{idx_f + 1}"

            if lid not in known_lines or sku not in known_skus:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_ORPHAN_FK",
                        table_name="firm_work_orders",
                        row_key=rk,
                        message_zh=f"锁定工单引用了未知产线 '{lid}' 或未知成品 '{sku}'。",
                        suggested_fix_zh="核对产线编码映射或成品主数据。",
                    )
                )
                continue
            if _is_bad_num(qty) or float(qty) < 0.0:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_NEGATIVE_OR_NAN",
                        table_name="firm_work_orders",
                        row_key=rk,
                        message_zh=f"锁定工单数量 ({qty}) 为负或非数值。",
                        suggested_fix_zh="修正 ERP 锁定工单剩余数量为非负数。",
                    )
                )
                continue

            if mfg_line_skus:
                if (lid, sku) not in mfg_line_skus:
                    violations.append(
                        GateViolation(
                            severity="HARD_BLOCK",
                            rule_id="ERP_LINE_INCOMPATIBLE_SKU",
                            table_name="firm_work_orders",
                            row_key=rk,
                            message_zh=f"产线 {lid} 在制造能力边 (manufacturing_edges) 中无成品 {sku} 生产资质。",
                            suggested_fix_zh="重新分派工单至具备该 SKU 资质的工厂/产线，或补齐 manufacturing_edges.csv。",
                        )
                    )
                    continue
            else:
                fam = sku_family.get(sku, "")
                if fam and lid in line_families and fam not in line_families[lid]:
                    violations.append(
                        GateViolation(
                            severity="HARD_BLOCK",
                            rule_id="ERP_LINE_INCOMPATIBLE_SKU",
                            table_name="firm_work_orders",
                            row_key=rk,
                            message_zh=f"产线 {lid} 不支持产品族 {fam}（物料 {sku}）。",
                            suggested_fix_zh="重新核对工单分派产线或更新产线能力矩阵。",
                        )
                    )
                    continue

            rate = mfg_line_rates.get((lid, sku), max(1e-6, line_rates.get(lid, 100.0)))
            agg_hours[(lid, pid)] = agg_hours.get((lid, pid), 0.0) + float(qty) / rate

        for (lid, pid), used_h in sorted(agg_hours.items()):
            sr = shift_info.get(lid)
            if sr is None:
                continue
            eff = float(sr.get("calibrated_effective_cap_ratio", 0.94))
            h_shift = float(sr.get("hours_per_shift_month", 192.0))
            base_cap = int(sr.get("base_shifts", 2)) * h_shift * eff
            max_cap = int(sr.get("max_shifts", 3)) * h_shift * eff + float(sr.get("max_overtime_hours_per_month", 60.0))
            if used_h > max_cap + 1e-3:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_FIRM_WO_EXCEEDS_MAX_CAP",
                        table_name="firm_work_orders",
                        row_key=f"{lid}|{pid}",
                        message_zh=(
                            f"{pid} 期已锁定工单累计需 {used_h:.1f} 小时，超出产线 {lid} 极限可用工时 {max_cap:.1f} 小时"
                            f"（缺口 {used_h - max_cap:.1f} 小时）。"
                        ),
                        suggested_fix_zh="在 ERP 中释放部分可延后工单、分流至同厂其他产线或开启委外加工。",
                    )
                )
            elif used_h > base_cap + 1e-3:
                violations.append(
                    GateViolation(
                        severity="WARN",
                        rule_id="ERP_FIRM_WO_EXCEEDS_BASE_CAP",
                        table_name="firm_work_orders",
                        row_key=f"{lid}|{pid}",
                        message_zh=f"{pid} 期锁定工单需 {used_h:.1f} 小时，超出常规班次工时 {base_cap:.1f} 小时，需启用增班或加班。",
                        suggested_fix_zh="确认预算内允许增班/加班，或改用 flex_capacity / mip_optimal 策略求解。",
                    )
                )

    # 5~6. 需求表完整性、锁定量倒挂与极端单价检查
    if dem_df is not None and not dem_df.empty:
        for idx_d, dr in dem_df.iterrows():
            pid = str(dr.get("period_id", ""))
            cid = str(dr.get("customer_or_region_id", ""))
            sku = str(dr.get("sku_id", ""))
            rk = f"{pid}|{cid}|{sku}" if (pid or cid or sku) else f"dem_{idx_d}"
            if sku not in known_skus or (cid and cid not in known_sites):
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_ORPHAN_FK",
                        table_name="monthly_demand_plan",
                        row_key=rk,
                        message_zh=f"需求行引用了未注册客户/区域 '{cid}' 或物料 '{sku}'。",
                        suggested_fix_zh="先补全 sites.csv / products.csv 或修正需求预测映射。",
                    )
                )
            fq = dr.get("forecast_qty", None)
            lq = dr.get("locked_qty", 0.0)
            if _is_bad_num(fq) or float(fq) < 0.0 or _is_bad_num(lq) or float(lq) < 0.0:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_NEGATIVE_OR_NAN",
                        table_name="monthly_demand_plan",
                        row_key=rk,
                        message_zh=f"需求量 ({fq}) 或锁定量 ({lq}) 为负或非数值。",
                        suggested_fix_zh="清洗 ERP 需求表中的负预测或 NaN 单元格。",
                    )
                )
            elif float(lq) > float(fq) + 1e-6:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_LOCKED_EXCEEDS_FORECAST",
                        table_name="monthly_demand_plan",
                        row_key=rk,
                        message_zh=f"已锁定在手订单 ({lq}) 大于总预测需求 ({fq})，出现需求倒挂。",
                        suggested_fix_zh="令 forecast_qty >= locked_qty（在 ERP 汇总时同步冲减/上调总需求）。",
                    )
                )

            price = dr.get("unit_selling_price_cny", None)
            if price is not None:
                if _is_bad_num(price) or float(price) <= 0.0:
                    violations.append(
                        GateViolation(
                            severity="HARD_BLOCK",
                            rule_id="ERP_INVALID_PRICE",
                            table_name="monthly_demand_plan",
                            row_key=rk,
                            message_zh=f"销售单价 ({price}) 非正数或缺失，将导致毛利测算严重失真。",
                            suggested_fix_zh="在 ERP 价目表或主数据中补齐有效售价。",
                        )
                    )
                else:
                    ref_val = sku_unit_value.get(sku, 0.0)
                    p_f = float(price)
                    if ref_val > 0.0 and (
                        p_f > ref_val * price_deviation_ratio or p_f < ref_val / price_deviation_ratio
                    ):
                        violations.append(
                            GateViolation(
                                severity="WARN",
                                rule_id="ERP_EXTREME_PRICE_DEVIATION",
                                table_name="monthly_demand_plan",
                                row_key=rk,
                                message_zh=(
                                    f"售价 {p_f:.2f} 元与主数据单位货值 {ref_val:.2f} 元偏差超过 {price_deviation_ratio:.0f} 倍。"
                                ),
                                suggested_fix_zh="核对单位换算（件/箱/托）或币种是否混用。",
                            )
                        )

    # 7~9. 图边连通性与单源风险门禁（无制造资质 / 无合格供货或断路 / 独家单源预警）
    mfg_df = bundle.manufacturing_edges
    sup_df = bundle.supply_edges
    dist_df = bundle.distribution_edges

    mfg_skus: dict[str, set[str]] = {}
    if not mfg_df.empty:
        for _, mr in mfg_df.iterrows():
            mfg_skus.setdefault(str(mr["sku_id"]), set()).add(str(mr["factory_id"]))

    bom_by_fg: dict[str, set[str]] = {}
    if not bundle.bom.empty:
        for _, br in bundle.bom.iterrows():
            bom_by_fg.setdefault(str(br["finished_sku_id"]), set()).add(str(br["component_sku_id"]))

    active_sup_pairs: set[tuple[str, str]] = set()
    if not sup_df.empty:
        for _, sr in sup_df.iterrows():
            cap = sr.get("max_monthly_capacity_qty")
            if cap is not None and pd.notna(cap) and float(cap) <= 0.0:
                continue
            active_sup_pairs.add((str(sr["factory_id"]), str(sr["raw_sku_id"])))

    trunk_allowed: set[tuple[str, str, str]] = set()
    dc_ids_set = {
        str(x)
        for x in bundle.sites.loc[bundle.sites["site_type"].isin(["DC", "CROSS_DOCK"]), "site_id"].tolist()
    } if not bundle.sites.empty else set()
    if not dist_df.empty:
        for _, dr in dist_df.iterrows():
            orig = str(dr["origin_site_id"])
            dest = str(dr["dest_site_id"])
            if dest in dc_ids_set:
                trunk_allowed.add((orig, dest, str(dr["sku_id"])))

    if dem_df is not None and not dem_df.empty and not mfg_df.empty:
        pos_dem = dem_df[dem_df["forecast_qty"].astype(float) > 0.0]
        dem_skus = sorted({str(x) for x in pos_dem["sku_id"].tolist()})
        for sku in dem_skus:
            qual_facs = mfg_skus.get(sku, set())
            if not qual_facs:
                violations.append(
                    GateViolation(
                        severity="HARD_BLOCK",
                        rule_id="ERP_UNMANUFACTURABLE_DEMAND_SKU",
                        table_name="manufacturing_edges",
                        row_key=sku,
                        message_zh=f"需求成品 {sku} 在全网 12 厂/所有产线中没有任何有效制造能力边（Deny by Default）。",
                        suggested_fix_zh="在 ERP 工艺路线/生产版本补充该 SKU 的合格产线或于 manufacturing_edges.csv 声明资质。",
                    )
                )
                continue

            # 校验该成品至少有一家合格工厂的所有 BOM 原料都有有效供应商边
            reqs = bom_by_fg.get(sku, set())
            if reqs and not sup_df.empty:
                ok_fac_exists = any(all((fid, rm) in active_sup_pairs for rm in reqs) for fid in qual_facs)
                if not ok_fac_exists:
                    violations.append(
                        GateViolation(
                            severity="HARD_BLOCK",
                            rule_id="ERP_NO_QUALIFIED_SUPPLIER",
                            table_name="supply_edges",
                            row_key=sku,
                            message_zh=f"成品 {sku} 的合格生产工厂均缺少完整 BOM 原料供应边或有效月产能已归零。",
                            suggested_fix_zh="为对应工厂与原料补充合格供应商边，或提升 max_monthly_capacity_qty。",
                        )
                    )

        # 检查每个有需求的 (dc_id, sku_id) 是否有至少 1 条从合格工厂发往该 DC 的干线边
        if not dist_df.empty and "dc_id" in pos_dem.columns:
            seen_dc_sku: set[tuple[str, str]] = set()
            for _, dr in pos_dem.iterrows():
                did = str(dr.get("dc_id") or "")
                sku = str(dr["sku_id"])
                if not did or did not in dc_ids_set or (did, sku) in seen_dc_sku:
                    continue
                seen_dc_sku.add((did, sku))
                qual_facs = mfg_skus.get(sku, set())
                if qual_facs and not any(
                    (fid, did, sku) in trunk_allowed or (fid, did, "*") in trunk_allowed for fid in qual_facs
                ):
                    violations.append(
                        GateViolation(
                            severity="HARD_BLOCK",
                            rule_id="ERP_NO_QUALIFIED_SUPPLIER",
                            table_name="distribution_edges",
                            row_key=f"{did}|{sku}",
                            message_zh=f"需求仓 {did} 的成品 {sku} 在合格制造工厂之间没有任何许可干线分销边。",
                            suggested_fix_zh="在 distribution_edges.csv 补充合格工厂到该 DC 的通路，或调整需求归属仓。",
                        )
                    )

    # 规则 9：独家供应商（SOLE）与单厂专属成品单源断链风险预警
    if not sup_df.empty:
        sole_df = sup_df[sup_df["role"].astype(str) == "SOLE"]
        if not sole_df.empty:
            sole_sups = sorted({str(x) for x in sole_df["supplier_id"].tolist()})
            sole_rms = sorted({str(x) for x in sole_df["raw_sku_id"].tolist()})
            violations.append(
                GateViolation(
                    severity="WARN",
                    rule_id="ERP_SINGLE_SOURCE_RISK",
                    table_name="supply_edges",
                    row_key=",".join(sole_sups[:5]),
                    message_zh=(
                        f"识别到 {len(sole_sups)} 家独家供应商（{', '.join(sole_sups[:5])}）"
                        f"独家承接 {len(sole_rms)} 种物料，存在单源断链高风险敞口。"
                    ),
                    suggested_fix_zh="核查安全库存缓冲并推进潜在二供认证，或提前运行断链压力测试。",
                )
            )

    if mfg_skus:
        excl_skus = sorted(sku for sku, fset in mfg_skus.items() if len(fset) == 1)
        if excl_skus:
            violations.append(
                GateViolation(
                    severity="WARN",
                    rule_id="ERP_SINGLE_SOURCE_RISK",
                    table_name="manufacturing_edges",
                    row_key=",".join(excl_skus[:5]),
                    message_zh=(
                        f"识别到 {len(excl_skus)} 个单厂专属成品（{', '.join(excl_skus[:5])}），仅单一工厂具备生产资质。"
                    ),
                    suggested_fix_zh="针对专属工厂安排前置防呆缓冲库存及预防性维保窗口错峰。",
                )
            )

    hb = sum(1 for v in violations if v.severity == "HARD_BLOCK")
    wn = sum(1 for v in violations if v.severity == "WARN")
    passed = hb == 0
    if passed and wn == 0:
        summary_zh = "所有 9 项 ERP 脏数据熔断与拓扑连通性门禁全部通过，可安全进入滚动优化。"
    elif passed:
        summary_zh = f"无严重阻断，发现 {wn} 项业务/单源风险预警，可带预警进入试算并建议复核。"
    else:
        summary_zh = f"已拦截：存在 {hb} 项致命脏数据、无资质孤岛或硬能力冲突（另有 {wn} 项预警），请先处理后再放行求解。"

    return CircuitBreakerReport(
        passed=passed,
        hard_block_count=hb,
        warn_count=wn,
        violations=violations,
        summary_zh=summary_zh,
    )
