"""Anylo 自主表驱动离散事件仿真（DES）内核、4 大策略插槽与自动寻参包。"""

from engine.des.compiler import (
    CompiledDesNetwork,
    CompiledEvent,
    LaneSpec,
    LineSpec,
    SourcingOption,
    compile_case_to_des_network,
    compute_lane_freight,
)
from engine.des.contracts import (
    ConservationAudit,
    DesConfig,
    DesExperimentResult,
    DesOptimizationConfig,
    DesOptimizationResult,
    DesRiskAnalysisConfig,
    DesRiskAnalysisResult,
    DesScenarioCompareResult,
    DesVariationConfig,
    DesVariationResult,
    SingleRepResult,
    StochasticDisruptionSpec,
    VariationAxis,
)
from engine.des.experiments import (
    VARIATION_PARAM_CATALOG,
    run_parameter_variation,
    run_risk_analysis,
    run_scenario_comparison,
    suggest_default_risk_specs,
)
from engine.des.kernel import run_single_replication
from engine.des.optimizer import optimize_des_parameters
from engine.des.policies import POLICY_META, build_policy_slots
from engine.des.runner import run_des_experiment

__all__ = [
    "POLICY_META",
    "VARIATION_PARAM_CATALOG",
    "CompiledDesNetwork",
    "CompiledEvent",
    "ConservationAudit",
    "DesConfig",
    "DesExperimentResult",
    "DesOptimizationConfig",
    "DesOptimizationResult",
    "DesRiskAnalysisConfig",
    "DesRiskAnalysisResult",
    "DesScenarioCompareResult",
    "DesVariationConfig",
    "DesVariationResult",
    "LaneSpec",
    "LineSpec",
    "SingleRepResult",
    "SourcingOption",
    "StochasticDisruptionSpec",
    "VariationAxis",
    "build_policy_slots",
    "compile_case_to_des_network",
    "compute_lane_freight",
    "optimize_des_parameters",
    "run_des_experiment",
    "run_parameter_variation",
    "run_risk_analysis",
    "run_scenario_comparison",
    "run_single_replication",
    "suggest_default_risk_specs",
]
