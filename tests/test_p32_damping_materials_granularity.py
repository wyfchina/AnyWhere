"""P3.2 前置加固回归。

覆盖三件事：
1. 迭代闭环：产能调整惩罚计价、乒乓振荡检测、未收敛/振荡时 KPI 门禁。
2. 多级工艺耦合：自产半成品无库存且无上游供给批时禁止下游凭空开工（L2 mapper 与 L1 口径一致）。
3. 反馈粒度与标定：产线级排产计划、多代表月代表周标定（按季节/品种结构抽样 + 需求加权融合）。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from engine.adapters.python_shopfloor import PythonShopfloorAdapter
from engine.adapters.simio_isa95_mapper import SimioContractError, build_isa95_package
from engine.orchestrator import (
    _detect_oscillation,
    _materials_without_supply_info,
    run_fast_loop,
)
from engine.scenario_loader import CaseBundle, load_case_scenario
from engine.solvers import solve_interplant_fast
from engine.sop.calibrator import _pick_representative_months, calibrate_shopfloor_for_sop

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def _orders(bundle: CaseBundle, run_id: str) -> pd.DataFrame:
    return solve_interplant_fast(bundle=bundle, run_id=run_id, seed=42).plant_orders_df


def _table(pkg, name: str) -> pd.DataFrame:
    for key, df in pkg.tables.items():
        if key.lower() == name.lower():
            return df
    raise AssertionError(f"数据包缺少表 {name}，实际表：{sorted(pkg.tables)}")


def _contains(df: pd.DataFrame, token: str) -> bool:
    return bool(df.astype(str).apply(lambda c: c.str.contains(token, na=False, regex=False)).any().any())


def _make_semi_finished(bundle: CaseBundle, orders: pd.DataFrame) -> tuple[CaseBundle, str]:
    """把某张在产 BOM 的一个原料组件改造成“自产半成品”（它本身是另一张 BOM 的成品），并清空其初始库存。"""
    bom = bundle.bom.copy()
    order_skus = {str(x) for x in orders["sku_id"].tolist()}
    in_production = bom[bom["finished_sku_id"].astype(str).isin(order_skus)]
    assert not in_production.empty, "在产 SKU 应至少有一条 BOM"
    row = in_production.iloc[0].copy()
    semi = str(row["component_sku_id"])

    finished = {str(x) for x in bom["finished_sku_id"].tolist()}
    raw_only = [str(c) for c in bom["component_sku_id"].tolist() if str(c) not in finished]
    assert len(raw_only) >= 2, "需要至少两个纯原料组件以构造非自环的半成品 BOM"
    upstream = next(c for c in raw_only if c != semi)

    row["finished_sku_id"] = semi
    row["component_sku_id"] = upstream
    bom2 = pd.concat([bom, pd.DataFrame([row])], ignore_index=True)

    inv = bundle.inventory_policies
    inv2 = inv[inv["sku_id"].astype(str) != semi].reset_index(drop=True)
    return replace(bundle, bom=bom2, inventory_policies=inv2), semi


# --------------------------------------------------------------------------- ② 迭代闭环


def _cap_frame(value: float) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "factory_id": "PLT_SZ",
                "period_id": "W15",
                "line_or_family_id": "LINE_SZ_1",
                "effective_cap_ratio": value,
            }
        ]
    )


def test_detect_oscillation_flags_ping_pong_only() -> None:
    """同一 (工厂, 周, 产线) 最近两轮变化量都超容差且符号相反才判振荡。"""
    osc, keys, swing = _detect_oscillation([_cap_frame(0.70), _cap_frame(0.92), _cap_frame(0.70)], tol=0.02)
    assert osc is True
    assert keys == ["PLT_SZ|W15|LINE_SZ_1"]
    assert swing > 0.2

    osc_mono, keys_mono, _ = _detect_oscillation([_cap_frame(0.70), _cap_frame(0.80), _cap_frame(0.90)], tol=0.02)
    assert osc_mono is False
    assert keys_mono == []

    osc_flat, _, _ = _detect_oscillation([_cap_frame(0.80), _cap_frame(0.81), _cap_frame(0.80)], tol=0.02)
    assert osc_flat is False, "变化量低于容差不算振荡"

    osc_short, _, _ = _detect_oscillation([_cap_frame(0.70), _cap_frame(0.92)], tol=0.02)
    assert osc_short is False, "不足三轮无法判定振荡"


def test_capacity_adjust_penalty_prices_plan_churn() -> None:
    """相对上一轮产线级排产的负荷变动按产能小时计价；产线级计划必须落在真实产线上。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    base = solve_interplant_fast(bundle=bundle, run_id="P32_PEN_BASE", seed=42)
    assert base.line_production_plan, "产线级排产计划不应为空"

    line_ids = {str(x) for x in bundle.production_lines["line_id"].tolist()}
    assert {key[1] for key in base.line_production_plan} <= line_ids

    prev = {key: qty * 0.5 for key, qty in base.line_production_plan.items()}
    r0 = solve_interplant_fast(
        bundle=bundle,
        run_id="P32_PEN_0",
        seed=42,
        prev_line_plan=prev,
        capacity_adjust_penalty_cny_per_hour=0.0,
    )
    r180 = solve_interplant_fast(
        bundle=bundle,
        run_id="P32_PEN_180",
        seed=42,
        prev_line_plan=prev,
        capacity_adjust_penalty_cny_per_hour=180.0,
    )
    assert r0.cost_breakdown["capacity_adjust_penalty_cny"] == pytest.approx(0.0)
    assert r180.cost_breakdown["capacity_adjust_penalty_cny"] > 0.0


