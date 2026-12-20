"""标准多 Sheet 主数据 Excel 模板生成、批量解析校验与工程落盘工具（零案例硬编码）。"""

from __future__ import annotations

import io
import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import yaml
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from engine import schema_registry as registry
from engine.project_templates import (
    _PROJECT_ID_PATTERN,
    _RESERVED_PROJECT_IDS,
    _build_template_tables,
)
from engine.scenario_loader import (
    DISTRIBUTION_EDGE_COLS,
    MANUFACTURING_EDGE_COLS,
    SUPPLY_EDGE_COLS,
    CaseBundle,
    CaseManifest,
    ScenarioOverlay,
)
from engine.storage.repository import (
    SCENARIO_TABLE_CSV_FILES,
    _coerce_table_rows_with_report,
    audit_case_bundle_report,
    get_scenario_table_schema,
)
from engine.validation_service import ROW_LEVEL_CODES, rebase_table_issues

# 14 张标准导入工作表元数据：(table_name, 中文名, 是否核心必填, 业务用途说明)
MASTER_EXCEL_SHEETS: tuple[tuple[str, str, bool, str], ...] = (
    ("sites", "站点主数据", True, "定义供应商、工厂、分拨仓与客户节点经纬度及类型"),
    ("products", "物料主数据", True, "定义成品/原料编码、单位重量、体积、托盘规整与单价"),
    ("transport_lanes", "运输通道与运价", True, "定义站间运距、车型载重、时效、截单时间及计费标准"),
    ("distribution_edges", "分销路由边", True, "定义货源/工厂→仓、仓→客户的供货资格、优先级与路由策略"),
    ("inventory_policies", "库存策略", False, "定义各节点 SKU 的期初库存、安全库存 s、上限 S 与持货费率"),
    ("demand_orders", "客户需求订单", True, "定义客户 SKU 需求数量、下单时间与期望交期"),
    ("facility_expenses", "站点运营费用", False, "定义站点固定运营费、日持货单费与场地占用费"),
    ("fleets", "自有/合约车队", False, "定义末端发运站点的配送车辆类型、数量及单车日费"),
    ("supply_edges", "原料供应边", False, "有工厂制造时定义供应商→工厂原料供货价格、交期与独家/主备角色"),
    ("production_lines", "车间产线", False, "有工厂制造时定义产线日班次工时、额定节拍与加工单价"),
    ("manufacturing_edges", "产线工艺资格边", False, "有工厂制造时定义产线可生产品类、对应 BOM 与良率"),
    ("bom", "物料清单 (BOM)", False, "有工厂制造时定义成品与原料组件的消耗配比"),
    ("changeover_matrix", "换型切换矩阵", False, "有工厂制造时定义跨品种换型分钟数与切换费用"),
    ("events", "风险与扰动事件", False, "定义计划停机、线路中断或需求波动概率窗口（可选）"),
)

_SHEET_ALIASES: dict[str, str] = {}
for _tname, _zh, _, _ in MASTER_EXCEL_SHEETS:
    _SHEET_ALIASES[_tname.lower()] = _tname
    _csv_stem = SCENARIO_TABLE_CSV_FILES[_tname].removesuffix(".csv").lower()
    _SHEET_ALIASES[_csv_stem] = _tname
    _SHEET_ALIASES[_zh.lower()] = _tname

