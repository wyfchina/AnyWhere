"""NO-L2 Top-K 候选解池：后端无关的 No-Good Cut 循环。

后端封装（``engine/sop/solver_backend.py``）目前没有 Gurobi Solution Pool 接口，
且每次 ``Solve()`` 都会重建模型，因此这里用「重建模型 + 追加约束」的方式实现解池，
对 Gurobi / HiGHS / CBC / SCIP 一视同仁：

1. **No-Good Cut**：对上一轮已得到的 0-1 组合追加
   ``Σ_{取值=1} x − Σ_{取值=0} x ≤ |{取值=1}| − 1``，排除该组合本身；
2. **严格劣化下界**：目标函数 ``≥ 上一轮目标 + 容差``，保证候选解目标严格单调劣化
   （并列最优解不进入解池）。

每一轮都必须**证明最优**（MIP Gap 收紧到 0），否则「次优」没有意义：``SolverOptions``
默认 Gap 为 0.005，若沿用默认，后一轮可能在 0.5% 的间隙内提前停机，从而漏掉目标值更优的
备选网络（ALX 标杆对账已实测到该现象，见 ``docs/evidence/phase2/no-l2/``）。
判定「已证明最优」时给 ``POOL_PROVEN_GAP_TOLERANCE`` 的浮点容差：求解器在 Gap=0 下仍会
返回 ~1e-15 的噪声，按 ``> 0.0`` 判定会把已证明最优的候选误报为未证明。
若某轮因时限只拿到可行解，会在结果包 ``warnings`` 中显式披露。

候选解按 ``iteration = 1..K`` 编号，第 1 套即最优解；求解不到更多可行解时解池提前结束，
并在结果包 ``warnings`` 中说明实际套数。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from engine.no.contracts import NoPlanResult, NoRunConfig, NoSolutionCandidate
from engine.no.ir import NoModelInput
from engine.no.kernel import BinaryAssignment, _run_single
from engine.no.module_base import NoBuildContext, NoModelModule
from engine.sop.solver_backend import MipVar

STRICT_IMPROVE_ABSOLUTE = 1e-6
STRICT_IMPROVE_RELATIVE = 1e-9
#: 解池轮次必须证明最优：沿用默认 0.005 会漏掉间隙内更优的备选网络
POOL_MIP_GAP = 0.0
#: 判定「已证明最优」的 Gap 容差：求解器在 Gap=0 时仍会返回 ~1e-15 的浮点噪声
#: （ALX 标杆对账实测 Gurobi 返回 3.7e-15），按 ``> 0.0`` 判定会把已证明最优的候选误报为未证明
POOL_PROVEN_GAP_TOLERANCE = 1e-9


def register_pool_constraints(
    ctx: NoBuildContext,
    no_good_cuts: tuple[BinaryAssignment, ...],
    min_objective: float | None,
) -> None:
    """Top-K 解池的附加约束：逐轮排除已得到的 0-1 组合，并要求目标严格劣于上一轮。

    由 ``kernel._run_single`` 在存在附加约束时局部导入调用（避免 ``kernel`` ↔ ``solution_pool`` 循环依赖）。
    """
    for index, cut in enumerate(no_good_cuts, start=1):
        terms: list[tuple[MipVar, float]] = []
        ones = 0
        for family, key, value in cut:
            var = ctx.peek(family, *key)
            if var is None:
                continue
            if int(value) == 1:
                terms.append((var, 1.0))
                ones += 1
            else:
                terms.append((var, -1.0))
        if not terms:
            continue
        ctx.add_constraint(
            f"NOGOOD|{index}",
            lb=None,
            ub=float(ones - 1),
            terms=terms,
            category="SOLUTION_POOL",
            description_zh=f"Top-K 解池：排除第 {index} 轮已得到的 0-1 组合",
            suggested_action_zh="如需更多备选网络，请调大 solution_pool_size",
        )
    if min_objective is not None:
        ctx.add_constraint(
            "POOL|STRICT_IMPROVE",
            lb=float(min_objective),
            ub=None,
            terms=list(ctx.objective_terms()),
            category="SOLUTION_POOL",
            description_zh=f"Top-K 解池：目标函数须严格劣于上一轮（≥ {min_objective:.6f}）",
            suggested_action_zh="如需保留目标相同的并列最优解，请改用单轮求解（solution_pool_size=1）",
        )


def run_no_plan_pool(
    model_input: NoModelInput,
    config: NoRunConfig,
    modules: Sequence[NoModelModule] | None = None,
    *,
    max_threads: int = 0,
) -> NoPlanResult:
    """产出最多 ``config.solution_pool_size`` 套严格次优的备选网络。

    返回最优解（iteration = 1）的结果包，``solution_pool`` 中附带全部候选解。
    ``max_threads`` 透传给每轮求解的 ``SolverOptions.threads``（默认 0 = 求解器默认）。
    """
    requested = int(config.solution_pool_size)
    candidates: list[NoSolutionCandidate] = []
    cuts: list[BinaryAssignment] = []
    min_objective: float | None = None
    best: NoPlanResult | None = None

    for iteration in range(1, requested + 1):
        result = _run_single(
            model_input,
            config,
            modules,
            tuple(cuts),
            min_objective,
            mip_gap=POOL_MIP_GAP,
            max_threads=max_threads,
        )
        if best is None:
            best = result
        if result.status not in ("OPTIMAL", "FEASIBLE") or not result.binary_assignment:
            break
        candidates.append(
            NoSolutionCandidate(
                iteration=iteration,
                status=result.status,
                objective_total=result.objective_total,
                cost_breakdown=dict(result.cost_breakdown),
                mip_gap=result.mip_gap,
                tables=dict(result.tables),
            )
        )
        cuts.append(result.binary_assignment)
        min_objective = result.objective_total + max(
            STRICT_IMPROVE_ABSOLUTE, abs(result.objective_total) * STRICT_IMPROVE_RELATIVE
        )

    if best is None:  # pragma: no cover - requested 至少为 1，循环必然执行一次
        raise RuntimeError("Top-K 解池未执行任何一轮求解")
    if not candidates:
        return best

    warnings = tuple(best.warnings)
    if len(candidates) < requested:
        warnings += (
            f"Top-K 解池：请求 {requested} 套候选解，实际只找到 {len(candidates)} 套"
            "（后续轮次无可行解或无新的 0-1 组合）。",
        )
    unproven = [
        candidate
        for candidate in candidates
        if candidate.status != "OPTIMAL"
        or (candidate.mip_gap or 0.0) > POOL_PROVEN_GAP_TOLERANCE
    ]
    if unproven:
        warnings += (
            "Top-K 解池：第 "
            + "、".join(str(candidate.iteration) for candidate in unproven)
            + " 套未证明最优（时限内只拿到可行解），可能存在目标值更优的备选网络。",
        )
    return replace(best, solution_pool=tuple(candidates), warnings=warnings)
