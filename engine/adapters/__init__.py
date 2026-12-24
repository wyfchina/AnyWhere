"""可插拔适配器协议包（L1 Python 车间仿真与后端协议）。

Phase 1 变更：L2 Simio 全栈（ISA-95 映射、Simio 适配器与传输层）已从主分支删除，
本包只保留 L1 车间适配器与协议定义；历史实现仅存于 Git 标签 ``archive/pre-no-first-v1``。
"""

from engine.adapters.protocols import ShopfloorAdapter, SimulationBackend
from engine.adapters.python_shopfloor import PythonShopfloorAdapter

__all__ = [
    "PythonShopfloorAdapter",
    "ShopfloorAdapter",
    "SimulationBackend",
]
