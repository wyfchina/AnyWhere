"""S&OP 多求解器统一后端与严格不可行冲突核（IIS）提取器。

支持：
- 商业求解器：Gurobi（原生 ``gurobipy`` + ``model.computeIIS()``）
- 开源求解器：OR-Tools（HiGHS / CBC / SCIP / GLOP）+ 弹性松弛 Farkas 对偶与删减过滤（Elastic + Deletion IIS）

注意：切勿通过 OR-Tools ``CreateSolver("GUROBI")`` 加载商业求解器，
以免在含中文用户路径的 Windows 环境下触发 OR-Tools C++ 动态库加载断言崩溃。
"""

from __future__ import annotations

import importlib
import importlib.util
import math
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from ortools.linear_solver import pywraplp

SolverPreference = Literal["AUTO", "GUROBI", "HIGHS", "CBC", "SCIP", "GLOP"]
SolveStatus = Literal["OPTIMAL", "FEASIBLE", "INFEASIBLE", "UNBOUNDED", "TIME_LIMIT", "OTHER"]

_INF_THRESH = 1e20
_PROBE_CACHE: list[dict[str, Any]] | None = None


@dataclass
class SolverOptions:
    """多求解器统一运行参数。"""

    mip_gap: float = 0.005
    time_limit_seconds: float = 120.0
    threads: int = 0
    fallback_to_open_source: bool = True


@dataclass
class ConstraintMeta:
    """约束或带界变量的业务元数据，供 IIS 中文冲突报告映射。"""

    name: str
    category: str
    period_id: str = "ALL"
    entity_id: str = ""
    sku_id: str = ""
    description_zh: str = ""
    suggested_action_zh: str = ""


@dataclass
class IisRawResult:
    """求解器不可行冲突核（IIS）原始结构化输出。"""

    method: str
    solver_name: str
    elapsed_seconds: float
    constraints: list[tuple[str, str]]  # [(base_constraint_name, bound_side: EQ|UB|LB)]
    var_bounds: list[tuple[str, Literal["LB", "UB"], float]]
    notes: list[str] = field(default_factory=list)


def _is_neg_inf(val: float) -> bool:
    return math.isinf(val) and val < 0 or val <= -_INF_THRESH


def _is_pos_inf(val: float) -> bool:
    return math.isinf(val) and val > 0 or val >= _INF_THRESH


def _probe_gurobi() -> dict[str, Any]:
    info: dict[str, Any] = {
        "id": "GUROBI",
        "label_zh": "Gurobi（商业求解器 · 原生 IIS）",
        "tier": "commercial",
        "available": False,
        "supports_mip": True,
        "supports_native_iis": True,
        "version": None,
        "reason": "未安装 gurobipy",
    }
    if "gurobipy" not in sys.modules and importlib.util.find_spec("gurobipy") is None:
        return info
    env = None
    try:
        gp = importlib.import_module("gurobipy")
        env = gp.Env(empty=True)
        env.setParam("OutputFlag", 0)
        env.start()
        ver_t = gp.gurobi.version() if hasattr(gp, "gurobi") and hasattr(gp.gurobi, "version") else None
        ver = ".".join(str(x) for x in ver_t) if isinstance(ver_t, tuple) else getattr(gp, "__version__", "installed")
        info["available"] = True
        info["version"] = str(ver)
        info["reason"] = "就绪"
    except Exception as exc:  # noqa: BLE001
        info["reason"] = f"授权或初始化失败: {exc}"
    finally:
        if env is not None:
            try:
                env.dispose()
            except Exception:  # noqa: BLE001
                pass
    return info


def _probe_ortools_backend(
    backend_id: str,
    label_zh: str,
    supports_mip: bool,
) -> dict[str, Any]:
    info: dict[str, Any] = {
        "id": backend_id,
        "label_zh": label_zh,
        "tier": "open_source",
        "available": False,
        "supports_mip": supports_mip,
        "supports_native_iis": False,
        "version": "OR-Tools",
        "reason": "求解器未编入当前 OR-Tools",
    }
    try:
        solver = pywraplp.Solver.CreateSolver(backend_id)
        if solver is not None:
            info["available"] = True
            info["reason"] = "就绪"
            try:
                info["version"] = solver.SolverVersion()
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        info["reason"] = str(exc)
    return info


