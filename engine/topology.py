"""工程拓扑特征派生（通用规则，不含任何案例专属编码）。

用途：数据工坊导航壳层据此判断「纯分销 / 制造」工程形态，并透出统一工作制口径。

规则来源：
- 制造侧判定：站点角色出现 ``FACTORY``、或存在产线资源 / 制造资质边 / BOM 任一数据，
  即视为制造工程；四者皆无才判定为纯分销工程（与 ``engine/contracts.py`` 中
  ``pure_distribution`` 的口径一致：既无工厂也无生产工单）。
- 工作制口径：复用 ``engine.adapters._calendar`` 的统一常量与解析函数，
  不在本模块另立默认值。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from engine.adapters._calendar import resolve_workdays_per_week

#: 站点角色枚举中代表工厂的取值（与规范字段模型 sites.site_type 枚举一致）
FACTORY_SITE_TYPE = "FACTORY"

#: 除工厂站点外，其余可判定「具备制造能力」的数据表（bundle 属性名）
_MANUFACTURING_ATTRS: tuple[str, ...] = ("production_lines", "manufacturing_edges", "bom")


def _frame(bundle: Any, attr: str) -> pd.DataFrame:
    """取出 bundle 上的数据表；缺失或类型不符时返回空表（不抛错）。"""
    obj = getattr(bundle, attr, None)
    return obj if isinstance(obj, pd.DataFrame) else pd.DataFrame()


def describe_topology(bundle: Any) -> dict[str, Any]:
    """返回工程拓扑特征：工厂/产线有无、是否纯分销、统一工作制口径。"""
    sites = _frame(bundle, "sites")
    has_factories = False
    if "site_type" in sites.columns:
        has_factories = any(
            str(value).strip().upper() == FACTORY_SITE_TYPE
            for value in sites["site_type"].tolist()
            if value is not None
        )

    has_production_lines = not _frame(bundle, "production_lines").empty
    has_manufacturing_data = (
        has_factories
        or has_production_lines
        or any(not _frame(bundle, attr).empty for attr in _MANUFACTURING_ATTRS)
    )

    return {
        "has_factories": has_factories,
        "has_production_lines": has_production_lines,
        "is_pure_distribution": not has_manufacturing_data,
        "workdays_per_week": resolve_workdays_per_week(None),
    }
