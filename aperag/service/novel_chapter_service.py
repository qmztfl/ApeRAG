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

"""Business service for novel chapters."""

import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelChapterNumberConflictException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelVolumeNotFoundException,
    ValidationException,
)
from aperag.novel.models import NovelChapter, NovelChapterStatus

logger = logging.getLogger(__name__)

DEFAULT_CHAPTER_PAGE_SIZE = 20
MAX_CHAPTER_PAGE_SIZE = 100

#: Sentinel for "the caller did not provide this field".
#:
#: Distinguishing "not provided" from "explicitly ``None``" is required for
#: ``volume_id``: ``volume_id=UNSET`` leaves the volume unchanged, while
#: ``volume_id=None`` moves the chapter out of its volume. The same mechanism
#: lets ``summary=None`` clear the summary without touching other fields.
UNSET = object()


@dataclass(frozen=True)
class NovelChapterPage:
    """One page of chapters plus the pagination metadata used by the API."""

    items: list[NovelChapter]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NovelChapterService:
    def __init__(self, session: AsyncSession = None):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)

    async def _ensure_project_owner(self, project_id: str, user_id: str) -> None:
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

    async def _resolve_chapter(self, chapter_id: str, user_id: str) -> NovelChapter:
        """Load a chapter and verify the user owns its project."""
        chapter = await self.db_ops.get_novel_chapter(chapter_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)
        # A non-owner must not learn that the chapter exists.
        project = await self.db_ops.get_novel_project_by_id(chapter.project_id, user_id)
        if project is None:
            raise NovelChapterNotFoundException(chapter_id)
        return chapter

    async def _validate_volume(self, project_id: str, volume_id: str) -> None:
        """Ensure a chapter's target volume belongs to the same project."""
        if volume_id is None:
            return
        volume = await self.db_ops.get_novel_volume(volume_id, project_id)
        if volume is None:
            raise NovelVolumeNotFoundException(volume_id)

    async def create_chapter(
        self,
        project_id: str,
        user_id: str,
        title: str,
        chapter_number: Optional[int] = None,
        volume_id: Optional[str] = None,
        summary: Optional[str] = None,
        sort_order: Optional[int] = None,
    ) -> NovelChapter:
        """Create a chapter. ``chapter_number`` is auto-assigned when omitted."""
        await self._ensure_project_owner(project_id, user_id)
        if not title or not title.strip():
            raise ValidationException("title is required")
        await self._validate_volume(project_id, volume_id)

        if chapter_number is None:
            chapter_number = await self.db_ops.max_novel_chapter_number(project_id) + 1
        elif await self.db_ops.novel_chapter_number_exists(project_id, chapter_number):
            raise NovelChapterNumberConflictException(project_id, chapter_number)

        if sort_order is None:
            sort_order = await self.db_ops.max_novel_chapter_sort_order(project_id) + 1

        chapter = NovelChapter(
            project_id=project_id,
            volume_id=volume_id,
            chapter_number=chapter_number,
            title=title.strip(),
            summary=summary,
            sort_order=sort_order,
        )
        try:
            return await self.db_ops.create_novel_chapter(chapter)
        except IntegrityError as exc:
            raise NovelChapterNumberConflictException(project_id, chapter_number) from exc

    async def get_chapter(self, chapter_id: str, user_id: str) -> NovelChapter:
        return await self._resolve_chapter(chapter_id, user_id)

    async def get_project_chapter(self, project_id: str, chapter_id: str, user_id: str) -> NovelChapter:
        """Load a chapter scoped to a project owned by ``user_id``.

        The project is resolved first, so a missing / soft-deleted / foreign
        project is reported exactly like the list and create endpoints, and a
        chapter that belongs to another project is indistinguishable from a
        missing one (no cross-project information leak).
        """
        await self._ensure_project_owner(project_id, user_id)
        chapter = await self.db_ops.get_novel_chapter(chapter_id, project_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)
        return chapter

    async def list_chapters(
        self,
        project_id: str,
        user_id: str,
        volume_id: Optional[str] = None,
        status=None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[list[NovelChapter], int]:
        await self._ensure_project_owner(project_id, user_id)
        return await self.db_ops.list_novel_chapters_by_project(
            project_id=project_id, volume_id=volume_id, status=status, page=page, page_size=page_size
        )

    async def list_chapters_page(
        self,
        project_id: str,
        user_id: str,
        volume_id: Optional[str] = None,
        status=None,
        page: int = 1,
        page_size: int = DEFAULT_CHAPTER_PAGE_SIZE,
    ) -> NovelChapterPage:
        """List chapters with validated pagination and API-ready metadata.

        This is additive: :meth:`list_chapters` keeps its existing
        ``(items, total)`` contract for current callers.
        """
        page, page_size = self._validate_pagination(page, page_size)
        status = self._coerce_chapter_status(status)

        items, total = await self.list_chapters(
            project_id,
            user_id,
            volume_id=volume_id,
            status=status.value if status is not None else None,
            page=page,
            page_size=page_size,
        )

        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        return NovelChapterPage(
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
        if page_size > MAX_CHAPTER_PAGE_SIZE:
            raise ValidationException(
                "page_size exceeds the maximum",
                {"page_size": page_size, "max": MAX_CHAPTER_PAGE_SIZE},
            )
        return page, page_size

    @staticmethod
    def _coerce_chapter_status(status) -> Optional[NovelChapterStatus]:
        if status is None:
            return None
        if isinstance(status, NovelChapterStatus):
            return status
        if isinstance(status, str):
            try:
                return NovelChapterStatus(status)
            except ValueError as exc:
                raise ValidationException(
                    "status must be one of DRAFT, ACTIVE, ARCHIVED",
                    {"status": status},
                ) from exc
        raise ValidationException(
            "status must be one of DRAFT, ACTIVE, ARCHIVED",
            {"status": status},
        )

    async def update_chapter(
        self,
        chapter_id: str,
        user_id: str,
        title=UNSET,
        summary=UNSET,
        status=UNSET,
        chapter_number=UNSET,
        volume_id=UNSET,
        sort_order=UNSET,
    ) -> NovelChapter:
        """Partially update chapter metadata.

        Omitted fields are left untouched while an explicit ``None`` clears a
        nullable field, so ``volume_id=None`` is an explicit "move this chapter
        out of its volume" operation rather than a no-op. Fields that are NOT
        NULL in the model (title / status / chapter_number / sort_order) reject
        an explicit ``None`` instead of silently ignoring it.
        """
        chapter = await self._resolve_chapter(chapter_id, user_id)

        values = {}
        if title is not UNSET:
            if title is None or not title.strip():
                raise ValidationException("title must not be empty")
            values["title"] = title.strip()
        if summary is not UNSET:
            values["summary"] = summary
        if status is not UNSET:
            values["status"] = self._coerce_chapter_status(status)
        if chapter_number is not UNSET:
            if isinstance(chapter_number, bool) or not isinstance(chapter_number, int):
                raise ValidationException("chapter_number must be an integer", {"chapter_number": chapter_number})
            if chapter_number != chapter.chapter_number:
                if await self.db_ops.novel_chapter_number_exists(
                    chapter.project_id, chapter_number, exclude_id=chapter_id
                ):
                    raise NovelChapterNumberConflictException(chapter.project_id, chapter_number)
            values["chapter_number"] = chapter_number
        if volume_id is not UNSET:
            # ``None`` is allowed and detaches the chapter; a real id must belong
            # to the same project, otherwise the move would cross projects.
            await self._validate_volume(chapter.project_id, volume_id)
            values["volume_id"] = volume_id
        if sort_order is not UNSET:
            if isinstance(sort_order, bool) or not isinstance(sort_order, int) or sort_order < 0:
                raise ValidationException("sort_order must be a non-negative integer", {"sort_order": sort_order})
            values["sort_order"] = sort_order

        if not values:
            return chapter

        try:
            updated = await self.db_ops.update_novel_chapter(chapter_id, chapter.project_id, values)
        except IntegrityError as exc:
            conflict_number = chapter_number if chapter_number is not UNSET else None
            raise NovelChapterNumberConflictException(chapter.project_id, conflict_number) from exc

        if updated is None:
            raise NovelChapterNotFoundException(chapter_id)
        return updated

    async def delete_chapter(self, chapter_id: str, user_id: str) -> None:
        """Soft delete a chapter. Its revision history is preserved.

        The repository also retires the chapter's mirror Document (its indexes
        are marked for deletion, the body objects are kept), so a deleted chapter
        stops being retrievable; the existing index reconciler performs the
        physical index cleanup, no broker call is made from this request.
        """
        chapter = await self._resolve_chapter(chapter_id, user_id)
        deleted = await self.db_ops.soft_delete_novel_chapter(chapter_id, chapter.project_id)
        if not deleted:
            raise NovelChapterNotFoundException(chapter_id)

    async def reorder_chapters(
        self,
        project_id: str,
        user_id: str,
        ordered_ids: List[str],
        volume_id: Optional[str] = None,
    ) -> int:
        """Reorder chapters. ``ordered_ids`` must be a permutation of the scope."""
        await self._ensure_project_owner(project_id, user_id)
        chapters = await self.db_ops.list_novel_chapters_for_reorder(project_id, volume_id=volume_id)
        existing_ids = {c.id for c in chapters}
        if set(ordered_ids) != existing_ids or len(ordered_ids) != len(existing_ids):
            raise NovelInvalidOperationException(
                "ordered_ids must contain exactly the chapters in scope",
                {"project_id": project_id, "volume_id": volume_id},
            )
        updated = await self.db_ops.reorder_novel_chapters(project_id, ordered_ids)
        if updated != len(ordered_ids):
            raise NovelInvalidOperationException(
                "failed to reorder all chapters", {"project_id": project_id, "updated": updated}
            )
        return updated


novel_chapter_service = NovelChapterService()
