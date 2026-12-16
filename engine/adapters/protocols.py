"""Anylo 双侧可插拔抽象协议定义（车间仿真层与厂际/末端求解后端）。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

import pandas as pd

if TYPE_CHECKING:
    from engine.parsers.alx_results import AlxScenarioMetrics
    from engine.scenario_loader import CaseBundle


class ShopfloorAdapter(Protocol):
    """车间仿真/排程引擎统一抽象接口（与具体工具无关）。"""

    level: Literal["L0_ALX", "L1_PYTHON", "L2_EXTERNAL"]

    def run_schedule(
        self,
        orders: pd.DataFrame,
        shopfloor_params: dict[str, Any],
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """接收规范化生产工单与车间参数，返回工单反馈表与时段产能反馈表。"""
        ...


class SimulationBackend(Protocol):
    """厂际与末端仿真/优化执行后端抽象接口（文件交换 / OpenAPI / 代理求解）。"""

    backend_name: str

    def prepare_scenario(self, bundle: CaseBundle, work_dir: Path) -> Path:
        """将统一案例场景包物化为后端可执行的场景输入产物。"""
        ...

    def collect_results(self, results_dir: Path, scenario_id: str) -> AlxScenarioMetrics:
        """从后端运行输出目录收集并标准化核心 KPI 与跨表守恒指标。"""
        ...
