# Copyright 2025 ApeCloud, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Business service for novel import jobs."""

import logging
from typing import Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelImportJobNotFoundException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.models import ImportJobStatus, NovelImportJob
from aperag.utils.utils import utc_now

logger = logging.getLogger(__name__)


class NovelImportService:
    def __init__(self, session: AsyncSession = None):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    async def _ensure_project_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    async def _resolve_job(self, job_id: str, user_id: str) -> NovelImportJob:
        job = await self.db_ops.get_novel_import_job(job_id)
        if job is None:
            raise NovelImportJobNotFoundException(job_id)
        project = await self.db_ops.get_novel_project_by_id(job.project_id, user_id)
        if project is None:
            raise NovelImportJobNotFoundException(job_id)
        return job

    async def create_import_job(
        self,
        project_id: str,
        user_id: str,
        source_filename: str,
        source_format: str,
        source_path: Optional[str] = None,
        options: Optional[dict] = None,
    ) -> NovelImportJob:
        """Create a pending import job."""
        await self._ensure_project_owner(project_id, user_id)
        if not source_filename or not source_filename.strip():
            raise ValidationException("source_filename is required")
        if not source_format or not source_format.strip():
            raise ValidationException("source_format is required")

        job = NovelImportJob(
            project_id=project_id,
            source_path=source_path,
            source_filename=source_filename.strip(),
            source_format=source_format.strip(),
            status=ImportJobStatus.PENDING,
            progress=0,
            options=options if options is not None else {},
            created_by=user_id,
        )
        return await self.db_ops.create_novel_import_job(job)

    async def get_import_job(self, job_id: str, user_id: str) -> NovelImportJob:
        return await self._resolve_job(job_id, user_id)

    async def list_import_jobs(
        self,
        project_id: str,
        user_id: str,
        status=None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[list[NovelImportJob], int]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_novel_import_jobs_by_project(
            project_id=project_id, status=status, page=page, page_size=page_size
        )

    async def update_import_progress(
        self,
        job_id: str,
        user_id: str,
        progress: int,
        status: Optional[ImportJobStatus] = None,
    ) -> NovelImportJob:
        """Update an import job's progress and (optionally) its status."""
        job = await self._resolve_job(job_id, user_id)
        if progress is None or progress < 0 or progress > 100:
            raise ValidationException("progress must be within [0, 100]")

        values: dict = {"progress": progress}
        if status is not None:
            values["status"] = status
            if status == ImportJobStatus.RUNNING and job.started_at is None:
                values["started_at"] = utc_now()
            if status in (ImportJobStatus.COMPLETED, ImportJobStatus.FAILED) and job.completed_at is None:
                values["completed_at"] = utc_now()

        updated = await self.db_ops.update_novel_import_job(job_id, values)
        if updated is None:
            raise NovelImportJobNotFoundException(job_id)
        return updated

    async def complete_import_job(
        self, job_id: str, user_id: str, result_summary: Optional[dict] = None
    ) -> NovelImportJob:
        """Mark an import job as completed and store its result summary."""
        await self._resolve_job(job_id, user_id)
        values = {
            "status": ImportJobStatus.COMPLETED,
            "progress": 100,
            "result_summary": result_summary if result_summary is not None else {},
            "completed_at": utc_now(),
        }
        updated = await self.db_ops.update_novel_import_job(job_id, values)
        if updated is None:
            raise NovelImportJobNotFoundException(job_id)
        return updated

    async def save_import_error(self, job_id: str, user_id: str, error_message: str) -> NovelImportJob:
        """Record a failure and mark the job as failed."""
        if not error_message:
            raise ValidationException("error_message is required")
        await self._resolve_job(job_id, user_id)
        values = {
            "status": ImportJobStatus.FAILED,
            "error_message": error_message,
            "completed_at": utc_now(),
        }
        updated = await self.db_ops.update_novel_import_job(job_id, values)
        if updated is None:
            raise NovelImportJobNotFoundException(job_id)
        return updated

    async def get_import_result(self, job_id: str, user_id: str) -> dict:
        """Return a lightweight snapshot of an import job's result."""
        job = await self._resolve_job(job_id, user_id)
        return {
            "id": job.id,
            "project_id": job.project_id,
            "status": job.status,
            "progress": job.progress,
            "result_summary": job.result_summary,
            "error_message": job.error_message,
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        }


novel_import_service = NovelImportService()
