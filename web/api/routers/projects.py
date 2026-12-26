"""工程项目、场景谱系（Base + Overlay）与主数据表路由。"""

from __future__ import annotations

import json
import math
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import yaml
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.excel_onboarding import (
    build_master_excel_template,
    commit_excel_project,
    export_bundle_to_master_excel,
    parse_and_validate_master_excel,
)
from engine.project_templates import create_project_from_template, list_project_templates
from engine.run_gate import confirm_scenario_inputs, evaluate_run_gate
from engine.scenario_loader import ScenarioOverlay
from engine.storage.models import ProjectRow, ScenarioRow, SimulationRunRow, SiteRow
from engine.storage.repository import (
    SCENARIO_TABLE_CSV_FILES,
    VALID_SCENARIO_TABLES,
    CsvResyncNotNeededError,
    delete_project_from_db,
    get_csv_sync_states,
    get_locally_edited_tables,
    get_scenario_table_schema,
    load_bundle_from_db,
    load_production_shift_tiers,
    resync_scenario_table_csv,
    sync_case_to_db,
    update_production_shift_tiers_in_db,
    update_scenario_table_in_db,
)
from engine.topology import describe_topology
from web.api.bootstrap import (
    import_case_dir_to_db,
    list_available_examples,
    load_example_project,
    sync_workspace_to_db,
)
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session

router = APIRouter(prefix="/projects", tags=["projects"])

_VALID_TABLES = set(VALID_SCENARIO_TABLES)

#: Q8-A 新增独立表：已建库表、可在线编辑，但不属于 CaseBundle / Excel 模板 / 案例 CSV
_Q8A_TABLES: tuple[str, ...] = ("production_shift_tiers",)


class LoadExampleRequest(BaseModel):
    include_demo_runs: bool = True


class CreateProjectRequest(BaseModel):
    project_id: str = Field(min_length=2, max_length=64)
    template_id: Literal["blank", "distribution_only", "single_factory_multi_dc", "multi_factory_bom"] = (
        "distribution_only"
    )
    description: str = ""
    horizon_start: str | None = None
    horizon_weeks: int = Field(default=12, ge=1, le=104)
    currency: Literal["CNY", "USD"] = "CNY"
    alx_export_currency: Literal["USD", "CNY"] = "USD"
    cny_per_usd: float = Field(default=7.2, gt=0.0, le=50.0)
    default_country: str = "China"


class UpdateTableRequest(BaseModel):
    rows: list[dict[str, Any]]
    dry_run: bool = False
    write_back_csv: bool = False


class DeriveScenarioRequest(BaseModel):
    scenario_id: str = Field(min_length=1, max_length=120)
    description: str = ""
    parent_scenario_id: str | None = None
    period_demand_multipliers: dict[str, float] = Field(default_factory=dict)
    inventory_multipliers: list[dict[str, Any]] = Field(default_factory=list)
    changeover_time_multiplier: float = Field(default=1.0, gt=0.0)
    events: list[dict[str, Any]] = Field(default_factory=list)
    path_co2_per_unit: dict[str, float] = Field(default_factory=dict)


