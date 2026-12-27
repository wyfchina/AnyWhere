"""2.4-h 补：ALX ``NO_Master_Planning`` **实调** ``run_no_plan()`` 真引擎对账。

与 ``verify_no_l3_alx_master_planning.py``（只做 ALX 表内算术复算）不同，本脚本把 ALX 输入
装入 NO 契约（``NoModelInput`` + ``NoRunConfig``），**直接调用** ``engine/no/kernel.py::run_no_plan()``，
用当前 NO 引擎（L1 制造/产能 + L2 站点开闭/资产数量约束 + L3 收入 ``MAX_PROFIT``）求解
12 期预生产与 3 座 ``Consider`` DC 选址，并逐项对照 ALX 迭代 1–3。

分两个阶段：

* **阶段 A：Top-K 解池**（``solution_pool_size=3``）——复现 ALX 的「迭代 1–3」语义
  （No-Good Cut 排除上一轮 0-1 组合 + 目标严格劣化），并按「保留的 DC」与 ALX 迭代配对。
* **阶段 B：固定选址复算**（``solution_pool_size=1``，按 ALX ``Custom Table 2`` 逐迭代的
  关闭/保留状态把两座 DC 置 ``EXCLUDE``、保留的一座置 ``INCLUDE``）——在**同一选址结构**上
  逐迭代对照目标值、成本分项、逐期库存结转、产量、送达量与车道流量。

装载口径（全部取自 ALX 输入表，除「弧集合」外不做任何再计算）：

* **期间**：``Periods`` 12 期（Month 01..12，2023 全年）。期间映射统一基于**唯一期间 ID**，
  同时兼容引擎 ``P1..P12`` 与 ALX ``Month 01..Month 12`` 两种标签写法；映射构造期校验
  重复 / 冲突，解析期对未知标签 fail-closed 报错，各表另校验**缺期与重复键**，
  并对配对迭代做 **12 期逐期对账**（超差即抛错、脚本非 0 退出）。
* **节点**：工厂 ``Laval``（transit）、6 座 ``Site 1..6`` 仓库（transit）、
  3 座 ``Consider`` DC（transit）、100 个客户（sink）。
* **弧**：**只使用 ALX 输出 ``Custom Table 1`` 观测到的 131 条弧**（3 条 Laval→DC + 18 条 DC→WH
  + 110 条 WH→Customer，跨 3 轮迭代取并集）。ALX 距离为道路里程（``Paths.Straight=False``，
  观测值与球面距离之比 1.07–2.62，非固定系数），未观测的 490 条 WH→Customer 弧距离无法由
  ``Locations`` 经纬度复原，故不建模并如实披露。
* **单件运输成本**：``Paths`` 的「Cost per unit」费率 × ``Custom Table 1`` 距离 × 0.007 m³/wheel
  （``Unit Conversions``：1 wheel = 0.007 m³；``Amount unit`` = m³）。费率按「起点类别 → 终点类别」
  取 0.02 / 0.05 / 0.09 USD/m³·km，并用 CT1 的 ``Transportation Cost, per item`` 逐弧反证。
* **需求**：由输入 ``Demand``（ID → 客户）＋ ``Historic Demand``（ID + 日期 + 数量）按客户 × 自然月聚合，
  与 ALX ``Custom Table 10``（迭代 1 的 ``Demand Min/Max/Satisfied``）交叉核对。
* **产能**：ALX ``Production`` 只给 ``Max Throughput = 3200``（件/期）而无工时口径，
  故按「1 班 × 160 小时/月 × 有效系数 1.0」建模，``rate_units_per_hour = 3200 / 160 = 20``，
  使 ``CAP`` 行等价于「每期产量 ≤ 3200」；``Min Throughput = 0``、无增开班次/加班/委外。
* **持货**：引擎 ``NoInventory.holding_cost_per_unit_period`` 为**单一费率**，ALX 为
  「日费率 × 当期天数 × 0.007」的**逐期费率**且按**平均库存**计价。本脚本按「平均天数 365/12」
  折算单一费率，并在报告中额外给出「引擎期末库存 × ALX 逐期费率」与「平均库存 × ALX 逐期费率」
  两种重算，用于隔离口径差。
* **开闭与资产约束**：6 座仓库 ``INCLUDE``（强制常开）、3 座 DC ``CONSIDER``；
  ``Assets Constraints`` 为 ``DCs ∈ [1, 2]``（All periods）；Laval 未登记选址属性（视为常开、
  无 ``otherCost``，与 ALX ``Facility Expenses`` 一致）。
* **目标**：``MAX_PROFIT``；引擎 ``objective_total = 总成本 − 收入 = −利润``（与 ALX ``Objective`` 符号相反）。

输出：``alx-master-planning-engine.json`` 与 ``alx-master-planning-engine.md``（同目录）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    CONSIDER_FACILITY,
    EXCLUDE_FACILITY,
    INCLUDE_FACILITY,
    SINK_ROLE,
    TRANSIT_ROLE,
    NoArc,
    NoAssetsConstraint,
    NoDemand,
    NoFacility,
    NoInventory,
    NoLine,
    NoManufacturingEdge,
    NoModelInput,
    NoNode,
    NoPeriod,
    NoRevenueRate,
)
from engine.no.kernel import run_no_plan

ROOT = Path(__file__).resolve().parents[4]
IN_XLSX = ROOT / "output/alx/no_benchmarks/inputs/NO_Master_Planning.xlsx"
OUT_XLSX = ROOT / "output/alx/no_benchmarks/outputs/NO Master Planning.xlsx"
EVIDENCE_DIR = Path(__file__).resolve().parent

SKU = "Cheese"
LINE_ID = "Laval-Line"
HOURS_PER_SHIFT_MONTH = 160.0
BASE_SHIFTS = 1
CUBIC_METER_PER_WHEEL = 0.007
AVG_DAYS_PER_PERIOD = 365.0 / 12.0
TOLERANCE = 1e-6
ZERO_QTY = 1e-9
POOL_SIZE = 3


def sheet(path: Path, name: str, header: int = 0) -> pd.DataFrame:
    frame = pd.read_excel(path, sheet_name=name, header=header)
    frame.columns = [str(col).strip() for col in frame.columns]
    return frame


def out_table(idx: int) -> pd.DataFrame:
    return sheet(OUT_XLSX, f"Custom Table {idx}", header=5)


def _text(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = str(value).strip()
    return "" if text.lower() == "nan" else text


class PeriodMapper:
    """统一基于**唯一期间 ID** 的期间映射。

    引擎结果表的期间标签可能是 ``P1..P12``，也可能是 ALX 标签 ``Month 01..Month 12``
    （引擎按 ``Periods.Name`` 装载时即后者）；本映射器对两种写法都兼容，并：

    * 构造期校验**重复 / 冲突**（同一期间 ID 重复、同一别名指向不同期间一律报错）；
    * 解析期对无法识别的标签 fail-closed 报错（绝不静默丢行或按 0 顶替）。
    """

    def __init__(self, periods: tuple[NoPeriod, ...]) -> None:
        self._by_id: dict[int, NoPeriod] = {}
        self._alias_to_id: dict[str, int] = {}
        conflicts: list[str] = []
        for period in periods:
            pid = int(period.index)
            if pid in self._by_id:
                conflicts.append(
                    f"期间 ID {pid} 重复（{self._by_id[pid].label} / {period.label}）"
                )
                continue
            self._by_id[pid] = period
            for alias in self._aliases(period):
                previous = self._alias_to_id.get(alias)
                if previous is not None and previous != pid:
                    conflicts.append(f"标签 {alias} 同时指向期间 {previous} 与 {pid}")
                    continue
                self._alias_to_id[alias] = pid
        if conflicts:
            raise ValueError("期间映射存在重复 / 冲突：" + "；".join(conflicts))

    @staticmethod
    def _aliases(period: NoPeriod) -> tuple[str, ...]:
        label = _text(period.label)
        ordinal = int(period.index) + 1
        raw = (
            label,
            f"P{ordinal}",
            f"P{ordinal:02d}",
            f"Month {ordinal:02d}",
            f"Month {ordinal}",
        )
        aliases: list[str] = []
        for item in raw:
            if not item:
                continue
            for variant in (item, item.lower(), item.upper()):
                if variant not in aliases:
                    aliases.append(variant)
        return tuple(aliases)

    @property
    def ids(self) -> tuple[int, ...]:
        return tuple(sorted(self._by_id))

    def label(self, period_id: int) -> str:
        return _text(self._by_id[period_id].label)

    def resolve(self, raw: object, *, where: str) -> int:
        key = _text(raw)
        for candidate in (key, key.lower(), key.upper()):
            period_id = self._alias_to_id.get(candidate)
            if period_id is not None:
                return period_id
        raise ValueError(
            f"{where}：无法识别的期间标签 {key!r}"
            f"（支持 P1..P{len(self._by_id)} 与 Month 01..Month {len(self._by_id):02d}）"
        )

    def require_all_periods(self, period_ids: set[int], *, where: str) -> None:
        missing = [self.label(pid) for pid in self.ids if pid not in period_ids]
        if missing:
            raise ValueError(f"{where}：期间缺失 {missing}（逐期对账不完整）")

    @staticmethod
    def reject_duplicates(keys: list[tuple], *, where: str) -> None:
        seen: set[tuple] = set()
        duplicated: list[tuple] = []
        for key in keys:
            if key in seen:
                duplicated.append(key)
            seen.add(key)
        if duplicated:
            raise ValueError(f"{where}：期间键重复 {sorted(set(duplicated))[:10]}（共 {len(duplicated)} 处）")


def _diff_stats(
    engine: dict[tuple, float], alx: dict[tuple, float], *, skip_zero_engine: bool = False
) -> dict[str, object]:
    """按键比对两份明细：缺失键、仅单侧键与公共键最大绝对差。"""
    if skip_zero_engine:
        engine = {key: value for key, value in engine.items() if abs(value) > ZERO_QTY}
    engine_keys = set(engine)
    alx_keys = set(alx)
    common = engine_keys & alx_keys
    max_diff = max((abs(engine[key] - alx[key]) for key in common), default=0.0)
    return {
        "engine_keys": len(engine_keys),
        "alx_keys": len(alx_keys),
        "common_keys": len(common),
        "only_in_engine": sorted(str(key) for key in engine_keys - alx_keys)[:10],
        "only_in_engine_max_abs": max(
            (abs(engine[key]) for key in engine_keys - alx_keys), default=0.0
        ),
        "only_in_alx": sorted(str(key) for key in alx_keys - engine_keys)[:10],
        "only_in_alx_max_abs": max((abs(alx[key]) for key in alx_keys - engine_keys), default=0.0),
        "max_abs_diff": max_diff,
    }


def read_path_rates() -> dict[tuple[str, str], dict[str, object]]:
    """读 ``Paths`` 的「Cost per unit」费率。

    该表把参数写成「标签列 + 取值列」交替的行内结构（``Col 1='CO2 per unit'``、
    ``Col 3='Cost per unit'``、``Col 5='Amount unit'``），取值在标签右侧相邻列。
    """
    paths = sheet(IN_XLSX, "Paths")
    details: dict[tuple[str, str], dict[str, object]] = {}
    for row in paths.to_dict("records"):
        values = list(row.values())
        labels = [_text(value) for value in values]
        if "Cost per unit" not in labels:
            raise ValueError(f"Paths 行 {_text(row['ID'])} 缺少「Cost per unit」标签列")
        index = labels.index("Cost per unit")
        details[(_text(row["From"]), _text(row["To"]))] = {
            "rate": float(values[index + 1]),
            "amount_unit": values[labels.index("Amount unit") + 1] if "Amount unit" in labels else "",
            "straight": bool(row["Straight"]),
            "min_load_ratio": float(row["Min Load, ratio"]),
            "vehicle_policy": _text(row["Transportation Policy"]),
        }
    return details


def main() -> None:  # noqa: C901 - 对账脚本以线性流程为主，拆分只会割裂口径说明
    periods_frame = sheet(IN_XLSX, "Periods")
    periods = tuple(
        NoPeriod(
            index=index,
            label=_text(row["Name"]),
            start_date=str(pd.Timestamp(row["Start"]).date()),
            end_date=str(pd.Timestamp(row["End"]).date()),
        )
        for index, row in enumerate(periods_frame.to_dict("records"))
    )
    periods_map = PeriodMapper(periods)
    index_to_label = {period.index: period.label for period in periods}
    period_days = {
        period.index: (pd.Timestamp(period.end_date) - pd.Timestamp(period.start_date)).days + 1
        for period in periods
    }

    # ---- 站点与分组 ----
    group_sites = sheet(IN_XLSX, "Groups Sites")
    group_of = {
        _text(row["Contents"]): _text(row["Groups ID"]) for row in group_sites.to_dict("records")
    }
    dc_frame = sheet(IN_XLSX, "Distribution Centers")
    site_initially_open = {
        _text(row["Name"]): bool(row["Initially Open"]) for row in dc_frame.to_dict("records")
    }
    warehouses = tuple(site for site, group in group_of.items() if group == "Warehouses")
    consider_dcs = tuple(site for site, group in group_of.items() if group == "DCs")
    factory = _text(sheet(IN_XLSX, "Production").iloc[0]["Site"])

    expenses = sheet(IN_XLSX, "Facility Expenses")
    carrying_daily = {
        _text(row["Facility"]): float(row["Value"])
        for row in expenses.to_dict("records")
        if _text(row["Expense Type"]) == "carryingCost"
    }
    other_daily = {
        _text(row["Facility"]): float(row["Value"])
        for row in expenses.to_dict("records")
        if _text(row["Expense Type"]) == "otherCost"
    }

    production_row = sheet(IN_XLSX, "Production").iloc[0]
    max_throughput = float(production_row["Max Throughput"])
    min_throughput = float(production_row["Min Throughput"])
    production_cost = float(production_row["Production Cost"])

    product_row = sheet(IN_XLSX, "Products").iloc[0]
    selling_price = float(product_row["Selling Price"])
    product_cost = float(product_row["Cost"])

    storages = sheet(IN_XLSX, "Product Storages")
    initial_stock = {
        _text(row["Facility"]): float(row["Initial Stock, units"])
        for row in storages.to_dict("records")
        if _text(row["Facility"]) not in {"", "(All sites)"}
    }

    # ---- 需求（输入侧聚合） ----
    demand_frame = sheet(IN_XLSX, "Demand")
    demand_customer = {
        _text(row["ID"]): _text(row["Customer"]) for row in demand_frame.to_dict("records")
    }
    historic = sheet(IN_XLSX, "Historic Demand")
    demand_input: dict[tuple[str, int], float] = {}
    for row in historic.to_dict("records"):
        customer = demand_customer[_text(row["ID"])]
        stamp = pd.Timestamp(row["Date"])
        key = (customer, periods_map.resolve(f"Month {stamp.month:02d}", where="Historic Demand 自然月"))
        demand_input[key] = demand_input.get(key, 0.0) + float(row["Quantity"])
    customers = tuple(sorted({customer for customer, _ in demand_input}))

    # ---- ALX 输出 ----
    ct1 = out_table(1)
    ct2 = out_table(2)
    ct5 = out_table(5)
    ct6 = out_table(6)
    ct10 = out_table(10)
    ct13 = out_table(13)
    ct14 = out_table(14)

    # ---- 弧：CT1 观测弧并集 + 费率反证 ----
    path_rates = read_path_rates()

    def class_rate(origin: str, dest: str) -> float:
        if origin == factory:
            return float(path_rates[("Laval location", "DCs")]["rate"])
        if origin in consider_dcs and dest in warehouses:
            return float(path_rates[("DCs", "Warehouses")]["rate"])
        if origin in warehouses:
            return float(path_rates[("Warehouses", "Customers")]["rate"])
        raise ValueError(f"弧 {origin} → {dest} 无法映射到 Paths 费率类别")

    arc_distance: dict[tuple[str, str], float] = {}
    arc_rate_gap: list[float] = []
    arc_distance_conflicts: list[str] = []
    for row in ct1.to_dict("records"):
        origin = _text(row["From"])
        dest = _text(row["To"])
        distance = float(row["Distance"])
        key = (origin, dest)
        if key in arc_distance and abs(arc_distance[key] - distance) > TOLERANCE:
            arc_distance_conflicts.append(f"{origin} → {dest}")
        arc_distance[key] = distance
        per_item = float(row["Transportation Cost, per item"])
        arc_rate_gap.append(
            abs(per_item - class_rate(origin, dest) * distance * CUBIC_METER_PER_WHEEL)
        )

    arcs = tuple(
        NoArc(
            lane_id=f"{origin}->{dest}",
            origin=origin,
            dest=dest,
            unit_costs=((SKU, class_rate(origin, dest) * distance * CUBIC_METER_PER_WHEEL),),
            cost_basis=(
                f"Paths 费率 {class_rate(origin, dest)} USD/m³·km × CT1 距离 {distance:.6f} km"
                f" × {CUBIC_METER_PER_WHEEL} m³/wheel"
            ),
        )
        for (origin, dest), distance in sorted(arc_distance.items())
    )

    # ---- 节点 ----
    nodes = tuple(
        [
            NoNode(site_id=factory, site_type="FACTORY", role=TRANSIT_ROLE),
            *[
                NoNode(site_id=site, site_type="WAREHOUSE", role=TRANSIT_ROLE)
                for site in sorted(warehouses)
            ],
            *[
                NoNode(site_id=site, site_type="DC", role=TRANSIT_ROLE)
                for site in sorted(consider_dcs)
            ],
            *[
                NoNode(site_id=customer, site_type="CUSTOMER", role=SINK_ROLE)
                for customer in customers
            ],
        ]
    )

    # ---- 库存参数 ----
    def site_group(site: str) -> str:
        return factory if site == factory else group_of[site]

    holding_sites = (factory, *sorted(warehouses), *sorted(consider_dcs))
    inventories = tuple(
        NoInventory(
            site_id=site,
            sku_id=SKU,
            initial_on_hand=initial_stock.get(site, 0.0),
            holding_cost_per_unit_period=(
                carrying_daily[site_group(site)] * AVG_DAYS_PER_PERIOD * CUBIC_METER_PER_WHEEL
            ),
        )
        for site in holding_sites
    )

    # ---- 制造 ----
    rate_units_per_hour = max_throughput / (BASE_SHIFTS * HOURS_PER_SHIFT_MONTH)
    lines = (
        NoLine(
            line_id=LINE_ID,
            factory_id=factory,
            base_shifts=BASE_SHIFTS,
            max_shifts=BASE_SHIFTS,
            hours_per_shift_month=HOURS_PER_SHIFT_MONTH,
            effective_cap_ratio=1.0,
            extra_shift_fixed_cost_cny=0.0,
            max_overtime_hours=0.0,
            overtime_cost_cny_per_hour=0.0,
            subcontract_allowed=False,
            subcontract_max_units=0.0,
            subcontract_premium_cny_per_unit=0.0,
        ),
    )
    manufacturing_edges = (
        NoManufacturingEdge(
            factory_id=factory,
            line_id=LINE_ID,
            sku_id=SKU,
            rate_units_per_hour=rate_units_per_hour,
            processing_cost_cny_per_unit=production_cost,
            yield_rate=1.0,
            role="PRIMARY",
            priority_rank=1,
        ),
    )

    # ---- 选址与资产约束 ----
    base_facilities = tuple(
        [
            *[
                NoFacility(
                    site_id=site,
                    inclusion_type=INCLUDE_FACILITY,
                    initially_open=site_initially_open[site],
                    other_cost_cny_per_day=other_daily["Warehouses"],
                )
                for site in sorted(warehouses)
            ],
            *[
                NoFacility(
                    site_id=site,
                    inclusion_type=CONSIDER_FACILITY,
                    initially_open=site_initially_open[site],
                    other_cost_cny_per_day=other_daily["DCs"],
                )
                for site in sorted(consider_dcs)
            ],
        ]
    )
    assets_frame = sheet(IN_XLSX, "Assets Constraints")
    assets_constraints = tuple(
        NoAssetsConstraint(
            constraint_id=_text(row["ID"]),
            group_name=_text(row["Group"]),
            site_ids=tuple(
                sorted(site for site, group in group_of.items() if group == _text(row["Group"]))
            ),
            min_open=int(row["Min"]),
            max_open=None if pd.isna(row["Max"]) else int(row["Max"]),
        )
        for row in assets_frame.to_dict("records")
    )

    revenue_rates = (
        NoRevenueRate(
            rate_id=f"price-{SKU}",
            sku_id=SKU,
            selling_price=selling_price,
            description="ALX Products.Selling Price（全客户、全期间）",
        ),
    )

    demands = tuple(
        NoDemand(customer_id=customer, sku_id=SKU, period=period, qty=qty)
        for (customer, period), qty in sorted(demand_input.items())
    )

    model_input = NoModelInput(
        periods=periods,
        nodes=nodes,
        arcs=arcs,
        skus=(SKU,),
        demands=demands,
        inventories=inventories,
        assumptions=(
            "弧集合只含 ALX CT1 观测到的 131 条弧；未观测的 490 条 WH→Customer 弧因道路里程"
            "无法由经纬度复原而未建模。",
            "持货按引擎单一费率（平均天数 365/12 × 日费率 × 0.007）计价，ALX 为逐期天数费率"
            "且按平均库存计价。",
            "产能按 Max Throughput 反推为 1 班 × 160 小时/月 × 20 件/小时（等价每期 ≤ 3200 件）。",
        ),
        lines=lines,
        manufacturing_edges=manufacturing_edges,
        facilities=base_facilities,
        assets_constraints=assets_constraints,
        revenue_rates=revenue_rates,
    )
    base_config = NoRunConfig(
        period_days=30,
        num_periods=len(periods),
        allow_unmet_demand=False,
        allow_extra_shifts=False,
        allow_overtime=False,
        allow_subcontract=False,
        allow_overflow_warehouse=False,
        allow_spot_transport=False,
        objective_mode="MAX_PROFIT",
        time_limit_seconds=300.0,
    )

    # ---- ALX 迭代口径 ----
    alx_objective = {
        int(row["Iteration"]): float(row["Objective"]) for row in ct14.to_dict("records")
    }
    alx_members: dict[int, dict[str, float]] = {}
    for row in ct13.to_dict("records"):
        alx_members.setdefault(int(row["Iteration"]), {})[_text(row["Objective Member"])] = float(
            row["Value"]
        )
    alx_closed: dict[int, set[str]] = {}
    for row in ct2.to_dict("records"):
        if _text(row["New State"]) == "Closed":
            alx_closed.setdefault(int(row["Iteration"]), set()).add(_text(row["Site"]))
    alx_production: dict[int, dict[int, float]] = {}
    for row in ct6.to_dict("records"):
        iteration = int(row["Iteration"])
        period_id = periods_map.resolve(_text(row["Period"]), where="ALX Custom Table 6")
        bucket = alx_production.setdefault(iteration, {})
        if period_id in bucket:
            raise ValueError(
                f"ALX Custom Table 6：迭代 {iteration} 期间 {periods_map.label(period_id)} 重复"
            )
        bucket[period_id] = float(row["Amount"])
    alx_flow: dict[int, dict[tuple[int, str, str], tuple[float, float]]] = {}
    for row in ct1.to_dict("records"):
        key = (
            periods_map.resolve(_text(row["Period"]), where="ALX Custom Table 1"),
            _text(row["From"]),
            _text(row["To"]),
        )
        bucket = alx_flow.setdefault(int(row["Iteration"]), {})
        previous = bucket.get(key, (0.0, 0.0))
        bucket[key] = (
            previous[0] + float(row["Flow"]),
            previous[1] + float(row["Transportation Cost, total"]),
        )
    alx_storage: dict[int, dict[tuple[str, int], dict[str, float]]] = {}
    for row in ct5.to_dict("records"):
        iteration = int(row["Iteration"])
        key = (
            _text(row["Facility"]),
            periods_map.resolve(_text(row["Period"]), where="ALX Custom Table 5"),
        )
        bucket = alx_storage.setdefault(iteration, {})
        if key in bucket:
            raise ValueError(f"ALX Custom Table 5：迭代 {iteration} 键 {key} 重复")
        bucket[key] = {
            "in_flow": float(row["In Flow"]),
            "initial": float(row["Initial Storage"]),
            "storage": float(row["Storage"]),
            "out_flow": float(row["Out Flow"]),
            "carrying_per_unit": float(row["Carrying Cost, per unit"]),
            "carrying_total": float(row["Total Carrying Cost"]),
        }
    ct10_iter1 = ct10[ct10["Iteration"] == 1]
    alx_demand: dict[tuple[str, int], float] = {}
    alx_demand_min: dict[tuple[str, int], float] = {}
    alx_demand_max: dict[tuple[str, int], float] = {}
    for row in ct10_iter1.to_dict("records"):
        key = (
            _text(row["Customer"]),
            periods_map.resolve(_text(row["Period"]), where="ALX Custom Table 10"),
        )
        if key in alx_demand:
            raise ValueError(f"ALX Custom Table 10（迭代 1）：键 {key} 重复")
        alx_demand[key] = float(row["Satisfied"])
        alx_demand_min[key] = float(row["Demand Min"])
        alx_demand_max[key] = float(row["Demand Max"])

    def compare_with_alx(
        tables: dict[str, pd.DataFrame],
        breakdown: dict[str, float],
        objective_total: float,
        iteration: int | None,
    ) -> dict[str, object]:
        """把一套引擎结果表与指定 ALX 迭代逐项对照。"""
        engine_profit = -objective_total
        alx_objective_value = alx_objective.get(iteration) if iteration else None
        alx_member = alx_members.get(iteration, {}) if iteration else {}
        alx_iter_storage = alx_storage.get(iteration, {}) if iteration else {}

        engine_transport = float(tables["flows"]["cost_cny"].sum())
        engine_carrying = float(tables["inventory"]["holding_cost_cny"].sum())
        engine_production = float(tables["production"]["cost_cny"].sum())
        engine_other = float(tables["other_costs"]["other_cost_per_period_cny"].sum())
        engine_revenue = -float(breakdown.get("收入", 0.0))

        alx_transport = -alx_member.get("Transportation Cost", 0.0)
        alx_production_cost = -alx_member.get("Production Cost", 0.0)
        alx_other_cost = -alx_member.get("Other Cost", 0.0)
        alx_carrying_cost = -alx_member.get("Carrying Cost", 0.0)
        alx_revenue = alx_member.get("Revenue", 0.0)

        engine_ending: dict[tuple[str, int], float] = {}
        engine_beginning: dict[tuple[str, int], float] = {}
        inventory_rows = list(tables["inventory"].to_dict("records"))
        inventory_keys = [
            (
                _text(row["site_id"]),
                periods_map.resolve(_text(row["period"]), where="引擎 inventory 表"),
            )
            for row in inventory_rows
        ]
        periods_map.reject_duplicates(inventory_keys, where="引擎 inventory 表")
        periods_map.require_all_periods(
            {period_id for _, period_id in inventory_keys}, where="引擎 inventory 表"
        )
        for key, row in zip(inventory_keys, inventory_rows, strict=True):
            engine_ending[key] = float(row["ending_qty"])
            engine_beginning[key] = float(row["beginning_qty"])

        engine_in: dict[tuple[str, int], float] = {
            (site, period): 0.0 for site in holding_sites for period in index_to_label
        }
        engine_out: dict[tuple[str, int], float] = {
            (site, period): 0.0 for site in holding_sites for period in index_to_label
        }
        flow_rows = list(tables["flows"].to_dict("records"))
        flow_keys = [
            (
                periods_map.resolve(_text(row["period"]), where="引擎 flows 表"),
                _text(row["origin_site_id"]),
                _text(row["dest_site_id"]),
            )
            for row in flow_rows
        ]
        periods_map.reject_duplicates(flow_keys, where="引擎 flows 表")
        periods_map.require_all_periods(
            {key[0] for key in flow_keys}, where="引擎 flows 表"
        )
        for key, row in zip(flow_keys, flow_rows, strict=True):
            qty = float(row["qty"])
            if abs(qty) <= ZERO_QTY:
                continue
            period, origin, dest = key
            if (dest, period) in engine_in:
                engine_in[(dest, period)] += qty
            if (origin, period) in engine_out:
                engine_out[(origin, period)] += qty

        alx_ending = {key: value["storage"] for key, value in alx_iter_storage.items()}
        alx_initial = {key: value["initial"] for key, value in alx_iter_storage.items()}
        alx_in = {key: value["in_flow"] for key, value in alx_iter_storage.items()}
        alx_out = {key: value["out_flow"] for key, value in alx_iter_storage.items()}

        production_rows = list(tables["production"].to_dict("records"))
        production_keys = [
            periods_map.resolve(_text(row["period"]), where="引擎 production 表")
            for row in production_rows
        ]
        periods_map.reject_duplicates(production_keys, where="引擎 production 表")
        periods_map.require_all_periods(set(production_keys), where="引擎 production 表")
        engine_production_qty = {
            key: float(row["qty"])
            for key, row in zip(production_keys, production_rows, strict=True)
        }

        demand_rows = list(tables["demand"].to_dict("records"))
        demand_keys = [
            (
                _text(row["customer_id"]),
                periods_map.resolve(_text(row["period"]), where="引擎 demand 表"),
            )
            for row in demand_rows
        ]
        periods_map.reject_duplicates(demand_keys, where="引擎 demand 表")
        periods_map.require_all_periods(
            {period_id for _, period_id in demand_keys}, where="引擎 demand 表"
        )
        engine_delivered = {
            key: float(row["delivered_qty"])
            for key, row in zip(demand_keys, demand_rows, strict=True)
        }
        engine_flow_qty = {
            key: float(row["qty"]) for key, row in zip(flow_keys, flow_rows, strict=True)
        }
        engine_flow_cost = {
            key: float(row["cost_cny"]) for key, row in zip(flow_keys, flow_rows, strict=True)
        }
        alx_iter_flow = alx_flow.get(iteration, {}) if iteration else {}
        alx_flow_qty = {key: value[0] for key, value in alx_iter_flow.items()}
        alx_flow_cost = {key: value[1] for key, value in alx_iter_flow.items()}

        carrying_recalc_ending = 0.0
        carrying_recalc_average = 0.0
        for (site, period), value in alx_iter_storage.items():
            rate = value["carrying_per_unit"]
            ending = engine_ending.get((site, period), 0.0)
            beginning = engine_beginning.get((site, period), 0.0)
            carrying_recalc_ending += ending * rate
            carrying_recalc_average += (beginning + ending) / 2.0 * rate

        profit_gap = None if alx_objective_value is None else engine_profit - alx_objective_value
        component_gaps = {
            "transport": engine_transport - alx_transport,
            "production": engine_production - alx_production_cost,
            "other": engine_other - alx_other_cost,
            "carrying": engine_carrying - alx_carrying_cost,
            "revenue": engine_revenue - alx_revenue,
        }
        residual = (
            None
            if profit_gap is None
            else profit_gap + sum(component_gaps.values())
        )

        storage_ending_stats = _diff_stats(engine_ending, alx_ending)
        production_stats = _diff_stats(
            engine_production_qty, alx_production.get(iteration, {}) if iteration else {}
        )
        demand_stats = _diff_stats(engine_delivered, alx_demand)
        flow_qty_stats = _diff_stats(engine_flow_qty, alx_flow_qty, skip_zero_engine=True)
        flow_cost_stats = _diff_stats(engine_flow_cost, alx_flow_cost, skip_zero_engine=True)

        # ---- 12 期逐期对账（fail-closed：缺期 / 超差一律抛错，脚本以非 0 退出）----
        period_reconciliation: dict[str, object] = {"checked": False}
        if iteration is not None:
            alx_iter_production = alx_production.get(iteration, {})
            per_period: list[dict[str, object]] = []
            for period_id in periods_map.ids:
                engine_prod = engine_production_qty.get(period_id)
                alx_prod = alx_iter_production.get(period_id)
                if engine_prod is None or alx_prod is None:
                    raise ValueError(
                        f"迭代 {iteration} 期间 {periods_map.label(period_id)} 缺产量对账数据"
                        f"（引擎={engine_prod}，ALX={alx_prod}）"
                    )
                storage_diff = max(
                    (
                        abs(engine_ending[key] - alx_ending[key])
                        for key in alx_ending
                        if key[1] == period_id and key in engine_ending
                    ),
                    default=0.0,
                )
                demand_diff = max(
                    (
                        abs(engine_delivered[key] - alx_demand[key])
                        for key in alx_demand
                        if key[1] == period_id and key in engine_delivered
                    ),
                    default=0.0,
                )
                per_period.append(
                    {
                        "period": periods_map.label(period_id),
                        "engine_production_qty": engine_prod,
                        "alx_production_qty": alx_prod,
                        "production_abs_diff": abs(engine_prod - alx_prod),
                        "storage_ending_max_abs_diff": storage_diff,
                        "demand_max_abs_diff": demand_diff,
                    }
                )
            for row in per_period:
                for field in (
                    "production_abs_diff",
                    "storage_ending_max_abs_diff",
                    "demand_max_abs_diff",
                ):
                    if float(row[field]) > TOLERANCE:
                        raise ValueError(
                            f"迭代 {iteration} 期间 {row['period']} 逐期对账未通过："
                            f"{field}={row[field]} > {TOLERANCE}"
                        )
            for name, stats in (
                ("库存期末量（CT5）", storage_ending_stats),
                ("产量（CT6）", production_stats),
                ("送达量（CT10）", demand_stats),
                ("车道流量（CT1）", flow_qty_stats),
            ):
                if float(stats["max_abs_diff"]) > TOLERANCE:
                    raise ValueError(
                        f"迭代 {iteration} {name} 对账未通过：max_abs_diff={stats['max_abs_diff']}"
                    )
            period_reconciliation = {
                "checked": True,
                "periods": len(per_period),
                "tolerance": TOLERANCE,
                "all_periods_passed": True,
                "per_period": per_period,
            }

        return {
            "engine_profit": engine_profit,
            "alx_objective": alx_objective_value,
            "profit_gap": profit_gap,
            "cost_vs_alx": {
                "transport": {"engine": engine_transport, "alx": alx_transport},
                "production": {"engine": engine_production, "alx": alx_production_cost},
                "other": {"engine": engine_other, "alx": alx_other_cost},
                "carrying": {"engine": engine_carrying, "alx": alx_carrying_cost},
                "revenue": {"engine": engine_revenue, "alx": alx_revenue},
            },
            "profit_gap_decomposition": {
                "components": component_gaps,
                "unexplained_residual": residual,
            },
            "carrying_recalc_on_engine_inventory": {
                "engine_single_rate": engine_carrying,
                "ending_x_alx_period_rate": carrying_recalc_ending,
                "average_x_alx_period_rate": carrying_recalc_average,
                "alx_reported": alx_carrying_cost,
            },
            "storage_vs_ct5": {
                "ending_qty": storage_ending_stats,
                "beginning_qty": _diff_stats(engine_beginning, alx_initial),
                "in_flow": _diff_stats(engine_in, alx_in),
                "out_flow": _diff_stats(engine_out, alx_out),
            },
            "production_vs_ct6": production_stats,
            "demand_vs_ct10": demand_stats,
            "flow_qty_vs_ct1": flow_qty_stats,
            "flow_cost_vs_ct1": flow_cost_stats,
            "period_reconciliation": period_reconciliation,
            "assets_constraints": tables["assets_constraints"].to_dict("records"),
        }

    def open_dcs_by_period(tables: dict[str, pd.DataFrame]) -> dict[str, list[str]]:
        mapping: dict[str, list[str]] = {}
        for row in tables["site_state"].to_dict("records"):
            site = _text(row["site_id"])
            if site in consider_dcs and _text(row["new_state"]) == "Open":
                mapping.setdefault(_text(row["period"]), []).append(site)
        return {period: sorted(sites) for period, sites in sorted(mapping.items())}

    # ---- 阶段 A：Top-K 解池 ----
    pool_config = replace(base_config, solution_pool_size=POOL_SIZE)
    pool_result = run_no_plan(model_input, pool_config)
    pool_candidates: list[dict[str, object]] = []
    for candidate in pool_result.solution_pool:
        kept = sorted(
            {
                site
                for sites in open_dcs_by_period(candidate.tables).values()
                for site in sites
            }
        )
        matched = next(
            (
                iteration
                for iteration, closed in alx_closed.items()
                if set(consider_dcs) - closed == set(kept)
            ),
            None,
        )
        pool_candidates.append(
            {
                "iteration": candidate.iteration,
                "status": candidate.status,
                "mip_gap": candidate.mip_gap,
                "engine_objective_total": candidate.objective_total,
                "kept_dcs": kept,
                "open_dcs_by_period": open_dcs_by_period(candidate.tables),
                "matched_alx_iteration": matched,
                **compare_with_alx(
                    candidate.tables,
                    candidate.cost_breakdown,
                    candidate.objective_total,
                    matched,
                ),
            }
        )

    # ---- 阶段 B：按 ALX 各迭代选址固定复算 ----
    fixed_runs: list[dict[str, object]] = []
    for iteration in sorted(alx_objective):
        closed = alx_closed.get(iteration, set())
        kept = sorted(set(consider_dcs) - closed)
        facilities = tuple(
            replace(
                facility,
                inclusion_type=(
                    EXCLUDE_FACILITY
                    if facility.site_id in closed
                    else INCLUDE_FACILITY
                    if facility.site_id in kept
                    else facility.inclusion_type
                ),
            )
            for facility in base_facilities
        )
        fixed_input = replace(model_input, facilities=facilities)
        fixed_result = run_no_plan(fixed_input, base_config)
        fixed_runs.append(
            {
                "alx_iteration": iteration,
                "alx_closed_dcs": sorted(closed),
                "forced_open_dcs": kept,
                "status": fixed_result.status,
                "solver": fixed_result.solver,
                "mip_gap": fixed_result.mip_gap,
                "elapsed_seconds": fixed_result.elapsed_seconds,
                "engine_objective_total": fixed_result.objective_total,
                "open_dcs_by_period": open_dcs_by_period(fixed_result.tables),
                "cost_breakdown": dict(fixed_result.cost_breakdown),
                "warnings": list(fixed_result.warnings),
                **compare_with_alx(
                    fixed_result.tables,
                    fixed_result.cost_breakdown,
                    fixed_result.objective_total,
                    iteration,
                ),
            }
        )

    demand_vs_ct10 = {
        "input_vs_satisfied": _diff_stats(demand_input, alx_demand),
        "input_vs_demand_min": _diff_stats(demand_input, alx_demand_min),
        "input_vs_demand_max": _diff_stats(demand_input, alx_demand_max),
        "total_input": float(sum(demand_input.values())),
        "total_ct10_satisfied": float(sum(alx_demand.values())),
    }

    reconciled_runs = [
        {"scope": "阶段B", "iteration": item["alx_iteration"], **item["period_reconciliation"]}
        for item in fixed_runs
    ] + [
        {
            "scope": "阶段A",
            "iteration": item["matched_alx_iteration"],
            **item["period_reconciliation"],
        }
        for item in pool_candidates
        if item["matched_alx_iteration"] is not None
    ]
    reconciliation_summary = {
        "periods": len(periods),
        "tolerance": TOLERANCE,
        "checked_runs": len(reconciled_runs),
        "all_periods_passed": all(bool(item["all_periods_passed"]) for item in reconciled_runs),
        "runs": [
            {
                "scope": item["scope"],
                "iteration": item["iteration"],
                "periods": item["periods"],
                "all_periods_passed": item["all_periods_passed"],
            }
            for item in reconciled_runs
        ],
    }

    report = {
        "engine_entry": (
            "engine/no/kernel.py::run_no_plan(model_input, config)；"
            "阶段 A solution_pool_size=3，阶段 B solution_pool_size=1（按 ALX 选址固定）"
        ),
        "pool_run": {
            "status": pool_result.status,
            "solver": pool_result.solver,
            "is_mip": pool_result.is_mip,
            "mip_gap": pool_result.mip_gap,
            "elapsed_seconds": pool_result.elapsed_seconds,
            "modules": list(pool_result.modules),
            "input_fingerprint": pool_result.input_fingerprint,
            "config_fingerprint": pool_result.config_fingerprint,
            "output_fingerprint": pool_result.output_fingerprint,
            "objective_total": pool_result.objective_total,
            "objective_check_delta": pool_result.objective_check_delta,
            "kpi_publishable": pool_result.kpi_publishable,
            "kpi_gate_reason": pool_result.kpi_gate_reason,
            "warnings": list(pool_result.warnings),
            "assumptions": list(pool_result.assumptions),
        },
        "input": {
            "periods": len(periods),
            "nodes": len(nodes),
            "arcs": len(arcs),
            "skus": 1,
            "demands": len(demands),
            "inventories": len(inventories),
            "facilities": len(base_facilities),
            "assets_constraints": len(assets_constraints),
            "arcs_by_class": {
                "factory_to_dc": sum(1 for arc in arcs if arc.origin == factory),
                "dc_to_warehouse": sum(
                    1 for arc in arcs if arc.origin in consider_dcs and arc.dest in warehouses
                ),
                "warehouse_to_customer": sum(1 for arc in arcs if arc.origin in warehouses),
            },
            "observed_wh_to_customer_arcs": sum(1 for arc in arcs if arc.origin in warehouses),
            "potential_wh_to_customer_arcs": len(warehouses) * len(customers),
        },
        "rate_verification": {
            "path_rates": {f"{key[0]} -> {key[1]}": value for key, value in path_rates.items()},
            "ct1_per_item_max_abs_diff": max(arc_rate_gap, default=0.0),
            "arc_distance_conflicts": sorted(set(arc_distance_conflicts)),
        },
        "capacity_derivation": {
            "alx_max_throughput": max_throughput,
            "alx_min_throughput": min_throughput,
            "hours_per_shift_month": HOURS_PER_SHIFT_MONTH,
            "base_shifts": BASE_SHIFTS,
            "rate_units_per_hour": rate_units_per_hour,
            "implied_cap_units_per_period": BASE_SHIFTS * HOURS_PER_SHIFT_MONTH * rate_units_per_hour,
            "processing_cost_cny_per_unit": production_cost,
            "product_cost": product_cost,
            "selling_price": selling_price,
        },
        "holding_rate_derivation": {
            "avg_days_per_period": AVG_DAYS_PER_PERIOD,
            "carrying_daily": carrying_daily,
            "engine_rate_per_unit_period": {
                site: carrying_daily[site_group(site)] * AVG_DAYS_PER_PERIOD * CUBIC_METER_PER_WHEEL
                for site in holding_sites
            },
        },
        "demand_cross_check": demand_vs_ct10,
        "alx_objectives": alx_objective,
        "alx_closed_dcs": {
            str(iteration): sorted(sites) for iteration, sites in alx_closed.items()
        },
        "phase_a_pool": pool_candidates,
        "phase_b_fixed": fixed_runs,
        "period_reconciliation_summary": reconciliation_summary,
        "period_days": {index_to_label[index]: days for index, days in period_days.items()},
    }

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / "alx-master-planning-engine.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=float), encoding="utf-8"
    )

    def fmt(value: object, spec: str = ",.6f") -> str:
        return "—" if value is None else format(float(value), spec)

    lines: list[str] = [
        "# ALX `NO_Master_Planning` 实调 `run_no_plan()` 对账",
        "",
        f"- 引擎入口：`{report['engine_entry']}`",
        f"- 阶段 A 求解状态：`{pool_result.status}`，求解器 `{pool_result.solver}`，"
        f"MIP Gap `{pool_result.mip_gap}`，耗时 `{pool_result.elapsed_seconds:.2f}s`",
        f"- 启用模块：`{', '.join(pool_result.modules)}`",
        f"- 输入指纹：`{pool_result.input_fingerprint}`；配置指纹：`{pool_result.config_fingerprint}`",
        f"- 目标自洽差（成本分解 − 求解器目标）：`{pool_result.objective_check_delta:.3e}`",
        f"- KPI 门禁：`{pool_result.kpi_publishable}`"
        + (f"（{pool_result.kpi_gate_reason}）" if pool_result.kpi_gate_reason else ""),
        f"- 阶段 A 告警：`{json.dumps(list(pool_result.warnings), ensure_ascii=False)}`"
        "（2.4-j 起「未证明最优」判定带 1e-9 容差，Gurobi 在 Gap=0 下的 ~1e-15 浮点噪声不再误报）",
        "",
        "## 1. 装载规模与口径验证",
        "",
        f"- 输入规模：`{json.dumps(report['input'], ensure_ascii=False, default=float)}`",
        f"- Paths 费率：`{json.dumps(report['rate_verification']['path_rates'], ensure_ascii=False)}`",
        f"- CT1「Transportation Cost, per item」与「费率 × 距离 × 0.007」最大差："
        f"`{report['rate_verification']['ct1_per_item_max_abs_diff']:.3e}`",
        f"- 同一弧跨迭代距离冲突：`{report['rate_verification']['arc_distance_conflicts']}`",
        f"- 产能推导：`{json.dumps(report['capacity_derivation'], ensure_ascii=False, default=float)}`",
        f"- 持货费率推导：`{json.dumps(report['holding_rate_derivation'], ensure_ascii=False, default=float)}`",
        "",
        "## 2. 需求交叉核对（输入聚合 vs CT10 迭代 1）",
        "",
        f"`{json.dumps(demand_vs_ct10, ensure_ascii=False, default=float)}`",
        "",
        "## 3. 阶段 A：Top-3 解池（`solution_pool_size=3`）",
        "",
        f"- ALX 目标值：`{json.dumps(alx_objective, ensure_ascii=False, default=float)}`",
        f"- ALX 各迭代关闭的 DC：`{json.dumps(report['alx_closed_dcs'], ensure_ascii=False)}`",
        "",
        "| 引擎候选 | 状态 | MIP Gap | 引擎利润 | 保留 DC | 配对 ALX 迭代 | ALX 目标 | 利润差 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in pool_candidates:
        lines.append(
            f"| {item['iteration']} | {item['status']} | {item['mip_gap']:.3e} | "
            f"{fmt(item['engine_profit'])} | {', '.join(item['kept_dcs']) or '—'} | "
            f"{item['matched_alx_iteration'] or '—'} | {fmt(item['alx_objective'])} | "
            f"{fmt(item['profit_gap'])} |"
        )
    lines += ["", "候选 2/3 的逐期开仓结构（与 ALX 迭代 2/3 的「单 DC」结构不同）：", ""]
    for item in pool_candidates[1:]:
        lines.append(
            f"- 候选 {item['iteration']}：`{json.dumps(item['open_dcs_by_period'], ensure_ascii=False)}`"
        )
    lines += [
        "",
        "## 4. 阶段 B：按 ALX 各迭代选址固定复算（`solution_pool_size=1`）",
        "",
        "| ALX 迭代 | 关闭 DC | 引擎利润 | ALX 目标 | 利润差 | 未解释残差 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in fixed_runs:
        lines.append(
            f"| {item['alx_iteration']} | {', '.join(item['alx_closed_dcs'])} | "
            f"{fmt(item['engine_profit'])} | {fmt(item['alx_objective'])} | "
            f"{fmt(item['profit_gap'])} | "
            f"{fmt(item['profit_gap_decomposition']['unexplained_residual'], '.3e')} |"
        )
    lines += ["", "### 逐迭代明细", ""]
    for item in fixed_runs:
        lines += [
            f"#### ALX 迭代 {item['alx_iteration']}（强制开启 {', '.join(item['forced_open_dcs'])}）",
            "",
            f"- 求解：`{item['status']}` / `{item['solver']}` / Gap `{item['mip_gap']}` / "
            f"耗时 `{item['elapsed_seconds']:.2f}s`",
            f"- 成本分项：`{json.dumps(item['cost_vs_alx'], ensure_ascii=False, default=float)}`",
            f"- 利润差分解：`{json.dumps(item['profit_gap_decomposition'], ensure_ascii=False, default=float)}`",
            f"- 持货口径重算：`{json.dumps(item['carrying_recalc_on_engine_inventory'], ensure_ascii=False, default=float)}`",
            f"- 期末库存 ↔ CT5 Storage：`{json.dumps(item['storage_vs_ct5']['ending_qty'], ensure_ascii=False, default=float)}`",
            f"- 期初库存 ↔ CT5 Initial Storage：`{json.dumps(item['storage_vs_ct5']['beginning_qty'], ensure_ascii=False, default=float)}`",
            f"- 流入 ↔ CT5 In Flow：`{json.dumps(item['storage_vs_ct5']['in_flow'], ensure_ascii=False, default=float)}`",
            f"- 流出 ↔ CT5 Out Flow：`{json.dumps(item['storage_vs_ct5']['out_flow'], ensure_ascii=False, default=float)}`",
            f"- 产量 ↔ CT6 Amount：`{json.dumps(item['production_vs_ct6'], ensure_ascii=False, default=float)}`",
            f"- 送达量 ↔ CT10 Satisfied：`{json.dumps(item['demand_vs_ct10'], ensure_ascii=False, default=float)}`",
            f"- 车道流量 ↔ CT1 Flow：`{json.dumps(item['flow_qty_vs_ct1'], ensure_ascii=False, default=float)}`",
            f"- 车道运输成本 ↔ CT1：`{json.dumps(item['flow_cost_vs_ct1'], ensure_ascii=False, default=float)}`",
            "- 资产约束（DCs 开启数，按期）：`"
            + json.dumps(
                {row["period"]: row["open_count"] for row in item["assets_constraints"]},
                ensure_ascii=False,
                default=float,
            )
            + f"`；全部满足：{all(row['satisfied'] for row in item['assets_constraints'])}",
            "",
        ]
    lines += [
        "",
        "### 12 期逐期对账（fail-closed）",
        "",
        f"- 统一期间映射：按唯一期间 ID（{len(periods)} 期），同时兼容 `P1..P{len(periods)}` 与 "
        f"`Month 01..Month {len(periods):02d}` 标签；构造期校验重复 / 冲突，解析期对未知标签报错，"
        "各表校验缺期与重复键。",
        f"- 逐期对账阈值：`{TOLERANCE}`；已校验运行数：`{reconciliation_summary['checked_runs']}`；"
        f"全部通过：`{reconciliation_summary['all_periods_passed']}`",
        "",
        "| 范围 | ALX 迭代 | 期数 | 全部通过 |",
        "| --- | --- | --- | --- |",
        *[
            f"| {item['scope']} | {item['iteration']} | {item['periods']} | "
            f"{'是' if item['all_periods_passed'] else '否'} |"
            for item in reconciliation_summary["runs"]
        ],
        "",
    ]
    for item in fixed_runs:
        reconciliation = item["period_reconciliation"]
        if not reconciliation.get("checked"):
            continue
        lines += [
            f"#### 阶段 B · ALX 迭代 {item['alx_iteration']} 逐期明细",
            "",
            "| 期间 | 引擎产量 | ALX 产量 | 产量差 | 期末库存最大差 | 送达量最大差 |",
            "| --- | --- | --- | --- | --- | --- |",
            *[
                f"| {row['period']} | {fmt(row['engine_production_qty'])} | "
                f"{fmt(row['alx_production_qty'])} | {fmt(row['production_abs_diff'], '.3e')} | "
                f"{fmt(row['storage_ending_max_abs_diff'], '.3e')} | "
                f"{fmt(row['demand_max_abs_diff'], '.3e')} |"
                for row in reconciliation["per_period"]
            ],
            "",
        ]
    lines += [
        "## 5. 引擎披露",
        "",
        *[f"- 阶段 A warning：{item}" for item in pool_result.warnings],
        *[f"- 阶段 A assumption：{item}" for item in pool_result.assumptions],
        "",
        "## 6. 口径差与边界（如实披露）",
        "",
        "1. 弧集合只含 ALX 观测到的 131 条弧；未观测的 490 条 WH→Customer 弧未建模"
        "（ALX 距离为道路里程，观测值与球面距离之比 1.07–2.62，无法由经纬度复原）。",
        "2. 持货口径：引擎按**期末库存 × 单一费率（平均天数）**；ALX 按**平均库存 × 逐期天数费率**。"
        "「持货口径重算」给出两种口径在同一库存轨迹上的金额，用于隔离口径差。",
        "3. 引擎 `objective_total = 总成本 − 收入 = −利润`，与 ALX `Objective` 符号相反；"
        "本报告一律以「引擎利润 = −objective_total」与 ALX 目标值比较。",
        "4. 产能按 `Max Throughput` 反推工时口径（1 班 × 160 小时/月 × 20 件/小时），"
        "ALX 未给工时参数；`Min Throughput = 0`，无增开班次/加班/委外。",
        "5. ALX 的「迭代 1–3」在选址结构上是**三套全期单 DC 网络**（Orleans / Auxerre / Limoges），"
        "而引擎 Top-3 解池的「严格次优」解允许**跨期换仓**（候选 2 在 P11、候选 3 在 P12 改用 DC Auxerre，"
        "其余 11 期仍为 DC Orleans；每期开仓数恒为 1，资产约束上限 2 未被用满），"
        "因此阶段 A 的候选 2/3 与 ALX 迭代 2/3 结构不同；阶段 B 用固定选址复算做同结构对照。",
        "",
    ]
    (EVIDENCE_DIR / "alx-master-planning-engine.md").write_text("\n".join(lines), encoding="utf-8")
    print(
        "12 期逐期对账："
        f"{reconciliation_summary['periods']} 期 / 阈值 {TOLERANCE} / "
        f"已校验 {reconciliation_summary['checked_runs']} 次运行 / "
        f"全部通过={reconciliation_summary['all_periods_passed']}"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=float))


if __name__ == "__main__":
    main()