_COL_NOTES_ZH: dict[str, str] = {
    "site_id": "站点唯一编码（必填）",
    "site_name": "站点中文名称",
    "site_type": "站点类型：SUPPLIER / FACTORY / DC / CROSS_DOCK / CUSTOMER",
    "latitude": "纬度（-90 ~ 90）",
    "longitude": "经度（-180 ~ 180）",
    "timezone": "时区，如 Asia/Shanghai",
    "open_hours_json": "营业时间 JSON（可空）",
    "dock_gates_count": "装卸月台数量（整数）",
    "sku_id": "物料编码（必填）",
    "sku_name": "物料名称",
    "product_family": "物料组，原料请填 RAW_MAT",
    "unit_weight_kg": "单件重量（kg，>=0）",
    "unit_volume_m3": "单件体积（m3，>=0）",
    "units_per_pallet": "每托盘件数（>0）",
    "unit_value": "物料单价/货值（用于采购估值与持货费计算）",
    "lane_id": "运输通道唯一编码",
    "origin_site_id": "起点站点编码（须存在于 sites）",
    "dest_site_id": "终点站点编码（须存在于 sites）",
    "transport_mode": "运输方式：FTL / LTL / VAN / RAIL / PARCEL",
    "vehicle_type": "车型标识",
    "rate_type": "计费方式：PER_KG_WITH_MIN / FIXED_PER_TRIP / DISTANCE_AND_FIXED",
    "distance_km": "公路里程（km，>=0）",
    "transit_hours": "在途时长（小时，>=0）",
    "cutoff_time_hhmm": "每日截单时刻，如 17:00",
    "edge_id": "关系边唯一编码",
    "role": "角色：SOLE / EXCLUSIVE / PRIMARY / BACKUP",
    "priority_rank": "寻源优先级（整数 >=1，越小越优先）",
    "sourcing_policy": "路由策略：SINGLE / PRIORITY / SPLIT_RATIO / CLOSEST",
    "facility_id": "设施站点编码（须存在于 sites）",
    "initial_on_hand": "期初可用库存（件）",
    "safety_stock_s": "再订货点 / 安全库存 s",
    "target_max_S": "目标库存上限 S（须 >= safety_stock_s）",
    "annual_holding_rate": "年持货费率（如 0.18）",
    "trace_id": "订单全链路追溯编号（唯一）",
    "customer_id": "客户编码（须存在于 sites）",
    "order_qty": "订单需求数量（>0）",
    "order_created_at": "下单日期时间（YYYY-MM-DD HH:MM:SS 或日期单元格）",
    "customer_due_at": "期望交货日期时间（须不早于下单时间）",
    "expense_type": "费用类型：otherCost / facilityCost / carryingCost",
    "value_cny": "费用金额（本位币）",
    "factory_id": "工厂站点编码（须为 FACTORY 类型站点）",
    "line_id": "产线唯一编码",
    "daily_shift_hours": "日班次可用工时（小时，>0）",
    "rate_units_per_hour": "额定产出节拍（件/小时，>0）",
    "processing_cost_cny_per_unit": "单位加工成本",
    "bom_id": "BOM 清单编号",
    "finished_sku_id": "成品编码",
    "component_sku_id": "子件/原料编码",
    "component_qty": "单件成品耗用子件数量（>0）",
}

_HEADER_FILL = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
_HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)
_TITLE_FONT = Font(color="1E3A5F", bold=True, size=12)
_META_HEADER_FILL = PatternFill(start_color="E8EEF5", end_color="E8EEF5", fill_type="solid")


def _table_columns_for_excel(table_name: str) -> list[str]:
    if table_name == "supply_edges":
        return list(SUPPLY_EDGE_COLS)
    if table_name == "manufacturing_edges":
        return list(MANUFACTURING_EDGE_COLS)
    if table_name == "distribution_edges":
        return list(DISTRIBUTION_EDGE_COLS)
    return [c["name"] for c in get_scenario_table_schema(table_name)]


def _normalize_excel_cell(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, float) and math.isnan(val):
        return None
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.to_pydatetime().isoformat(timespec="seconds")
    if isinstance(val, datetime):
        return val.isoformat(timespec="seconds")
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day).isoformat(timespec="seconds")
    if hasattr(val, "item"):
        return val.item()
    return val


