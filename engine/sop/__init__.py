"""Anylo 18 个月月度 S&OP 产-仓-运匹配规划包（模式 B 秒算内核 + 契约校验）。"""

from engine.sop.calibrator import (
    LastmileCalibrationReport,
    ShopfloorCalibrationReport,
    calibrate_lastmile_for_sop,
    calibrate_shopfloor_for_sop,
    run_representative_week_calibration,
)
from engine.sop.contracts import (
    STRATEGY_PRESETS,
    FirmWorkOrderLock,
    MonthlyDemandRecord,
    PreviousPlanBaseline,
    ProductionShiftTierRecord,
    SopDataPackage,
    SopPeriodBucket,
    SopPlanResult,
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
from engine.sop.rolling import apply_monthly_snapshot_to_sop
from engine.sop.solver_backend import (
    SolverOptions,
    SolverPreference,
    probe_available_solvers,
)
from engine.sop.variance import MonthlyActualRecord, PlanVsActualReport, evaluate_plan_vs_actual

# 2.5c-S3 切流：以下公开名由 NO 适配层（底层 engine/no/kernel.py）实现，旧名保留以兼容既有导入路径；
# 2.5c-S4：legacy `engine/sop/planner.py` 已退场，S&OP 求解唯一实现为 `engine/sop/no_adapter.py`。
# 这里按 PEP 562 延迟导入：engine.no.modules.* 依赖 engine.sop.solver_backend，
# 若在模块级导入 no_adapter，则「先 import engine.no.*」的调用方会撞上循环导入。
_NO_ENTRY_ALIASES: dict[str, str] = {
    "solve_sop_plan_via_no": "solve_sop_plan_via_no",
    "diagnose_sop_infeasibility_via_no": "diagnose_sop_infeasibility_via_no",
    "compare_sop_strategies_via_no": "compare_sop_strategies_via_no",
    "solve_sop_plan": "solve_sop_plan_via_no",
    "diagnose_sop_infeasibility": "diagnose_sop_infeasibility_via_no",
    "compare_sop_strategies": "compare_sop_strategies_via_no",
}


def __getattr__(name: str) -> object:
    target = _NO_ENTRY_ALIASES.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from engine.sop import no_adapter

    value = getattr(no_adapter, target)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_NO_ENTRY_ALIASES})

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
    "compare_sop_strategies_via_no",
    "diagnose_sop_infeasibility",
    "diagnose_sop_infeasibility_via_no",
    "evaluate_plan_vs_actual",
    "probe_available_solvers",
    "run_representative_week_calibration",
    "solve_sop_plan",
    "solve_sop_plan_via_no",
    "translate_iis_to_chinese",
]
