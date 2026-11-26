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
from datetime import timedelta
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

# ``source_filename`` is stored in a String(512) column.
MAX_SOURCE_FILENAME_LENGTH = 512

# An import job still in a non-terminal status after this long is treated as
# abandoned (its worker crashed) and reclaimed by the reconciler.
DEFAULT_STALE_JOB_TIMEOUT_SECONDS = 3600


def _normalize_source_path(source_path: Optional[str]) -> Optional[str]:
    """Reject absolute / traversal source paths and return a clean relative one.

    ``source_path`` is a client-supplied object-store key; blindly trusting it
    would allow a caller to point an import at another user's namespace (or
    outside the ``novel/`` prefix entirely).
    """
    if source_path is None:
        return None
    path = source_path.strip()
    if not path:
        return None
    normalized = path.replace("\\", "/")
    first_segment = normalized.split("/", 1)[0]
    if normalized.startswith("/") or first_segment.endswith(":"):
        raise ValidationException("source_path must be a relative object path", {"source_path": source_path})
    segments = [seg for seg in normalized.split("/") if seg not in ("", ".")]
    if any(seg == ".." for seg in segments):
        raise ValidationException("source_path must not contain '..' segments", {"source_path": source_path})
    return "/".join(segments)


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
        """Create a pending import job.

        Validates the client-supplied source before persisting: the filename
        must pass the same extension whitelist / size limit as a regular upload,
        and ``source_path`` (when given) must stay inside the ``novel/``
        namespace. Unknown ``file_size`` is treated as 0 (the object store
        enforces the real limit again when the file is read).
        """
        await self._ensure_project_owner(project_id, user_id)

        filename = (source_filename or "").strip()
        if not filename:
            raise ValidationException("source_filename is required")
        if len(filename) > MAX_SOURCE_FILENAME_LENGTH:
            raise ValidationException("source_filename is too long", {"max_length": MAX_SOURCE_FILENAME_LENGTH})
        if "/" in filename or "\\" in filename:
            raise ValidationException("source_filename must be a bare filename", {"source_filename": source_filename})
        if not source_format or not source_format.strip():
            raise ValidationException("source_format is required")
        fmt = source_format.strip()

        declared_size = 0
        if isinstance(options, dict) and options.get("file_size") is not None:
            try:
                declared_size = int(options["file_size"])
            except (TypeError, ValueError):
                raise ValidationException("options.file_size must be an integer")

        # Reuse the document service validator so import sources obey the same
        # extension whitelist and size cap as the regular upload flow, instead
        # of re-implementing (and drifting from) that policy here.
        from aperag.service.document_service import document_service

        document_service._validate_file(filename, declared_size)

        job = NovelImportJob(
            project_id=project_id,
            source_path=_normalize_source_path(source_path),
            source_filename=filename,
            source_format=fmt,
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

    async def fail_stale_jobs(self, timeout_seconds: int = DEFAULT_STALE_JOB_TIMEOUT_SECONDS, limit: int = 100) -> dict:
        """Fail import jobs abandoned in a non-terminal status (worker crash).

        A job that is claimed (``RUNNING``) by a worker that then crashes would
        otherwise stay in flight forever; this makes the failure observable and
        the job retryable instead of silently stuck.
        """
        cutoff = utc_now() - timedelta(seconds=timeout_seconds)
        stale = await self.db_ops.list_stale_novel_import_jobs(
            statuses=[ImportJobStatus.PENDING, ImportJobStatus.RUNNING],
            older_than=cutoff,
            limit=limit,
        )
        failed = 0
        for job in stale:
            updated = await self.db_ops.update_novel_import_job(
                job.id,
                {
                    "status": ImportJobStatus.FAILED,
                    "error_message": "import job abandoned (no worker progress); marked failed by reconciler",
                    "completed_at": utc_now(),
                },
            )
            if updated is not None:
                failed += 1
        return {"candidates": len(stale), "failed": failed}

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