def _style_worksheet(ws: openpyxl.worksheet.worksheet.Worksheet, cols: list[str], rows_count: int) -> None:
    ws.freeze_panes = "A2"
    for col_idx, col_name in enumerate(cols, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        note = _COL_NOTES_ZH.get(col_name)
        if note:
            cell.comment = Comment(note, "Anylo")
        max_len = max(len(str(col_name)), 10)
        for r_idx in range(2, min(rows_count + 2, 42)):
            v = ws.cell(row=r_idx, column=col_idx).value
            if v is not None:
                max_len = max(max_len, min(32, len(str(v))))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(36, max_len + 4)


def _write_workbook_bytes(
    meta_rows: list[tuple[str, Any, str]],
    table_frames: dict[str, pd.DataFrame],
) -> bytes:
    wb = openpyxl.Workbook()

    # Sheet 1: 填报说明
    ws_guide = wb.active
    ws_guide.title = "填报说明"
    ws_guide.append(["Anylo 多表主数据导入工作簿填写说明"])
    ws_guide["A1"].font = _TITLE_FONT
    ws_guide.append(["1. 请在「project_meta」工作表填写工程唯一编号（字母/数字/下划线/连字符）、计划起始日与计划周数。"])
    ws_guide.append(["2. 第 1 行为标准英文字段表头，请勿修改或删除列名；鼠标悬停表头可查看中文字段说明。"])
    ws_guide.append(["3. 纯分销物流网络（无工厂）可仅填写核心必填表，制造产线与 BOM 留空表头即可。"])
    ws_guide.append([])
    ws_guide.append(["工作表名称", "中文业务含义", "填报要求", "业务用途"])
    for c_idx in range(1, 5):
        c = ws_guide.cell(row=6, column=c_idx)
        c.fill = _HEADER_FILL
        c.font = _HEADER_FONT
    for tname, zh, req, desc in MASTER_EXCEL_SHEETS:
        ws_guide.append([tname, zh, "核心必填" if req else "按需选填", desc])
    for idx, w in enumerate((24, 18, 12, 58), start=1):
        ws_guide.column_dimensions[get_column_letter(idx)].width = w

    # Sheet 2: project_meta
    ws_meta = wb.create_sheet("project_meta")
    ws_meta.append(["field", "value", "说明"])
    for c_idx in range(1, 4):
        c = ws_meta.cell(row=1, column=c_idx)
        c.fill = _META_HEADER_FILL
        c.font = Font(bold=True, size=10)
    for k, v, tip in meta_rows:
        ws_meta.append([k, v, tip])
    for idx, w in enumerate((24, 30, 46), start=1):
        ws_meta.column_dimensions[get_column_letter(idx)].width = w

    # Sheets 3..16: 14 张标准数据表
    for tname, _, _, _ in MASTER_EXCEL_SHEETS:
        cols = _table_columns_for_excel(tname)
        ws = wb.create_sheet(tname)
        ws.append(cols)
        df = table_frames.get(tname)
        written = 0
        if df is not None and not df.empty:
            for rec in df.to_dict("records"):
                row_vals = [_normalize_excel_cell(rec.get(c)) for c in cols]
                ws.append(row_vals)
                written += 1
        _style_worksheet(ws, cols, written)

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def build_master_excel_template(
    template_id: str = "distribution_only",
    include_sample_rows: bool = True,
    project_id: str = "my_supply_chain",
    horizon_weeks: int = 12,
) -> bytes:
    """生成可直接填写并回传建库的标准多 Sheet 主数据 Excel 模板。"""
    start_dt = datetime(2027, 1, 4, 0, 0, 0)
    effective_tpl = template_id if include_sample_rows else "blank"
    raw_tables = _build_template_tables(effective_tpl, start_dt, horizon_weeks, "China")

    frames: dict[str, pd.DataFrame] = {}
    for tname, _, _, _ in MASTER_EXCEL_SHEETS:
        csv_file = SCENARIO_TABLE_CSV_FILES[tname]
        cols = _table_columns_for_excel(tname)
        rows = raw_tables.get(csv_file, [])
        frames[tname] = pd.DataFrame(rows, columns=cols) if rows else pd.DataFrame(columns=cols)

    meta_rows = [
        ("project_id", project_id, "工程唯一编号（2–64 位字母/数字/下划线/连字符）"),
        ("description", f"主数据导入工程（{template_id}）", "工程中文业务说明"),
        ("horizon_start", start_dt.strftime("%Y-%m-%d"), "计划起始日期（YYYY-MM-DD）"),
        ("horizon_weeks", int(horizon_weeks), "计划周期周数（1–104）"),
        ("currency", "CNY", "本位币种（CNY / USD）"),
        ("alx_export_currency", "USD", "对标导出币种（USD / CNY）"),
        ("cny_per_usd", 7.2, "人民币兑美元汇率"),
        ("default_country", "China", "默认国家/地区"),
        ("baseline_scenario_id", f"{project_id}_Baseline", "基线方案名称"),
    ]
    return _write_workbook_bytes(meta_rows, frames)


def export_bundle_to_master_excel(bundle: CaseBundle) -> bytes:
    """将任意工程场景导出为同格式可编辑多 Sheet 主数据 Excel 工作簿。"""
    m = bundle.manifest
    frames: dict[str, pd.DataFrame] = {}
    for tname, _, _, _ in MASTER_EXCEL_SHEETS:
        df = getattr(bundle, tname)
        cols = _table_columns_for_excel(tname)
        frames[tname] = df.reindex(columns=cols) if df is not None and not df.empty else pd.DataFrame(columns=cols)

    meta_rows = [
        ("project_id", m.case_id, "工程唯一编号（重新导入新工程请修改此处或上传表单）"),
        ("description", bundle.scenario_description or m.description, "工程中文业务说明"),
        ("horizon_start", m.horizon_start.strftime("%Y-%m-%d"), "计划起始日期（YYYY-MM-DD）"),
        ("horizon_weeks", int(m.horizon_weeks), "计划周期周数（1–104）"),
        ("currency", m.currency, "本位币种（CNY / USD）"),
        ("alx_export_currency", m.alx_export_currency, "对标导出币种（USD / CNY）"),
        ("cny_per_usd", float(m.cny_per_usd), "人民币兑美元汇率"),
        ("default_country", m.default_country, "默认国家/地区"),
        ("baseline_scenario_id", bundle.scenario_id, "基线方案名称"),
    ]
    return _write_workbook_bytes(meta_rows, frames)


def _read_meta_sheet(wb: openpyxl.Workbook) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for sname in wb.sheetnames:
        if sname.strip().lower() in {"project_meta", "meta", "工程信息"}:
            ws = wb[sname]
            for row in ws.iter_rows(min_row=2, values_only=True):
                if not row or row[0] is None:
                    continue
                k = str(row[0]).strip()
                if not k:
                    continue
                v = row[1] if len(row) > 1 else None
                out[k] = _normalize_excel_cell(v)
            break
    return out


def _read_raw_sheet_rows(ws: openpyxl.worksheet.worksheet.Worksheet) -> tuple[list[str], list[dict[str, Any]]]:
    raw_rows = list(ws.iter_rows(values_only=True))
    if not raw_rows:
        return [], []
    headers = [str(c).strip() if c is not None else "" for c in raw_rows[0]]
    valid_cols = [(idx, h) for idx, h in enumerate(headers) if h]
    if not valid_cols:
        return [], []

    records: list[dict[str, Any]] = []
    for r in raw_rows[1:]:
        if not r or all(v is None or (isinstance(v, str) and not v.strip()) for v in r):
            continue
        first_val = r[0] if len(r) > 0 else None
        if isinstance(first_val, str) and first_val.strip().startswith("#"):
            continue
        rec = {
            h: _normalize_excel_cell(r[idx] if idx < len(r) else None)
            for idx, h in valid_cols
        }
        records.append(rec)
    return [h for _, h in valid_cols], records


def parse_and_validate_master_excel(
    xlsx_bytes: bytes,
    override_project_id: str | None = None,
    override_description: str | None = None,
    existing_project_ids: set[str] | None = None,
    cases_dir: Path | None = None,
) -> dict[str, Any]:
    """解析多 Sheet 主数据 Excel，逐表执行类型/必填校验与跨表外键体检。"""
    try:
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"无法读取 Excel 工作簿（请确认是有效 .xlsx 文件）: {exc}") from exc

    try:
        meta = _read_meta_sheet(wb)
        raw_pid = (override_project_id or "").strip() or str(meta.get("project_id") or "").strip()
        raw_desc = (override_description or "").strip() or str(meta.get("description") or "").strip()

        cross_errors: list[str] = []
        if not raw_pid:
            cross_errors.append("缺少工程编号（project_id），请在上传表单或 project_meta 表中填写")
        elif not _PROJECT_ID_PATTERN.fullmatch(raw_pid):
            cross_errors.append("工程编号仅支持 2–64 位字母、数字、下划线或连字符，且须以字母或数字开头")
        elif raw_pid.lower() in _RESERVED_PROJECT_IDS:
            cross_errors.append(f"工程编号 '{raw_pid}' 为系统保留名称，请更换其他名称")
        else:
            if existing_project_ids and raw_pid in existing_project_ids:
                cross_errors.append(f"工作区中已存在工程 '{raw_pid}'，请更换工程编号")
            elif cases_dir is not None and (cases_dir / raw_pid).exists():
                cross_errors.append(f"本地目录已存在工程 '{raw_pid}'，请更换工程编号")

        h_start_raw = meta.get("horizon_start") or "2027-01-04"
        try:
            horizon_start = datetime.fromisoformat(str(h_start_raw).strip())
        except ValueError:
            cross_errors.append(f"project_meta 中 horizon_start 日期格式无效: {h_start_raw}")
            horizon_start = datetime(2027, 1, 4, 0, 0, 0)

        try:
            horizon_weeks = int(float(meta.get("horizon_weeks") or 12))
            if not (1 <= horizon_weeks <= 104):
                raise ValueError("out of range")
        except (TypeError, ValueError):
            cross_errors.append("project_meta 中 horizon_weeks 必须为 1–104 的整数")
            horizon_weeks = 12

        currency = str(meta.get("currency") or "CNY").strip().upper()
        if currency not in {"CNY", "USD"}:
            cross_errors.append(f"不支持的本位币 '{currency}'，仅支持 CNY 或 USD")
            currency = "CNY"

        alx_ccy = str(meta.get("alx_export_currency") or "USD").strip().upper()
        if alx_ccy not in {"CNY", "USD"}:
            alx_ccy = "USD"

        try:
            cny_per_usd = float(meta.get("cny_per_usd") or 7.2)
            if cny_per_usd <= 0:
                raise ValueError("non-positive")
        except (TypeError, ValueError):
            cross_errors.append("project_meta 中 cny_per_usd 必须为大于 0 的数字")
            cny_per_usd = 7.2

        default_country = str(meta.get("default_country") or "China").strip() or "China"
        baseline_sc_id = str(meta.get("baseline_scenario_id") or f"{raw_pid or 'Case'}_Baseline").strip()

        sheet_by_table: dict[str, openpyxl.worksheet.worksheet.Worksheet] = {}
        for sname in wb.sheetnames:
            mapped = _SHEET_ALIASES.get(sname.strip().lower())
            if mapped and mapped not in sheet_by_table:
                sheet_by_table[mapped] = wb[sname]

        frames: dict[str, pd.DataFrame] = {}
        sheet_reports: list[dict[str, Any]] = []
        total_sheet_errors = 0
        row_reports: dict[str, Any] = {}

        for tname, zh_label, is_required, _ in MASTER_EXCEL_SHEETS:
            ws = sheet_by_table.get(tname)
            expected_cols = _table_columns_for_excel(tname)
            if ws is None:
                frames[tname] = pd.DataFrame(columns=expected_cols)
                errs = [f"工作簿缺少必填工作表 '{tname}'（{zh_label}）"] if is_required else []
                total_sheet_errors += len(errs)
                sheet_reports.append(
                    {
                        "table_name": tname,
                        "label_zh": zh_label,
                        "required": is_required,
                        "present": False,
                        "row_count": 0,
                        "status": "ERROR" if errs else "EMPTY",
                        "errors": errs,
                        "warnings": [],
                        "issues": [],
                    }
                )
                continue

            headers, records = _read_raw_sheet_rows(ws)
            missing_cols = [c for c in expected_cols[:3] if c not in headers] if headers else expected_cols[:3]
            if not records:
                frames[tname] = pd.DataFrame(columns=expected_cols)
                errs = (
                    [f"必填工作表 '{tname}'（{zh_label}）数据行为空"]
                    if is_required
                    else ([f"工作表 '{tname}' 缺少表头字段: {', '.join(missing_cols)}"] if not headers else [])
                )
                total_sheet_errors += len(errs)
                sheet_reports.append(
                    {
                        "table_name": tname,
                        "label_zh": zh_label,
                        "required": is_required,
                        "present": True,
                        "row_count": 0,
                        "status": "ERROR" if errs else "EMPTY",
                        "errors": errs,
                        "warnings": [],
                        "issues": [],
                    }
                )
                continue

            coerced_df, row_report = _coerce_table_rows_with_report(tname, records)
            row_errs = row_report.error_messages()
            frames[tname] = coerced_df
            row_reports[tname] = row_report
            total_sheet_errors += len(row_errs)
            sheet_reports.append(
                {
                    "table_name": tname,
                    "label_zh": zh_label,
                    "required": is_required,
                    "present": True,
                    "row_count": int(len(coerced_df)),
                    "status": "ERROR" if row_errs else "OK",
                    "errors": row_errs[:20],
                    "warnings": row_report.warning_messages()[:20],
                    "issues": [iss.to_dict() for iss in row_report.issues[:50]],
                }
            )
    finally:
        wb.close()

    # 仅在单表无行级解析失败时继续执行跨表外键与图边体检
    if raw_pid and not any(r["status"] == "ERROR" for r in sheet_reports):
        manifest = CaseManifest(
            case_id=raw_pid,
            description=raw_desc or f"Excel 导入工程（{raw_pid}）",
            scenario_version="3.4.3",
            scenario_type="SIM",
            horizon_start=horizon_start,
            horizon_weeks=horizon_weeks,
            timezone="Asia/Shanghai",
            currency=currency,  # type: ignore[arg-type]
            alx_export_currency=alx_ccy,  # type: ignore[arg-type]
            cny_per_usd=cny_per_usd,
            default_country=default_country,
            strict_graph_mode=True,
        )
        bundle = CaseBundle(
            case_dir=Path("."),
            manifest=manifest,
            scenario_id=baseline_sc_id,
            scenario_description=f"{manifest.description} - 基线方案",
            sites=frames["sites"],
            products=frames["products"],
            bom=frames["bom"],
            supplier_catalog=pd.DataFrame(
                columns=["supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny", "reliability_pct"]
            ),
            production_lines=frames["production_lines"],
            changeover_matrix=frames["changeover_matrix"],
            transport_lanes=frames["transport_lanes"],
            inventory_policies=frames["inventory_policies"],
            sourcing_rules=pd.DataFrame(columns=["destination_id", "sku_id", "sourcing_type", "source_ids"]),
            demand_orders=frames["demand_orders"],
            facility_expenses=frames["facility_expenses"],
            events=frames["events"],
            supply_edges=frames["supply_edges"],
            manufacturing_edges=frames["manufacturing_edges"],
            distribution_edges=frames["distribution_edges"],
            fleets=frames["fleets"],
        )
        cross_report = audit_case_bundle_report(bundle)
        for tname, rep in row_reports.items():
            if registry.has_table(tname):
                # 行级规则已由 sheet 报告覆盖，跨表体检只保留外键与遗留口径问题；
                # 跨表问题行号映射回工作表原始行序
                cross_report = rebase_table_issues(
                    cross_report,
                    table_name=tname,
                    row_index_map=getattr(rep, "row_index_map", None),
                    drop_codes=ROW_LEVEL_CODES,
                )
        cross_errors.extend(cross_report.error_messages())
        cross_warnings = cross_report.warning_messages()
        cross_issues = [iss.to_dict() for iss in cross_report.issues[:50]]
    else:
        cross_warnings = []
        cross_issues = []

    sites_df = frames["sites"]
    total_errors = total_sheet_errors + len(cross_errors)
    summary = {
        "project_id": raw_pid,
        "description": raw_desc or (f"Excel 导入工程（{raw_pid}）" if raw_pid else ""),
        "horizon_start": horizon_start.strftime("%Y-%m-%d"),
        "horizon_weeks": horizon_weeks,
        "currency": currency,
        "alx_export_currency": alx_ccy,
        "cny_per_usd": cny_per_usd,
        "default_country": default_country,
        "baseline_scenario_id": baseline_sc_id,
        "sites_count": int(len(sites_df)),
        "factories_count": int((sites_df["site_type"].astype(str) == "FACTORY").sum()) if not sites_df.empty else 0,
        "dcs_count": int(sites_df["site_type"].astype(str).isin(["DC", "CROSS_DOCK"]).sum()) if not sites_df.empty else 0,
        "customers_count": int((sites_df["site_type"].astype(str) == "CUSTOMER").sum()) if not sites_df.empty else 0,
        "products_count": int(len(frames["products"])),
        "orders_count": int(len(frames["demand_orders"])),
    }
    return {
        "valid": total_errors == 0,
        "total_errors": total_errors,
        "summary": summary,
        "sheet_reports": sheet_reports,
        "cross_table_errors": cross_errors[:30],
        "cross_table_warnings": cross_warnings[:30],
        "cross_table_issues": cross_issues[:50],
        "_frames": frames,
        "_manifest_meta": {
            "project_id": raw_pid,
            "description": summary["description"],
            "horizon_start": horizon_start,
            "horizon_weeks": horizon_weeks,
            "currency": currency,
            "alx_export_currency": alx_ccy,
            "cny_per_usd": cny_per_usd,
            "default_country": default_country,
            "baseline_scenario_id": baseline_sc_id,
        },
    }