def probe_available_solvers(force_refresh: bool = False) -> list[dict[str, Any]]:
    """探测当前环境可用的商业与开源线性/混合整数求解器列表。"""
    global _PROBE_CACHE
    if _PROBE_CACHE is not None and not force_refresh:
        return [dict(item) for item in _PROBE_CACHE]

    ortools_specs = [
        ("HIGHS", "HiGHS（开源高性能 MILP / LP）", True),
        ("CBC", "COIN-OR CBC（开源标准 MILP）", True),
        ("SCIP", "SCIP（开源学术/商业可用 MILP）", True),
        ("GLOP", "Google GLOP（开源纯线性规划 LP）", False),
    ]
    results = [_probe_gurobi()]
    for bid, label_zh, supp_mip in ortools_specs:
        results.append(_probe_ortools_backend(bid, label_zh, supp_mip))

    _PROBE_CACHE = results
    return [dict(item) for item in results]


def resolve_solver_backend(
    preference: SolverPreference,
    require_mip: bool,
    fallback_to_open_source: bool = True,
) -> tuple[str, bool, list[str]]:
    """根据用户偏好、模型整型需求与环境可用性选定求解器后端。"""
    available_list = probe_available_solvers(force_refresh=False)
    by_id = {item["id"]: item for item in available_list}
    warnings: list[str] = []

    mip_priority = ["GUROBI", "HIGHS", "CBC", "SCIP"]
    lp_priority = ["GUROBI", "HIGHS", "GLOP", "CBC", "SCIP"]

    if preference == "AUTO":
        order = mip_priority if require_mip else lp_priority
        for cand in order:
            meta = by_id.get(cand)
            if meta and meta["available"]:
                return cand, bool(require_mip and meta["supports_mip"]), warnings
        if not require_mip:
            raise RuntimeError("未检测到任何可用的线性规划求解器")
        if by_id.get("GLOP", {}).get("available") and fallback_to_open_source:
            warnings.append("未检测到可用 MIP 求解器，已自动松弛为 GLOP 线性规划")
            return "GLOP", False, warnings
        raise RuntimeError("未检测到任何可用的 MIP 求解器（GUROBI / HiGHS / CBC / SCIP）")

    selected = by_id.get(preference)
    if selected and selected["available"]:
        if require_mip and not selected["supports_mip"]:
            for cand in ["HIGHS", "CBC", "SCIP", "GUROBI"]:
                cmeta = by_id.get(cand)
                if cmeta and cmeta["available"] and cmeta["supports_mip"]:
                    warnings.append(f"所选求解器 {preference} 不支持整数决策，已自动切换为 {cand}")
                    return cand, True, warnings
            if fallback_to_open_source:
                warnings.append(f"所选求解器 {preference} 不支持整数决策且无可用 MIP 后端，将自动连续松弛")
                return preference, False, warnings
            raise RuntimeError(f"所选求解器 {preference} 不支持整数规划")
        return preference, bool(require_mip and selected["supports_mip"]), warnings

    reason = selected["reason"] if selected else f"未知求解器 {preference}"
    if not fallback_to_open_source:
        raise RuntimeError(f"指定求解器 {preference} 不可用：{reason}")

    fallback_order = ["HIGHS", "CBC", "SCIP", "GUROBI"] if require_mip else ["HIGHS", "GLOP", "CBC", "SCIP", "GUROBI"]
    for cand in fallback_order:
        if cand == preference:
            continue
        cmeta = by_id.get(cand)
        if cmeta and cmeta["available"]:
            warnings.append(f"指定求解器 {preference} 不可用（{reason}），已自动回退至 {cand}")
            return cand, bool(require_mip and cmeta["supports_mip"]), warnings

    raise RuntimeError(f"指定求解器 {preference} 不可用且无兜底求解器：{reason}")


