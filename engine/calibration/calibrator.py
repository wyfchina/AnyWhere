"""可配置多维参数空间基线自动校准器（零案例硬编码）。

职责：
1. 定义 ``CalibrationParamSpec`` 与 ``CalibrationConfig``（默认 4 维：提前期、换型耗时、安全库存、运价）；
2. 提供纯函数 ``apply_calibration_multipliers``（无副作用返回新 ``CaseBundle``）；
3. 通过预算受控的“单维灵敏度扫描 + 坐标精调”搜索最优乘子并输出：
   - 兼容 ``ScenarioOverlay`` 的 ``calibrated_baseline.yaml``；
   - 《基线校准签收单》（``calibration_signoff.md`` / ``.json``）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np
import yaml
from pydantic import BaseModel, Field, model_validator

from engine.calibration.evaluator import (
    CalibrationEvaluation,
    HistoricalBaseline,
    evaluate_fast_loop_vs_actuals,
)
from engine.scenario_loader import CaseBundle
from engine.sop.fast_loop import run_fast_loop

CalibrationTarget = Literal["lead_time", "changeover_time", "inventory", "transport_cost"]

_PARAM_ALIAS_TO_TARGET: dict[str, CalibrationTarget] = {
    "lead_time": "lead_time",
    "lead_time_multiplier": "lead_time",
    "changeover_time": "changeover_time",
    "changeover_time_multiplier": "changeover_time",
    "inventory": "inventory",
    "inventory_multiplier": "inventory",
    "transport_cost": "transport_cost",
    "transport_cost_multiplier": "transport_cost",
}


class CalibrationParamSpec(BaseModel):
    """单个可校准参数维度声明。"""

    name: str = Field(min_length=1)
    target: CalibrationTarget
    min_val: float = Field(default=0.5, gt=0.0)
    max_val: float = Field(default=2.0, gt=0.0)
    grid_points: int = Field(default=5, ge=1, le=21)
    locked: bool = False
    initial_val: float = Field(default=1.0, gt=0.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> CalibrationParamSpec:
        if self.max_val < self.min_val:
            raise ValueError(f"参数 {self.name} 的 max_val ({self.max_val}) 不能小于 min_val ({self.min_val})")
        return self


def default_calibration_params() -> list[CalibrationParamSpec]:
    """内置四维默认校准参数模板。"""
    return [
        CalibrationParamSpec(
            name="lead_time_multiplier",
            target="lead_time",
            min_val=0.5,
            max_val=2.0,
            grid_points=5,
        ),
        CalibrationParamSpec(
            name="changeover_time_multiplier",
            target="changeover_time",
            min_val=0.5,
            max_val=2.0,
            grid_points=5,
        ),
        CalibrationParamSpec(
            name="inventory_multiplier",
            target="inventory",
            min_val=0.5,
            max_val=2.0,
            grid_points=5,
        ),
        CalibrationParamSpec(
            name="transport_cost_multiplier",
            target="transport_cost",
            min_val=0.6,
            max_val=1.8,
            grid_points=5,
        ),
    ]


class CalibrationConfig(BaseModel):
    """基线校准预算与搜索策略配置。"""

    params: list[CalibrationParamSpec] = Field(default_factory=default_calibration_params)
    weights: dict[str, float] = Field(default_factory=dict)
    max_rounds: int = Field(default=2, ge=1, le=5)
    max_evals: int = Field(default=36, ge=2, le=500)
    info_delay_weeks: int = Field(default=1, ge=0, le=8)
    seed: int = 42
    max_vrp_seconds_per_wave: int = Field(default=1, ge=1, le=10)
    fast_loop_max_iters: int = Field(default=2, ge=1, le=5)

    @classmethod
    def from_yaml(cls, path: Path | str) -> CalibrationConfig:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.model_validate(raw)


def apply_calibration_multipliers(
    bundle: CaseBundle,
    multipliers: dict[str, float],
) -> CaseBundle:
    """按参数乘子无副作用地生成缩放后的新 ``CaseBundle``。"""
    target_mults: dict[CalibrationTarget, float] = {
        "lead_time": 1.0,
        "changeover_time": 1.0,
        "inventory": 1.0,
        "transport_cost": 1.0,
    }
    for k, v in multipliers.items():
        tgt = _PARAM_ALIAS_TO_TARGET.get(str(k).strip())
        if tgt is None:
            raise ValueError(f"未知校准参数维度或别名: {k}")
        val = float(v)
        if val <= 0.0:
            raise ValueError(f"校准乘子必须 > 0，收到 {k}={val}")
        target_mults[tgt] = val

    new_sup = bundle.supplier_catalog.copy()
    new_lanes = bundle.transport_lanes.copy()
    new_co = bundle.changeover_matrix.copy()
    new_inv = bundle.inventory_policies.copy()

    lt_m = target_mults["lead_time"]
    if abs(lt_m - 1.0) > 1e-9:
        if not new_sup.empty and "lead_time_hours" in new_sup.columns:
            new_sup["lead_time_hours"] = (new_sup["lead_time_hours"].astype(float) * lt_m).clip(lower=0.5).round(4)
        if not new_lanes.empty and "transit_hours" in new_lanes.columns:
            new_lanes["transit_hours"] = (new_lanes["transit_hours"].astype(float) * lt_m).clip(lower=0.25).round(4)

    co_m = target_mults["changeover_time"]
    if abs(co_m - 1.0) > 1e-9 and not new_co.empty and "changeover_minutes" in new_co.columns:
        new_co["changeover_minutes"] = (new_co["changeover_minutes"].astype(float) * co_m).clip(lower=0.0).round(4)

    inv_m = target_mults["inventory"]
    if abs(inv_m - 1.0) > 1e-9 and not new_inv.empty:
        for col in ("safety_stock_s", "target_max_S", "initial_on_hand"):
            if col in new_inv.columns:
                new_inv[col] = (new_inv[col].astype(float) * inv_m).clip(lower=0.0).round(4)
        if {"safety_stock_s", "target_max_S"}.issubset(new_inv.columns):
            new_inv["target_max_S"] = np.maximum(new_inv["target_max_S"], new_inv["safety_stock_s"])

    tx_m = target_mults["transport_cost"]
    if abs(tx_m - 1.0) > 1e-9 and not new_lanes.empty:
        for col in ("fixed_trip_cost_cny", "rate_per_km_cny", "rate_per_kg_cny", "min_charge_cny"):
            if col in new_lanes.columns:
                new_lanes[col] = (new_lanes[col].astype(float) * tx_m).clip(lower=0.0).round(4)

    return replace(
        bundle,
        supplier_catalog=new_sup,
        transport_lanes=new_lanes,
        changeover_matrix=new_co,
        inventory_policies=new_inv,
    )


@dataclass
class CalibrationResult:
    """基线校准完整产物包。"""

    scenario_id: str
    baseline_eval: CalibrationEvaluation
    calibrated_eval: CalibrationEvaluation
    best_multipliers: dict[str, float]
    target_multipliers: dict[str, float]
    sensitivity_curves: dict[str, list[dict[str, float]]]
    calibrated_overlay: dict[str, Any]
    eval_history: list[dict[str, Any]]
    total_evals: int
    calibrated_bundle: CaseBundle

    def to_signoff_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "total_evals": self.total_evals,
            "baseline_loss": self.baseline_eval.overall_loss,
            "calibrated_loss": self.calibrated_eval.overall_loss,
            "loss_reduction_pct": round(
                (self.baseline_eval.overall_loss - self.calibrated_eval.overall_loss)
                / max(self.baseline_eval.overall_loss, 1e-9)
                * 100.0,
                2,
            ),
            "best_multipliers": self.best_multipliers,
            "target_multipliers": self.target_multipliers,
            "baseline_eval": self.baseline_eval.to_dict(),
            "calibrated_eval": self.calibrated_eval.to_dict(),
            "sensitivity_curves": self.sensitivity_curves,
            "calibrated_overlay": self.calibrated_overlay,
            "eval_history": self.eval_history,
        }


def _targets_from_vector(
    params: list[CalibrationParamSpec],
    param_values: dict[str, float],
) -> dict[str, float]:
    out: dict[str, float] = {
        "lead_time": 1.0,
        "changeover_time": 1.0,
        "inventory": 1.0,
        "transport_cost": 1.0,
    }
    for p in params:
        out[p.target] = round(float(param_values[p.name]), 4)
    return out


def _build_calibrated_overlay(
    bundle: CaseBundle,
    target_mults: dict[str, float],
) -> dict[str, Any]:
    """生成直接兼容 ``ScenarioOverlay`` 的字典结构。"""
    inv_m = round(float(target_mults["inventory"]), 4)
    co_m = round(float(target_mults["changeover_time"]), 4)
    lt_m = round(float(target_mults["lead_time"]), 4)
    tx_m = round(float(target_mults["transport_cost"]), 4)

    return {
        "scenario_id": f"{bundle.scenario_id}_calibrated",
        "description": (
            f"校准基线乘子推荐: lead_time={lt_m}, changeover_time={co_m}, "
            f"inventory={inv_m}, transport_cost={tx_m}"
        ),
        "changeover_time_multiplier": co_m,
        "inventory_multipliers": [
            {
                "safety_stock_multiplier": inv_m,
                "target_max_multiplier": inv_m,
                "initial_on_hand_multiplier": inv_m,
            }
        ],
    }


def calibrate_baseline(
    bundle: CaseBundle,
    historical: HistoricalBaseline,
    config: CalibrationConfig | None = None,
) -> CalibrationResult:
    """执行预算受控的多维基线校准：先单维灵敏度扫描，再坐标精调。"""
    cfg = config or CalibrationConfig()
    params = cfg.params

    # 缓存已评估的 target 四元组 -> (CalibrationEvaluation, CaseBundle)
    eval_cache: dict[tuple[float, float, float, float], tuple[CalibrationEvaluation, CaseBundle]] = {}
    eval_history: list[dict[str, Any]] = []

    def _eval_point(
        param_vals: dict[str, float],
        phase: str,
    ) -> tuple[CalibrationEvaluation, CaseBundle]:
        t_map = _targets_from_vector(params, param_vals)
        key = (
            t_map["lead_time"],
            t_map["changeover_time"],
            t_map["inventory"],
            t_map["transport_cost"],
        )
        if key in eval_cache:
            return eval_cache[key]

        scaled_bundle = apply_calibration_multipliers(bundle, t_map)
        fast_res = run_fast_loop(
            scaled_bundle,
            max_iters=cfg.fast_loop_max_iters,
            seed=cfg.seed,
            info_delay_weeks=cfg.info_delay_weeks,
            validate_contracts=False,
            max_vrp_seconds_per_wave=cfg.max_vrp_seconds_per_wave,
        )
        ev = evaluate_fast_loop_vs_actuals(
            scaled_bundle,
            fast_res,
            historical,
            weights=cfg.weights,
        )
        eval_cache[key] = (ev, scaled_bundle)
        eval_history.append(
            {
                "eval_idx": len(eval_cache),
                "phase": phase,
                "overall_loss": ev.overall_loss,
                **{p.name: round(float(param_vals[p.name]), 4) for p in params},
            }
        )
        return ev, scaled_bundle

    # 1. 基线评估
    init_vals = {p.name: round(float(p.initial_val), 4) for p in params}
    baseline_eval, baseline_bundle = _eval_point(init_vals, "baseline")
    best_vals = dict(init_vals)
    best_eval = baseline_eval
    best_bundle = baseline_bundle

    # 2. 首轮：单维灵敏度扫描（固定其余维于初始值）
    sensitivity_curves: dict[str, list[dict[str, float]]] = {p.name: [] for p in params}
    round1_axis_best: dict[str, float] = dict(init_vals)

    for p in params:
        if p.locked or p.grid_points <= 1 or abs(p.max_val - p.min_val) < 1e-6:
            sensitivity_curves[p.name].append(
                {"value": round(float(init_vals[p.name]), 4), "overall_loss": baseline_eval.overall_loss}
            )
            continue

        grid_vals = sorted({round(float(x), 4) for x in np.linspace(p.min_val, p.max_val, p.grid_points)} | {round(float(p.initial_val), 4)})
        axis_best_val = init_vals[p.name]
        axis_best_loss = baseline_eval.overall_loss

        for gval in grid_vals:
            cand = dict(init_vals)
            cand[p.name] = gval
            t_map = _targets_from_vector(params, cand)
            ckey = (
                t_map["lead_time"],
                t_map["changeover_time"],
                t_map["inventory"],
                t_map["transport_cost"],
            )
            if ckey not in eval_cache and len(eval_cache) >= cfg.max_evals:
                continue
            ev, b_cand = _eval_point(cand, f"sensitivity:{p.name}")
            sensitivity_curves[p.name].append({"value": gval, "overall_loss": ev.overall_loss})
            if ev.overall_loss < axis_best_loss - 1e-7:
                axis_best_loss = ev.overall_loss
                axis_best_val = gval
            if ev.overall_loss < best_eval.overall_loss - 1e-7:
                best_eval = ev
                best_vals = dict(cand)
                best_bundle = b_cand

        sensitivity_curves[p.name].sort(key=lambda r: r["value"])
        round1_axis_best[p.name] = axis_best_val

    # 3. 组合首轮各维边际最优（同时尝试全步联合向量与阻尼半步联合向量，防多维同时过冲）
    for joint_phase, j_vec in (
        ("round1_joint", round1_axis_best),
        (
            "round1_damped_joint",
            {
                p.name: round(0.5 * (init_vals[p.name] + round1_axis_best[p.name]), 4)
                for p in params
            },
        ),
    ):
        if len(eval_cache) >= cfg.max_evals:
            break
        jev, jbundle = _eval_point(j_vec, joint_phase)
        if jev.overall_loss < best_eval.overall_loss - 1e-7:
            best_eval = jev
            best_vals = dict(j_vec)
            best_bundle = jbundle

    # 若两个联合向量均未超过单维最优，再逐轴尝试接纳半步中点
    if best_vals == init_vals or any(
        abs(best_vals[p.name] - init_vals[p.name]) < 1e-4 and abs(round1_axis_best[p.name] - init_vals[p.name]) >= 1e-4
        for p in params
        if not p.locked
    ):
        for p in params:
            if len(eval_cache) >= cfg.max_evals:
                break
            if p.locked or p.grid_points <= 1 or abs(p.max_val - p.min_val) < 1e-6:
                continue
            target_v = round1_axis_best[p.name]
            if abs(best_vals[p.name] - target_v) < 1e-4:
                continue
            mid_v = round(0.5 * (best_vals[p.name] + target_v), 4)
            if abs(mid_v - best_vals[p.name]) < 1e-4:
                continue
            cand = dict(best_vals)
            cand[p.name] = mid_v
            ev, b_cand = _eval_point(cand, f"round1_coord:{p.name}")
            if ev.overall_loss < best_eval.overall_loss - 1e-7:
                best_eval = ev
                best_vals = dict(cand)
                best_bundle = b_cand

    # 4. 次轮起：多维坐标局部精调（按剩余预算均衡分配给所有未锁定维度，避免末位维度饥饿）
    for r_idx in range(2, cfg.max_rounds + 1):
        if len(eval_cache) >= cfg.max_evals:
            break
        unlocked = [
            p for p in params if not (p.locked or p.grid_points <= 1 or abs(p.max_val - p.min_val) < 1e-6)
        ]
        if not unlocked:
            break
        improved_in_round = False
        for idx_p, p in enumerate(unlocked):
            remaining_total = cfg.max_evals - len(eval_cache)
            if remaining_total <= 0:
                break
            dims_left = max(1, len(unlocked) - idx_p)
            per_dim_cap = max(1, remaining_total // dims_left)

            base_step = (p.max_val - p.min_val) / max(2, p.grid_points - 1)
            step = base_step / (2 ** (r_idx - 1))
            cur_v = best_vals[p.name]
            # 优先沿灵敏度最优值方向试探 ±step/2 与 ±step
            pref_dir = 1.0 if round1_axis_best[p.name] >= cur_v else -1.0
            raw_deltas = (pref_dir * step, -pref_dir * step * 0.5, pref_dir * step * 0.5, -pref_dir * step)
            tried = 0
            for delta in raw_deltas:
                if tried >= per_dim_cap:
                    break
                nv = round(float(np.clip(cur_v + delta, p.min_val, p.max_val)), 4)
                if abs(nv - best_vals[p.name]) < 1e-4:
                    continue
                cand = dict(best_vals)
                cand[p.name] = nv
                t_map = _targets_from_vector(params, cand)
                ckey = (
                    t_map["lead_time"],
                    t_map["changeover_time"],
                    t_map["inventory"],
                    t_map["transport_cost"],
                )
                is_new = ckey not in eval_cache
                if is_new and len(eval_cache) >= cfg.max_evals:
                    break
                ev, b_cand = _eval_point(cand, f"refine_r{r_idx}:{p.name}")
                if is_new:
                    tried += 1
                if ev.overall_loss < best_eval.overall_loss - 1e-7:
                    best_eval = ev
                    best_vals = dict(cand)
                    best_bundle = b_cand
                    improved_in_round = True
        if not improved_in_round:
            break

    final_targets = _targets_from_vector(params, best_vals)
    overlay = _build_calibrated_overlay(bundle, final_targets)

    return CalibrationResult(
        scenario_id=bundle.scenario_id,
        baseline_eval=baseline_eval,
        calibrated_eval=best_eval,
        best_multipliers=best_vals,
        target_multipliers=final_targets,
        sensitivity_curves=sensitivity_curves,
        calibrated_overlay=overlay,
        eval_history=eval_history,
        total_evals=len(eval_cache),
        calibrated_bundle=best_bundle,
    )


def render_calibration_signoff_markdown(result: CalibrationResult) -> str:
    """生成《基线校准签收单》Markdown 文档。"""
    b_loss = result.baseline_eval.overall_loss
    c_loss = result.calibrated_eval.overall_loss
    red_pct = (b_loss - c_loss) / max(b_loss, 1e-9) * 100.0

    lines: list[str] = [
        "# 基线校准签收单",
        "",
        f"- 场景标识：`{result.scenario_id}`",
        f"- 评估货币：`{result.calibrated_eval.currency}`",
        f"- 累计仿真评估次数：`{result.total_evals}`",
        f"- 综合加权 WAPE（校准前 → 校准后）：`{b_loss:.4f}` → `{c_loss:.4f}`（下降 `{red_pct:.2f}%`）",
        "",
        "## 1. 推荐校准乘子汇总",
        "",
        "| 参数维度 | 乘子值 |",
        "| :--- | ---: |",
    ]
    for name, val in result.best_multipliers.items():
        lines.append(f"| `{name}` | `{val:.4f}` |")

    lines.extend(
        [
            "",
            "## 2. 校准前 vs 校准后分项误差对比",
            "",
            "| 指标 | 口径 | 校准前 WAPE | 校准前 Bias | 校准后 WAPE | 校准后 Bias | 历史均值 | 校准后仿真均值 |",
            "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    base_map = {m.metric_name: m for m in result.baseline_eval.metric_errors}
    for cm in result.calibrated_eval.metric_errors:
        bm = base_map.get(cm.metric_name)
        bw = f"{bm.wape:.4f}" if bm else "-"
        bb = f"{bm.bias:+.4f}" if bm else "-"
        lines.append(
            f"| `{cm.metric_name}` | `{cm.scope}` | {bw} | {bb} | "
            f"{cm.wape:.4f} | {cm.bias:+.4f} | {cm.actual_mean:.2f} | {cm.sim_mean:.2f} |"
        )

    lines.extend(["", "## 3. 单维灵敏度扫描概览", ""])
    for pname, pts in result.sensitivity_curves.items():
        pts_str = ", ".join(f"{pt['value']:.2f}→{pt['overall_loss']:.4f}" for pt in pts)
        lines.append(f"- `{pname}`: {pts_str}")

    lines.extend(["", "## 4. 校准前诊断与未拟合残差说明", ""])
    lines.append("- **校准前诊断**：")
    for d in result.baseline_eval.diagnoses:
        lines.append(f"  - {d}")
    lines.append("- **校准后残差结论**：")
    for d in result.calibrated_eval.diagnoses:
        lines.append(f"  - {d}")

    return "\n".join(lines) + "\n"
