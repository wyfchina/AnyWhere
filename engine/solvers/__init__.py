"""Anylo 末端路径求解器包（OR-Tools 驱动）。

Phase 1 变更：厂际快循环求解器已迁至 ``engine.sop.interplant``，本包只保留末端 CVRPTW
（作为可选插件，按需引用）；历史实现仅存于 Git 标签 ``archive/pre-no-first-v1``。
"""

from engine.solvers.lastmile_vrp import (
    LastmileVrpResult,
    solve_lastmile_vrp_and_gates,
)

__all__ = [
    "LastmileVrpResult",
    "solve_lastmile_vrp_and_gates",
]