def commit_excel_project(cases_dir: Path, parsed: dict[str, Any]) -> Path:
    """将校验通过的解析结果原子写出为规范声明式工程目录 ``cases/<project_id>/``。"""
    if not parsed.get("valid"):
        raise ValueError("Excel 主数据校验未通过，禁止落盘")

    m = parsed["_manifest_meta"]
    frames: dict[str, pd.DataFrame] = parsed["_frames"]
    pid = str(m["project_id"])
    case_dir = cases_dir / pid
    if case_dir.exists():
        raise FileExistsError(f"工程目录已存在: {pid}")

    manifest = CaseManifest(
        case_id=pid,
        description=str(m["description"]),
        scenario_version="3.4.3",
        scenario_type="SIM",
        horizon_start=m["horizon_start"],
        horizon_weeks=int(m["horizon_weeks"]),
        timezone="Asia/Shanghai",
        currency=m["currency"],
        alx_export_currency=m["alx_export_currency"],
        cny_per_usd=float(m["cny_per_usd"]),
        default_country=str(m["default_country"]),
        strict_graph_mode=True,
    )
    overlay = ScenarioOverlay(
        scenario_id=str(m["baseline_scenario_id"]),
        description=f"{manifest.description} - 基线方案",
        path_co2_per_unit={"TRUCK_10T_FTL": 0.00018, "TRUCK_5T_LTL": 0.00024, "VAN_CITY": 0.00032},
    )

    base_dir = case_dir / "base"
    scen_dir = case_dir / "scenarios"
    base_dir.mkdir(parents=True, exist_ok=False)
    scen_dir.mkdir(parents=True, exist_ok=False)

    (case_dir / "case.yaml").write_text(
        yaml.safe_dump(manifest.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (scen_dir / "baseline.yaml").write_text(
        yaml.safe_dump(overlay.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    for tname, csv_name in SCENARIO_TABLE_CSV_FILES.items():
        if tname in ("supplier_catalog", "sourcing_rules"):
            continue
        cols = _table_columns_for_excel(tname)
        df = frames.get(tname)
        out_df = df.reindex(columns=cols) if df is not None and not df.empty else pd.DataFrame(columns=cols)
        out_df.to_csv(base_dir / csv_name, index=False, encoding="utf-8-sig")

    return case_dir
