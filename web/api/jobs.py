"""基于 SQLite + ThreadPoolExecutor 的本地异步任务执行器（不阻塞前端交互）。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.storage.models import AsyncJobRow
from engine.storage.repository import init_project_db


class JobManager:
    """持久化异步后台任务调度器。"""

    def __init__(self, db_path: Path, max_workers: int = 2) -> None:
        self.db_path = db_path
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="anylo-job")

    def _update_row(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress_pct: float | None = None,
        message: str | None = None,
        result: dict[str, Any] | None = None,
        error_text: str | None = None,
    ) -> None:
        engine = init_project_db(self.db_path)
        try:
            with Session(engine) as session:
                row = session.get(AsyncJobRow, job_id)
                if row is None:
                    return
                if status is not None:
                    row.status = status
                if progress_pct is not None:
                    row.progress_pct = float(progress_pct)
                if message is not None:
                    row.message = message
                if result is not None:
                    row.result_json = json.dumps(result, ensure_ascii=False)
                if error_text is not None:
                    row.error_text = error_text
                row.updated_at = datetime.now(timezone.utc)
                session.commit()
        finally:
            engine.dispose()

    def submit_job(
        self,
        job_type: str,
        project_id: str,
        scenario_id: str,
        fn: Callable[[Callable[[float, str], None]], dict[str, Any]],
        initial_message: str = "任务已加入队列",
    ) -> dict[str, Any]:
        job_id = f"JOB_{job_type.upper()}_{uuid.uuid4().hex[:10]}"
        engine = init_project_db(self.db_path)
        try:
            with Session(engine) as session:
                row = AsyncJobRow(
                    job_id=job_id,
                    job_type=job_type,
                    project_id=project_id,
                    scenario_id=scenario_id,
                    status="QUEUED",
                    progress_pct=0.0,
                    message=initial_message,
                    result_json="{}",
                )
                session.add(row)
                session.commit()
                snap = self._row_to_dict(row)
        finally:
            engine.dispose()

        def _runner() -> None:
            self._update_row(job_id, status="RUNNING", progress_pct=5.0, message="开始执行任务")

            def _progress(pct: float, msg: str) -> None:
                self._update_row(job_id, status="RUNNING", progress_pct=pct, message=msg)

            try:
                res = fn(_progress)
                self._update_row(
                    job_id,
                    status="COMPLETED",
                    progress_pct=100.0,
                    message="任务执行完成",
                    result=res,
                )
            except Exception as exc:
                self._update_row(
                    job_id,
                    status="FAILED",
                    progress_pct=100.0,
                    message=f"任务失败: {exc}",
                    error_text=repr(exc),
                )

        self._executor.submit(_runner)
        return snap

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        engine = init_project_db(self.db_path)
        try:
            with Session(engine) as session:
                row = session.get(AsyncJobRow, job_id)
                return self._row_to_dict(row) if row is not None else None
        finally:
            engine.dispose()

    def list_jobs(self, project_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        engine = init_project_db(self.db_path)
        try:
            with Session(engine) as session:
                stmt = select(AsyncJobRow).order_by(AsyncJobRow.created_at.desc()).limit(limit)
                if project_id:
                    stmt = (
                        select(AsyncJobRow)
                        .where(AsyncJobRow.project_id == project_id)
                        .order_by(AsyncJobRow.created_at.desc())
                        .limit(limit)
                    )
                rows = session.scalars(stmt).all()
                return [self._row_to_dict(r) for r in rows]
        finally:
            engine.dispose()

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)

    @staticmethod
    def _row_to_dict(row: AsyncJobRow) -> dict[str, Any]:
        return {
            "job_id": row.job_id,
            "job_type": row.job_type,
            "project_id": row.project_id,
            "scenario_id": row.scenario_id,
            "status": row.status,
            "progress_pct": row.progress_pct,
            "message": row.message,
            "result": json.loads(row.result_json or "{}"),
            "error_text": row.error_text,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
