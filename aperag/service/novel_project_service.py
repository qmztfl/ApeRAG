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

"""Business service for novel projects."""

import logging
from dataclasses import dataclass
from typing import Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.models import CollectionStatus, CollectionType
from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelCollectionAlreadyLinkedException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.models import NovelProject, NovelProjectStatus

logger = logging.getLogger(__name__)

DEFAULT_PROJECT_PAGE_SIZE = 20
MAX_PROJECT_PAGE_SIZE = 100

PATCHABLE_PROJECT_FIELDS = {"title", "description", "genre", "settings"}


@dataclass(frozen=True)
class NovelProjectPage:
    """One page of projects plus the pagination metadata used by the API."""

    items: list[NovelProject]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NovelProjectService:
    def __init__(self, session: AsyncSession = None):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    async def _validate_collection(self, collection_id: str, user_id: str) -> None:
        """Ensure a to-be-linked collection exists, is owned by ``user_id`` and usable.

        ``query_collection`` already scopes the lookup to the owner and excludes
        soft-deleted rows, so a collection owned by a different user is
        indistinguishable from a missing one (no cross-user information leak).
        """
        collection = await self.db_ops.query_collection(user_id, collection_id)
        if collection is None:
            raise NovelInvalidOperationException(
                "collection not found or not owned by user",
                {"collection_id": collection_id},
            )
        if collection.type != CollectionType.DOCUMENT or collection.status != CollectionStatus.ACTIVE:
            raise NovelInvalidOperationException(
                "collection must be an active document collection",
                {
                    "collection_id": collection_id,
                    "collection_type": collection.type,
                    "collection_status": collection.status,
                },
            )

    async def create_project(
        self,
        user_id: str,
        title: str,
        description: Optional[str] = None,
        genre: Optional[str] = None,
        settings: Optional[dict] = None,
        collection_id: Optional[str] = None,
    ) -> NovelProject:
        """Create a novel project owned by ``user_id``."""
        if not title or not title.strip():
            raise ValidationException("title is required")

        if collection_id:
            await self._validate_collection(collection_id, user_id)
            existing = await self.db_ops.get_novel_project_by_collection_id(collection_id)
            if existing is not None:
                raise NovelCollectionAlreadyLinkedException(collection_id)

        project = NovelProject(
            user_id=user_id,
            title=title.strip(),
            description=description,
            genre=genre,
            settings=settings if settings is not None else {},
            collection_id=collection_id,
        )
        try:
            return await self.db_ops.create_novel_project(project)
        except IntegrityError as exc:
            # Unique constraint on collection_id; only reachable under a race.
            if collection_id:
                raise NovelCollectionAlreadyLinkedException(collection_id) from exc
            raise

    async def get_project(self, project_id: str, user_id: str) -> NovelProject:
        """Get a project owned by ``user_id`` or raise ``NovelProjectNotFoundException``."""
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)
        return project

    async def list_projects(
        self, user_id: str, status=None, page: int = 1, page_size: int = 20
    ) -> Tuple[list[NovelProject], int]:
        return await self.db_ops.list_novel_projects_by_user(
            user_id=user_id, status=status, page=page, page_size=page_size
        )

    async def list_projects_page(
        self,
        user_id: str,
        status=None,
        page: int = 1,
        page_size: int = DEFAULT_PROJECT_PAGE_SIZE,
    ) -> NovelProjectPage:
        """List projects with validated pagination and API-ready metadata.

        This is additive: :meth:`list_projects` keeps its existing
        ``(items, total)`` contract for current callers.
        """
        page, page_size = self._validate_pagination(page, page_size)
        status = self._coerce_project_status(status)

        items, total = await self.list_projects(
            user_id=user_id,
            status=status.value if status is not None else None,
            page=page,
            page_size=page_size,
        )

        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        return NovelProjectPage(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            has_next=page < total_pages,
            has_prev=page > 1,
        )

    @staticmethod
    def _validate_pagination(page: int, page_size: int) -> Tuple[int, int]:
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValidationException("page must be a positive integer", {"page": page})
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValidationException("page_size must be a positive integer", {"page_size": page_size})
        if page_size > MAX_PROJECT_PAGE_SIZE:
            raise ValidationException(
                "page_size exceeds the maximum",
                {"page_size": page_size, "max": MAX_PROJECT_PAGE_SIZE},
            )
        return page, page_size

    @staticmethod
    def _coerce_project_status(status) -> Optional[NovelProjectStatus]:
        if status is None:
            return None
        if isinstance(status, NovelProjectStatus):
            return status
        if isinstance(status, str):
            try:
                return NovelProjectStatus(status)
            except ValueError as exc:
                raise ValidationException(
                    "status must be one of DRAFT, ACTIVE, ARCHIVED",
                    {"status": status},
                ) from exc
        raise ValidationException(
            "status must be one of DRAFT, ACTIVE, ARCHIVED",
            {"status": status},
        )

    async def update_project(
        self,
        project_id: str,
        user_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        genre: Optional[str] = None,
        status=None,
        settings: Optional[dict] = None,
        collection_id: Optional[str] = None,
    ) -> NovelProject:
        """Update mutable project fields. ``None`` means "no change"."""
        if title is not None and not title.strip():
            raise ValidationException("title must not be empty")

        if collection_id:
            await self._validate_collection(collection_id, user_id)
            existing = await self.db_ops.get_novel_project_by_collection_id(collection_id)
            if existing is not None and existing.id != project_id:
                raise NovelCollectionAlreadyLinkedException(collection_id)

        values = {
            "title": title.strip() if title else None,
            "description": description,
            "genre": genre,
            "status": status,
            "settings": settings,
            "collection_id": collection_id,
        }
        try:
            project = await self.db_ops.update_novel_project(project_id, user_id, values)
        except IntegrityError as exc:
            if collection_id:
                raise NovelCollectionAlreadyLinkedException(collection_id) from exc
            raise

        if project is None:
            raise NovelProjectNotFoundException(project_id)
        return project

    async def patch_project(self, project_id: str, user_id: str, values: dict) -> NovelProject:
        """Partially update mutable project fields.

        Keys absent from ``values`` are left untouched, while an explicit
        ``None`` clears the corresponding nullable column.
        """
        unknown = set(values) - PATCHABLE_PROJECT_FIELDS
        if unknown:
            raise ValidationException("unsupported project fields", {"fields": sorted(unknown)})

        if "title" in values:
            title = values["title"]
            if title is None or not title.strip():
                raise ValidationException("title must not be empty")
            values = {**values, "title": title.strip()}

        project = await self.db_ops.patch_novel_project(project_id, user_id, values)
        if project is None:
            raise NovelProjectNotFoundException(project_id)
        return project

    async def delete_project(self, project_id: str, user_id: str) -> None:
        """Soft delete a project. Chapters and revisions are retained."""
        deleted = await self.db_ops.soft_delete_novel_project(project_id, user_id)
        if not deleted:
            raise NovelProjectNotFoundException(project_id)


novel_project_service = NovelProjectService()
