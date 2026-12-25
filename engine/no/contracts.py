"""NO 引擎统一契约：运行配置与不可变结果包。

NO-L0 的 ``NoRunConfig`` 只覆盖最小运行参数；``NoPlanResult`` 自带输入/输出指纹、
显式建模假设与诊断文本，便于证据绑定与后续 postprocess 接入。

说明：``OperationalSnapshot`` 仍留在 ``engine/sop/contracts.py``，按 NO-L1 计划
随旧求解链一并迁入本模块，本阶段不提前搬迁。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

import pandas as pd

from engine.no.ir import canonical_sha256

SolverPreference = Literal["AUTO", "GUROBI", "HIGHS", "CBC", "SCIP", "GLOP"]
_SOLVER_PREFERENCES: tuple[str, ...] = ("AUTO", "GUROBI", "HIGHS", "CBC", "SCIP", "GLOP")


@dataclass(frozen=True)
class NoRunConfig:
    """NO-L0 运行配置（不可变，构造即校验）。"""

    period_days: int = 30
    num_periods: int = 2
    start_date: date | None = None
    allow_unmet_demand: bool = False
    default_unmet_penalty_cny_per_unit: float | None = None
    min_service_level: float | None = None
    solver_preference: SolverPreference = "AUTO"
    time_limit_seconds: float = 60.0
    iis_max_seconds: float = 10.0

    def __post_init__(self) -> None:
        if self.period_days < 1:
            raise ValueError("period_days 必须为正整数")
        if self.num_periods < 1:
            raise ValueError("num_periods 必须为正整数")
        if self.solver_preference not in _SOLVER_PREFERENCES:
            raise ValueError(f"不支持的求解器偏好：{self.solver_preference}")
        if self.time_limit_seconds <= 0:
            raise ValueError("time_limit_seconds 必须大于 0")
        if self.iis_max_seconds <= 0:
            raise ValueError("iis_max_seconds 必须大于 0")
        if self.default_unmet_penalty_cny_per_unit is not None and (
            self.default_unmet_penalty_cny_per_unit <= 0
        ):
            raise ValueError("default_unmet_penalty_cny_per_unit 必须大于 0")
        if self.min_service_level is not None:
            if not 0.0 <= self.min_service_level <= 1.0:
                raise ValueError("min_service_level 必须在 0 与 1 之间")
            if not self.allow_unmet_demand:
                raise ValueError("设置服务下限时必须同时允许缺货（allow_unmet_demand=True）")

    def fingerprint(self) -> str:
        return canonical_sha256(self)


@dataclass(frozen=True)
class NoPlanResult:
    """NO 计划结果包（不可变）。

    ``tables`` 在 L0 固定包含 ``flows`` / ``supply`` / ``inventory`` / ``demand`` 四张明细；
    不可行或无可行解时为空字典，诊断信息见 ``diagnostics``。
    """

    status: str
    solver: str
    is_mip: bool
    elapsed_seconds: float
    mip_gap: float | None
    objective_total: float
    cost_breakdown: dict[str, float]
    objective_check_delta: float
    tables: dict[str, pd.DataFrame]
    diagnostics: tuple[str, ...]
    assumptions: tuple[str, ...]
    warnings: tuple[str, ...]
    modules: tuple[str, ...]
    config: NoRunConfig
    input_fingerprint: str
    config_fingerprint: str
    output_fingerprint: str
    kpi_publishable: bool = False

    @property
    def flows(self) -> pd.DataFrame:
        return self.tables.get("flows", pd.DataFrame())

    @property
    def inventory(self) -> pd.DataFrame:
        return self.tables.get("inventory", pd.DataFrame())

    @property
    def demand(self) -> pd.DataFrame:
        return self.tables.get("demand", pd.DataFrame())

    def summary_dict(self) -> dict[str, object]:
        """结果摘要（不含明细表），用于证据与日志。"""
        return {
            "status": self.status,
            "solver": self.solver,
            "is_mip": self.is_mip,
            "elapsed_seconds": round(self.elapsed_seconds, 6),
            "objective_total": round(self.objective_total, 9),
            "cost_breakdown": {k: round(v, 9) for k, v in sorted(self.cost_breakdown.items())},
            "objective_check_delta": round(self.objective_check_delta, 12),
            "modules": list(self.modules),
            "diagnostics": list(self.diagnostics),
            "assumptions": list(self.assumptions),
            "warnings": list(self.warnings),
            "input_fingerprint": self.input_fingerprint,
            "config_fingerprint": self.config_fingerprint,
            "output_fingerprint": self.output_fingerprint,
            "kpi_publishable": self.kpi_publishable,
            "table_rows": {name: int(len(frame)) for name, frame in sorted(self.tables.items())},
        }
