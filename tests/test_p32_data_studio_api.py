"""P3.2 Slice A + B 后端验收：tables-summary 汇总接口与 reference_items 增量字段。

覆盖范围：
- Slice A：``GET /api/projects/{pid}/scenarios/{sid}/tables-summary`` 的形状、16 张库表、
  已登记待入库实体、拓扑特征与 ``locally_edited`` 标记；
- Slice B：表预览接口在保留 ``reference_options`` 不变的前提下增量返回 ``reference_items``；
- ``engine/topology.py`` 纯分销 / 制造工程判定与统一工作制口径；
- 零 DDL：不新增库表列，既有 16 张表读写与预览形状保持兼容。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine import schema_registry as registry
from engine.storage.repository import (
    SCENARIO_TABLE_CSV_FILES,
    VALID_SCENARIO_TABLES,
    load_bundle_from_db,
    sync_case_to_db,
)
from engine.topology import describe_topology
from web.api.config import AppConfig
from web.api.main import create_app
from web.api.routers.projects import _build_reference_items

ROOT_DIR = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT_DIR / "cases"
CASE_ID = "sandbox_24w"


@pytest.fixture()
def studio_client(tmp_path: Path):
    case_copy = tmp_path / CASE_ID
    shutil.copytree(CASES_DIR / "examples" / CASE_ID, case_copy)
    db_path = tmp_path / "project.sqlite"
    sync_case_to_db(case_copy, db_path)
    cfg = AppConfig(
        root_dir=tmp_path,
        project_db=db_path,
        cases_dir=tmp_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist_missing",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        scenarios = client.get(f"/api/projects/{CASE_ID}/scenarios").json()["scenarios"]
        scenario_id = scenarios[0]["scenario_id"]
        yield client, scenario_id, db_path


def _summary(client: TestClient, scenario_id: str) -> dict[str, Any]:
    resp = client.get(f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/tables-summary")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _entry(summary: dict[str, Any], table_name: str) -> dict[str, Any]:
    return next(item for item in summary["tables"] if item["table_name"] == table_name)


# ---------------------------------------------------------------------------
# Slice A：tables-summary
# ---------------------------------------------------------------------------
def test_tables_summary_covers_16_tables_and_registered_pending_entities(studio_client) -> None:
    client, scenario_id, _ = studio_client
    summary = _summary(client, scenario_id)

    assert summary["project_id"] == CASE_ID
    assert summary["scenario_id"] == scenario_id

    names = [item["table_name"] for item in summary["tables"]]
    # 16 张库表必须全部出现且不重复
    for table_name in VALID_SCENARIO_TABLES:
        assert names.count(table_name) == 1, table_name
    # 已登记但未建库表的实体（情景参数对象等）追加在库表之后
    pending = [item for item in summary["tables"] if not item["db_editable"]]
    pending_names = {item["table_name"] for item in pending}
    # Q8-A（C1）：产线班次阶梯已建库表并可在线编辑，不再属于待入库实体
    assert "production_shift_tiers" not in pending_names
    shift_tiers = _entry(summary, "production_shift_tiers")
    assert shift_tiers["in_registry"] is True
    assert shift_tiers["db_editable"] is True
    assert shift_tiers["csv_file"] is None
    assert pending_names <= set(registry.list_table_names())
    # NO-First Phase 2 / 2.0-a：库存策略配置四表已登记字段规则但暂不纳入工坊，
    # 既不出现在库表清单，也不得被报成「已登记但未建库表」
    for name in registry.POLICY_CONFIG_TABLE_NAMES:
        assert registry.has_table(name)
        assert name not in names
    for item in pending:
        assert item["in_registry"] is True
        assert item["db_editable"] is False
        assert item["row_count"] == 0
        assert item["csv_file"] is None


def test_tables_summary_field_contract_and_registry_flags(studio_client) -> None:
    client, scenario_id, db_path = studio_client
    summary = _summary(client, scenario_id)
    bundle = load_bundle_from_db(db_path, CASE_ID, scenario_id)

    for item in summary["tables"]:
        assert set(item) == {
            "table_name",
            "row_count",
            "in_registry",
            "db_editable",
            "locally_edited",
            "csv_sync_pending",
            "csv_sync_error",
            "csv_sync_attempts",
            "csv_sync_last_attempt_at",
            "csv_file",
        }
        assert isinstance(item["row_count"], int)
        assert isinstance(item["in_registry"], bool)
        assert isinstance(item["db_editable"], bool)
        assert isinstance(item["locally_edited"], bool)
        assert isinstance(item["csv_sync_pending"], bool)
        assert isinstance(item["csv_sync_attempts"], int)
        assert item["csv_sync_error"] is None or isinstance(item["csv_sync_error"], str)
        assert item["in_registry"] == registry.has_table(item["table_name"])

    for table_name in VALID_SCENARIO_TABLES:
        item = _entry(summary, table_name)
        df = getattr(bundle, table_name)
        assert item["db_editable"] is True
        assert item["row_count"] == int(len(df))
        assert item["csv_file"] == SCENARIO_TABLE_CSV_FILES.get(table_name)
        # Slice C2：汇总按持久化状态如实返回；干净库没有待同步状态，因此为 false / None / 0
        assert item["csv_sync_pending"] is False
        assert item["csv_sync_error"] is None
        assert item["csv_sync_attempts"] == 0
        assert item["csv_sync_last_attempt_at"] is None

    # 行数与单表预览接口保持一致（抽样核对，避免口径漂移）
    for table_name in ("sites", "transport_lanes"):
        preview = client.get(
            f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/tables/{table_name}?limit=1"
        ).json()
        assert _entry(summary, table_name)["row_count"] == preview["total_rows"]


def test_tables_summary_topology_matches_bundle(studio_client) -> None:
    client, scenario_id, db_path = studio_client
    summary = _summary(client, scenario_id)
    bundle = load_bundle_from_db(db_path, CASE_ID, scenario_id)

    topology = summary["topology"]
    assert set(topology) == {
        "has_factories",
        "has_production_lines",
        "is_pure_distribution",
        "workdays_per_week",
    }
    assert topology == describe_topology(bundle)
    has_factories = any(
        str(v).strip().upper() == "FACTORY" for v in bundle.sites["site_type"].tolist()
    )
    assert topology["has_factories"] is has_factories
    assert topology["has_production_lines"] is (len(bundle.production_lines) > 0)
    # 统一工作制口径：5 天工作制
    assert topology["workdays_per_week"] == 5.0


def test_tables_summary_tracks_locally_edited_marker(studio_client) -> None:
    client, scenario_id, _ = studio_client
    assert _entry(_summary(client, scenario_id), "sites")["locally_edited"] is False

    preview = client.get(
        f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/tables/sites?limit=5000"
    ).json()
    saved = client.put(
        f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/tables/sites",
        json={"rows": preview["rows"], "dry_run": False, "write_back_csv": False},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["saved"] is True

    summary = _summary(client, scenario_id)
    assert _entry(summary, "sites")["locally_edited"] is True
    assert _entry(summary, "products")["locally_edited"] is False


def test_tables_summary_unknown_project_returns_404(studio_client) -> None:
    client, scenario_id, _ = studio_client
    resp = client.get(f"/api/projects/no_such_project/scenarios/{scenario_id}/tables-summary")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Slice B：reference_items 增量字段
# ---------------------------------------------------------------------------
def test_preview_reference_items_added_without_changing_reference_options(studio_client) -> None:
    client, scenario_id, db_path = studio_client
    resp = client.get(
        f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/tables/transport_lanes?limit=5"
    )
    assert resp.status_code == 200
    data = resp.json()

    # 向后兼容：reference_options 仍是「字段名 -> 候选编码列表」
    assert set(data["reference_options"]) >= {"origin_site_id", "dest_site_id"}
    for values in data["reference_options"].values():
        assert isinstance(values, list)
        assert all(isinstance(v, str) for v in values)

    # 增量字段：与 reference_options 同键，值为 {value,label,badge}
    assert set(data["reference_items"]) == set(data["reference_options"])
    bundle = load_bundle_from_db(db_path, CASE_ID, scenario_id)
    sites = bundle.sites.set_index("site_id")

    for field, items in data["reference_items"].items():
        assert [item["value"] for item in items] == data["reference_options"][field]
        for item in items:
            assert set(item) == {"value", "label", "badge"}
            site = sites.loc[item["value"]]
            assert item["label"] == str(site["site_name"]).strip()
            assert item["badge"] == str(site["site_type"]).strip()


def test_preview_reference_items_empty_for_non_registry_table(studio_client) -> None:
    client, scenario_id, _ = studio_client
    data = client.get(
        f"/api/projects/{CASE_ID}/scenarios/{scenario_id}/tables/bom?limit=1"
    ).json()
    assert data["table_meta"] is None
    assert data["reference_options"] == {}
    assert data["reference_items"] == {}


def test_build_reference_items_falls_back_to_code_without_name_columns() -> None:
    df = pd.DataFrame({"site_id": ["S1", "S2", "S1", None]})
    items = _build_reference_items(df, "site_id", "sites")
    assert items == [
        {"value": "S1", "label": "S1", "badge": None},
        {"value": "S2", "label": "S2", "badge": None},
    ]


def test_build_reference_items_uses_product_name_and_family() -> None:
    df = pd.DataFrame(
        {
            "sku_id": ["SKU_2", "SKU_1"],
            "sku_name": ["组件二", "组件一"],
            "product_family": ["PV", "PV"],
        }
    )
    items = _build_reference_items(df, "sku_id", "products")
    assert items == [
        {"value": "SKU_1", "label": "组件一", "badge": "PV"},
        {"value": "SKU_2", "label": "组件二", "badge": "PV"},
    ]


# ---------------------------------------------------------------------------
# 拓扑判定（合成 bundle，不依赖具体案例）
# ---------------------------------------------------------------------------
def _bundle(**frames: pd.DataFrame) -> SimpleNamespace:
    base = {
        "sites": pd.DataFrame(columns=["site_id", "site_type"]),
        "production_lines": pd.DataFrame(),
        "manufacturing_edges": pd.DataFrame(),
        "bom": pd.DataFrame(),
    }
    base.update(frames)
    return SimpleNamespace(**base)


def test_topology_pure_distribution_when_no_manufacturing_data() -> None:
    sites = pd.DataFrame({"site_id": ["DC_1", "DC_2"], "site_type": ["DC", "HUB"]})
    topology = describe_topology(_bundle(sites=sites))
    assert topology["has_factories"] is False
    assert topology["has_production_lines"] is False
    assert topology["is_pure_distribution"] is True
    assert topology["workdays_per_week"] == 5.0


@pytest.mark.parametrize(
    "frames",
    [
        {"sites": pd.DataFrame({"site_id": ["F_1"], "site_type": ["FACTORY"]})},
        {"production_lines": pd.DataFrame({"line_id": ["L1"]})},
        {"manufacturing_edges": pd.DataFrame({"origin_site_id": ["F_1"], "sku_id": ["SKU_1"]})},
        {"bom": pd.DataFrame({"parent_sku_id": ["SKU_1"], "child_sku_id": ["SKU_2"]})},
    ],
)
def test_topology_manufacturing_when_any_manufacturing_data(frames: dict[str, pd.DataFrame]) -> None:
    topology = describe_topology(_bundle(**frames))
    assert topology["is_pure_distribution"] is False


def test_topology_tolerates_missing_bundle_attributes() -> None:
    topology = describe_topology(SimpleNamespace())
    assert topology == {
        "has_factories": False,
        "has_production_lines": False,
        "is_pure_distribution": True,
        "workdays_per_week": 5.0,
    }
