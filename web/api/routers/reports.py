"""多方案对比 HTML 汇报简报与多表 Excel 核对包导出路由。"""

from __future__ import annotations

import html
import json
import uuid
from typing import Any, Literal

import openpyxl
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from engine.reconcile import compare_run_snapshots
from engine.storage.models import ProjectRow, SimulationRunRow
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session
from web.api.routers.runs import _row_to_run_snapshot

router = APIRouter(prefix="/reports", tags=["reports"])


class ExportReportRequest(BaseModel):
    run_ids: list[str] = Field(min_length=1)
    benchmark_run_id: str | None = None
    mode: Literal["union", "intersection"] = "union"
    scope: Literal["all", "interplant", "shopfloor", "lastmile", "coupled"] = "all"
    currency: Literal["USD", "CNY"] = "USD"
    fmt: Literal["html", "xlsx"] = "html"


def _render_html_brief(comp: dict[str, Any]) -> str:
    runs = comp["runs"]
    rows = comp["rows"]
    bench_id = comp["benchmark_run_id"]

    th_runs = "".join(
        f"<th>{html.escape(r['scenario_id'])}<br><small>{html.escape(r['backend'])} · {html.escape(r['run_id'])}</small></th>"
        for r in runs
    )
    body_rows = []
    for row in rows:
        tds = []
        for r in runs:
            c = row["cells"][r["run_id"]]
            if c["status"] == "NOT_EXPORTED" or c["value"] is None:
                tds.append('<td class="muted">未导出</td>')
            else:
                val_txt = f"{c['value']:,.4g}"
                delta_txt = ""
                if r["run_id"] != bench_id and c["delta_pct"] is not None:
                    cls = "pos" if (
                        (row["better"] == "higher" and c["delta"] > 0)
                        or (row["better"] == "lower" and c["delta"] < 0)
                    ) else ("neg" if c["delta"] != 0 else "")
                    delta_txt = f'<div class="delta {cls}">{c["delta_pct"]:+.2f}%</div>'
                tds.append(f"<td><div>{val_txt}</div>{delta_txt}</td>")
        body_rows.append(
            f"<tr><td>{html.escape(row['label'])}</td><td>{html.escape(row['group'])}</td><td>{html.escape(row['unit'])}</td>{''.join(tds)}</tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>Anylo 多方案跨层对比简报</title>
<style>
  body {{ font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #F7F8FA; color: #111827; margin: 32px; }}
  .card {{ background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 8px; padding: 24px; max-width: 1200px; margin: 0 auto; }}
  h1 {{ font-size: 20px; margin: 0 0 8px 0; }}
  .meta {{ color: #6B7280; font-size: 13px; margin-bottom: 20px; }}
  table {{ width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; font-size: 13px; }}
  th, td {{ border-bottom: 1px solid #E5E7EB; padding: 10px 12px; text-align: right; }}
  th:nth-child(-n+3), td:nth-child(-n+3) {{ text-align: left; }}
  th {{ background: #F9FAFB; font-weight: 600; }}
  .muted {{ color: #9CA3AF; }}
  .delta {{ font-size: 11px; margin-top: 2px; }}
  .pos {{ color: #059669; }}
  .neg {{ color: #DC2626; }}
  @media print {{ body {{ background: #FFFFFF; margin: 0; }} .card {{ border: none; }} }}
</style>
</head>
<body>
  <div class="card">
    <h1>Anylo 多方案跨层对比简报</h1>
    <div class="meta">基准运行：{html.escape(bench_id)} ｜ 对比模式：{html.escape(comp['mode'])} ｜ 切面：{html.escape(comp['scope'])} ｜ 货币：{html.escape(comp['currency'])}</div>
    <table>
      <thead>
        <tr><th>指标</th><th>层域分组</th><th>单位</th>{th_runs}</tr>
      </thead>
      <tbody>{''.join(body_rows)}</tbody>
    </table>
  </div>
</body>
</html>"""


@router.post("/export")
def export_comparison_report(
    req: ExportReportRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> Any:
    snapshots: list[dict[str, Any]] = []
    for rid in req.run_ids:
        row = session.get(SimulationRunRow, rid)
        if row is None:
            raise HTTPException(status_code=404, detail=f"未找到运行记录: {rid}")
        snapshots.append(_row_to_run_snapshot(row))

    rate = 7.2
    if snapshots:
        proj = session.get(ProjectRow, snapshots[0]["project_id"])
        if proj is not None:
            rate = float(proj.cny_per_usd)

    comp = compare_run_snapshots(
        snapshots,
        benchmark_run_id=req.benchmark_run_id,
        mode=req.mode,
        scope=req.scope,
        currency=req.currency,
        cny_per_usd=rate,
    )

    if req.fmt == "html":
        return HTMLResponse(content=_render_html_brief(comp))

    out_dir = cfg.exports_dir / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_xlsx = out_dir / f"comparison_report_{uuid.uuid4().hex[:8]}.xlsx"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Comparison_Matrix"
    headers = ["指标代码", "指标名称", "分组", "单位"]
    for r in comp["runs"]:
        headers.append(f"{r['scenario_id']} ({r['run_id']})")
        headers.append(f"{r['scenario_id']} Δ%")
    ws.append(headers)
    for row in comp["rows"]:
        line: list[Any] = [row["metric_key"], row["label"], row["group"], row["unit"]]
        for r in comp["runs"]:
            c = row["cells"][r["run_id"]]
            line.append(c["value"] if c["status"] == "AVAILABLE" else "NOT_EXPORTED")
            line.append(c["delta_pct"] if c["delta_pct"] is not None else "")
        ws.append(line)

    ws_cov = wb.create_sheet("Run_Coverage")
    ws_cov.append(["run_id", "scenario_id", "backend", "scope", "exported_metrics", "capabilities"])
    for r in comp["runs"]:
        ws_cov.append(
            [
                r["run_id"],
                r["scenario_id"],
                r["backend"],
                r["scope"],
                r["exported_metrics_count"],
                ", ".join(r["capabilities"]),
            ]
        )

    ws_sf = wb.create_sheet("Shopfloor_Lines")
    ws_sf.append(["run_id", "scenario_id", "factory", "line_id", "orders", "completed_qty", "changeover_hours", "utilization"])
    for snap in snapshots:
        sjson = json.loads(json.dumps(snap["summary"]))
        for lid, st in (sjson.get("line_stats") or {}).items():
            ws_sf.append(
                [
                    snap["run_id"],
                    snap["scenario_id"],
                    st.get("factory", ""),
                    lid,
                    st.get("orders", 0),
                    st.get("completed_qty", 0.0),
                    st.get("changeover_hours", 0.0),
                    st.get("utilization"),
                ]
            )

    wb.save(out_xlsx)
    return FileResponse(
        out_xlsx,
        filename=out_xlsx.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
