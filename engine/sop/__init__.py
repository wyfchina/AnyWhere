"""Anylo 18 个月月度 S&OP 产-仓-运匹配规划包（模式 B 秒算内核 + 契约校验）。"""

from engine.sop.calibrator import (
    LastmileCalibrationReport,
    ShopfloorCalibrationReport,
    calibrate_lastmile_for_sop,
    calibrate_shopfloor_for_sop,
    run_representative_week_calibration,
)
from engine.sop.contracts import (
    FirmWorkOrderLock,
    MonthlyDemandRecord,
    PreviousPlanBaseline,
    ProductionShiftTierRecord,
    SopDataPackage,
    SopPeriodBucket,
    SopRunConfig,
    SopStrategyPreset,
    TimeGranularity,
    TransportCapacityPoolRecord,
    WarehouseCapacityRecord,
    build_month_buckets,
    build_sop_data_package,
)
from engine.sop.diagnostics import (
    ConflictDiagnosisItem,
    build_sop_diagnostics,
    translate_iis_to_chinese,
)
from engine.sop.hooks import (
    SingleSourceCustomerHook,
    SopConstraintHook,
    SopSolverContext,
    SupplierMoqHook,
)
from engine.sop.planner import (
    STRATEGY_PRESETS,
    SopPlanResult,
    compare_sop_strategies,
    diagnose_sop_infeasibility,
    solve_sop_plan,
)
from engine.sop.rolling import apply_monthly_snapshot_to_sop
from engine.sop.solver_backend import (
    SolverOptions,
    SolverPreference,
    probe_available_solvers,
)
from engine.sop.variance import MonthlyActualRecord, PlanVsActualReport, evaluate_plan_vs_actual

__all__ = [
    "ConflictDiagnosisItem",
    "FirmWorkOrderLock",
    "LastmileCalibrationReport",
    "MonthlyActualRecord",
    "MonthlyDemandRecord",
    "PlanVsActualReport",
    "PreviousPlanBaseline",
    "ProductionShiftTierRecord",
    "STRATEGY_PRESETS",
    "ShopfloorCalibrationReport",
    "SingleSourceCustomerHook",
    "SolverOptions",
    "SolverPreference",
    "SopConstraintHook",
    "SopDataPackage",
    "SopPeriodBucket",
    "SopPlanResult",
    "SopRunConfig",
    "SopSolverContext",
    "SopStrategyPreset",
    "SupplierMoqHook",
    "TimeGranularity",
    "TransportCapacityPoolRecord",
    "WarehouseCapacityRecord",
    "apply_monthly_snapshot_to_sop",
    "build_month_buckets",
    "build_sop_data_package",
    "build_sop_diagnostics",
    "calibrate_lastmile_for_sop",
    "calibrate_shopfloor_for_sop",
    "compare_sop_strategies",
    "diagnose_sop_infeasibility",
    "evaluate_plan_vs_actual",
    "probe_available_solvers",
    "run_representative_week_calibration",
    "solve_sop_plan",
    "translate_iis_to_chinese",
]
