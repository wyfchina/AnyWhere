"""NO 默认模块组合注册表（自 ``kernel.py`` 抽离，保持内核只做编排）。

按 IR 是否携带 L1 / L2 / L3 要素选择默认模块组合；无对应要素时保持既有行为不变：
无 L1 要素 → NO-L0 三模块；无 L2 要素 → NO-L1 八模块；无 L3 要素 → NO-L2 组合。
"""

from __future__ import annotations

from engine.no.contracts import NoRunConfig
from engine.no.ir import NoModelInput
from engine.no.module_base import NoModelModule
from engine.no.modules.assets_constraints import AssetsConstraintsModule
from engine.no.modules.bom_production import BomProductionModule
from engine.no.modules.custom_constraints import CustomConstraintsModule
from engine.no.modules.demand_fulfillment import DemandFulfillmentModule
from engine.no.modules.facility_open_close import FacilityOpenCloseModule
from engine.no.modules.flow_balance import FlowBalanceModule
from engine.no.modules.inventory_carry import InventoryCarryModule
from engine.no.modules.outage_windows import OutageWindowsModule
from engine.no.modules.piecewise_pricing import PiecewisePricingModule
from engine.no.modules.rolling_stability import RollingStabilityModule
from engine.no.modules.safety_stock import SafetyStockModule
from engine.no.modules.share_bounds import ShareBoundsModule
from engine.no.modules.shift_capacity import ShiftCapacityModule
from engine.no.modules.tariffs_and_finance import TariffsAndFinanceModule
from engine.no.modules.transport_pools import TransportPoolsModule
from engine.no.modules.warehouse_capacity import WarehouseCapacityModule


def default_l0_modules() -> tuple[NoModelModule, ...]:
    """NO-L0 默认模块组合（纯 LP）。"""
    return (FlowBalanceModule(), DemandFulfillmentModule(), InventoryCarryModule())


def default_l1_modules(config: NoRunConfig, model_input: NoModelInput | None = None) -> tuple[NoModelModule, ...]:
    """NO-L1 默认模块组合：L0 三模块 + 制造/产能/仓储/运力/滚动稳定性。

    ``model_input`` 用于判断制造边是否登记了最小产量下限（``min_throughput_qty > 0``），
    命中时 ``BomProductionModule`` 需要 0-1 变量，必须在建 backend 之前声明 ``requires_mip``。
    """
    needs_min_throughput = bool(
        model_input is not None
        and any(
            float(edge.min_throughput_qty) > 0 for edge in model_input.manufacturing_edges
        )
    )
    return (
        FlowBalanceModule(),
        DemandFulfillmentModule(),
        InventoryCarryModule(),
        BomProductionModule(min_throughput=needs_min_throughput),
        ShiftCapacityModule(integer_shifts=config.integer_shifts),
        WarehouseCapacityModule(),
        TransportPoolsModule(),
        RollingStabilityModule(),
    )


def default_l2_modules(
    config: NoRunConfig, model_input: NoModelInput | None = None
) -> tuple[NoModelModule, ...]:
    """NO-L2 默认模块组合：L1 八模块 + 站点开闭/仓容分档 + 资产数量约束。"""
    return (
        *default_l1_modules(config, model_input),
        FacilityOpenCloseModule(),
        AssetsConstraintsModule(),
    )


def default_l3_modules(
    config: NoRunConfig, model_input: NoModelInput | None = None
) -> tuple[NoModelModule, ...]:
    """NO-L3 默认模块组合：L2 组合 + 声明式规则 / 关税财务 / 分段费率 / 安全库存 / 事件窗口 / 组内份额。"""
    return (
        *default_l2_modules(config, model_input),
        CustomConstraintsModule(),
        TariffsAndFinanceModule(),
        PiecewisePricingModule(),
        SafetyStockModule(),
        OutageWindowsModule(),
        ShareBoundsModule(),
    )


def default_modules_for(model_input: NoModelInput, config: NoRunConfig) -> tuple[NoModelModule, ...]:
    """按 IR 是否携带 L1/L2/L3 要素选择默认模块组合（无 L1 要素时与 L0 完全一致）。"""
    has_l3 = bool(
        model_input.business_rules
        or model_input.tariffs
        or model_input.piecewise_rates
        or model_input.revenue_rates
        or model_input.safety_stock_targets
        or model_input.outage_windows
        or model_input.carbon_factors
        or model_input.share_bounds
        or config.wacc_annual_rate > 0
    )
    if has_l3:
        return default_l3_modules(config, model_input)
    has_l2 = bool(
        model_input.facilities or model_input.assets_constraints or model_input.capacity_tiers
    )
    if has_l2:
        return default_l2_modules(config, model_input)
    has_l1 = bool(
        model_input.manufacturing_edges
        or model_input.supply_edges
        or model_input.lines
        or model_input.warehouses
        or model_input.transport_pools
        or model_input.firm_orders
        or model_input.previous_baseline is not None
    )
    return default_l1_modules(config, model_input) if has_l1 else default_l0_modules()
