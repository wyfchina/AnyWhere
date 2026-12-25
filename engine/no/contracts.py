"""NO 引擎统一契约：运行配置与不可变结果包。

``NoRunConfig`` 覆盖 L0 最小运行参数与 L1 制造/产能弹性开关；``NoPlanResult`` 自带输入/输出指纹、
显式建模假设、诊断文本与 KPI 发布门禁结论，便于证据绑定与 postprocess 接入。

``OperationalSnapshot`` 及其四类时点明细记录自 ``engine/sop/contracts.py`` 迁入本模块（NO-L1 拍板）；
``engine/sop/contracts.py`` 保留同名再导出，旧求解链与 API 导入路径不变。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field, model_validator

from engine.no.ir import canonical_sha256

SolverPreference = Literal["AUTO", "GUROBI", "HIGHS", "CBC", "SCIP", "GLOP"]
_SOLVER_PREFERENCES: tuple[str, ...] = ("AUTO", "GUROBI", "HIGHS", "CBC", "SCIP", "GLOP")

#: NO-L3 目标模式：总成本最小化 / 总利润最大化
ObjectiveMode = Literal["MIN_COST", "MAX_PROFIT"]
_OBJECTIVE_MODES: tuple[str, ...] = ("MIN_COST", "MAX_PROFIT")

#: 单轮已得 0-1 解的取值集合 ``(变量族, 变量键, 0/1)``；供 Top-K 解池生成 No-Good Cut
BinaryAssignment = tuple[tuple[str, tuple[str, ...], int], ...]


@dataclass(frozen=True)
class NoRunConfig:
    """NO 运行配置（不可变，构造即校验）。

    L0 参数保持不变；L1 追加制造与产能弹性开关、滚动稳定性参数与 KPI 门禁阈值。
    """

    period_days: int = 30
    num_periods: int = 2
    start_date: date | None = None
    allow_unmet_demand: bool = False
    default_unmet_penalty_cny_per_unit: float | None = None
    min_service_level: float | None = None
    solver_preference: SolverPreference = "AUTO"
    time_limit_seconds: float = 60.0
    iis_max_seconds: float = 10.0
    # ---- NO-L1 制造与产能弹性 ----
    integer_shifts: bool = False
    allow_extra_shifts: bool = True
    allow_overtime: bool = True
    allow_subcontract: bool = True
    allow_overflow_warehouse: bool = True
    allow_spot_transport: bool = True
    strict_hard_constraints: bool = True
    frozen_periods: int = 0
    slushy_periods: int = 0
    churn_penalty_cny_per_unit: float = 0.0
    capacity_adjust_penalty_cny_per_hour: float = 0.0
    kpi_max_mip_gap: float = 0.005
    kpi_relaxation_tolerance: float = 1e-6
    # 持货成本年化口径：单期持货 = 年费率 × 货值 × 计划期天数 / holding_day_count_basis。
    # 默认 365（精确日历年口径）；与旧链「÷ 12」对账时显式传 360（= 30 天 × 12 个月）。
    holding_day_count_basis: float = 365.0
    # ---- NO-L2 战略选址与 Top-K 解池 ----
    # 候选解池大小：1 表示只要最优解；K > 1 时用 No-Good Cut 逐轮追加约束，
    # 产出最多 K 套严格次优的备选网络（iteration = 1..K）。
    solution_pool_size: int = 1
    # ---- NO-L3 商业规则、关税财务与目标模式 ----
    # 目标模式：MIN_COST=总成本最小化；MAX_PROFIT=总利润最大化。
    # 两种模式都走「最小化」目标：MAX_PROFIT 时收入以负系数进入目标（总成本 − 收入），
    # cost_breakdown 中的「收入」为负值，objective_total = 总成本 − 收入 = −利润。
    objective_mode: str = "MIN_COST"
    # 营运资金成本年化率（WACC）：按期末库存货值计提营运资金成本；0 表示不计。
    wacc_annual_rate: float = 0.0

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
        if self.frozen_periods < 0 or self.slushy_periods < 0:
            raise ValueError("frozen_periods 与 slushy_periods 不能为负")
        if self.churn_penalty_cny_per_unit < 0:
            raise ValueError("churn_penalty_cny_per_unit 不能为负")
        if self.capacity_adjust_penalty_cny_per_hour < 0:
            raise ValueError("capacity_adjust_penalty_cny_per_hour 不能为负")
        if self.kpi_max_mip_gap < 0:
            raise ValueError("kpi_max_mip_gap 不能为负")
        if self.kpi_relaxation_tolerance < 0:
            raise ValueError("kpi_relaxation_tolerance 不能为负")
        if self.holding_day_count_basis <= 0:
            raise ValueError("holding_day_count_basis 必须大于 0")
        if self.solution_pool_size < 1:
            raise ValueError("solution_pool_size 必须是不小于 1 的整数")
        if self.objective_mode not in _OBJECTIVE_MODES:
            raise ValueError(f"不支持的目标模式：{self.objective_mode}")
        if self.wacc_annual_rate < 0:
            raise ValueError("wacc_annual_rate 不能为负")

    def fingerprint(self) -> str:
        """配置指纹。

        ``solution_pool_size`` 与 NO-L3 新增参数取默认值时剔除，保持既有证据指纹不变。
        """
        payload = asdict(self)
        if self.solution_pool_size == 1:
            payload.pop("solution_pool_size", None)
        if self.objective_mode == "MIN_COST":
            payload.pop("objective_mode", None)
        if self.wacc_annual_rate == 0.0:
            payload.pop("wacc_annual_rate", None)
        return canonical_sha256(payload)


@dataclass(frozen=True)
class NoSolutionCandidate:
    """Top-K 候选解池中的一套网络方案（``iteration`` = 1..K，1 为最优解）。"""

    iteration: int
    status: str
    objective_total: float
    cost_breakdown: dict[str, float]
    mip_gap: float | None
    tables: dict[str, pd.DataFrame]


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
    kpi_gate_reason: str = ""
    #: 已求解时给出全部 0-1 变量的取值 ``(变量族, 变量键, 0/1)``，供 Top-K 的 No-Good Cut 复用
    binary_assignment: BinaryAssignment = ()
    #: ``solution_pool_size > 1`` 时的候选解池（iteration = 1..K）；默认只含最优解时为空
    solution_pool: tuple[NoSolutionCandidate, ...] = ()
    #: 不可行时的结构化 IIS 报告（约束 / 变量界限 / 备注 / 提取方法）；已求解或非不可行时为 ``None``
    iis: dict[str, Any] | None = None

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
            "kpi_gate_reason": self.kpi_gate_reason,
            "solution_pool": [
                {
                    "iteration": candidate.iteration,
                    "status": candidate.status,
                    "objective_total": round(candidate.objective_total, 9),
                }
                for candidate in self.solution_pool
            ],
            "table_rows": {name: int(len(frame)) for name, frame in sorted(self.tables.items())},
        }


# ---------------------------------------------------------------- 运营级时点快照（自 engine/sop/contracts.py 迁入）


class InventorySnapshotRecord(BaseModel):
    """时点站点实时库存明细（自 engine/twin/snapshot.py 迁入，字段兼容）。"""

    site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    on_hand_qty: float = Field(ge=0.0)
    reserved_qty: float = Field(default=0.0, ge=0.0)


class InTransitShipmentRecord(BaseModel):
    """时点在途调拨/采购运单明细（自 engine/twin/snapshot.py 迁入，字段兼容）。"""

    shipment_id: str = Field(min_length=1)
    origin_site_id: str = Field(min_length=1)
    dest_site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    qty: float = Field(gt=0.0)
    eta_at: datetime


class WipOrderRecord(BaseModel):
    """时点车间在制工单明细（自 engine/twin/snapshot.py 迁入，字段兼容）。"""

    wo_id: str = Field(min_length=1)
    factory_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    remaining_qty: float = Field(gt=0.0)
    completed_qty: float = Field(default=0.0, ge=0.0)
    expected_finish_at: datetime
    line_id: str | None = None
    trace_id: str | None = None


class RollingDemandOrderRecord(BaseModel):
    """滚动窗口内已锁定订单与短期需求预测（自 engine/twin/snapshot.py 迁入，字段兼容）。"""

    trace_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    order_qty: float = Field(gt=0.0)
    order_created_at: datetime
    customer_due_at: datetime
    is_locked: bool = True

    @model_validator(mode="after")
    def _check_due_after_create(self) -> RollingDemandOrderRecord:
        if self.customer_due_at < self.order_created_at:
            raise ValueError("customer_due_at 不得早于 order_created_at")
        return self


class OperationalSnapshot(BaseModel):
    """运营级时点实态快照契约（自 engine/twin/snapshot.py 迁入，字段兼容）。"""

    snapshot_id: str = Field(min_length=1)
    as_of: datetime
    horizon_weeks: int = Field(default=4, ge=1, le=12)
    inventory: list[InventorySnapshotRecord] = Field(default_factory=list)
    in_transit: list[InTransitShipmentRecord] = Field(default_factory=list)
    wip_orders: list[WipOrderRecord] = Field(default_factory=list)
    rolling_orders: list[RollingDemandOrderRecord] = Field(default_factory=list)
    active_events: list[dict[str, Any]] = Field(default_factory=list)
    notes: str = ""
