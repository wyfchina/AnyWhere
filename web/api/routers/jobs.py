"""本地异步后台任务查询路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from web.api.deps import get_job_manager
from web.api.jobs import JobManager

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("")
def list_jobs(
    project_id: str | None = None,
    limit: int = Query(default=30, ge=1, le=200),
    jm: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    return {"jobs": jm.list_jobs(project_id=project_id, limit=limit)}


@router.get("/{job_id}")
def get_job_status(job_id: str, jm: JobManager = Depends(get_job_manager)) -> dict[str, Any]:
    job = jm.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"未找到异步任务: {job_id}")
    return job
