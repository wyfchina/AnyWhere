"""P3.2 Slice C3-3a：ALX 导出库存策略口径（取消 0.35×s、来源标注、fail-closed 阻断）。

口径依据 ``docs/p3-inventory-policy-diff-plan.md`` v4 ⑤ 与用户 2026-12-23 拍板：
Min = 再订货点、Max = 目标上限、Safety stock = 用户填的安全库存；无 ALX 等价映射即阻断。
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from engine.exporters.alx_excel import export_case_to_alx_excel
from engine.exporters.alx_inventory_policy import (
    SIDECAR_COLUMNS,
    AlxPolicyExportBlocked,
    resolve_alx_inventory_policies,
    sidecar_path_for,
)
from engine.scenario_loader import load_case_scenario

ROOT = Path(__file__).resolve().parent.parent
CASE_DIR = ROOT / "cases" / "benchmarks" / "bm_t1_single_chain"


@pytest.fixture(scope="module")
def bundle() -> Any:
    return load_case_scenario(CASE_DIR, "baseline")


def _read_inventory(path: Path) -> list[dict[str, Any]]:
    wb = openpyxl.load_workbook(path, data_only=True)
    try:
        ws = wb["Inventory"]
        headers = [c.value for c in ws[1]]
        rows: list[dict[str, Any]] = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row[0] is None:
                continue
            rows.append(dict(zip(headers, row)))
        return rows
    finally:
        wb.close()


def _read_sidecar(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _by_pair(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(str(r["Facility"]), str(r["Product"])): r for r in rows}


def _sidecar_by_pair(rows: list[dict[str, str]]) -> dict[tuple[str, str], dict[str, str]]:
    return {(r["facility_id"], r["sku_id"]): r for r in rows}


def _ext(**fields: Any) -> dict[str, Any]:
    return {"facility_id": "DC_01", "sku_id": "FG_A", **fields}


def _global_default(**fields: Any) -> dict[str, Any]:
    return {"scope": "global_default", "facility_id": "", "enabled": True, **fields}


# ---------------------------------------------------------------- 取消 0.35 × s


def test_export_without_config_drops_035_factor(bundle: Any, tmp_path: Path) -> None:
    """常规（非严格）导出不再写 0.35 × s；基础行 Min/Max 取基础行 s/S。"""
    out = tmp_path / "loose.xlsx"
    export_case_to_alx_excel(bundle, out)
    rows = _by_pair(_read_inventory(out))

    assert len(rows) == 3
    dc = rows[("DC_01", "FG_A")]
    assert dc["Policy Type"] == "InventoryPolicyMinMaxSafetyStock"
    assert float(dc["Col 2"]) == 320.0  # Max = 目标上限
    assert float(dc["Col 4"]) == 120.0  # Min = 再订货点
    assert float(dc["Col 6"]) == 0.0  # Safety stock = 用户填的安全库存（旧口径为 42.0）
    assert float(dc["Initial Stock, units"]) == 220.0

    plt = rows[("PLT_01", "RM_01")]
    assert float(plt["Col 2"]) == 600.0
    assert float(plt["Col 4"]) == 200.0
    assert float(plt["Col 6"]) == 0.0  # 旧口径为 70.0
    assert float(plt["Initial Stock, units"]) == 400.0

    # 工厂 × 成品无基础行：沿用按需补货（等价性未核对，见来源标注）
    od = rows[("PLT_01", "FG_A")]
    assert od["Policy Type"] == "InventoryPolicyOnDemand"
    assert float(od["Initial Stock, units"]) == 0.0


def test_strict_export_keeps_benchmark_shape(bundle: Any, tmp_path: Path) -> None:
    """严格对标模式数值不变（Safety stock 本来就是 0.0，Minimum Split Ratio 仍 0.99）。"""
    out = tmp_path / "strict.xlsx"
    export_case_to_alx_excel(bundle, out, benchmark_strict=True)
    rows = _read_inventory(out)
    assert len(rows) == 3
    for row in rows:
        assert abs(float(row["Minimum Split Ratio"]) - 0.99) < 1e-6
        if row["Policy Type"] == "InventoryPolicyMinMaxSafetyStock":
            assert float(row["Col 6"]) == 0.0


# ---------------------------------------------------------------- 来源标注


def test_sidecar_written_next_to_workbook(bundle: Any, tmp_path: Path) -> None:
    """来源标注随工作簿旁路输出，不改动 ALX 工作簿结构。"""
    out = tmp_path / "case.xlsx"
    export_case_to_alx_excel(bundle, out)
    src_path = sidecar_path_for(out)
    assert src_path == tmp_path / "case_policy_sources.csv"
    assert src_path.is_file()

    rows = _read_sidecar(src_path)
    assert len(rows) == 3
    assert tuple(rows[0].keys()) == SIDECAR_COLUMNS

    by_pair = _sidecar_by_pair(rows)
    dc = by_pair[("DC_01", "FG_A")]
    assert dc["min_level"] == "base_row"
    assert dc["min_source"] == "migrated"
    assert dc["max_level"] == "base_row"
    assert dc["safety_stock_value"] == "0.0"
    assert dc["safety_stock_level"] == "base_row"
    assert dc["safety_stock_source"] == "migrated_unconfirmed"
    assert dc["min_stock_floor_source"] == "not_configured"
    assert dc["has_base_row"] == "True"
    assert dc["active"] == "True"

    od = by_pair[("PLT_01", "FG_A")]
    assert od["alx_policy_type"] == "InventoryPolicyOnDemand"
    assert od["active"] == "False"
    assert "等价性未核对" in od["notes"]

    # 工作簿本身不加列、不加表
    wb = openpyxl.load_workbook(out, data_only=True)
    try:
        assert len(wb["Inventory"][1]) == 20
        assert "policy_sources" not in wb.sheetnames
    finally:
        wb.close()


def test_user_entered_values_win_and_are_labelled(bundle: Any, tmp_path: Path) -> None:
    """独立配置覆盖基础行：Min=用户再订货点、Safety stock=用户安全库存、Max 沿用基础行。"""
    out = tmp_path / "ext.xlsx"
    export_case_to_alx_excel(
        bundle,
        out,
        policy_config={
            "extensions": [
                _ext(
                    policy_type="ss",
                    reorder_point=150.0,
                    reorder_point_source="user_entered",
                    safety_stock=50.0,
                    safety_stock_source="user_entered",
                )
            ]
        },
    )
    dc = _by_pair(_read_inventory(out))[("DC_01", "FG_A")]
    assert float(dc["Col 4"]) == 150.0
    assert float(dc["Col 2"]) == 320.0
    assert float(dc["Col 6"]) == 50.0

    side = _sidecar_by_pair(_read_sidecar(sidecar_path_for(out)))[("DC_01", "FG_A")]
    assert side["min_level"] == "independent"
    assert side["min_source"] == "user_entered"
    assert side["max_level"] == "base_row"
    assert side["safety_stock_level"] == "independent"
    assert side["safety_stock_source"] == "user_entered"


def test_floor_and_order_qty_are_annotated_not_exported(bundle: Any, tmp_path: Path) -> None:
    """保底与独立批量在 ALX 侧无等价映射：只标注，不静默填 0、不加列。"""
    out = tmp_path / "floor.xlsx"
    export_case_to_alx_excel(
        bundle,
        out,
        policy_config={
            "extensions": [_ext(order_qty=30.0, order_qty_source="user_entered")],
            "floors": [
                {
                    "facility_id": "DC_01",
                    "sku_id": "FG_A",
                    "min_stock_floor": 50.0,
                    "source": "user_entered",
                }
            ],
        },
    )
    rows = _read_inventory(out)
    assert len(rows[0]) == 20  # 未新增列
    side = _sidecar_by_pair(_read_sidecar(sidecar_path_for(out)))[("DC_01", "FG_A")]
    assert side["min_stock_floor"] == "50.0"
    assert side["min_stock_floor_source"] == "user_entered"
    assert "无等价映射" in side["notes"]
    assert "独立批量仅 (R,Q) 适用" in side["notes"]


# ---------------------------------------------------------------- fail-closed 阻断


@pytest.mark.parametrize("policy_type", ["rq", "dos"])
def test_unmapped_policy_type_blocks_export(bundle: Any, tmp_path: Path, policy_type: str) -> None:
    """(R,Q) / DOS 无 ALX 等价映射：阻断导出并列出受影响组合，且不写任何文件。"""
    out = tmp_path / f"blocked_{policy_type}.xlsx"
    with pytest.raises(AlxPolicyExportBlocked) as exc:
        export_case_to_alx_excel(bundle, out, policy_config={"extensions": [_ext(policy_type=policy_type)]})

    blockers = exc.value.blockers
    assert [(b["facility_id"], b["sku_id"]) for b in blockers] == [("DC_01", "FG_A")]
    assert policy_type in blockers[0]["reason"]
    assert not out.exists()
    assert not sidecar_path_for(out).exists()


def test_explicit_periodic_review_blocks_export(bundle: Any, tmp_path: Path) -> None:
    """显式周期检查的 ALX 列语义未实跑核对：阻断，不静默写成连续检查。"""
    out = tmp_path / "blocked_periodic.xlsx"
    with pytest.raises(AlxPolicyExportBlocked) as exc:
        export_case_to_alx_excel(
            bundle,
            out,
            policy_config={"extensions": [_ext(review_mode="periodic", review_period_days=7)]},
        )
    assert "周期检查" in exc.value.blockers[0]["reason"]
    assert not out.exists()


def test_active_pair_without_sS_blocks_export(bundle: Any, tmp_path: Path) -> None:
    """默认值激活了无基础行组合但没给 s/S：阻断并列出这些组合（基础行组合不受影响）。"""
    out = tmp_path / "blocked_nos.xlsx"
    with pytest.raises(AlxPolicyExportBlocked) as exc:
        export_case_to_alx_excel(bundle, out, policy_config={"assignments": [_global_default(policy_type="ss")]})

    pairs = sorted((b["facility_id"], b["sku_id"]) for b in exc.value.blockers)
    assert pairs == [("DC_01", "RM_01"), ("PLT_01", "FG_A")]
    assert "缺少再订货点或目标上限" in exc.value.blockers[0]["reason"]
    assert not out.exists()


def test_blocked_export_lists_every_affected_pair(bundle: Any, tmp_path: Path) -> None:
    """多个受影响组合全部列出，不只报第一个。"""
    out = tmp_path / "blocked_many.xlsx"
    with pytest.raises(AlxPolicyExportBlocked) as exc:
        export_case_to_alx_excel(
            bundle,
            out,
            policy_config={
                "extensions": [
                    {"facility_id": "DC_01", "sku_id": "FG_A", "policy_type": "rq"},
                    {"facility_id": "PLT_01", "sku_id": "RM_01", "policy_type": "dos"},
                ]
            },
        )
    assert len(exc.value.blockers) == 2


# ---------------------------------------------------------------- 组合枚举与默认值


def test_resolution_covers_tracked_sites_times_all_skus(bundle: Any) -> None:
    """解析口径与引擎一致：DC + 工厂 × 全部 SKU，基础行标记来自既有 16 表。"""
    view = resolve_alx_inventory_policies(bundle, None)
    assert sorted(view.pairs) == [
        ("DC_01", "FG_A"),
        ("DC_01", "RM_01"),
        ("PLT_01", "FG_A"),
        ("PLT_01", "RM_01"),
    ]
    assert view.pairs[("DC_01", "FG_A")].has_base_row is True
    assert view.pairs[("DC_01", "RM_01")].has_base_row is False
    assert view.pairs[("DC_01", "RM_01")].active is False
    assert view.blocked is False


def test_global_default_activates_uncovered_pairs(bundle: Any, tmp_path: Path) -> None:
    """显式启用的全局默认会激活无基础行组合：导出新增策略行（不再按需补货）。"""
    out = tmp_path / "default.xlsx"
    export_case_to_alx_excel(
        bundle,
        out,
        policy_config={
            "assignments": [
                _global_default(
                    policy_type="ss",
                    reorder_point=100.0,
                    order_up_to_S=200.0,
                    source="user_entered",
                )
            ]
        },
    )
    rows = _by_pair(_read_inventory(out))
    assert len(rows) == 4
    for key in (("DC_01", "FG_A"), ("DC_01", "RM_01"), ("PLT_01", "FG_A"), ("PLT_01", "RM_01")):
        row = rows[key]
        assert row["Policy Type"] == "InventoryPolicyMinMaxSafetyStock"
        assert float(row["Col 4"]) == 100.0
        assert float(row["Col 2"]) == 200.0

    side = _sidecar_by_pair(_read_sidecar(sidecar_path_for(out)))[("DC_01", "RM_01")]
    assert side["min_level"] == "global_default"
    assert side["min_source"] == "user_entered"
    assert side["active"] == "True"


def test_disabled_default_changes_nothing(bundle: Any, tmp_path: Path) -> None:
    """默认值默认关闭：未启用的全局默认不参与解析，导出与无配置一致。"""
    out = tmp_path / "disabled.xlsx"
    export_case_to_alx_excel(
        bundle,
        out,
        policy_config={
            "assignments": [
                {
                    "scope": "global_default",
                    "facility_id": "",
                    "enabled": False,
                    "policy_type": "ss",
                    "reorder_point": 100.0,
                    "order_up_to_S": 200.0,
                }
            ]
        },
    )
    rows = _by_pair(_read_inventory(out))
    assert len(rows) == 3
    assert rows[("PLT_01", "FG_A")]["Policy Type"] == "InventoryPolicyOnDemand"
    assert float(rows[("DC_01", "FG_A")]["Col 4"]) == 120.0