def _clean_record(rec: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in rec.items():
        if v is None:
            out[k] = None
        elif isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            out[k] = None
        elif isinstance(v, pd.Timestamp):
            out[k] = None if pd.isna(v) else v.isoformat()
        elif hasattr(v, "item"):
            out[k] = v.item()
        else:
            out[k] = v
    return out


@router.get("")
def list_projects(session: Session = Depends(get_db_session)) -> dict[str, Any]:
    projs = session.scalars(select(ProjectRow).order_by(ProjectRow.project_id)).all()
    out: list[dict[str, Any]] = []
    for p in projs:
        scens = session.scalars(select(ScenarioRow).where(ScenarioRow.project_id == p.project_id)).all()
        runs = session.scalars(select(SimulationRunRow).where(SimulationRunRow.project_id == p.project_id)).all()
        site_cnt = 0
        if scens:
            site_cnt = len(
                session.scalars(select(SiteRow.id).where(SiteRow.scenario_pk == scens[0].id)).all()
            )
        out.append(
            {
                "project_id": p.project_id,
                "description": p.description,
                "case_dir": p.case_dir,
                "horizon_start": p.horizon_start.isoformat() if p.horizon_start else None,
                "horizon_weeks": p.horizon_weeks,
                "timezone": p.timezone,
                "currency": p.currency,
                "alx_export_currency": p.alx_export_currency,
                "cny_per_usd": p.cny_per_usd,
                "scenario_count": len(scens),
                "run_count": len(runs),
                "site_count": site_cnt,
            }
        )
    return {"projects": out}


@router.post("/sync")
def sync_projects(cfg: AppConfig = Depends(get_app_config)) -> dict[str, Any]:
    return sync_workspace_to_db(cfg)


@router.get("/templates")
def get_project_templates() -> dict[str, Any]:
    return {"templates": list_project_templates()}


@router.get("/excel-template")
def download_master_excel_template(
    template_id: Literal["blank", "distribution_only", "single_factory_multi_dc", "multi_factory_bom"] = Query(
        default="distribution_only"
    ),
    include_sample_rows: bool = Query(default=True),
) -> Response:
    data = build_master_excel_template(
        template_id=template_id,
        include_sample_rows=include_sample_rows,
        project_id="my_supply_chain",
        horizon_weeks=12,
    )
    fname = f"anylo_master_template_{template_id}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.post("/import-excel")
async def import_project_from_excel(
    file: UploadFile = File(...),
    project_id: str | None = Form(default=None),
    description: str | None = Form(default=None),
    dry_run: bool = Form(default=True),
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    fname = (file.filename or "").lower()
    if fname and not fname.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="请上传 .xlsx 格式的标准主数据工作簿")

    raw_bytes = await file.read()
    existing_ids = set(session.scalars(select(ProjectRow.project_id)).all())

    try:
        parsed = parse_and_validate_master_excel(
            raw_bytes,
            override_project_id=project_id,
            override_description=description,
            existing_project_ids=existing_ids,
            cases_dir=cfg.cases_dir,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    payload: dict[str, Any] = {
        "valid": bool(parsed["valid"]),
        "saved": False,
        "dry_run": bool(dry_run),
        "total_errors": int(parsed["total_errors"]),
        "summary": parsed["summary"],
        "sheet_reports": parsed["sheet_reports"],
        "cross_table_errors": parsed["cross_table_errors"],
        "cross_table_warnings": parsed.get("cross_table_warnings", []),
        "cross_table_issues": parsed.get("cross_table_issues", []),
        "project_id": parsed["summary"]["project_id"],
        "scenarios": [],
    }

    if dry_run:
        return payload

    if not parsed["valid"]:
        all_errs = list(parsed["cross_table_errors"])
        for rep in parsed["sheet_reports"]:
            if rep["errors"]:
                all_errs.append(f"{rep['label_zh']}({rep['table_name']}): {rep['errors'][0]}")
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Excel 主数据校验未通过，已阻止建库",
                "errors": all_errs[:10],
                "warnings": list(parsed.get("cross_table_warnings", []))[:10],
            },
        )

    case_dir = commit_excel_project(cfg.cases_dir, parsed)
    imported = import_case_dir_to_db(cfg, case_dir, include_demo_runs=False)
    payload["saved"] = True
    payload["project_id"] = imported["project_id"]
    payload["scenarios"] = imported["scenarios"]
    payload["case_dir"] = str(case_dir)
    return payload


