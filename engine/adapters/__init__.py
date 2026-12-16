"""可插拔适配器协议包（L1 Python 与 L2 Simio 车间仿真及后端协议）。"""

from engine.adapters.protocols import ShopfloorAdapter, SimulationBackend
from engine.adapters.python_shopfloor import PythonShopfloorAdapter
from engine.adapters.simio_isa95_mapper import (
    ISA95_INPUT_TABLES,
    ISA95_LOG_TYPES,
    ISA95_OUTPUT_TABLES,
    SIMIO_CONTRACT_VERSION,
    SimioContractError,
    SimioIsa95Package,
    build_isa95_package,
    parse_isa95_outputs,
)
from engine.adapters.simio_shopfloor import SimioShopfloorAdapter, compare_l1_l2_feedback
from engine.adapters.simio_transports import (
    SimioAwaitingExternalRunError,
    SimioExchangeStore,
    SimioFileTransport,
    SimioMcpTransport,
    SimioRawResult,
    SimioSafetyGateError,
    SimioTransport,
    SimioTransportError,
    SimioWebApiTransport,
)

__all__ = [
    "ISA95_INPUT_TABLES",
    "ISA95_LOG_TYPES",
    "ISA95_OUTPUT_TABLES",
    "PythonShopfloorAdapter",
    "SIMIO_CONTRACT_VERSION",
    "ShopfloorAdapter",
    "SimioAwaitingExternalRunError",
    "SimioContractError",
    "SimioExchangeStore",
    "SimioFileTransport",
    "SimioIsa95Package",
    "SimioMcpTransport",
    "SimioRawResult",
    "SimioSafetyGateError",
    "SimioShopfloorAdapter",
    "SimioTransport",
    "SimioTransportError",
    "SimioWebApiTransport",
    "SimulationBackend",
    "build_isa95_package",
    "compare_l1_l2_feedback",
    "parse_isa95_outputs",
]
