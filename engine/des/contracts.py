"""自主表驱动离散事件仿真（DES）配置与结果契约定义（零案例硬编码）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field


class StochasticDisruptionSpec(BaseModel):
    """风险分析随机概率触发事件规则（按每次 Replication 独立抽样）。"""

    spec_id: str = "RISK_1"
    name: str = "随机中断冲击"
    event_type: Literal["FacilityStateChange", "PathStateChange", "DemandCoefficient"] = (
        "FacilityStateChange"
    )
    target_id: str = "ALL_FACTORIES"
    trigger_probability: float = Field(default=0.60, ge=0.0, le=1.0)
    onset_min_day: float = Field(default=14.0, ge=0.0)
    onset_max_day: float = Field(default=90.0, ge=0.0)
    duration_min_days: float = Field(default=3.0, gt=0.0)
    duration_mode_days: float = Field(default=7.0, gt=0.0)
    duration_max_days: float = Field(default=14.0, gt=0.0)
    demand_multiplier: float = Field(default=1.40, ge=0.0, le=5.0)


class DesConfig(BaseModel):
    """表驱动离散事件仿真参数与 4 大可插拔策略插槽配置。"""

    replenishment_policy: Literal["ss", "rq", "dos"] = "ss"
    review_period_days: int = Field(default=0, ge=0, le=30)
    dos_target_days: float = Field(default=14.0, gt=0.0)
    dos_rop_days: float = Field(default=7.0, gt=0.0)

    sourcing_policy: Literal["priority", "cheapest", "closest", "split_ratio"] = "closest"
    facility_cost_basis: Literal["running_peak", "daily_on_hand"] = "running_peak"

    production_policy: Literal["fifo", "edd", "min_changeover"] = "min_changeover"
    production_batch_size: float = Field(default=1.0, ge=1.0)

    consolidation_policy: Literal["immediate", "ftl_lanes_only", "ftl_min_load"] = "ftl_lanes_only"
    min_load_factor: float = Field(default=0.70, ge=0.0, le=1.0)
    max_consolidation_wait_hours: float = Field(default=24.0, ge=0.0, le=168.0)

    allow_split_orders: bool = True
    backorder_mode: Literal[
        "backorder_with_timeout", "lost_sales", "unlimited_backorder"
    ] = "unlimited_backorder"
    backorder_grace_hours: float = Field(default=72.0, ge=0.0, le=720.0)
    include_stockout_penalty_in_pnl: bool = False

    n_replications: int = Field(default=10, ge=1, le=200)
    base_seed: int = 42
    demand_cv: float = Field(default=0.10, ge=0.0, le=0.60)
    lead_time_cv: float = Field(default=0.08, ge=0.0, le=0.50)
    enable_disruptions: bool = True

    parallel_mode: Literal["auto", "serial", "process"] = "auto"
    max_workers: int = Field(default=4, ge=1, le=16)

    safety_stock_multipliers: dict[str, float] = Field(default_factory=dict)
    target_max_multipliers: dict[str, float] = Field(default_factory=dict)
    stochastic_disruptions: list[StochasticDisruptionSpec] = Field(default_factory=list)
    failure_service_level: float = Field(default=0.96, ge=0.0, le=1.0)
    recovery_service_level: float = Field(default=0.98, ge=0.0, le=1.0)
    record_traces: bool = True


@dataclass(frozen=True)
class ConservationAudit:
    """跨节点-SKU 物质守恒与非负库存黑盒审计结果。"""

    passed: bool
    max_abs_error: float
    min_on_hand: float
    checked_pairs: int
    violations: list[str] = field(default_factory=list)


@dataclass
class SingleRepResult:
    """单次 Replication 仿真输出包。"""

    replication: int
    seed: int
    pnl: dict[str, float]
    total_cost: float
    otif_ratio: float
    product_service_level: float
    mean_lead_time_days: float
    max_lead_time_days: float
    on_time_qty: float
    late_qty: float
    dropped_qty: float
    total_orders: int
    satisfied_orders: int
    on_time_orders: int
    bullwhip_mean: float
    available_inventory_mean: float
    total_network_inventory_mean: float
    safety_stock_mean: float
    stockout_penalty_cny: float
    total_produced_qty: float
    total_processing_hours: float
    changeover_hours: float
    changeover_cost: float
    production_orders_total: int
    production_orders_completed: int
    production_orders_pending: int
    backlog_orders_count: int
    max_backlog_hours: float
    shipments_count: int
    total_distance_km: float
    avg_load_factor: float
    co2_total: float
    events_triggered_count: int
    recovery_mean_days: float
    line_stats: dict[str, dict[str, Any]]
    changeover_matrix_stats: list[dict[str, Any]]
    daily_revenue: list[float]
    daily_total_cost: list[float]
    daily_profit: list[float]
    daily_inventory: list[float]
    daily_on_time: list[float]
    daily_late: list[float]
    daily_dropped: list[float]
    daily_service_level: list[float]
    daily_lead_time: list[float]
    conservation_audit: ConservationAudit
    orders_trace: list[dict[str, Any]] = field(default_factory=list)
    interplant_flows: list[dict[str, Any]] = field(default_factory=list)
    disruption_duration_days: float = 0.0
    operational_ttr_days: float = 0.0
    tts_days: float = 0.0
    alx_ttr_days: float = 0.0
    triggered_event_targets: list[str] = field(default_factory=list)
    # --- P3.2 Slice C3-2：库存策略与持有成本拆分 ---
    carrying_cost_safety_stock: float = 0.0
    dos_zero_demand_skipped: int = 0
    dos_zero_demand_pairs: list[str] = field(default_factory=list)
    # --- P3.2 Slice C3-2b：缺少需求依据但按显式最低库存保底补货 ---
    dos_floor_orders: int = 0
    dos_floor_pairs: list[str] = field(default_factory=list)
    policy_clamped_pairs: list[str] = field(default_factory=list)


@dataclass
class DesExperimentResult:
    """多 Replication 离散事件仿真聚合结果（与全平台工作台口径兼容）。"""

    run_id: str
    scenario_id: str
    config: DesConfig
    n_replications: int
    elapsed_seconds: float
    orders_per_second: float
    pnl: dict[str, float]
    total_cost: float
    pnl_balanced: bool
    service_level_summary: dict[str, float]
    inventory_summary: dict[str, float]
    safety_stock_summary: dict[str, float]
    lead_time_summary: dict[str, float]
    fulfillment_summary: dict[str, float]
    shipments_summary: dict[str, Any]
    orders_summary: dict[str, Any]
    bullwhip_summary: dict[str, float]
    recovery_summary: dict[str, float]
    production_orders_total: int
    production_orders_completed: int
    production_orders_pending: int
    total_produced_qty: float
    total_processing_hours: float
    backlog_orders_count: int
    max_backlog_hours: float
    changeover_total_hours: float
    changeover_total_cost: float
    line_stats: dict[str, dict[str, Any]]
    changeover_matrix_stats: list[dict[str, Any]]
    co2_total: float
    events_triggered_count: int
    replication_bands: dict[str, list[dict[str, float]]]
    daily_timeseries: list[dict[str, Any]]
    conservation_audit: ConservationAudit
    representative_traces: list[dict[str, Any]] = field(default_factory=list)
    representative_flows: list[dict[str, Any]] = field(default_factory=list)
    replications_summary: list[dict[str, Any]] = field(default_factory=list)
    # --- P3.2 Slice C3-2：库存策略生效统计、持有成本拆分与运行快照 ---
    carrying_cost_summary: dict[str, float] = field(default_factory=dict)
    policy_summary: dict[str, Any] = field(default_factory=dict)
    policy_snapshot: dict[str, Any] | None = None


class DesOptimizationConfig(BaseModel):
    """安全库存与补货参数自动寻优配置。"""

    target_otif: float = Field(default=0.95, ge=0.50, le=1.0)
    scope: Literal["global_dc", "per_dc"] = "global_dc"
    max_evals: int = Field(default=18, ge=4, le=80)
    replications_per_eval: int = Field(default=5, ge=1, le=30)
    confirm_replications: int = Field(default=10, ge=1, le=50)
    min_multiplier: float = Field(default=0.50, ge=0.10, le=1.50)
    max_multiplier: float = Field(default=2.20, ge=1.00, le=5.00)
    sla_penalty_weight: float = Field(default=8.0, gt=0.0)
    base_des_config: DesConfig = Field(default_factory=DesConfig)


@dataclass
class DesOptimizationResult:
    """仿真参数自动寻优结果。"""

    scenario_id: str
    opt_config: DesOptimizationConfig
    dimension_names: list[str]
    best_params: dict[str, float]
    baseline_summary: dict[str, Any]
    best_summary: dict[str, Any]
    best_result: DesExperimentResult
    history: list[dict[str, Any]]
    recommended_policies: list[dict[str, Any]]
    elapsed_seconds: float


class VariationAxis(BaseModel):
    """参数变化扫描维度定义（支持连续数值数组或策略枚举值列表）。"""

    param_name: str
    values: list[Any] = Field(min_length=1, max_length=20)


class DesVariationConfig(BaseModel):
    """通用 1D / 2D 参数变化扫描实验配置。"""

    axes: list[VariationAxis] = Field(min_length=1, max_length=2)
    replications_per_point: int = Field(default=5, ge=1, le=50)
    base_des_config: DesConfig = Field(default_factory=DesConfig)


@dataclass
class DesVariationResult:
    """通用参数变化网格扫描实验结果。"""

    scenario_id: str
    axes: list[dict[str, Any]]
    n_points: int
    replications_per_point: int
    elapsed_seconds: float
    points: list[dict[str, Any]]
    best_profit_point: dict[str, Any]
    best_otif_point: dict[str, Any]
    lowest_cost_point: dict[str, Any]
    all_conserved: bool


class DesRiskAnalysisConfig(BaseModel):
    """随机风险分析实验配置（含蒙特卡洛复制次数与概率中断列表）。"""

    n_replications: int = Field(default=20, ge=2, le=200)
    disruptions: list[StochasticDisruptionSpec] = Field(default_factory=list)
    include_scenario_events: bool = True
    base_des_config: DesConfig = Field(default_factory=DesConfig)


@dataclass
class DesRiskAnalysisResult:
    """随机风险分析实验结果（含 TTR/TTS 分布、利润风险 VaR90 与薄弱节点排行）。"""

    scenario_id: str
    n_replications: int
    elapsed_seconds: float
    baseline_summary: dict[str, Any]
    shock_summary: dict[str, Any]
    risk_kpis: dict[str, Any]
    ttr_histogram: list[dict[str, Any]]
    profit_loss_histogram: list[dict[str, Any]]
    target_vulnerability: list[dict[str, Any]]
    shock_bands: dict[str, list[dict[str, float]]]
    baseline_otif_curve: list[dict[str, float]]
    baseline_profit_curve: list[dict[str, float]]
    replication_records: list[dict[str, Any]]
    shock_experiment_result: DesExperimentResult
    conservation_audit: ConservationAudit


@dataclass
class DesScenarioCompareResult:
    """同随机种子（CRN）多场景批量对比结果。"""

    project_id: str
    baseline_scenario_id: str
    n_replications: int
    elapsed_seconds: float
    rows: list[dict[str, Any]]
    bands_by_scenario: dict[str, dict[str, list[dict[str, float]]]]
    all_conserved: bool
    results_by_scenario: dict[str, DesExperimentResult]