class MipVar:
    """延迟物化决策变量句柄（兼容 OR-Tools pywraplp 变量读取接口）。"""

    __slots__ = ("index", "name", "lb", "ub", "is_int", "_value")

    def __init__(self, index: int, name: str, lb: float, ub: float, is_int: bool) -> None:
        self.index = index
        self.name = name
        self.lb = float(lb)
        self.ub = float(ub)
        self.is_int = bool(is_int)
        self._value = 0.0

    def solution_value(self) -> float:
        return float(self._value)


class MipConstraint:
    """延迟物化线性约束句柄（支持覆盖式 SetCoefficient 语义）。"""

    __slots__ = ("name", "lb", "ub", "coeffs")

    def __init__(self, name: str, lb: float, ub: float) -> None:
        self.name = name
        self.lb = float(lb)
        self.ub = float(ub)
        self.coeffs: dict[int, float] = {}

    def SetCoefficient(self, var: MipVar, coef: float) -> None:
        c = float(coef)
        if c == 0.0:
            self.coeffs.pop(var.index, None)
        else:
            self.coeffs[var.index] = c


class MipObjective:
    """延迟物化目标函数句柄（兼容 SetMinimization / SetCoefficient / GetCoefficient）。"""

    __slots__ = ("sense", "coeffs")

    def __init__(self) -> None:
        self.sense: Literal["MIN", "MAX"] = "MIN"
        self.coeffs: dict[int, float] = {}

    def SetMinimization(self) -> None:
        self.sense = "MIN"

    def SetMaximization(self) -> None:
        self.sense = "MAX"

    def SetCoefficient(self, var: MipVar, coef: float) -> None:
        c = float(coef)
        if c == 0.0:
            self.coeffs.pop(var.index, None)
        else:
            self.coeffs[var.index] = c

    def GetCoefficient(self, var: MipVar) -> float:
        return float(self.coeffs.get(var.index, 0.0))


@dataclass
class _LinearRow:
    expanded_name: str
    base_name: str
    side: Literal["EQ", "UB", "LB"]
    sense: Literal["==", "<=", ">="]
    rhs: float
    coeffs: list[tuple[int, float]]