def test_fast_loop_baseline_publishes_kpi() -> None:
    """基线收敛且无振荡时 KPI 可发布；门禁字段必须出现在结果与摘要中。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    res = run_fast_loop(bundle, max_iters=2, seed=42)
    assert res.kpi_publishable is True
    assert res.oscillation_detected is False
    assert res.kpi_gate_reason == ""
    summary = res.summary
    assert summary["kpi_publishable"] is True
    assert summary["oscillation_detected"] is False
    assert summary["capacity_adjust_penalty_cny_per_hour"] == pytest.approx(180.0)


# --------------------------------------------------------------------------- ③ 多级工艺耦合


def test_mapper_blocks_unstocked_self_made_semi_finished() -> None:
    """自产半成品既无初始库存也未声明上游供给批时，禁止下游凭空开工（默认即开启）。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle, "P32_SEMI")
    semi_bundle, semi = _make_semi_finished(bundle, orders)

    with pytest.raises(SimioContractError, match="凭空开工"):
        build_isa95_package(semi_bundle, orders, {"run_id": "P32_SEMI"})

    pkg = build_isa95_package(
        semi_bundle,
        orders,
        {"run_id": "P32_SEMI", "semi_supply_lots": [{"MaterialName": semi, "Quantity": 500.0}]},
    )
    mats = _table(pkg, "Materials")
    hit = mats.astype(str).apply(lambda c: c.str.contains(semi, na=False, regex=False)).any(axis=1)
    assert hit.any(), "半成品应出现在 Materials 表"
    if "InfiniteAvailability" in mats.columns:
        assert not mats.loc[hit, "InfiniteAvailability"].astype(bool).any(), "半成品不得设为无限供应"
    assert _contains(_table(pkg, "MaterialLots"), semi), "显式供给批应写入 MaterialLots"

    pkg_warn = build_isa95_package(
        semi_bundle,
        orders,
        {"run_id": "P32_SEMI", "allow_unstocked_semi_finished": True},
    )
    assert any("allow_unstocked_semi_finished" in w for w in pkg_warn.material_warnings)


def test_l1_shopfloor_flags_unstocked_semi_finished() -> None:
    """L1 与 L2 口径一致：自产半成品无初始库存同样判 MATERIAL_SHORT。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle, "P32_L1")
    semi_bundle, _semi = _make_semi_finished(bundle, orders)

    wo_df, _cap_df = PythonShopfloorAdapter().run_schedule(
        orders,
        {"bundle": semi_bundle, "run_id": "P32_L1", "seed": 42},
    )
    assert _contains(wo_df, "MATERIAL_SHORT")


# --------------------------------------------------------------------------- ④ 粒度与标定


def test_calibration_uses_multiple_representative_months() -> None:
    """按季节/品种结构抽取多个代表月分别标定：默认行写融合值，另按期间落实测行。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    out_pkg, rep = calibrate_shopfloor_for_sop(bundle, max_representative_months=3)

    n_months = int(out_pkg.monthly_demand_plan["period_id"].nunique())
    months = _pick_representative_months(out_pkg, bundle, max_months=3)
    assert len(months) == min(3, n_months)
    assert months == sorted(months)
    assert rep.representative_months == months
    assert rep.blend_method == "demand_weighted_mean"
    assert len(rep.per_month) == len(months)

    sh_df = out_pkg.production_shift_tiers
    ratios = sh_df["calibrated_effective_cap_ratio"].astype(float)
    assert ((ratios >= 0.35) & (ratios <= 1.0)).all(), "系数仍需落在既有钳制区间内"

    pid_norm = sh_df["period_id"].fillna("DEFAULT").astype(str).str.strip()
    is_default = pid_norm.isin({"", "DEFAULT"})
    default_rows = sh_df[is_default]
    period_rows = sh_df[~is_default]
    assert len(rep.line_ratios) == len(default_rows)
    assert all(row["spread"] >= 0.0 for row in rep.line_ratios)
    assert len(period_rows) == len(months) * len(default_rows)
    assert set(period_rows["period_id"].astype(str)) == {str(m) for m in months}
    assert (period_rows["calibration_source"].astype(str) == "MEASURED").all()
    assert set(period_rows["season_code"].astype(str)) <= {
        "PEAK",
        "NORMAL",
        "LOW",
        "NEW_PRODUCT",
    }


