"""L2 Simio 车间仿真适配器（实现 ``ShopfloorAdapter`` 协议，支持 L1/L2 热切换与交叉校核）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import pandas as pd

from engine.adapters.simio_isa95_mapper import (
    SimioIsa95Package,
    SimioRoutingMode,
    SimioRunMode,
    build_isa95_package,
    parse_isa95_outputs,
)
from engine.adapters.simio_transports import (
    SimioFileTransport,
    SimioMcpTransport,
    SimioRawResult,
    SimioTransport,
)
from engine.scenario_loader import CaseBundle


class SimioShopfloorAdapter:
    """L2 Simio 外部车间排程/仿真适配器，向上严格遵循 ``ShopfloorAdapter`` 协议。"""

    level: Literal["L0_ALX", "L1_PYTHON", "L2_EXTERNAL"] = "L2_EXTERNAL"

    def __init__(
        self,
        transport: SimioTransport | None = None,
        default_mode: SimioRunMode = "plan",
        default_routing_mode: SimioRoutingMode = "product",
        exchange_root: Path | str = "output/simio_exchange",
    ) -> None:
        self.transport: SimioTransport = transport or SimioMcpTransport()
        self.default_mode: SimioRunMode = default_mode
        self.default_routing_mode: SimioRoutingMode = default_routing_mode
        self.exchange_root = Path(exchange_root)

    def run_schedule(
        self,
        orders: pd.DataFrame,
        shopfloor_params: dict[str, Any],
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """接收规范化生产工单与车间参数，通过 Simio 执行并返回 ``(wo_feedback_df, capacity_feedback_df)``。"""
        bundle: CaseBundle | None = shopfloor_params.get("bundle")
        if bundle is None:
            raise ValueError("shopfloor_params 必须包含 'bundle' (CaseBundle)")

        merged_params = dict(shopfloor_params)
        merged_params.setdefault("mode", self.default_mode)
        merged_params.setdefault("routing_mode", self.default_routing_mode)

        package = build_isa95_package(bundle, orders, merged_params)
        active_transport: SimioTransport = merged_params.get("transport") or self.transport
        raw_result = active_transport.execute(package)
        return parse_isa95_outputs(package, raw_result.outputs, raw_result.logs, bundle, orders)

    def export_for_simio(
        self,
        bundle: CaseBundle,
        orders: pd.DataFrame,
        exchange_root: Path | str | None = None,
        run_id: str | None = None,
        mode: SimioRunMode | None = None,
        routing_mode: SimioRoutingMode | None = None,
        file_format: Literal["csv", "json"] = "csv",
        wip_snapshot: pd.DataFrame | None = None,
        factory_id: str | None = None,
    ) -> tuple[SimioIsa95Package, Path]:
        """将当前工单与主数据导出为离线 Simio ISA-95 交换目录（支持单厂切片）。"""
        params: dict[str, Any] = {
            "mode": mode or self.default_mode,
            "routing_mode": routing_mode or self.default_routing_mode,
        }
        if run_id:
            params["run_id"] = run_id
        if wip_snapshot is not None:
            params["wip_snapshot"] = wip_snapshot
        if factory_id:
            params["factory_id"] = factory_id

        package = build_isa95_package(bundle, orders, params)
        root = Path(exchange_root) if exchange_root is not None else self.exchange_root
        file_tp = SimioFileTransport(root, file_format=file_format, auto_collect_if_present=False)
        run_dir = file_tp.export_package(package)
        return package, run_dir

    def collect_simio_feedback(
        self,
        bundle: CaseBundle,
        orders: pd.DataFrame,
        run_dir: Path | str,
        mode: SimioRunMode | None = None,
        routing_mode: SimioRoutingMode | None = None,
        wip_snapshot: pd.DataFrame | None = None,
        factory_id: str | None = None,
    ) -> tuple[pd.DataFrame, pd.DataFrame, SimioRawResult]:
        """从离线 Simio 输出目录读取结果并转换为标准车间反馈表。"""
        rdir = Path(run_dir)
        file_tp = SimioFileTransport(rdir.parent)
        raw_res = file_tp.collect_outputs(rdir)
        manifest = raw_res.metadata.get("manifest") or {}

        params: dict[str, Any] = {
            "run_id": manifest.get("run_id") or rdir.name,
            "mode": mode or manifest.get("mode") or self.default_mode,
            "routing_mode": routing_mode or manifest.get("routing_mode") or self.default_routing_mode,
        }
        eff_fid = factory_id or manifest.get("factory_id")
        if eff_fid:
            params["factory_id"] = eff_fid
        if wip_snapshot is not None:
            params["wip_snapshot"] = wip_snapshot
        package = build_isa95_package(bundle, orders, params)
        wo_df, cap_df = parse_isa95_outputs(package, raw_res.outputs, raw_res.logs, bundle, orders)
        return wo_df, cap_df, raw_res


def compare_l1_l2_feedback(
    l1_wo: pd.DataFrame,
    l1_cap: pd.DataFrame,
    l2_wo: pd.DataFrame,
    l2_cap: pd.DataFrame,
) -> dict[str, Any]:
    """量化对比同一批工单下 L1 Python 与 L2 Simio 的核心车间反馈差异。"""

    def _wo_metrics(df: pd.DataFrame) -> dict[str, Any]:
        if df is None or df.empty:
            return {
                "orders": 0,
                "completed_qty": 0.0,
                "changeover_hours": 0.0,
                "avg_delay_minutes": 0.0,
                "otif_ratio": 1.0,
                "delay_reasons": {},
            }
        n = len(df)
        on_time = int((df["delay_minutes"] <= 0.0).sum())
        reasons = {str(k): int(v) for k, v in df["delay_reason_code"].value_counts().items()}
        return {
            "orders": int(n),
            "completed_qty": round(float(df["completed_qty"].sum()), 4),
            "changeover_hours": round(float(df["changeover_minutes"].sum()) / 60.0, 4),
            "avg_delay_minutes": round(float(df["delay_minutes"].mean()), 2),
            "otif_ratio": round(on_time / max(1, n), 4),
            "delay_reasons": reasons,
        }

    m1 = _wo_metrics(l1_wo)
    m2 = _wo_metrics(l2_wo)

    cap1_mean = round(float(l1_cap["effective_cap_ratio"].mean()), 4) if l1_cap is not None and not l1_cap.empty else 1.0
    cap2_mean = round(float(l2_cap["effective_cap_ratio"].mean()), 4) if l2_cap is not None and not l2_cap.empty else 1.0

    line_diffs: list[dict[str, Any]] = []
    max_cap_diff = 0.0
    if (
        l1_cap is not None
        and not l1_cap.empty
        and l2_cap is not None
        and not l2_cap.empty
    ):
        g1 = l1_cap.groupby("line_or_family_id")["effective_cap_ratio"].mean()
        g2 = l2_cap.groupby("line_or_family_id")["effective_cap_ratio"].mean()
        for lid in sorted(set(g1.index) | set(g2.index)):
            v1 = float(g1.get(lid, 1.0))
            v2 = float(g2.get(lid, 1.0))
            diff = round(v2 - v1, 4)
            max_cap_diff = max(max_cap_diff, abs(diff))
            line_diffs.append(
                {
                    "line_id": str(lid),
                    "l1_effective_cap_ratio": round(v1, 4),
                    "l2_effective_cap_ratio": round(v2, 4),
                    "delta": diff,
                }
            )

    return {
        "l1": {**m1, "avg_effective_cap_ratio": cap1_mean},
        "l2": {**m2, "avg_effective_cap_ratio": cap2_mean},
        "deltas": {
            "changeover_hours": round(m2["changeover_hours"] - m1["changeover_hours"], 4),
            "avg_delay_minutes": round(m2["avg_delay_minutes"] - m1["avg_delay_minutes"], 2),
            "otif_ratio": round(m2["otif_ratio"] - m1["otif_ratio"], 4),
            "avg_effective_cap_ratio": round(cap2_mean - cap1_mean, 4),
            "max_line_cap_ratio_diff": round(max_cap_diff, 4),
        },
        "line_diffs": line_diffs,
    }