class MipModel:
    """统一数学规划中间表示（IR）与多后端求解/IIS 执行器。"""

    def __init__(
        self,
        backend_name: str,
        is_mip: bool,
        options: SolverOptions | None = None,
    ) -> None:
        self.backend_name = backend_name
        self.is_mip = bool(is_mip)
        self.options = options or SolverOptions()
        self._vars: list[MipVar] = []
        self._var_names: set[str] = set()
        self._constraints: list[MipConstraint] = []
        self._constr_names: set[str] = set()
        self._objective = MipObjective()
        self.constraint_meta: dict[str, ConstraintMeta] = {}
        self.var_meta: dict[str, ConstraintMeta] = {}

        self._status: SolveStatus = "OTHER"
        self._obj_val: float = 0.0
        self._mip_gap: float | None = None
        self._bound_conflict_vars: list[MipVar] = []
        self._expanded_to_base: dict[str, tuple[str, str]] = {}

        # 后端存活句柄（保留至 close()，供求解后立即触发原生 IIS）
        self._gurobi_env: Any = None
        self._gurobi_model: Any = None
        self._gurobi_vars: list[Any] = []
        self._gurobi_constrs: list[Any] = []

    def infinity(self) -> float:
        return 1e30

    def _dedup_name(self, raw_name: str, seen: set[str]) -> str:
        name = raw_name
        if name in seen:
            idx = 1
            while f"{raw_name}__dup{idx}" in seen:
                idx += 1
            name = f"{raw_name}__dup{idx}"
        seen.add(name)
        return name

    def NumVar(self, lb: float, ub: float, name: str) -> MipVar:
        clean_name = self._dedup_name(str(name), self._var_names)
        v = MipVar(len(self._vars), clean_name, lb, ub, is_int=False)
        self._vars.append(v)
        return v

    def IntVar(self, lb: float, ub: float, name: str) -> MipVar:
        clean_name = self._dedup_name(str(name), self._var_names)
        v = MipVar(len(self._vars), clean_name, lb, ub, is_int=self.is_mip)
        self._vars.append(v)
        return v

    def Objective(self) -> MipObjective:
        return self._objective

    def Constraint(self, lb: float, ub: float, name: str) -> MipConstraint:
        clean_name = self._dedup_name(str(name), self._constr_names)
        ct = MipConstraint(clean_name, lb, ub)
        self._constraints.append(ct)
        return ct

    def register_constraint_meta(self, meta: ConstraintMeta) -> None:
        self.constraint_meta[meta.name] = meta

    def register_var_meta(self, meta: ConstraintMeta) -> None:
        self.var_meta[meta.name] = meta

    def objective_value(self) -> float:
        return float(self._obj_val)

    def mip_gap(self) -> float | None:
        return self._mip_gap

    def _expand_constraints(self) -> list[_LinearRow]:
        rows: list[_LinearRow] = []
        self._expanded_to_base = {}
        for ct in self._constraints:
            lb, ub = ct.lb, ct.ub
            if _is_neg_inf(lb) and _is_pos_inf(ub):
                continue
            coeffs = sorted((vi, c) for vi, c in ct.coeffs.items() if abs(c) > 1e-15)
            if not _is_neg_inf(lb) and not _is_pos_inf(ub) and abs(lb - ub) <= 1e-12:
                rows.append(_LinearRow(ct.name, ct.name, "EQ", "==", lb, coeffs))
                self._expanded_to_base[ct.name] = (ct.name, "EQ")
            elif _is_neg_inf(lb) and not _is_pos_inf(ub):
                rows.append(_LinearRow(ct.name, ct.name, "UB", "<=", ub, coeffs))
                self._expanded_to_base[ct.name] = (ct.name, "UB")
            elif _is_pos_inf(ub) and not _is_neg_inf(lb):
                rows.append(_LinearRow(ct.name, ct.name, "LB", ">=", lb, coeffs))
                self._expanded_to_base[ct.name] = (ct.name, "LB")
            else:
                # 有限双边区间拆为 <= ub 与 >= lb，保证 Gurobi 与 Farkas 对偶边界严格区分
                ub_name = ct.name
                lb_name = f"{ct.name}__LB"
                rows.append(_LinearRow(ub_name, ct.name, "UB", "<=", ub, coeffs))
                rows.append(_LinearRow(lb_name, ct.name, "LB", ">=", lb, coeffs))
                self._expanded_to_base[ub_name] = (ct.name, "UB")
                self._expanded_to_base[lb_name] = (ct.name, "LB")
        return rows

    def Solve(self) -> SolveStatus:
        self._bound_conflict_vars = [v for v in self._vars if v.lb > v.ub + 1e-9]
        if self._bound_conflict_vars:
            self._status = "INFEASIBLE"
            return self._status

        if self.backend_name == "GUROBI":
            return self._solve_gurobi()
        return self._solve_ortools()

    def _solve_gurobi(self) -> SolveStatus:
        gp = importlib.import_module("gurobipy")
        GRB = gp.GRB
        self.close()

        env = gp.Env(empty=True)
        env.setParam("OutputFlag", 0)
        env.start()
        m = gp.Model("anylo_sop", env=env)
        m.setParam("TimeLimit", float(self.options.time_limit_seconds))
        if self.is_mip:
            m.setParam("MIPGap", float(self.options.mip_gap))
        if self.options.threads > 0:
            m.setParam("Threads", int(self.options.threads))

        gvars: list[Any] = []
        for v in self._vars:
            lb = -GRB.INFINITY if _is_neg_inf(v.lb) else float(v.lb)
            ub = GRB.INFINITY if _is_pos_inf(v.ub) else float(v.ub)
            vtype = GRB.INTEGER if (v.is_int and self.is_mip) else GRB.CONTINUOUS
            gvars.append(m.addVar(lb=lb, ub=ub, vtype=vtype, name=v.name))
        m.update()

        obj_pairs = [(float(c), gvars[vi]) for vi, c in self._objective.coeffs.items() if abs(c) > 1e-15]
        obj_expr = gp.LinExpr(obj_pairs) if obj_pairs else gp.LinExpr()
        m.setObjective(obj_expr, GRB.MINIMIZE if self._objective.sense == "MIN" else GRB.MAXIMIZE)

        expanded = self._expand_constraints()
        gconstrs: list[Any] = []
        sense_map = {"==": GRB.EQUAL, "<=": GRB.LESS_EQUAL, ">=": GRB.GREATER_EQUAL}
        for row in expanded:
            expr = gp.LinExpr([(float(c), gvars[vi]) for vi, c in row.coeffs]) if row.coeffs else gp.LinExpr()
            gconstrs.append(m.addLConstr(expr, sense_map[row.sense], float(row.rhs), name=row.expanded_name))
        m.update()

        m.optimize()
        if m.Status == GRB.INF_OR_UNBD:
            m.setParam("DualReductions", 0)
            m.optimize()

        self._gurobi_env = env
        self._gurobi_model = m
        self._gurobi_vars = gvars
        self._gurobi_constrs = gconstrs

        if m.Status == GRB.OPTIMAL:
            self._status = "OPTIMAL"
        elif m.Status == GRB.INFEASIBLE:
            self._status = "INFEASIBLE"
        elif m.Status == GRB.UNBOUNDED:
            self._status = "UNBOUNDED"
        elif m.Status == GRB.TIME_LIMIT:
            self._status = "FEASIBLE" if getattr(m, "SolCount", 0) > 0 else "TIME_LIMIT"
        else:
            self._status = "FEASIBLE" if getattr(m, "SolCount", 0) > 0 else "OTHER"

        if getattr(m, "SolCount", 0) > 0:
            self._obj_val = float(m.ObjVal)
            if self.is_mip:
                try:
                    self._mip_gap = float(m.MIPGap)
                except Exception:  # noqa: BLE001
                    self._mip_gap = 0.0
            else:
                self._mip_gap = 0.0
            for v, gv in zip(self._vars, gvars, strict=True):
                v._value = float(gv.X)

        return self._status

    def _solve_ortools(self) -> SolveStatus:
        s = pywraplp.Solver.CreateSolver(self.backend_name)
        if s is None:
            raise RuntimeError(f"无法创建 OR-Tools 求解器: {self.backend_name}")

        s.SetTimeLimit(int(max(1.0, self.options.time_limit_seconds) * 1000))
        if self.options.threads > 0 and hasattr(s, "SetNumThreads"):
            try:
                s.SetNumThreads(int(self.options.threads))
            except Exception:  # noqa: BLE001
                pass

        inf = s.infinity()
        ovars: list[Any] = []
        for v in self._vars:
            lb = -inf if _is_neg_inf(v.lb) else float(v.lb)
            ub = inf if _is_pos_inf(v.ub) else float(v.ub)
            if v.is_int and self.is_mip:
                ovars.append(s.IntVar(int(round(lb)), int(round(ub)), v.name))
            else:
                ovars.append(s.NumVar(lb, ub, v.name))

        obj = s.Objective()
        if self._objective.sense == "MIN":
            obj.SetMinimization()
        else:
            obj.SetMaximization()
        for vi, c in self._objective.coeffs.items():
            if abs(c) > 1e-15:
                obj.SetCoefficient(ovars[vi], float(c))

        for ct in self._constraints:
            lb = -inf if _is_neg_inf(ct.lb) else float(ct.lb)
            ub = inf if _is_pos_inf(ct.ub) else float(ct.ub)
            oct_item = s.Constraint(lb, ub, ct.name)
            for vi, c in ct.coeffs.items():
                if abs(c) > 1e-15:
                    oct_item.SetCoefficient(ovars[vi], float(c))

        status_code = pywraplp.Solver.ABNORMAL
        if self.is_mip:
            try:
                params = pywraplp.MPSolverParameters()
                params.SetDoubleParam(params.RELATIVE_MIP_GAP, float(self.options.mip_gap))
                status_code = s.Solve(params)
            except Exception:  # noqa: BLE001
                status_code = s.Solve()
        else:
            status_code = s.Solve()

        if status_code == pywraplp.Solver.OPTIMAL:
            self._status = "OPTIMAL"
        elif status_code == pywraplp.Solver.FEASIBLE:
            self._status = "FEASIBLE"
        elif status_code == pywraplp.Solver.INFEASIBLE:
            self._status = "INFEASIBLE"
        elif status_code == pywraplp.Solver.UNBOUNDED:
            self._status = "UNBOUNDED"
        else:
            self._status = "OTHER"

        if status_code in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
            self._obj_val = float(obj.Value())
            self._mip_gap = 0.0 if status_code == pywraplp.Solver.OPTIMAL else None
            for v, ov in zip(self._vars, ovars, strict=True):
                v._value = float(ov.solution_value())

        return self._status

    def compute_iis(self, max_seconds: float = 10.0) -> IisRawResult:
        """提取当前不可行模型的极小冲突子系统（IIS / Conflict Refiner）。"""
        t0 = time.monotonic()
        if self._bound_conflict_vars:
            return IisRawResult(
                method="BOUND_SANITY_CHECK",
                solver_name=self.backend_name,
                elapsed_seconds=round(time.monotonic() - t0, 4),
                constraints=[],
                var_bounds=[(v.name, "LB", v.lb) for v in self._bound_conflict_vars]
                + [(v.name, "UB", v.ub) for v in self._bound_conflict_vars],
                notes=["存在变量下界大于上界的直接矛盾，未进入数值迭代即定位完成。"],
            )

        if self.backend_name == "GUROBI" and self._gurobi_model is not None:
            return self._iis_with_gurobi(t0)
        return self._iis_with_open_source_farkas(t0, max_seconds=max_seconds)

    def _iis_with_gurobi(self, t0: float) -> IisRawResult:
        m = self._gurobi_model
        m.computeIIS()
        constrs: list[tuple[str, str]] = []
        seen_c: set[tuple[str, str]] = set()
        for gc in self._gurobi_constrs:
            if getattr(gc, "IISConstr", 0):
                base_name, side = self._expanded_to_base.get(str(gc.ConstrName), (str(gc.ConstrName), "EQ"))
                key = (base_name, side)
                if key not in seen_c:
                    seen_c.add(key)
                    constrs.append(key)

        var_bounds: list[tuple[str, Literal["LB", "UB"], float]] = []
        for v, gv in zip(self._vars, self._gurobi_vars, strict=True):
            if getattr(gv, "IISLB", 0):
                var_bounds.append((v.name, "LB", float(v.lb)))
            if getattr(gv, "IISUB", 0):
                var_bounds.append((v.name, "UB", float(v.ub)))

        return IisRawResult(
            method="GUROBI_NATIVE_IIS",
            solver_name="GUROBI",
            elapsed_seconds=round(time.monotonic() - t0, 4),
            constraints=constrs,
            var_bounds=var_bounds,
        )

    def _iis_with_open_source_farkas(self, t0: float, max_seconds: float = 10.0) -> IisRawResult:
        """开源求解器 IIS 提取：Stage 1 弹性 LP + Farkas 对偶支持 -> Stage 2 删减过滤 -> Stage 3 纯整性兜底。"""
        expanded = self._expand_constraints()
        notes: list[str] = []

        # Stage 1: 构造连续松弛弹性 LP（对所有约束加最小 L1 松弛）
        lp = pywraplp.Solver.CreateSolver("GLOP") or pywraplp.Solver.CreateSolver("HIGHS_LINEAR_PROGRAMMING")
        if lp is None:
            raise RuntimeError("开源 IIS 提取需要 GLOP 或 HiGHS LP 求解器")
        inf = lp.infinity()

        lp_vars = [
            lp.NumVar(
                -inf if _is_neg_inf(v.lb) else float(v.lb),
                inf if _is_pos_inf(v.ub) else float(v.ub),
                v.name,
            )
            for v in self._vars
        ]
        lp_obj = lp.Objective()
        lp_obj.SetMinimization()

        row_cts: list[Any] = []
        row_slacks: list[list[Any]] = []
        for row in expanded:
            is_balance = row.base_name.startswith(("BRM_", "BFG_", "BDC_"))
            w = 10.0 if is_balance else 1.0
            if row.sense == "==":
                ct = lp.Constraint(float(row.rhs), float(row.rhs), row.expanded_name)
                for vi, c in row.coeffs:
                    ct.SetCoefficient(lp_vars[vi], float(c))
                s_pos = lp.NumVar(0.0, inf, f"__ESLP_{row.expanded_name}")
                s_neg = lp.NumVar(0.0, inf, f"__ESLN_{row.expanded_name}")
                ct.SetCoefficient(s_pos, 1.0)
                ct.SetCoefficient(s_neg, -1.0)
                lp_obj.SetCoefficient(s_pos, w)
                lp_obj.SetCoefficient(s_neg, w)
                row_slacks.append([s_pos, s_neg])
            elif row.sense == "<=":
                ct = lp.Constraint(-inf, float(row.rhs), row.expanded_name)
                for vi, c in row.coeffs:
                    ct.SetCoefficient(lp_vars[vi], float(c))
                s_ub = lp.NumVar(0.0, inf, f"__ESLU_{row.expanded_name}")
                ct.SetCoefficient(s_ub, -1.0)
                lp_obj.SetCoefficient(s_ub, w)
                row_slacks.append([s_ub])
            else:
                ct = lp.Constraint(float(row.rhs), inf, row.expanded_name)
                for vi, c in row.coeffs:
                    ct.SetCoefficient(lp_vars[vi], float(c))
                s_lb = lp.NumVar(0.0, inf, f"__ESLL_{row.expanded_name}")
                ct.SetCoefficient(s_lb, 1.0)
                lp_obj.SetCoefficient(s_lb, w)
                row_slacks.append([s_lb])
            row_cts.append(ct)

        lp_st = lp.Solve()
        total_slack = 0.0
        if lp_st in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
            total_slack = sum(sv.solution_value() for sl in row_slacks for sv in sl)

        def _check_subset_infeasible(
            row_indices: list[int],
            use_mip: bool = False,
            relax_bound: tuple[int, Literal["LB", "UB"]] | None = None,
        ) -> bool:
            sname = self.backend_name if (use_mip and self.backend_name in ("HIGHS", "CBC", "SCIP")) else "GLOP"
            if use_mip and sname == "GLOP":
                sname = "HIGHS" if pywraplp.Solver.CreateSolver("HIGHS") is not None else "CBC"
            sub = pywraplp.Solver.CreateSolver(sname)
            if sub is None:
                return False
            sub.SetTimeLimit(2000)
            sinf = sub.infinity()
            svars: list[Any] = []
            for v in self._vars:
                lb = -sinf if _is_neg_inf(v.lb) else float(v.lb)
                ub = sinf if _is_pos_inf(v.ub) else float(v.ub)
                if relax_bound is not None and relax_bound[0] == v.index:
                    if relax_bound[1] == "LB":
                        lb = -sinf
                    else:
                        ub = sinf
                if use_mip and v.is_int and self.is_mip:
                    svars.append(sub.IntVar(int(round(lb)), int(round(ub)), v.name))
                else:
                    svars.append(sub.NumVar(lb, ub, v.name))
            for r_idx in row_indices:
                r = expanded[r_idx]
                rlb = float(r.rhs) if r.sense in ("==", ">=") else -sinf
                rub = float(r.rhs) if r.sense in ("==", "<=") else sinf
                rct = sub.Constraint(rlb, rub, r.expanded_name)
                for vi, c in r.coeffs:
                    rct.SetCoefficient(svars[vi], float(c))
            res_code = sub.Solve()
            return res_code == pywraplp.Solver.INFEASIBLE

        # Stage 3 分支：LP 松弛自身可行，说明是整型/二元约束导致的纯整性冲突
        pure_mip_conflict = total_slack <= 1e-6
        if not pure_mip_conflict:
            cand: list[int] = []
            slack_nonzero_set: set[int] = set()
            for r_idx, (ct, sls) in enumerate(zip(row_cts, row_slacks, strict=True)):
                dual_v = abs(float(ct.dual_value()))
                sl_v = sum(float(sv.solution_value()) for sv in sls)
                if sl_v > 1e-6:
                    slack_nonzero_set.add(r_idx)
                if dual_v > 1e-6 or sl_v > 1e-6:
                    cand.append(r_idx)

            if not cand or not _check_subset_infeasible(cand, use_mip=False):
                cand = list(range(len(expanded)))

            # 将强业务冲突行放在后面，使其在对称冲突中优先被保留而非被删掉
            ordered_cand = [i for i in cand if i not in slack_nonzero_set] + [
                i for i in cand if i in slack_nonzero_set
            ]
            active_set = set(ordered_cand)
            for idx in ordered_cand:
                if time.monotonic() - t0 > max_seconds:
                    notes.append("删减过滤达到时间上限，已返回最小候选冲突集。")
                    break
                trial = [i for i in ordered_cand if i in active_set and i != idx]
                if _check_subset_infeasible(trial, use_mip=False):
                    active_set.remove(idx)
            final_indices = [i for i in ordered_cand if i in active_set]
            use_mip_bounds = False
        else:
            notes.append("连续松弛存在可行解，冲突源于整型或二元开关约束（如 MOQ / 单源锁定）。")
            all_idx = list(range(len(expanded)))
            # 优先保留结构平衡与外挂/整型约束，先试删普通冗余边界
            active_set = set(all_idx)
            for idx in all_idx:
                if time.monotonic() - t0 > max_seconds:
                    notes.append("整型冲突删减达到时间上限，已返回最小候选冲突集。")
                    break
                trial = [i for i in all_idx if i in active_set and i != idx]
                if _check_subset_infeasible(trial, use_mip=True):
                    active_set.remove(idx)
            final_indices = [i for i in all_idx if i in active_set]
            use_mip_bounds = True

        # 探测参与极小冲突子系统的关键变量界限（如 ub=0 禁用超额策略或供应上限）
        var_bounds: list[tuple[str, Literal["LB", "UB"], float]] = []
        active_var_indices = sorted({vi for r_idx in final_indices for vi, _ in expanded[r_idx].coeffs})
        for vi in active_var_indices:
            if time.monotonic() - t0 > max_seconds:
                break
            v = self._vars[vi]
            if not _is_neg_inf(v.lb) and v.lb > 1e-9:
                if not _check_subset_infeasible(final_indices, use_mip=use_mip_bounds, relax_bound=(vi, "LB")):
                    var_bounds.append((v.name, "LB", float(v.lb)))
            if not _is_pos_inf(v.ub) and v.ub < 1e15:
                if not _check_subset_infeasible(final_indices, use_mip=use_mip_bounds, relax_bound=(vi, "UB")):
                    var_bounds.append((v.name, "UB", float(v.ub)))

        constrs: list[tuple[str, str]] = []
        seen_c: set[tuple[str, str]] = set()
        for r_idx in final_indices:
            r = expanded[r_idx]
            key = (r.base_name, r.side)
            if key not in seen_c:
                seen_c.add(key)
                constrs.append(key)

        return IisRawResult(
            method="ELASTIC_DELETION_IIS",
            solver_name=self.backend_name,
            elapsed_seconds=round(time.monotonic() - t0, 4),
            constraints=constrs,
            var_bounds=var_bounds,
            notes=notes,
        )

    def close(self) -> None:
        if self._gurobi_model is not None:
            try:
                self._gurobi_model.dispose()
            except Exception:  # noqa: BLE001
                pass
            self._gurobi_model = None
        if self._gurobi_env is not None:
            try:
                self._gurobi_env.dispose()
            except Exception:  # noqa: BLE001
                pass
            self._gurobi_env = None
        self._gurobi_vars = []
        self._gurobi_constrs = []