def test_calibration_single_month_backward_compatible() -> None:
    """显式指定月份时退化为单代表月标定，保持既有行为。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    _pkg0, rep0 = calibrate_shopfloor_for_sop(bundle, max_representative_months=1)
    target = rep0.representative_months[0]
    assert rep0.blend_method == "single_month"

    _out, rep = calibrate_shopfloor_for_sop(bundle, target_month_id=target)
    assert rep.representative_months == [target]
    assert rep.blend_method == "single_month"
    assert len(rep.per_month) == 1


# --------------------------------------------------------------------------- 原料供给信息与 KPI 门禁


def test_materials_without_supply_info_detection() -> None:
    """既无初始库存也无供应商边的原料才算"到货时间无法估计"；基线案例不应命中。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle, "P32_SUPPLY")
    assert _materials_without_supply_info(bundle, orders) == []

    comp = str(bundle.bom["component_sku_id"].iloc[0])
    inv = bundle.inventory_policies
    inv2 = inv[inv["sku_id"].astype(str) != comp].reset_index(drop=True)
    se = bundle.supply_edges
    se2 = se[se["raw_sku_id"].astype(str) != comp].reset_index(drop=True)
    broken = replace(bundle, inventory_policies=inv2, supply_edges=se2)
    assert _materials_without_supply_info(broken, orders) == [comp]


def test_kpi_gate_blocks_unknown_material_supply(monkeypatch: pytest.MonkeyPatch) -> None:
    """无供给信息的原料不硬阻断工单（流程照常跑完），但本轮 KPI 不可发布并给出原因。"""
    import engine.orchestrator as orch

    monkeypatch.setattr(orch, "_materials_without_supply_info", lambda bundle, orders: ["RM_99"])
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    res = run_fast_loop(bundle, max_iters=2, seed=42)
    assert res.kpi_publishable is False
    assert "RM_99" in res.kpi_gate_reason
    assert len(res.iterations) >= 1


# --------------------------------------------------------------------------- 班次日历前置（模型侧 Work Schedule）