@router.post("")
def create_project(
    req: CreateProjectRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    pid = req.project_id.strip()
    if session.get(ProjectRow, pid) is not None:
        raise HTTPException(status_code=409, detail=f"工程 ID '{pid}' 已存在于工作区")

    start_dt: datetime | None = None
    if req.horizon_start and req.horizon_start.strip():
        try:
            start_dt = datetime.fromisoformat(req.horizon_start.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"无效计划起始日期格式: {req.horizon_start}") from exc

    try:
        case_dir = create_project_from_template(
            cases_dir=cfg.cases_dir,
            project_id=pid,
            template_id=req.template_id,
            description=req.description,
            horizon_start=start_dt,
            horizon_weeks=req.horizon_weeks,
            currency=req.currency,
            alx_export_currency=req.alx_export_currency,
            cny_per_usd=req.cny_per_usd,
            default_country=req.default_country,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    imported = import_case_dir_to_db(cfg, case_dir, include_demo_runs=False)
    return {
        "project_id": imported["project_id"],
        "template_id": req.template_id,
        "case_dir": str(case_dir),
        "scenarios": imported["scenarios"],
        "runs_imported": imported["runs_imported"],
    }


@router.get("/examples")
def list_examples(cfg: AppConfig = Depends(get_app_config)) -> dict[str, Any]:
    return {"examples": list_available_examples(cfg)}


@router.post("/examples/{example_id}/load")
def load_example(
    example_id: str,
    req: LoadExampleRequest | None = None,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    include_runs = req.include_demo_runs if req is not None else True
    try:
        return load_example_project(cfg, example_id, include_demo_runs=include_runs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{project_id}")
def delete_project(
    project_id: str,
    delete_files: bool = Query(default=False),
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    proj = session.get(ProjectRow, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")
    proj_case_dir = Path(proj.case_dir) if proj.case_dir else None

    try:
        res = delete_project_from_db(cfg.project_db, project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    files_deleted = False
    if delete_files and proj_case_dir is not None:
        resolved_cases = cfg.cases_dir.resolve()
        expected_dir = (resolved_cases / project_id).resolve()
        try:
            is_direct_workspace_project = (
                proj_case_dir.resolve() == expected_dir
                and expected_dir.parent == resolved_cases
                and expected_dir.name not in {"examples", "benchmarks", "templates"}
                and expected_dir.is_dir()
            )
        except OSError:
            is_direct_workspace_project = False
        if is_direct_workspace_project:
            shutil.rmtree(expected_dir)
            files_deleted = True

    res["files_deleted"] = files_deleted
    return res


@router.get("/{project_id}/scenarios")
def list_project_scenarios(
    project_id: str,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    proj = session.get(ProjectRow, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")

    scens = session.scalars(
        select(ScenarioRow).where(ScenarioRow.project_id == project_id).order_by(ScenarioRow.id)
    ).all()
    runs = session.scalars(
        select(SimulationRunRow)
        .where(SimulationRunRow.project_id == project_id)
        .order_by(SimulationRunRow.created_at.desc())
    ).all()

    runs_by_scen: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        sjson = json.loads(r.summary_json or "{}")
        runs_by_scen.setdefault(r.scenario_id, []).append(
            {
                "run_id": r.run_id,
                "backend": r.backend,
                "scope": sjson.get("scope", "coupled"),
                "native_currency": sjson.get("native_currency", "CNY" if r.backend.startswith("L1") else "USD"),
                "status": r.status,
                "converged": r.converged,
                "capabilities": sjson.get("capabilities", []),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )

    items: list[dict[str, Any]] = []
    for sc in scens:
        items.append(
            {
                "scenario_id": sc.scenario_id,
                "scenario_name": sc.scenario_name,
                "description": sc.description,
                "parent_scenario_id": sc.parent_scenario_id,
                "period_demand_multipliers": json.loads(sc.period_demand_multipliers_json or "{}"),
                "path_co2_per_unit": json.loads(sc.path_co2_per_unit_json or "{}"),
                "runs": runs_by_scen.get(sc.scenario_id, []),
            }
        )
    return {"project_id": project_id, "scenarios": items}


@router.post("/{project_id}/scenarios/derive")
def derive_scenario(
    project_id: str,
    req: DeriveScenarioRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    proj = session.get(ProjectRow, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")

    case_dir = Path(proj.case_dir)
    if not case_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"工程本地目录不可用: {case_dir}")

    overlay = ScenarioOverlay.model_validate(
        {
            "scenario_id": req.scenario_id,
            "description": req.description,
            "period_demand_multipliers": req.period_demand_multipliers,
            "inventory_multipliers": req.inventory_multipliers,
            "changeover_time_multiplier": req.changeover_time_multiplier,
            "events": req.events,
            "path_co2_per_unit": req.path_co2_per_unit,
        }
    )

    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", req.scenario_id).strip("_").lower() or "derived_scenario"
    scen_file = case_dir / "scenarios" / f"{slug}.yaml"
    scen_file.parent.mkdir(parents=True, exist_ok=True)
    payload = overlay.model_dump(mode="json")
    if req.parent_scenario_id:
        payload["parent_scenario_id"] = req.parent_scenario_id
    scen_file.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")

    sync_case_to_db(case_dir, cfg.project_db, scenario_names=[slug])
    if req.parent_scenario_id:
        scen_row = session.scalar(
            select(ScenarioRow).where(
                ScenarioRow.project_id == project_id,
                ScenarioRow.scenario_id == req.scenario_id,
            )
        )
        if scen_row is not None:
            scen_row.parent_scenario_id = req.parent_scenario_id
            session.commit()
    return {
        "project_id": project_id,
        "scenario_id": req.scenario_id,
        "scenario_name": slug,
        "yaml_path": str(scen_file),
    }


#: 外键候选项的「业务名 / 角色」来源列（规格 §5.2）
_REFERENCE_LABEL_BADGE: dict[str, tuple[str, str]] = {
    "sites": ("site_name", "site_type"),
    "products": ("sku_name", "product_family"),
    "production_lines": ("line_name", "factory_id"),
}


def _text(value: Any) -> str:
    """把单元格值转成去空白的文本；None / NaN 视为空串。"""
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value).strip()


def _build_reference_items(ref_df: pd.DataFrame, ref_field: str, ref_table: str) -> list[dict[str, Any]]:
    """构造外键候选项 ``{value, label, badge}``（名称/角色列缺失时回退为编码本身）。"""
    label_col, badge_col = _REFERENCE_LABEL_BADGE.get(ref_table, ("", ""))
    cols = [ref_field] + [c for c in (label_col, badge_col) if c and c in ref_df.columns]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rec in ref_df[cols].to_dict("records"):
        value = _text(rec.get(ref_field))
        if not value or value in seen:
            continue
        seen.add(value)
        label = _text(rec.get(label_col)) if label_col in cols else ""
        badge = _text(rec.get(badge_col)) if badge_col in cols else ""
        items.append({"value": value, "label": label or value, "badge": badge or None})
    items.sort(key=lambda item: item["value"])
    return items[:500]


def _build_references(
    bundle: Any,
    table_name: str,
) -> tuple[dict[str, list[str]], dict[str, list[dict[str, Any]]]]:
    """按规范字段模型的外键声明构造 ``reference_options`` 与 ``reference_items``。"""
    reference_options: dict[str, list[str]] = {}
    reference_items: dict[str, list[dict[str, Any]]] = {}
    if not registry.has_table(table_name):
        return reference_options, reference_items
    for f in registry.get_table(table_name).fields:
        if not f.references:
            continue
        ref_table, _, ref_field = f.references.partition(".")
        ref_df = getattr(bundle, ref_table, None)
        if isinstance(ref_df, pd.DataFrame) and ref_field in ref_df.columns:
            values = {
                str(v).strip()
                for v in ref_df[ref_field].tolist()
                if v is not None and not (isinstance(v, float) and math.isnan(v)) and str(v).strip()
            }
            reference_options[f.name] = sorted(values)[:500]
            reference_items[f.name] = _build_reference_items(ref_df, ref_field, ref_table)
    return reference_options, reference_items


@router.get("/{project_id}/scenarios/{scenario_id}/tables-summary")
def get_scenario_tables_summary(
    project_id: str,
    scenario_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """Slice A：一次返回全部库表汇总、已登记待入库实体状态与工程拓扑特征。

    - ``tables``：先按 ``VALID_SCENARIO_TABLES`` 给出 16 张库表，再给出 Q8-A 新增独立表
      （``production_shift_tiers``：已建库表、``db_editable=true``、无案例 CSV 映射），
      最后追加已在 ``engine/schema_registry.py`` 登记但尚未建库表的实体（情景参数对象等），
      后者 ``db_editable=false``、``row_count=0``、``csv_file=null``；
      库存策略配置四表（``registry.POLICY_CONFIG_TABLE_NAMES``）已建库但暂不纳入工坊，
      因此既不出现在库表清单，也不计入待入库实体；
    - ``csv_sync_pending`` / ``csv_sync_error`` / ``csv_sync_attempts`` / ``csv_sync_last_attempt_at``：
      Slice C2 起按持久化状态如实返回（``scenario_csv_sync_states``，有行即待同步），
      跨进程与多人交接不再丢失；「库内已改、CSV 未回写」的持久化标记仍见 ``locally_edited``；
    - ``topology``：工厂/产线有无、是否纯分销与统一工作制口径（见 ``engine/topology.py``）。
    """
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    edited = set(get_locally_edited_tables(cfg.project_db, project_id, scenario_id))
    sync_states = get_csv_sync_states(cfg.project_db, project_id, scenario_id)

    def _sync_fields(name: str) -> dict[str, Any]:
        state = sync_states.get(name)
        if state is None:
            return {
                "csv_sync_pending": False,
                "csv_sync_error": None,
                "csv_sync_attempts": 0,
                "csv_sync_last_attempt_at": None,
            }
        return {
            "csv_sync_pending": True,
            "csv_sync_error": state.get("error"),
            "csv_sync_attempts": int(state.get("attempt_count") or 0),
            "csv_sync_last_attempt_at": state.get("last_attempt_at"),
        }

    tables: list[dict[str, Any]] = []
    for name in VALID_SCENARIO_TABLES:
        df = getattr(bundle, name, None)
        tables.append(
            {
                "table_name": name,
                "row_count": int(len(df)) if isinstance(df, pd.DataFrame) else 0,
                "in_registry": registry.has_table(name),
                "db_editable": True,
                "locally_edited": name in edited,
                **_sync_fields(name),
                "csv_file": SCENARIO_TABLE_CSV_FILES.get(name) or None,
            }
        )

    for name in _Q8A_TABLES:
        df = load_production_shift_tiers(cfg.project_db, project_id, scenario_id)
        tables.append(
            {
                "table_name": name,
                "row_count": int(len(df)),
                "in_registry": True,
                "db_editable": True,
                "locally_edited": False,
                "csv_sync_pending": False,
                "csv_sync_error": None,
                "csv_sync_attempts": 0,
                "csv_sync_last_attempt_at": None,
                "csv_file": None,
            }
        )

    for name in registry.list_table_names():
        if name in _VALID_TABLES or name in _Q8A_TABLES:
            continue
        if name in registry.POLICY_CONFIG_TABLE_NAMES:
            # 库存策略配置四表已在库中建表，只是尚未纳入工坊（写入接口与界面见 C3-3b）；
            # 既不计入库表清单，也不能报成「已登记但未建库表」
            continue
        if name in registry.BUSINESS_ASSUMPTION_TABLE_NAMES:
            # Phase 4 / 4.1-2 商业假设台账三表：已建库表，但只经 /api/v1/headless/assumptions/*
            # 写入与确认（不纳入数据工坊），因此同样不计入「已登记但未建库表」
            continue
        tables.append(
            {
                "table_name": name,
                "row_count": 0,
                "in_registry": True,
                "db_editable": False,
                "locally_edited": False,
                "csv_sync_pending": False,
                "csv_sync_error": None,
                "csv_sync_attempts": 0,
                "csv_sync_last_attempt_at": None,
                "csv_file": None,
            }
        )

    return {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "topology": describe_topology(bundle),
        "tables": tables,
    }


def _get_q8a_table_preview(
    project_id: str,
    scenario_id: str,
    table_name: str,
    offset: int,
    limit: int,
    cfg: AppConfig,
) -> dict[str, Any]:
    """Q8-A 独立表预览（响应结构与 16 张主数据表一致；该表无案例 CSV，``csv_file`` 为空）。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
        df = load_production_shift_tiers(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    total = int(len(df))
    sliced = df.iloc[offset : offset + limit]
    rows = [_clean_record(r) for r in sliced.to_dict("records")]
    reference_options, reference_items = _build_references(bundle, table_name)

    return {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "table_name": table_name,
        "columns": list(df.columns),
        "column_schema": registry.describe_table(table_name),
        "table_meta": registry.describe_table_meta(table_name),
        "reference_options": reference_options,
        "reference_items": reference_items,
        "locally_edited": False,
        "csv_sync_pending": False,
        "csv_sync_error": None,
        "csv_sync_attempts": 0,
        "csv_sync_last_attempt_at": None,
        "csv_file": "",
        "total_rows": total,
        "offset": offset,
        "limit": limit,
        "rows": rows,
    }


@router.get("/{project_id}/scenarios/{scenario_id}/tables/{table_name}")
def get_scenario_table_preview(
    project_id: str,
    scenario_id: str,
    table_name: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=5000),
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    if table_name in _Q8A_TABLES:
        return _get_q8a_table_preview(project_id, scenario_id, table_name, offset, limit, cfg)
    if table_name not in _VALID_TABLES:
        raise HTTPException(status_code=400, detail=f"未知表名: {table_name}")
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    df: pd.DataFrame = getattr(bundle, table_name)
    total = int(len(df))
    sliced = df.iloc[offset : offset + limit]
    rows = [_clean_record(r) for r in sliced.to_dict("records")]
    edited_tables = get_locally_edited_tables(cfg.project_db, project_id, scenario_id)
    sync_state = get_csv_sync_states(cfg.project_db, project_id, scenario_id).get(table_name)

    table_meta: dict[str, Any] | None = None
    if registry.has_table(table_name):
        table_meta = registry.describe_table_meta(table_name)
    reference_options, reference_items = _build_references(bundle, table_name)

    return {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "table_name": table_name,
        "columns": list(df.columns),
        "column_schema": get_scenario_table_schema(table_name),
        "table_meta": table_meta,
        "reference_options": reference_options,
        "reference_items": reference_items,
        "locally_edited": table_name in edited_tables,
        "csv_sync_pending": sync_state is not None,
        "csv_sync_error": sync_state.get("error") if sync_state else None,
        "csv_sync_attempts": int(sync_state.get("attempt_count") or 0) if sync_state else 0,
        "csv_sync_last_attempt_at": sync_state.get("last_attempt_at") if sync_state else None,
        "csv_file": SCENARIO_TABLE_CSV_FILES.get(table_name, ""),
        "total_rows": total,
        "offset": offset,
        "limit": limit,
        "rows": rows,
    }


@router.put("/{project_id}/scenarios/{scenario_id}/tables/{table_name}")
def update_scenario_table(
    project_id: str,
    scenario_id: str,
    table_name: str,
    req: UpdateTableRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    if table_name in _Q8A_TABLES:
        if req.write_back_csv:
            raise HTTPException(
                status_code=400,
                detail=f"表 {table_name} 无案例 CSV 映射，不支持回写 CSV",
            )
        try:
            res = update_production_shift_tiers_in_db(
                db_url_or_path=cfg.project_db,
                project_id=project_id,
                scenario_id=scenario_id,
                rows=req.rows,
                dry_run=req.dry_run,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        if table_name not in _VALID_TABLES:
            raise HTTPException(status_code=400, detail=f"未知表名: {table_name}")
        try:
            res = update_scenario_table_in_db(
                db_url_or_path=cfg.project_db,
                project_id=project_id,
                scenario_id=scenario_id,
                table_name=table_name,
                rows=req.rows,
                dry_run=req.dry_run,
                write_back_csv=req.write_back_csv,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not res["valid"] and not req.dry_run:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "数据校验未通过，已阻止写入",
                "errors": res["errors"],
                "warnings": res.get("warnings", []),
                "report": res.get("report"),
            },
        )
    return res


@router.post("/{project_id}/scenarios/{scenario_id}/tables/{table_name}/csv-resync")
def resync_scenario_table_csv_endpoint(
    project_id: str,
    scenario_id: str,
    table_name: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """Slice C2：把工程库当前数据重新回写案例 CSV（不改动工程库业务数据），用于交接恢复。

    - 仅支持配置了 CSV 映射的 16 张主数据表；Q8-A 独立表返回 400；
    - 仅在存在待同步差异（「库内已改、CSV 未回写」标记或待同步状态）时允许，否则返回 409；
    - 写盘失败时更新持久化状态并返回 200 + ``csv_sync_pending=true``（可恢复状态，不抛异常）。
    """
    if table_name in _Q8A_TABLES:
        raise HTTPException(status_code=400, detail=f"表 {table_name} 无案例 CSV 映射，不支持重新同步")
    if table_name not in _VALID_TABLES:
        raise HTTPException(status_code=400, detail=f"未知表名: {table_name}")
    try:
        return resync_scenario_table_csv(
            db_url_or_path=cfg.project_db,
            project_id=project_id,
            scenario_id=scenario_id,
            table_name=table_name,
        )
    except CsvResyncNotNeededError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}/scenarios/{scenario_id}/export-master-excel")
def export_scenario_master_excel(
    project_id: str,
    scenario_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> Response:
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    data = export_bundle_to_master_excel(bundle)
    safe_pid = re.sub(r"[^A-Za-z0-9_-]+", "_", project_id).strip("_") or "project"
    safe_sc = re.sub(r"[^A-Za-z0-9_-]+", "_", scenario_id).strip("_") or "scenario"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{safe_pid}_{safe_sc}_master_data.xlsx"'},
    )


@router.get("/{project_id}/scenarios/{scenario_id}/run-gate")
def get_scenario_run_gate(
    project_id: str,
    scenario_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """P3.3：查询运行前输入硬门禁状态（不抛 409/422，供界面渲染门禁状态条）。"""
    try:
        return evaluate_run_gate(cfg.project_db, project_id, scenario_id).to_dict()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{project_id}/scenarios/{scenario_id}/confirm")
def confirm_scenario_inputs_endpoint(
    project_id: str,
    scenario_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """P3.3：确认当前输入数据版本；存在任一 ERROR（422）或 CSV 待同步（409）时拒绝确认。"""
    try:
        decision = confirm_scenario_inputs(cfg.project_db, project_id, scenario_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not decision.passed:
        raise HTTPException(status_code=decision.status_code, detail=decision.to_dict())
    return decision.to_dict()