def test_mapper_work_schedule_and_workdays_params() -> None:
    """班次默认按 5 天工作制写入产线；路由枢纽保持固定容量，不跟随班次。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle, "P32_WS")

    pkg0 = build_isa95_package(bundle, orders, {"run_id": "P32_WS0"})
    assert pkg0.workdays_per_week == pytest.approx(5.0)
    res0 = next((df for k, df in pkg0.tables.items() if "resource" in k.lower()), None)
    assert res0 is not None
    lines0 = res0[res0["ObjectType"].astype(str) == "SchedServer"]
    hubs0 = res0[res0["ObjectType"].astype(str) == "SchedTransferNode"]
    assert (lines0["WorkSchedule"].astype(str) == "5DayWeek").all()
    assert (hubs0["WorkSchedule"].astype(str) == "").all()

    pkg1 = build_isa95_package(
        bundle,
        orders,
        {"run_id": "P32_WS1", "work_schedule_name": "6DayWeek", "workdays_per_week": 6.0},
    )
    assert pkg1.workdays_per_week == pytest.approx(6.0)
    res1 = next((df for k, df in pkg1.tables.items() if "resource" in k.lower()), None)
    assert res1 is not None
    lines1 = res1[res1["ObjectType"].astype(str) == "SchedServer"]
    hubs1 = res1[res1["ObjectType"].astype(str) == "SchedTransferNode"]
    assert (lines1["WorkSchedule"].astype(str) == "6DayWeek").all()
    assert (hubs1["WorkSchedule"].astype(str) == "").all()


# --------------------------------------------------------------------------- 工作制口径同步（L1 / L2 / 网络层）


def test_calendar_skips_weekend_under_five_day_week() -> None:
    """5 天工作制下周末不排产：周五下午开工的长作业顺延到下周一，且晚于 7 天口径。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from engine.adapters._calendar import (
        DEFAULT_WORKDAYS_PER_WEEK,
        advance_on_calendar,
        weekly_nominal_hours,
        workdays_weekday_set,
    )

    tz = ZoneInfo("Asia/Shanghai")
    friday = datetime(2027, 2, 5, 15, 0, tzinfo=tz)
    assert friday.weekday() == 4

    workdays = workdays_weekday_set(DEFAULT_WORKDAYS_PER_WEEK)
    assert workdays == frozenset({0, 1, 2, 3, 4})

    _s5, fin5, _b5 = advance_on_calendar(friday, 16 * 60, 8 * 60, 24 * 60, [], workdays)
    _s7, fin7, _b7 = advance_on_calendar(friday, 16 * 60, 8 * 60, 24 * 60, [], None)

    assert fin5.weekday() < 5, "5 天工作制下不得在周末完工"
    assert fin7.weekday() >= 5, "7 天口径对照应落在周六"
    assert fin5 > fin7

    assert weekly_nominal_hours(16.0) == pytest.approx(80.0)
    assert weekly_nominal_hours(16.0, 7) == pytest.approx(112.0)


def test_l1_nominal_week_follows_workdays_param() -> None:
    """L1 周名义工时与周末排产随工作制参数切换，与 L2 WorkSchedule 口径保持一致。"""
    from engine.adapters._calendar import weekly_nominal_hours

    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    orders = _orders(bundle, "P32_WD")
    adapter = PythonShopfloorAdapter()

    lines = bundle.production_lines
    exp5 = {
        str(lid): weekly_nominal_hours(h)
        for lid, h in zip(lines["line_id"], lines["daily_shift_hours"])
    }
    exp7 = {
        str(lid): weekly_nominal_hours(h, 7)
        for lid, h in zip(lines["line_id"], lines["daily_shift_hours"])
    }

    wo5, cap5 = adapter.run_schedule(orders, {"bundle": bundle, "run_id": "P32_WD5", "seed": 42})
    _wo7, cap7 = adapter.run_schedule(
        orders, {"bundle": bundle, "run_id": "P32_WD7", "seed": 42, "workdays_per_week": 7}
    )

    for _, r in cap5.iterrows():
        assert float(r["nominal_cap_hours"]) == pytest.approx(exp5[str(r["line_or_family_id"])])
    for _, r in cap7.iterrows():
        assert float(r["nominal_cap_hours"]) == pytest.approx(exp7[str(r["line_or_family_id"])])

    st5 = pd.to_datetime(wo5["actual_start_at"], format="ISO8601")
    fn5 = pd.to_datetime(wo5["actual_finish_at"], format="ISO8601")
    assert (st5.dt.weekday < 5).all(), "5 天工作制下不得在周末开工"
    assert (fn5.dt.weekday < 5).all(), "5 天工作制下不得在周末完工"


def test_representative_months_cover_season_strata() -> None:
    """季节分层抽样：必含全期峰值月；存在淡季时至少抽到一个淡季月（不再只抽峰值月）。"""
    from engine.sop.calibrator import _classify_seasons
    from engine.sop.contracts import build_sop_data_package

    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    pkg = build_sop_data_package(bundle)
    dem = pkg.monthly_demand_plan
    vol = {str(k): float(v) for k, v in dem.groupby("period_id")["forecast_qty"].sum().items()}
    cnt = {str(k): float(v) for k, v in dem.groupby("period_id")["sku_id"].nunique().items()}
    seasons = _classify_seasons(vol, cnt, sorted(vol))
    chosen = _pick_representative_months(pkg, bundle, max_months=4)

    peak = max(vol, key=lambda m: vol[m])
    assert peak in chosen, "代表月必须包含全期峰值月（末端标定目标月）"
    assert len(chosen) == 4
    if any(s == "LOW" for s in seasons.values()):
        assert any(seasons[m] == "LOW" for m in chosen), "存在淡季时必须抽到淡季代表月"

