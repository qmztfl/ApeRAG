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

"""Novel module repositories.

The repositories follow the ApeRAG ``AsyncRepositoryProtocol`` mixin convention:
they are assembled into :class:`aperag.db.ops.AsyncDatabaseOps`. A mixin method:

- opens its own transaction via ``execute_with_transaction`` for writes, or a
  read-only session via ``_execute_query`` for reads;
- returns ``None`` / ``False`` / ``0`` instead of raising, so that the service
  layer owns the translation into business exceptions;
- never performs ownership resolution or any other business decision beyond a
  simple ``project_id`` filter.

The only "rich" method is :meth:`AsyncChapterRevisionRepositoryMixin.create_chapter_revision_atomic`,
which encapsulates the row lock + append-only insert + compare-and-swap update
that must happen atomically to keep revision numbers concurrency safe.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.models import Document, DocumentStatus
from aperag.db.repositories.base import AsyncRepositoryProtocol
from aperag.novel import knowledge_models as knowledge
from aperag.novel.models import (
    ChapterRevision,
    DocumentSyncStatus,
    NovelChapter,
    NovelImportJob,
    NovelProject,
    NovelVolume,
)
from aperag.utils.utils import utc_now

# --------------------------------------------------------------------------- #
# Revision write result
# --------------------------------------------------------------------------- #

REVISION_WRITE_CREATED = "created"
REVISION_WRITE_UNCHANGED = "unchanged"
REVISION_WRITE_CONFLICT = "conflict"
REVISION_WRITE_NOT_FOUND = "not_found"


@dataclass
class RevisionWriteResult:
    """Outcome of an atomic revision write.

    ``status`` is one of the ``REVISION_WRITE_*`` constants. ``revision`` is set
    for the ``created`` and ``unchanged`` cases.
    """

    status: str
    revision: Optional[ChapterRevision] = None


class AsyncNovelProjectRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_project(self, project: NovelProject) -> NovelProject:
        """Create a novel project and return the refreshed instance."""

        async def _operation(session: AsyncSession):
            session.add(project)
            await session.flush()
            await session.refresh(project)
            return project

        return await self.execute_with_transaction(_operation)

    async def get_novel_project_by_id(self, project_id: str, user_id: str) -> Optional[NovelProject]:
        """Get an active project owned by ``user_id``; ``None`` means missing or not owned."""

        async def _query(session: AsyncSession):
            stmt = select(NovelProject).where(
                NovelProject.id == project_id,
                NovelProject.user_id == user_id,
                NovelProject.gmt_deleted.is_(None),
            )
            result = await session.execute(stmt)
            return result.scalars().first()

        return await self._execute_query(_query)

    async def get_novel_project_by_collection_id(self, collection_id: str) -> Optional[NovelProject]:
        """Get the (single) project linked to a dedicated collection."""

        async def _query(session: AsyncSession):
            stmt = select(NovelProject).where(
                NovelProject.collection_id == collection_id,
                NovelProject.gmt_deleted.is_(None),
            )
            result = await session.execute(stmt)
            return result.scalars().first()

        return await self._execute_query(_query)

    async def list_novel_project_ids_by_user(self, user_id: str) -> List[str]:
        """List the ids of all active projects owned by ``user_id`` (for scoped GC)."""

        async def _query(session: AsyncSession):
            stmt = select(NovelProject.id).where(
                NovelProject.user_id == user_id,
                NovelProject.gmt_deleted.is_(None),
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_novel_project_owners(self) -> List[Tuple[str, str]]:
        """List ``(project_id, user_id)`` for all active projects (background maintenance)."""

        async def _query(session: AsyncSession):
            stmt = select(NovelProject.id, NovelProject.user_id).where(NovelProject.gmt_deleted.is_(None))
            result = await session.execute(stmt)
            return [(row[0], row[1]) for row in result.all()]

        return await self._execute_query(_query)

    async def list_novel_projects_by_user(
        self, user_id: str, status=None, page: int = 1, page_size: int = 20
    ) -> Tuple[list[NovelProject], int]:
        """List active projects owned by ``user_id`` with pagination."""

        async def _query(session: AsyncSession):
            conditions = [NovelProject.user_id == user_id, NovelProject.gmt_deleted.is_(None)]
            if status is not None:
                conditions.append(NovelProject.status == status)

            stmt = (
                select(NovelProject)
                .where(*conditions)
                .order_by(NovelProject.gmt_created.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            result = await session.execute(stmt)
            items = list(result.scalars().all())
            total = await session.scalar(select(func.count(NovelProject.id)).where(*conditions))
            return items, total

        return await self._execute_query(_query)

    async def update_novel_project(
        self, project_id: str, user_id: str, values: Dict[str, object]
    ) -> Optional[NovelProject]:
        """Update mutable project fields. ``None`` values are treated as "no change"."""

        async def _operation(session: AsyncSession):
            stmt = select(NovelProject).where(
                NovelProject.id == project_id,
                NovelProject.user_id == user_id,
                NovelProject.gmt_deleted.is_(None),
            )
            result = await session.execute(stmt)
            project = result.scalars().first()
            if project is None:
                return None

            for key, value in values.items():
                if value is not None:
                    setattr(project, key, value)

            await session.flush()
            await session.refresh(project)
            return project

        return await self.execute_with_transaction(_operation)

    async def soft_delete_novel_project(self, project_id: str, user_id: str) -> bool:
        """Soft delete a project owned by ``user_id``. Returns ``False`` when not found."""

        async def _operation(session: AsyncSession):
            stmt = select(NovelProject).where(
                NovelProject.id == project_id,
                NovelProject.user_id == user_id,
                NovelProject.gmt_deleted.is_(None),
            )
            result = await session.execute(stmt)
            project = result.scalars().first()
            if project is None:
                return False

            project.gmt_deleted = utc_now()
            await session.flush()
            return True

        return await self.execute_with_transaction(_operation)


class AsyncNovelVolumeRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_volume(self, volume: NovelVolume) -> NovelVolume:
        async def _operation(session: AsyncSession):
            session.add(volume)
            await session.flush()
            await session.refresh(volume)
            return volume

        return await self.execute_with_transaction(_operation)

    async def get_novel_volume(self, volume_id: str, project_id: Optional[str] = None) -> Optional[NovelVolume]:
        """Get a volume, optionally constrained to a project (defence in depth)."""

        async def _query(session: AsyncSession):
            conditions = [NovelVolume.id == volume_id]
            if project_id is not None:
                conditions.append(NovelVolume.project_id == project_id)
            stmt = select(NovelVolume).where(*conditions)
            result = await session.execute(stmt)
            return result.scalars().first()

        return await self._execute_query(_query)

    async def list_novel_volumes_by_project(self, project_id: str) -> list[NovelVolume]:
        async def _query(session: AsyncSession):
            stmt = (
                select(NovelVolume)
                .where(NovelVolume.project_id == project_id)
                .order_by(NovelVolume.sort_order.asc(), NovelVolume.gmt_created.asc())
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def update_novel_volume(
        self, volume_id: str, project_id: str, values: Dict[str, object]
    ) -> Optional[NovelVolume]:
        async def _operation(session: AsyncSession):
            stmt = select(NovelVolume).where(NovelVolume.id == volume_id, NovelVolume.project_id == project_id)
            result = await session.execute(stmt)
            volume = result.scalars().first()
            if volume is None:
                return None

            for key, value in values.items():
                if value is not None:
                    setattr(volume, key, value)

            await session.flush()
            await session.refresh(volume)
            return volume

        return await self.execute_with_transaction(_operation)

    async def delete_novel_volume(self, volume_id: str, project_id: str) -> bool:
        """Hard delete a volume and detach its chapters (``volume_id`` -> NULL)."""

        async def _operation(session: AsyncSession):
            stmt = select(NovelVolume).where(NovelVolume.id == volume_id, NovelVolume.project_id == project_id)
            result = await session.execute(stmt)
            volume = result.scalars().first()
            if volume is None:
                return False

            # Detach chapters explicitly so the behaviour is identical on every
            # dialect (SQLite does not enforce the FK ON DELETE SET NULL rule).
            detach_stmt = (
                update(NovelChapter)
                .where(NovelChapter.volume_id == volume_id, NovelChapter.project_id == project_id)
                .values(volume_id=None, gmt_updated=utc_now())
            )
            await session.execute(detach_stmt)

            await session.delete(volume)
            await session.flush()
            return True

        return await self.execute_with_transaction(_operation)

    async def reorder_novel_volumes(self, project_id: str, ordered_ids: list[str]) -> int:
        """Assign ``sort_order`` following ``ordered_ids``; returns rows updated."""

        async def _operation(session: AsyncSession):
            updated = 0
            for index, volume_id in enumerate(ordered_ids):
                stmt = (
                    update(NovelVolume)
                    .where(NovelVolume.id == volume_id, NovelVolume.project_id == project_id)
                    .values(sort_order=index, gmt_updated=utc_now())
                )
                result = await session.execute(stmt)
                updated += result.rowcount or 0
            return updated

        return await self.execute_with_transaction(_operation)

    async def max_novel_volume_number(self, project_id: str) -> int:
        """Return the highest ``volume_number`` in a project (0 when none)."""

        async def _query(session: AsyncSession):
            stmt = select(func.max(NovelVolume.volume_number)).where(NovelVolume.project_id == project_id)
            return await session.scalar(stmt) or 0

        return await self._execute_query(_query)

    async def max_novel_volume_sort_order(self, project_id: str) -> int:
        async def _query(session: AsyncSession):
            stmt = select(func.max(NovelVolume.sort_order)).where(NovelVolume.project_id == project_id)
            return await session.scalar(stmt) or 0

        return await self._execute_query(_query)

    async def novel_volume_number_exists(
        self, project_id: str, volume_number: int, exclude_id: Optional[str] = None
    ) -> bool:
        async def _query(session: AsyncSession):
            conditions = [NovelVolume.project_id == project_id, NovelVolume.volume_number == volume_number]
            if exclude_id is not None:
                conditions.append(NovelVolume.id != exclude_id)
            stmt = select(func.count(NovelVolume.id)).where(*conditions)
            return (await session.scalar(stmt) or 0) > 0

        return await self._execute_query(_query)


class AsyncNovelChapterRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_chapter(self, chapter: NovelChapter) -> NovelChapter:
        async def _operation(session: AsyncSession):
            session.add(chapter)
            await session.flush()
            await session.refresh(chapter)
            return chapter

        return await self.execute_with_transaction(_operation)

    async def get_novel_chapter(self, chapter_id: str, project_id: Optional[str] = None) -> Optional[NovelChapter]:
        """Get an active chapter, optionally constrained to a project.

        When ``project_id`` is omitted the caller is responsible for resolving
        ownership (used by body/revision flows that start from a chapter id).
        """

        async def _query(session: AsyncSession):
            conditions = [NovelChapter.id == chapter_id, NovelChapter.gmt_deleted.is_(None)]
            if project_id is not None:
                conditions.append(NovelChapter.project_id == project_id)
            stmt = select(NovelChapter).where(*conditions)
            result = await session.execute(stmt)
            return result.scalars().first()

        return await self._execute_query(_query)

    async def list_novel_chapters_by_project(
        self,
        project_id: str,
        volume_id: Optional[str] = None,
        status=None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[list[NovelChapter], int]:
        async def _query(session: AsyncSession):
            conditions = [NovelChapter.project_id == project_id, NovelChapter.gmt_deleted.is_(None)]
            if volume_id is not None:
                conditions.append(NovelChapter.volume_id == volume_id)
            if status is not None:
                conditions.append(NovelChapter.status == status)

            stmt = (
                select(NovelChapter)
                .where(*conditions)
                .order_by(NovelChapter.sort_order.asc(), NovelChapter.chapter_number.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            result = await session.execute(stmt)
            items = list(result.scalars().all())
            total = await session.scalar(select(func.count(NovelChapter.id)).where(*conditions))
            return items, total

        return await self._execute_query(_query)

    async def list_novel_chapters_for_reorder(
        self, project_id: str, volume_id: Optional[str] = None
    ) -> list[NovelChapter]:
        async def _query(session: AsyncSession):
            conditions = [NovelChapter.project_id == project_id, NovelChapter.gmt_deleted.is_(None)]
            if volume_id is not None:
                conditions.append(NovelChapter.volume_id == volume_id)
            stmt = (
                select(NovelChapter)
                .where(*conditions)
                .order_by(NovelChapter.sort_order.asc(), NovelChapter.chapter_number.asc())
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def update_novel_chapter(
        self, chapter_id: str, project_id: str, values: Dict[str, object]
    ) -> Optional[NovelChapter]:
        async def _operation(session: AsyncSession):
            stmt = select(NovelChapter).where(
                NovelChapter.id == chapter_id,
                NovelChapter.project_id == project_id,
                NovelChapter.gmt_deleted.is_(None),
            )
            result = await session.execute(stmt)
            chapter = result.scalars().first()
            if chapter is None:
                return None

            for key, value in values.items():
                if value is not None:
                    setattr(chapter, key, value)

            await session.flush()
            await session.refresh(chapter)
            return chapter

        return await self.execute_with_transaction(_operation)

    async def soft_delete_novel_chapter(self, chapter_id: str, project_id: str) -> bool:
        """Soft delete a chapter. Revisions are intentionally left untouched."""

        async def _operation(session: AsyncSession):
            stmt = select(NovelChapter).where(
                NovelChapter.id == chapter_id,
                NovelChapter.project_id == project_id,
                NovelChapter.gmt_deleted.is_(None),
            )
            result = await session.execute(stmt)
            chapter = result.scalars().first()
            if chapter is None:
                return False

            chapter.gmt_deleted = utc_now()
            await session.flush()
            return True

        return await self.execute_with_transaction(_operation)

    async def reorder_novel_chapters(self, project_id: str, ordered_ids: list[str]) -> int:
        async def _operation(session: AsyncSession):
            updated = 0
            for index, chapter_id in enumerate(ordered_ids):
                stmt = (
                    update(NovelChapter)
                    .where(
                        NovelChapter.id == chapter_id,
                        NovelChapter.project_id == project_id,
                        NovelChapter.gmt_deleted.is_(None),
                    )
                    .values(sort_order=index, gmt_updated=utc_now())
                )
                result = await session.execute(stmt)
                updated += result.rowcount or 0
            return updated

        return await self.execute_with_transaction(_operation)

    async def max_novel_chapter_number(self, project_id: str) -> int:
        """Highest ``chapter_number`` among active chapters (0 when none)."""

        async def _query(session: AsyncSession):
            stmt = select(func.max(NovelChapter.chapter_number)).where(
                NovelChapter.project_id == project_id, NovelChapter.gmt_deleted.is_(None)
            )
            return await session.scalar(stmt) or 0

        return await self._execute_query(_query)

    async def max_novel_chapter_sort_order(self, project_id: str) -> int:
        async def _query(session: AsyncSession):
            stmt = select(func.max(NovelChapter.sort_order)).where(
                NovelChapter.project_id == project_id, NovelChapter.gmt_deleted.is_(None)
            )
            return await session.scalar(stmt) or 0

        return await self._execute_query(_query)

    async def novel_chapter_number_exists(
        self, project_id: str, chapter_number: int, exclude_id: Optional[str] = None
    ) -> bool:
        """Check the active-chapter partial unique index (soft-deleted numbers are reusable)."""

        async def _query(session: AsyncSession):
            conditions = [
                NovelChapter.project_id == project_id,
                NovelChapter.chapter_number == chapter_number,
                NovelChapter.gmt_deleted.is_(None),
            ]
            if exclude_id is not None:
                conditions.append(NovelChapter.id != exclude_id)
            stmt = select(func.count(NovelChapter.id)).where(*conditions)
            return (await session.scalar(stmt) or 0) > 0

        return await self._execute_query(_query)

    async def count_novel_chapters(self, project_id: str) -> int:
        async def _query(session: AsyncSession):
            stmt = select(func.count(NovelChapter.id)).where(
                NovelChapter.project_id == project_id, NovelChapter.gmt_deleted.is_(None)
            )
            return await session.scalar(stmt) or 0

        return await self._execute_query(_query)

    # ------------------------------------------------------------------ #
    # Mirror Document synchronization
    # ------------------------------------------------------------------ #
    async def upsert_chapter_document(
        self,
        *,
        chapter_id: str,
        project_id: str,
        revision_id: str,
        user: str,
        collection_id: str,
        document_name: str,
        content_hash: str,
        size: int,
        object_path: str,
        metadata: str,
        on_create: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> Optional[Document]:
        """Point a chapter's mirror Document at ``revision_id`` atomically.

        One chapter maps to exactly one Document (``novel_chapter.document_id``).
        This method finds that Document (or creates it) and rewrites only its
        body pointer + metadata, then links the chapter and flips its sync state
        to ``SYNCED`` — all inside one transaction.

        The chapter row is locked and its ``current_revision_id`` is compared
        against ``revision_id``; when a newer revision has already been promoted
        the method returns ``None`` and changes nothing, so a slow editor can
        never push a stale body over a newer one.

        Returns the updated/created Document, or ``None`` when the chapter is
        missing or has moved on. ``on_create`` (when provided) is awaited inside
        the same transaction, right before a brand new Document row is added, so
        the caller can enforce quotas atomically with the insert.
        """

        async def _operation(session: AsyncSession):
            stmt = (
                select(NovelChapter)
                .where(
                    NovelChapter.id == chapter_id,
                    NovelChapter.project_id == project_id,
                    NovelChapter.gmt_deleted.is_(None),
                )
                .with_for_update()
            )
            chapter = (await session.execute(stmt)).scalars().first()
            if chapter is None or chapter.current_revision_id != revision_id:
                return None

            document = None
            if chapter.document_id:
                document = (
                    (
                        await session.execute(
                            select(Document).where(
                                Document.id == chapter.document_id,
                                Document.status != DocumentStatus.DELETED,
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
            if document is None:
                # Fall back to the stable document name (covers a chapter whose
                # document_id was never persisted, or a soft-deleted document).
                document = (
                    (
                        await session.execute(
                            select(Document).where(
                                Document.user == user,
                                Document.collection_id == collection_id,
                                Document.name == document_name,
                                Document.gmt_deleted.is_(None),
                            )
                        )
                    )
                    .scalars()
                    .first()
                )

            if document is None:
                if on_create is not None:
                    # Quotas are consumed only when a new Document row is added.
                    await on_create(session)
                document = Document(
                    user=user,
                    name=document_name,
                    status=DocumentStatus.PENDING,
                    size=size,
                    collection_id=collection_id,
                    content_hash=content_hash,
                    object_path=object_path,
                    doc_metadata=metadata,
                )
                session.add(document)
            else:
                # Replace the body pointer in place. ``name`` stays stable so the
                # (collection_id, name) unique index is never violated.
                document.user = user
                document.collection_id = collection_id
                document.name = document_name
                document.size = size
                document.content_hash = content_hash
                document.object_path = object_path
                document.doc_metadata = metadata
                document.status = DocumentStatus.PENDING
                document.gmt_updated = utc_now()
                session.add(document)
            await session.flush()

            chapter.document_id = document.id
            chapter.document_synced_revision_id = revision_id
            chapter.document_sync_status = DocumentSyncStatus.SYNCED
            chapter.document_sync_error = None
            chapter.gmt_updated = utc_now()
            session.add(chapter)
            await session.flush()
            await session.refresh(document)
            return document

        return await self.execute_with_transaction(_operation)

    async def mark_novel_chapter_document_sync_failed(
        self, chapter_id: str, project_id: str, error: Optional[str]
    ) -> bool:
        """Record that the mirror Document for a chapter could not be updated.

        The chapter keeps its (already persisted) revision; later retries rely on
        the ``FAILED`` state plus the ``document_synced_revision_id`` drift.
        """

        async def _operation(session: AsyncSession):
            stmt = select(NovelChapter).where(
                NovelChapter.id == chapter_id,
                NovelChapter.project_id == project_id,
                NovelChapter.gmt_deleted.is_(None),
            )
            chapter = (await session.execute(stmt)).scalars().first()
            if chapter is None:
                return False

            chapter.document_sync_status = DocumentSyncStatus.FAILED
            chapter.document_sync_error = error
            chapter.gmt_updated = utc_now()
            session.add(chapter)
            await session.flush()
            return True

        return await self.execute_with_transaction(_operation)

    async def list_novel_chapters_pending_document_sync(self, project_id: str, limit: int = 100) -> List[NovelChapter]:
        """List chapters whose Document is behind their current revision.

        A chapter is pending when it has a body, is not soft deleted, and either
        its sync state is not ``SYNCED`` or the Document lags the current
        revision.
        """

        async def _query(session: AsyncSession):
            stmt = (
                select(NovelChapter)
                .where(
                    NovelChapter.project_id == project_id,
                    NovelChapter.gmt_deleted.is_(None),
                    NovelChapter.current_revision_id.isnot(None),
                    or_(
                        NovelChapter.document_sync_status != DocumentSyncStatus.SYNCED,
                        NovelChapter.document_synced_revision_id.is_(None),
                        NovelChapter.document_synced_revision_id != NovelChapter.current_revision_id,
                    ),
                )
                .order_by(NovelChapter.gmt_updated.asc())
                .limit(limit)
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)


class AsyncChapterRevisionRepositoryMixin(AsyncRepositoryProtocol):
    async def create_chapter_revision(self, revision: ChapterRevision) -> ChapterRevision:
        """Create a revision directly (no concurrency guard); mainly for internal/import use."""

        async def _operation(session: AsyncSession):
            session.add(revision)
            await session.flush()
            await session.refresh(revision)
            return revision

        return await self.execute_with_transaction(_operation)

    async def get_chapter_revision(self, revision_id: str) -> Optional[ChapterRevision]:
        async def _query(session: AsyncSession):
            stmt = select(ChapterRevision).where(ChapterRevision.id == revision_id)
            result = await session.execute(stmt)
            return result.scalars().first()

        return await self._execute_query(_query)

    async def list_chapter_revisions_by_chapter(
        self, chapter_id: str, page: int = 1, page_size: int = 20
    ) -> Tuple[list[ChapterRevision], int]:
        async def _query(session: AsyncSession):
            conditions = [ChapterRevision.chapter_id == chapter_id]
            stmt = (
                select(ChapterRevision)
                .where(*conditions)
                .order_by(ChapterRevision.revision_number.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            result = await session.execute(stmt)
            items = list(result.scalars().all())
            total = await session.scalar(select(func.count(ChapterRevision.id)).where(*conditions))
            return items, total

        return await self._execute_query(_query)

    async def count_chapter_revisions(self, chapter_id: str) -> int:
        async def _query(session: AsyncSession):
            stmt = select(func.count(ChapterRevision.id)).where(ChapterRevision.chapter_id == chapter_id)
            return await session.scalar(stmt) or 0

        return await self._execute_query(_query)

    async def list_all_revision_content_paths(self, project_id: Optional[str] = None) -> List[str]:
        """List every referenced object path, optionally scoped to a project (for GC)."""

        async def _query(session: AsyncSession):
            stmt = select(ChapterRevision.content_path).where(ChapterRevision.content_path.isnot(None))
            if project_id is not None:
                stmt = stmt.join(NovelChapter, ChapterRevision.chapter_id == NovelChapter.id).where(
                    NovelChapter.project_id == project_id
                )
            stmt = stmt.distinct()
            result = await session.execute(stmt)
            return [path for path in result.scalars().all() if path]

        return await self._execute_query(_query)

    async def create_chapter_revision_atomic(
        self,
        chapter_id: str,
        project_id: str,
        revision_factory: Callable[[int], ChapterRevision],
        content_hash: str,
        expected_revision_id: Optional[str],
    ) -> RevisionWriteResult:
        """Append a revision and promote it to current, atomically.

        Steps performed inside one transaction:

        1. ``SELECT ... FOR UPDATE`` the chapter row (serialises writers);
        2. compare the chapter's current revision against ``expected_revision_id``
           (optimistic concurrency, rejects silent overwrites);
        3. short-circuit when the current content hash already equals
           ``content_hash`` (no new version is created);
        4. allocate the next ``revision_number`` (safe because the chapter row is
           locked, with the unique constraint as a backstop);
        5. insert the immutable revision, then compare-and-swap
           ``novel_chapter.current_revision_id``.

        ``revision_factory`` receives the allocated revision number and must
        return a :class:`ChapterRevision` with all content fields populated;
        ``chapter_id`` / ``revision_number`` / ``base_revision_id`` are set here.
        """

        async def _operation(session: AsyncSession):
            stmt = (
                select(NovelChapter)
                .where(
                    NovelChapter.id == chapter_id,
                    NovelChapter.project_id == project_id,
                    NovelChapter.gmt_deleted.is_(None),
                )
                .with_for_update()
            )
            result = await session.execute(stmt)
            chapter = result.scalars().first()
            if chapter is None:
                return RevisionWriteResult(REVISION_WRITE_NOT_FOUND)

            current_id = chapter.current_revision_id
            if expected_revision_id != current_id:
                return RevisionWriteResult(REVISION_WRITE_CONFLICT)

            if current_id is not None:
                current_revision = (
                    (await session.execute(select(ChapterRevision).where(ChapterRevision.id == current_id)))
                    .scalars()
                    .first()
                )
                if current_revision is not None and current_revision.content_hash == content_hash:
                    return RevisionWriteResult(REVISION_WRITE_UNCHANGED, current_revision)

            max_number = await session.scalar(
                select(func.coalesce(func.max(ChapterRevision.revision_number), 0)).where(
                    ChapterRevision.chapter_id == chapter_id
                )
            )
            revision = revision_factory((max_number or 0) + 1)
            revision.chapter_id = chapter_id
            revision.base_revision_id = current_id
            session.add(revision)
            await session.flush()

            conditions = [
                NovelChapter.id == chapter_id,
                NovelChapter.project_id == project_id,
                NovelChapter.gmt_deleted.is_(None),
            ]
            if current_id is None:
                conditions.append(NovelChapter.current_revision_id.is_(None))
            else:
                conditions.append(NovelChapter.current_revision_id == current_id)

            cas = (
                update(NovelChapter)
                .where(*conditions)
                .values(
                    current_revision_id=revision.id,
                    word_count=revision.word_count,
                    # A new current revision always invalidates the mirror Document,
                    # so mark the chapter pending in the same statement (see
                    # DocumentSyncStatus). ``document_synced_revision_id`` is left
                    # untouched so the drift remains detectable.
                    document_sync_status=DocumentSyncStatus.PENDING,
                    gmt_updated=utc_now(),
                )
            )
            cas_result = await session.execute(cas)
            if (cas_result.rowcount or 0) != 1:
                # The chapter changed under us even though we hold a lock; bail out.
                return RevisionWriteResult(REVISION_WRITE_CONFLICT)

            # Keep the identity-mapped chapter in sync (a shared session may read
            # ``current_revision_id`` again right after this call).
            await session.refresh(chapter)
            await session.refresh(revision)
            return RevisionWriteResult(REVISION_WRITE_CREATED, revision)

        return await self.execute_with_transaction(_operation)


# --------------------------------------------------------------------------- #
# Novel knowledge repositories (M2.3.1)
# --------------------------------------------------------------------------- #


async def _create_row(repository, row):
    async def _operation(session: AsyncSession):
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return row

    return await repository.execute_with_transaction(_operation)


async def _get_scoped_row(repository, model, row_id: str, project_id: Optional[str] = None):
    async def _query(session: AsyncSession):
        conditions = [model.id == row_id]
        if project_id is not None:
            conditions.append(model.project_id == project_id)
        if hasattr(model, "gmt_deleted"):
            conditions.append(model.gmt_deleted.is_(None))
        result = await session.execute(select(model).where(*conditions))
        return result.scalars().first()

    return await repository._execute_query(_query)


async def _update_scoped_row(repository, model, row_id: str, project_id: str, values: Dict[str, object]):
    protected = {"id", "project_id", "gmt_created", "gmt_updated", "gmt_deleted"}
    unknown = set(values) - set(model.__table__.columns.keys()) - protected
    immutable = set(values) & protected
    if unknown or immutable:
        raise ValueError(f"Unsupported update fields: {sorted(unknown | immutable)}")

    async def _operation(session: AsyncSession):
        conditions = [model.id == row_id, model.project_id == project_id]
        if hasattr(model, "gmt_deleted"):
            conditions.append(model.gmt_deleted.is_(None))
        result = await session.execute(select(model).where(*conditions))
        row = result.scalars().first()
        if row is None:
            return None
        for key, value in values.items():
            setattr(row, key, value)
        if hasattr(model, "gmt_updated"):
            row.gmt_updated = utc_now()
        await session.flush()
        await session.refresh(row)
        return row

    return await repository.execute_with_transaction(_operation)


async def _soft_delete_scoped_row(repository, model, row_id: str, project_id: str) -> bool:
    async def _operation(session: AsyncSession):
        result = await session.execute(
            update(model)
            .where(model.id == row_id, model.project_id == project_id, model.gmt_deleted.is_(None))
            .values(gmt_deleted=utc_now(), gmt_updated=utc_now())
        )
        return (result.rowcount or 0) == 1

    return await repository.execute_with_transaction(_operation)


class AsyncNovelEntityRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_entity(self, entity: knowledge.NovelEntity) -> knowledge.NovelEntity:
        return await _create_row(self, entity)

    async def get_novel_entity(
        self, entity_id: str, project_id: Optional[str] = None
    ) -> Optional[knowledge.NovelEntity]:
        return await _get_scoped_row(self, knowledge.NovelEntity, entity_id, project_id)

    async def get_novel_entity_by_project(self, entity_id: str, project_id: str) -> Optional[knowledge.NovelEntity]:
        return await self.get_novel_entity(entity_id, project_id)

    async def list_novel_entities(
        self, project_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[knowledge.NovelEntity]:
        async def _query(session: AsyncSession):
            stmt = (
                select(knowledge.NovelEntity)
                .where(
                    knowledge.NovelEntity.project_id == project_id,
                    knowledge.NovelEntity.gmt_deleted.is_(None),
                )
                .order_by(knowledge.NovelEntity.gmt_created.asc(), knowledge.NovelEntity.id.asc())
                .offset(offset)
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_novel_entities_by_type(
        self, project_id: str, entity_type: knowledge.NovelEntityType
    ) -> List[knowledge.NovelEntity]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntity)
                .where(
                    knowledge.NovelEntity.project_id == project_id,
                    knowledge.NovelEntity.entity_type == entity_type,
                    knowledge.NovelEntity.gmt_deleted.is_(None),
                )
                .order_by(knowledge.NovelEntity.name.asc(), knowledge.NovelEntity.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_novel_entities_by_normalized_name(
        self, project_id: str, normalized_name: str
    ) -> List[knowledge.NovelEntity]:
        """Return name matches as candidates; this does not imply identity."""

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntity)
                .where(
                    knowledge.NovelEntity.project_id == project_id,
                    knowledge.NovelEntity.normalized_name == normalized_name,
                    knowledge.NovelEntity.gmt_deleted.is_(None),
                )
                .order_by(knowledge.NovelEntity.gmt_created.asc(), knowledge.NovelEntity.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_novel_entities_by_review_status(
        self, project_id: str, review_status: knowledge.KnowledgeReviewStatus
    ) -> List[knowledge.NovelEntity]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntity)
                .where(
                    knowledge.NovelEntity.project_id == project_id,
                    knowledge.NovelEntity.review_status == review_status,
                    knowledge.NovelEntity.gmt_deleted.is_(None),
                )
                .order_by(knowledge.NovelEntity.gmt_created.asc(), knowledge.NovelEntity.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def update_novel_entity(
        self, entity_id: str, project_id: str, values: Dict[str, object]
    ) -> Optional[knowledge.NovelEntity]:
        return await _update_scoped_row(self, knowledge.NovelEntity, entity_id, project_id, values)

    async def soft_delete_novel_entity(self, entity_id: str, project_id: str) -> bool:
        return await _soft_delete_scoped_row(self, knowledge.NovelEntity, entity_id, project_id)


class AsyncNovelEntityAliasRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_entity_alias(self, alias: knowledge.NovelEntityAlias) -> knowledge.NovelEntityAlias:
        return await _create_row(self, alias)

    async def get_novel_entity_alias(
        self, alias_id: str, project_id: Optional[str] = None
    ) -> Optional[knowledge.NovelEntityAlias]:
        return await _get_scoped_row(self, knowledge.NovelEntityAlias, alias_id, project_id)

    async def list_novel_entity_aliases(
        self,
        project_id: str,
        *,
        entity_id: Optional[str] = None,
        state: Optional[knowledge.AssertionState] = None,
        include_deleted: bool = False,
    ) -> List[knowledge.NovelEntityAlias]:
        async def _query(session: AsyncSession):
            conditions = [knowledge.NovelEntityAlias.project_id == project_id]
            if entity_id is not None:
                conditions.append(knowledge.NovelEntityAlias.entity_id == entity_id)
            if state is not None:
                conditions.append(knowledge.NovelEntityAlias.state == state)
            if not include_deleted:
                conditions.append(knowledge.NovelEntityAlias.gmt_deleted.is_(None))
            result = await session.execute(
                select(knowledge.NovelEntityAlias)
                .where(*conditions)
                .order_by(knowledge.NovelEntityAlias.gmt_created.asc(), knowledge.NovelEntityAlias.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def find_active_aliases_by_normalized_name(
        self, project_id: str, normalized_alias: str
    ) -> List[knowledge.NovelEntityAlias]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntityAlias)
                .where(
                    knowledge.NovelEntityAlias.project_id == project_id,
                    knowledge.NovelEntityAlias.normalized_alias == normalized_alias,
                    knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
                    knowledge.NovelEntityAlias.gmt_deleted.is_(None),
                )
                .order_by(knowledge.NovelEntityAlias.gmt_created.asc(), knowledge.NovelEntityAlias.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def update_novel_entity_alias(
        self, alias_id: str, project_id: str, values: Dict[str, object]
    ) -> Optional[knowledge.NovelEntityAlias]:
        return await _update_scoped_row(self, knowledge.NovelEntityAlias, alias_id, project_id, values)

    async def supersede_novel_entity_alias(
        self,
        alias_id: str,
        project_id: str,
        superseded_by_alias_id: str,
        *,
        narrative_to_chapter_id: Optional[str] = None,
        narrative_to_revision_id: Optional[str] = None,
    ) -> Optional[knowledge.NovelEntityAlias]:
        async def _operation(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntityAlias).where(
                    knowledge.NovelEntityAlias.id == alias_id,
                    knowledge.NovelEntityAlias.project_id == project_id,
                    knowledge.NovelEntityAlias.gmt_deleted.is_(None),
                )
            )
            alias = result.scalars().first()
            if alias is None:
                return None
            if (
                alias.state == knowledge.AssertionState.SUPERSEDED
                and alias.superseded_by_alias_id == superseded_by_alias_id
            ):
                return alias
            if alias.state != knowledge.AssertionState.ACTIVE:
                return None
            alias.state = knowledge.AssertionState.SUPERSEDED
            alias.superseded_by_alias_id = superseded_by_alias_id
            alias.narrative_to_chapter_id = narrative_to_chapter_id
            alias.narrative_to_revision_id = narrative_to_revision_id
            alias.gmt_updated = utc_now()
            await session.flush()
            await session.refresh(alias)
            return alias

        return await self.execute_with_transaction(_operation)

    async def soft_delete_novel_entity_alias(self, alias_id: str, project_id: str) -> bool:
        return await _soft_delete_scoped_row(self, knowledge.NovelEntityAlias, alias_id, project_id)


class AsyncNovelRelationshipRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_relationship(self, relationship: knowledge.NovelRelationship) -> knowledge.NovelRelationship:
        return await _create_row(self, relationship)

    async def get_novel_relationship(
        self, relationship_id: str, project_id: Optional[str] = None
    ) -> Optional[knowledge.NovelRelationship]:
        return await _get_scoped_row(self, knowledge.NovelRelationship, relationship_id, project_id)

    async def list_novel_relationships(
        self,
        project_id: str,
        *,
        state: Optional[knowledge.AssertionState] = None,
        include_deleted: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[knowledge.NovelRelationship]:
        async def _query(session: AsyncSession):
            conditions = [knowledge.NovelRelationship.project_id == project_id]
            if state is not None:
                conditions.append(knowledge.NovelRelationship.state == state)
            if not include_deleted:
                conditions.append(knowledge.NovelRelationship.gmt_deleted.is_(None))
            stmt = (
                select(knowledge.NovelRelationship)
                .where(*conditions)
                .order_by(knowledge.NovelRelationship.gmt_created.asc(), knowledge.NovelRelationship.id.asc())
                .offset(offset)
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_relationships_by_entity(
        self,
        project_id: str,
        entity_id: str,
        *,
        active_only: bool = False,
        include_deleted: bool = False,
    ) -> List[knowledge.NovelRelationship]:
        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelRelationship.project_id == project_id,
                or_(
                    knowledge.NovelRelationship.source_entity_id == entity_id,
                    knowledge.NovelRelationship.target_entity_id == entity_id,
                ),
            ]
            if active_only:
                conditions.append(knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE)
            if not include_deleted:
                conditions.append(knowledge.NovelRelationship.gmt_deleted.is_(None))
            result = await session.execute(
                select(knowledge.NovelRelationship)
                .where(*conditions)
                .order_by(knowledge.NovelRelationship.gmt_created.asc(), knowledge.NovelRelationship.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def get_active_relationship_by_assertion_key(
        self, project_id: str, assertion_key: str
    ) -> Optional[knowledge.NovelRelationship]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelRelationship).where(
                    knowledge.NovelRelationship.project_id == project_id,
                    knowledge.NovelRelationship.assertion_key == assertion_key,
                    knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                    knowledge.NovelRelationship.gmt_deleted.is_(None),
                )
            )
            return result.scalars().first()

        return await self._execute_query(_query)

    async def update_novel_relationship(
        self, relationship_id: str, project_id: str, values: Dict[str, object]
    ) -> Optional[knowledge.NovelRelationship]:
        return await _update_scoped_row(self, knowledge.NovelRelationship, relationship_id, project_id, values)

    async def supersede_novel_relationship(
        self,
        relationship_id: str,
        project_id: str,
        superseded_by_relationship_id: str,
        *,
        narrative_to_chapter_id: Optional[str] = None,
        narrative_to_revision_id: Optional[str] = None,
    ) -> Optional[knowledge.NovelRelationship]:
        async def _operation(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelRelationship).where(
                    knowledge.NovelRelationship.id == relationship_id,
                    knowledge.NovelRelationship.project_id == project_id,
                    knowledge.NovelRelationship.gmt_deleted.is_(None),
                )
            )
            relationship = result.scalars().first()
            if relationship is None:
                return None
            if (
                relationship.state == knowledge.AssertionState.SUPERSEDED
                and relationship.superseded_by_relationship_id == superseded_by_relationship_id
            ):
                return relationship
            if relationship.state != knowledge.AssertionState.ACTIVE:
                return None
            relationship.state = knowledge.AssertionState.SUPERSEDED
            relationship.superseded_by_relationship_id = superseded_by_relationship_id
            relationship.narrative_to_chapter_id = narrative_to_chapter_id
            relationship.narrative_to_revision_id = narrative_to_revision_id
            relationship.gmt_updated = utc_now()
            await session.flush()
            await session.refresh(relationship)
            return relationship

        return await self.execute_with_transaction(_operation)

    async def soft_delete_novel_relationship(self, relationship_id: str, project_id: str) -> bool:
        return await _soft_delete_scoped_row(self, knowledge.NovelRelationship, relationship_id, project_id)

    async def create_relationship_superseding_atomic(
        self,
        relationship: knowledge.NovelRelationship,
        superseded_relationship_id: Optional[str] = None,
    ) -> Optional[knowledge.NovelRelationship]:
        """Create a relationship and supersede its predecessor as one transaction.

        The partial unique index is the final idempotency arbiter. A savepoint
        isolates its IntegrityError so the surrounding PostgreSQL transaction
        remains usable for the read-back of the winning ACTIVE assertion.
        """

        async def _operation(session: AsyncSession):
            existing = (
                (
                    await session.execute(
                        select(knowledge.NovelRelationship).where(
                            knowledge.NovelRelationship.project_id == relationship.project_id,
                            knowledge.NovelRelationship.assertion_key == relationship.assertion_key,
                            knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                            knowledge.NovelRelationship.gmt_deleted.is_(None),
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                return existing

            old = None
            if superseded_relationship_id is not None:
                old = (
                    (
                        await session.execute(
                            select(knowledge.NovelRelationship)
                            .where(
                                knowledge.NovelRelationship.id == superseded_relationship_id,
                                knowledge.NovelRelationship.project_id == relationship.project_id,
                                knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                                knowledge.NovelRelationship.gmt_deleted.is_(None),
                            )
                            .with_for_update()
                        )
                    )
                    .scalars()
                    .first()
                )
                if old is None:
                    # A concurrent writer may have superseded the predecessor
                    # while this transaction waited for its row lock.
                    return (
                        (
                            await session.execute(
                                select(knowledge.NovelRelationship).where(
                                    knowledge.NovelRelationship.project_id == relationship.project_id,
                                    knowledge.NovelRelationship.assertion_key == relationship.assertion_key,
                                    knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                                    knowledge.NovelRelationship.gmt_deleted.is_(None),
                                )
                            )
                        )
                        .scalars()
                        .first()
                    )

            relationship.state = knowledge.AssertionState.ACTIVE
            relationship.gmt_deleted = None
            try:
                async with session.begin_nested():
                    session.add(relationship)
                    await session.flush()
                    if old is not None:
                        old.state = knowledge.AssertionState.SUPERSEDED
                        old.superseded_by_relationship_id = relationship.id
                        old.narrative_to_chapter_id = relationship.narrative_from_chapter_id
                        old.narrative_to_revision_id = relationship.narrative_from_revision_id
                        old.gmt_updated = utc_now()
                        await session.flush()
            except IntegrityError:
                existing = (
                    (
                        await session.execute(
                            select(knowledge.NovelRelationship).where(
                                knowledge.NovelRelationship.project_id == relationship.project_id,
                                knowledge.NovelRelationship.assertion_key == relationship.assertion_key,
                                knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                                knowledge.NovelRelationship.gmt_deleted.is_(None),
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if existing is not None:
                    return existing
                raise
            await session.refresh(relationship)
            return relationship

        return await self.execute_with_transaction(_operation)


def _evidence_natural_key_conditions(
    *,
    evidence_type,
    revision_id: Optional[str] = None,
    document_id: Optional[str] = None,
    span_start: Optional[int] = None,
    span_end: Optional[int] = None,
    quote_hash: Optional[str] = None,
):
    """Build the WHERE fragment of one Evidence natural key (§3.4).

    The three partial unique indexes are mutually exclusive, so the natural key
    is fully determined by the (revision/span) shape of the row:

    - revision + span  -> ``(revision_id, evidence_type, span_start, span_end)``;
    - revision, no span-> ``(revision_id, evidence_type, quote_hash)``;
    - document only    -> ``(document_id, evidence_type, quote_hash)``.
    """
    conditions = [knowledge.NovelEvidence.evidence_type == evidence_type]
    if revision_id is not None and span_start is not None:
        conditions += [
            knowledge.NovelEvidence.revision_id == revision_id,
            knowledge.NovelEvidence.span_start == span_start,
            knowledge.NovelEvidence.span_end == span_end,
        ]
    elif revision_id is not None:
        conditions += [
            knowledge.NovelEvidence.revision_id == revision_id,
            knowledge.NovelEvidence.span_start.is_(None),
            knowledge.NovelEvidence.quote_hash == quote_hash,
        ]
    else:
        conditions += [
            knowledge.NovelEvidence.revision_id.is_(None),
            knowledge.NovelEvidence.document_id == document_id,
            knowledge.NovelEvidence.quote_hash == quote_hash,
        ]
    return conditions


class AsyncNovelEvidenceRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_evidence(self, evidence: knowledge.NovelEvidence) -> knowledge.NovelEvidence:
        return await _create_row(self, evidence)

    async def find_novel_evidence_by_natural_key(
        self,
        project_id: str,
        *,
        evidence_type,
        revision_id: Optional[str] = None,
        document_id: Optional[str] = None,
        span_start: Optional[int] = None,
        span_end: Optional[int] = None,
        quote_hash: Optional[str] = None,
    ) -> Optional[knowledge.NovelEvidence]:
        """Return the live (non-deleted) evidence matching one natural key, if any."""

        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelEvidence.project_id == project_id,
                knowledge.NovelEvidence.gmt_deleted.is_(None),
                *_evidence_natural_key_conditions(
                    evidence_type=evidence_type,
                    revision_id=revision_id,
                    document_id=document_id,
                    span_start=span_start,
                    span_end=span_end,
                    quote_hash=quote_hash,
                ),
            ]
            result = await session.execute(
                select(knowledge.NovelEvidence)
                .where(*conditions)
                .order_by(knowledge.NovelEvidence.gmt_created.asc(), knowledge.NovelEvidence.id.asc())
            )
            return result.scalars().first()

        return await self._execute_query(_query)

    async def create_novel_evidence_idempotent(
        self,
        evidence: knowledge.NovelEvidence,
        *,
        evidence_type,
        revision_id: Optional[str] = None,
        document_id: Optional[str] = None,
        span_start: Optional[int] = None,
        span_end: Optional[int] = None,
        quote_hash: Optional[str] = None,
    ) -> knowledge.NovelEvidence:
        """Insert ``evidence``; on a natural-key race, return the winning row.

        The insert runs inside a savepoint so a real unique violation can be
        told apart from any other ``IntegrityError``: if the natural key is found
        afterwards the existing row wins, otherwise the error is re-raised.
        """
        natural_key = _evidence_natural_key_conditions(
            evidence_type=evidence_type,
            revision_id=revision_id,
            document_id=document_id,
            span_start=span_start,
            span_end=span_end,
            quote_hash=quote_hash,
        )

        async def _operation(session: AsyncSession):
            try:
                async with session.begin_nested():
                    session.add(evidence)
                    await session.flush()
            except IntegrityError:
                existing = (
                    (
                        await session.execute(
                            select(knowledge.NovelEvidence)
                            .where(
                                knowledge.NovelEvidence.project_id == evidence.project_id,
                                knowledge.NovelEvidence.gmt_deleted.is_(None),
                                *natural_key,
                            )
                            .order_by(knowledge.NovelEvidence.gmt_created.asc(), knowledge.NovelEvidence.id.asc())
                        )
                    )
                    .scalars()
                    .first()
                )
                if existing is not None:
                    return existing
                raise
            await session.refresh(evidence)
            return evidence

        return await self.execute_with_transaction(_operation)

    async def get_novel_evidence(
        self, evidence_id: str, project_id: Optional[str] = None
    ) -> Optional[knowledge.NovelEvidence]:
        return await _get_scoped_row(self, knowledge.NovelEvidence, evidence_id, project_id)

    async def list_novel_evidence(
        self,
        project_id: str,
        *,
        validity_status: Optional[knowledge.EvidenceValidityStatus] = None,
        include_deleted: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[knowledge.NovelEvidence]:
        async def _query(session: AsyncSession):
            conditions = [knowledge.NovelEvidence.project_id == project_id]
            if validity_status is not None:
                conditions.append(knowledge.NovelEvidence.validity_status == validity_status)
            if not include_deleted:
                conditions.append(knowledge.NovelEvidence.gmt_deleted.is_(None))
            stmt = (
                select(knowledge.NovelEvidence)
                .where(*conditions)
                .order_by(knowledge.NovelEvidence.gmt_created.asc(), knowledge.NovelEvidence.id.asc())
                .offset(offset)
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_evidence_by_revision(
        self, project_id: str, revision_id: str, *, include_deleted: bool = False
    ) -> List[knowledge.NovelEvidence]:
        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelEvidence.project_id == project_id,
                knowledge.NovelEvidence.revision_id == revision_id,
            ]
            if not include_deleted:
                conditions.append(knowledge.NovelEvidence.gmt_deleted.is_(None))
            result = await session.execute(
                select(knowledge.NovelEvidence)
                .where(*conditions)
                .order_by(knowledge.NovelEvidence.gmt_created.asc(), knowledge.NovelEvidence.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_evidence_by_chapter(
        self, project_id: str, chapter_id: str, *, include_deleted: bool = False
    ) -> List[knowledge.NovelEvidence]:
        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelEvidence.project_id == project_id,
                knowledge.NovelEvidence.chapter_id == chapter_id,
            ]
            if not include_deleted:
                conditions.append(knowledge.NovelEvidence.gmt_deleted.is_(None))
            result = await session.execute(
                select(knowledge.NovelEvidence)
                .where(*conditions)
                .order_by(knowledge.NovelEvidence.gmt_created.asc(), knowledge.NovelEvidence.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_evidence_by_document(
        self, project_id: str, document_id: str, *, include_deleted: bool = False
    ) -> List[knowledge.NovelEvidence]:
        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelEvidence.project_id == project_id,
                knowledge.NovelEvidence.document_id == document_id,
            ]
            if not include_deleted:
                conditions.append(knowledge.NovelEvidence.gmt_deleted.is_(None))
            result = await session.execute(
                select(knowledge.NovelEvidence)
                .where(*conditions)
                .order_by(knowledge.NovelEvidence.gmt_created.asc(), knowledge.NovelEvidence.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def update_novel_evidence(
        self, evidence_id: str, project_id: str, values: Dict[str, object]
    ) -> Optional[knowledge.NovelEvidence]:
        return await _update_scoped_row(self, knowledge.NovelEvidence, evidence_id, project_id, values)

    async def mark_evidence_stale(
        self, evidence_id: str, project_id: str, reason: str, at: Optional[datetime] = None
    ) -> bool:
        now = at or utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelEvidence)
                .where(
                    knowledge.NovelEvidence.id == evidence_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                    knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
                )
                .values(
                    validity_status=knowledge.EvidenceValidityStatus.STALE,
                    stale_reason=reason,
                    stale_at=now,
                    gmt_updated=now,
                )
            )
            if (result.rowcount or 0) == 1:
                return True
            status = await session.scalar(
                select(knowledge.NovelEvidence.validity_status).where(
                    knowledge.NovelEvidence.id == evidence_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                )
            )
            return status == knowledge.EvidenceValidityStatus.STALE

        return await self.execute_with_transaction(_operation)

    async def invalidate_evidence(
        self,
        evidence_id: str,
        project_id: str,
        reason: str,
        invalidated_by: Optional[str] = None,
        at: Optional[datetime] = None,
    ) -> bool:
        now = at or utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelEvidence)
                .where(
                    knowledge.NovelEvidence.id == evidence_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                    knowledge.NovelEvidence.validity_status != knowledge.EvidenceValidityStatus.INVALIDATED,
                )
                .values(
                    validity_status=knowledge.EvidenceValidityStatus.INVALIDATED,
                    stale_reason=None,
                    stale_at=None,
                    invalidated_reason=reason,
                    invalidated_at=now,
                    invalidated_by=invalidated_by,
                    gmt_updated=now,
                )
            )
            if (result.rowcount or 0) == 1:
                return True
            status = await session.scalar(
                select(knowledge.NovelEvidence.validity_status).where(
                    knowledge.NovelEvidence.id == evidence_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                )
            )
            return status == knowledge.EvidenceValidityStatus.INVALIDATED

        return await self.execute_with_transaction(_operation)

    async def restore_evidence_validity(self, evidence_id: str, project_id: str) -> bool:
        now = utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelEvidence)
                .where(
                    knowledge.NovelEvidence.id == evidence_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                    knowledge.NovelEvidence.validity_status != knowledge.EvidenceValidityStatus.VALID,
                )
                .values(
                    validity_status=knowledge.EvidenceValidityStatus.VALID,
                    stale_reason=None,
                    stale_at=None,
                    invalidated_reason=None,
                    invalidated_at=None,
                    invalidated_by=None,
                    gmt_updated=now,
                )
            )
            if (result.rowcount or 0) == 1:
                return True
            status = await session.scalar(
                select(knowledge.NovelEvidence.validity_status).where(
                    knowledge.NovelEvidence.id == evidence_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                )
            )
            return status == knowledge.EvidenceValidityStatus.VALID

        return await self.execute_with_transaction(_operation)

    async def soft_delete_novel_evidence(self, evidence_id: str, project_id: str) -> bool:
        return await _soft_delete_scoped_row(self, knowledge.NovelEvidence, evidence_id, project_id)


class _AsyncEvidenceLinkRepositoryMixin(AsyncRepositoryProtocol):
    async def create_link(self, link):
        specs = {
            knowledge.NovelEntityEvidence: (knowledge.NovelEntity, "entity_id"),
            knowledge.NovelEntityAliasEvidence: (knowledge.NovelEntityAlias, "alias_id"),
            knowledge.NovelRelationshipEvidence: (knowledge.NovelRelationship, "relationship_id"),
        }
        spec = specs.get(type(link))
        if spec is None:
            raise TypeError(f"Unsupported evidence link model: {type(link).__name__}")
        target_model, target_column = spec
        model = type(link)
        target_id = getattr(link, target_column)
        if link.link_type is None:
            link.link_type = knowledge.EvidenceLinkType.SUPPORTS

        async def _operation(session: AsyncSession):
            target_project = await session.scalar(
                select(target_model.project_id).where(
                    target_model.id == target_id,
                    target_model.project_id == link.project_id,
                )
            )
            evidence_project = await session.scalar(
                select(knowledge.NovelEvidence.project_id).where(
                    knowledge.NovelEvidence.id == link.evidence_id,
                    knowledge.NovelEvidence.project_id == link.project_id,
                )
            )
            if target_project != link.project_id or evidence_project != link.project_id:
                return None

            try:
                async with session.begin_nested():
                    session.add(link)
                    await session.flush()
            except IntegrityError:
                duplicate = (
                    (
                        await session.execute(
                            select(model).where(
                                model.project_id == link.project_id,
                                getattr(model, target_column) == target_id,
                                model.evidence_id == link.evidence_id,
                                model.link_type == link.link_type,
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if duplicate is not None:
                    return duplicate
                raise
            await session.refresh(link)
            return link

        return await self.execute_with_transaction(_operation)

    async def get_link(self, link_id: str, project_id: str):
        async def _query(session: AsyncSession):
            for model in (
                knowledge.NovelEntityEvidence,
                knowledge.NovelEntityAliasEvidence,
                knowledge.NovelRelationshipEvidence,
            ):
                result = await session.execute(select(model).where(model.id == link_id, model.project_id == project_id))
                row = result.scalars().first()
                if row is not None:
                    return row
            return None

        return await self._execute_query(_query)

    async def list_links_by_evidence(self, evidence_id: str, project_id: str):
        async def _query(session: AsyncSession):
            rows = []
            for model in (
                knowledge.NovelEntityEvidence,
                knowledge.NovelEntityAliasEvidence,
                knowledge.NovelRelationshipEvidence,
            ):
                result = await session.execute(
                    select(model)
                    .where(model.evidence_id == evidence_id, model.project_id == project_id)
                    .order_by(model.gmt_created.asc(), model.id.asc())
                )
                rows.extend(result.scalars().all())
            return rows

        return await self._execute_query(_query)

    async def list_links_by_target(self, target_id: str, project_id: str):
        async def _query(session: AsyncSession):
            rows = []
            specs = (
                (knowledge.NovelEntityEvidence, "entity_id"),
                (knowledge.NovelEntityAliasEvidence, "alias_id"),
                (knowledge.NovelRelationshipEvidence, "relationship_id"),
            )
            for model, target_column in specs:
                result = await session.execute(
                    select(model)
                    .where(getattr(model, target_column) == target_id, model.project_id == project_id)
                    .order_by(model.gmt_created.asc(), model.id.asc())
                )
                rows.extend(result.scalars().all())
            return rows

        return await self._execute_query(_query)

    async def delete_link(self, link_id: str, project_id: str) -> bool:
        """Remove only the association row; the evidence and knowledge remain."""

        async def _operation(session: AsyncSession):
            link = None
            for model in (
                knowledge.NovelEntityEvidence,
                knowledge.NovelEntityAliasEvidence,
                knowledge.NovelRelationshipEvidence,
            ):
                link = (
                    (await session.execute(select(model).where(model.id == link_id, model.project_id == project_id)))
                    .scalars()
                    .first()
                )
                if link is not None:
                    break
            if link is None:
                return False
            await session.delete(link)
            await session.flush()
            return True

        return await self.execute_with_transaction(_operation)


class AsyncNovelEntityEvidenceRepositoryMixin(_AsyncEvidenceLinkRepositoryMixin):
    pass


class AsyncNovelEntityAliasEvidenceRepositoryMixin(_AsyncEvidenceLinkRepositoryMixin):
    pass


class AsyncNovelRelationshipEvidenceRepositoryMixin(_AsyncEvidenceLinkRepositoryMixin):
    pass


class AsyncNovelEntityMergeLogRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_entity_merge_log(
        self, merge_log: knowledge.NovelEntityMergeLog
    ) -> knowledge.NovelEntityMergeLog:
        return await _create_row(self, merge_log)

    async def get_novel_entity_merge_log(
        self, merge_log_id: str, project_id: Optional[str] = None
    ) -> Optional[knowledge.NovelEntityMergeLog]:
        return await _get_scoped_row(self, knowledge.NovelEntityMergeLog, merge_log_id, project_id)

    async def list_merge_logs_by_project(
        self, project_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[knowledge.NovelEntityMergeLog]:
        async def _query(session: AsyncSession):
            stmt = (
                select(knowledge.NovelEntityMergeLog)
                .where(knowledge.NovelEntityMergeLog.project_id == project_id)
                .order_by(knowledge.NovelEntityMergeLog.gmt_created.asc(), knowledge.NovelEntityMergeLog.id.asc())
                .offset(offset)
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_merge_logs_by_source(
        self, project_id: str, source_entity_id: str
    ) -> List[knowledge.NovelEntityMergeLog]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntityMergeLog)
                .where(
                    knowledge.NovelEntityMergeLog.project_id == project_id,
                    knowledge.NovelEntityMergeLog.source_entity_id == source_entity_id,
                )
                .order_by(knowledge.NovelEntityMergeLog.gmt_created.asc(), knowledge.NovelEntityMergeLog.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_merge_logs_by_target(
        self, project_id: str, target_entity_id: str
    ) -> List[knowledge.NovelEntityMergeLog]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntityMergeLog)
                .where(
                    knowledge.NovelEntityMergeLog.project_id == project_id,
                    knowledge.NovelEntityMergeLog.target_entity_id == target_entity_id,
                )
                .order_by(knowledge.NovelEntityMergeLog.gmt_created.asc(), knowledge.NovelEntityMergeLog.id.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)


class AsyncNovelKnowledgeInvalidationJobRepositoryMixin(AsyncRepositoryProtocol):
    async def create_invalidation_job(
        self, job: knowledge.NovelKnowledgeInvalidationJob
    ) -> knowledge.NovelKnowledgeInvalidationJob:
        return await _create_row(self, job)

    async def get_invalidation_job(
        self, job_id: str, project_id: Optional[str] = None
    ) -> Optional[knowledge.NovelKnowledgeInvalidationJob]:
        return await _get_scoped_row(self, knowledge.NovelKnowledgeInvalidationJob, job_id, project_id)

    async def list_pending_invalidation_jobs(
        self, *, limit: int = 100
    ) -> List[knowledge.NovelKnowledgeInvalidationJob]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelKnowledgeInvalidationJob)
                .where(knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.PENDING)
                .order_by(
                    knowledge.NovelKnowledgeInvalidationJob.gmt_created.asc(),
                    knowledge.NovelKnowledgeInvalidationJob.id.asc(),
                )
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_retryable_invalidation_jobs(
        self, *, now: Optional[datetime] = None, limit: int = 100
    ) -> List[knowledge.NovelKnowledgeInvalidationJob]:
        now = now or utc_now()

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.status.in_(
                        [knowledge.InvalidationJobStatus.PENDING, knowledge.InvalidationJobStatus.FAILED]
                    ),
                    knowledge.NovelKnowledgeInvalidationJob.attempt_count
                    < knowledge.NovelKnowledgeInvalidationJob.max_attempts,
                    or_(
                        knowledge.NovelKnowledgeInvalidationJob.next_retry_at.is_(None),
                        knowledge.NovelKnowledgeInvalidationJob.next_retry_at <= now,
                    ),
                )
                .order_by(
                    knowledge.NovelKnowledgeInvalidationJob.gmt_created.asc(),
                    knowledge.NovelKnowledgeInvalidationJob.id.asc(),
                )
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_expired_running_invalidation_jobs(
        self, *, now: Optional[datetime] = None, limit: int = 100
    ) -> List[knowledge.NovelKnowledgeInvalidationJob]:
        now = now or utc_now()

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                    knowledge.NovelKnowledgeInvalidationJob.lease_expires_at <= now,
                )
                .order_by(
                    knowledge.NovelKnowledgeInvalidationJob.lease_expires_at.asc(),
                    knowledge.NovelKnowledgeInvalidationJob.id.asc(),
                )
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def enqueue_invalidation_job_atomic(
        self,
        project_id: str,
        chapter_id: str,
        target_revision_id: str,
        base_revision_id: Optional[str],
    ) -> knowledge.NovelKnowledgeInvalidationJob:
        """Idempotently enqueue in the caller's transaction when a session is injected."""

        async def _operation(session: AsyncSession):
            active_statuses = [
                knowledge.InvalidationJobStatus.PENDING,
                knowledge.InvalidationJobStatus.RUNNING,
                knowledge.InvalidationJobStatus.FAILED,
            ]
            existing = (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeInvalidationJob).where(
                            knowledge.NovelKnowledgeInvalidationJob.project_id == project_id,
                            knowledge.NovelKnowledgeInvalidationJob.chapter_id == chapter_id,
                            knowledge.NovelKnowledgeInvalidationJob.target_revision_id == target_revision_id,
                            knowledge.NovelKnowledgeInvalidationJob.status.in_(active_statuses),
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                return existing

            job = knowledge.NovelKnowledgeInvalidationJob(
                project_id=project_id,
                chapter_id=chapter_id,
                target_revision_id=target_revision_id,
                base_revision_id=base_revision_id,
                status=knowledge.InvalidationJobStatus.PENDING,
            )
            try:
                async with session.begin_nested():
                    session.add(job)
                    await session.flush()
            except IntegrityError:
                existing = (
                    (
                        await session.execute(
                            select(knowledge.NovelKnowledgeInvalidationJob).where(
                                knowledge.NovelKnowledgeInvalidationJob.project_id == project_id,
                                knowledge.NovelKnowledgeInvalidationJob.chapter_id == chapter_id,
                                knowledge.NovelKnowledgeInvalidationJob.target_revision_id == target_revision_id,
                                knowledge.NovelKnowledgeInvalidationJob.status.in_(active_statuses),
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if existing is not None:
                    return existing
                raise
            await session.refresh(job)
            return job

        return await self.execute_with_transaction(_operation)

    async def claim_invalidation_job(
        self,
        job_id: str,
        *,
        lease_seconds: int = 300,
        now: Optional[datetime] = None,
    ) -> Optional[knowledge.NovelKnowledgeInvalidationJob]:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = now or utc_now()
        token = secrets.token_hex(16)

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                    knowledge.NovelKnowledgeInvalidationJob.status.in_(
                        [knowledge.InvalidationJobStatus.PENDING, knowledge.InvalidationJobStatus.FAILED]
                    ),
                    knowledge.NovelKnowledgeInvalidationJob.attempt_count
                    < knowledge.NovelKnowledgeInvalidationJob.max_attempts,
                    or_(
                        knowledge.NovelKnowledgeInvalidationJob.next_retry_at.is_(None),
                        knowledge.NovelKnowledgeInvalidationJob.next_retry_at <= now,
                    ),
                )
                .values(
                    status=knowledge.InvalidationJobStatus.RUNNING,
                    attempt_count=knowledge.NovelKnowledgeInvalidationJob.attempt_count + 1,
                    started_at=now,
                    lease_token=token,
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    gmt_updated=now,
                )
                .execution_options(synchronize_session="fetch")
            )
            if (result.rowcount or 0) != 1:
                return None
            return (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeInvalidationJob)
                        .where(knowledge.NovelKnowledgeInvalidationJob.id == job_id)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .first()
            )

        return await self.execute_with_transaction(_operation)

    async def complete_invalidation_job(self, job_id: str, lease_token: str, *, now: Optional[datetime] = None) -> bool:
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                    knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                    knowledge.NovelKnowledgeInvalidationJob.lease_token == lease_token,
                )
                .values(
                    status=knowledge.InvalidationJobStatus.DONE,
                    finished_at=now,
                    last_error=None,
                    next_retry_at=None,
                    lease_token=None,
                    lease_expires_at=None,
                    gmt_updated=now,
                )
            )
            return (result.rowcount or 0) == 1

        return await self.execute_with_transaction(_operation)

    async def fail_invalidation_job(
        self,
        job_id: str,
        lease_token: str,
        error: str,
        *,
        next_retry_at: Optional[datetime] = None,
        now: Optional[datetime] = None,
    ) -> bool:
        now = now or utc_now()
        terminal = (
            knowledge.NovelKnowledgeInvalidationJob.attempt_count
            >= knowledge.NovelKnowledgeInvalidationJob.max_attempts
        )

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                    knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                    knowledge.NovelKnowledgeInvalidationJob.lease_token == lease_token,
                )
                .values(
                    status=case(
                        (terminal, knowledge.InvalidationJobStatus.FAILED.value),
                        else_=knowledge.InvalidationJobStatus.PENDING.value,
                    ),
                    last_error=error,
                    next_retry_at=next_retry_at,
                    finished_at=case((terminal, now), else_=None),
                    lease_token=None,
                    lease_expires_at=None,
                    gmt_updated=now,
                )
            )
            return (result.rowcount or 0) == 1

        return await self.execute_with_transaction(_operation)

    async def reclaim_expired_invalidation_jobs(
        self, *, now: Optional[datetime] = None, limit: int = 100
    ) -> List[knowledge.NovelKnowledgeInvalidationJob]:
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            candidates = (
                await session.execute(
                    select(
                        knowledge.NovelKnowledgeInvalidationJob.id,
                        knowledge.NovelKnowledgeInvalidationJob.attempt_count,
                        knowledge.NovelKnowledgeInvalidationJob.max_attempts,
                    )
                    .where(
                        knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                        knowledge.NovelKnowledgeInvalidationJob.lease_expires_at <= now,
                    )
                    .order_by(knowledge.NovelKnowledgeInvalidationJob.lease_expires_at.asc())
                    .limit(limit)
                )
            ).all()

            reclaimed_ids = []
            for job_id, attempts, max_attempts in candidates:
                next_status = (
                    knowledge.InvalidationJobStatus.FAILED
                    if attempts >= max_attempts
                    else knowledge.InvalidationJobStatus.PENDING
                )
                result = await session.execute(
                    update(knowledge.NovelKnowledgeInvalidationJob)
                    .where(
                        knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                        knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                        knowledge.NovelKnowledgeInvalidationJob.lease_expires_at <= now,
                    )
                    .values(
                        status=next_status,
                        lease_token=None,
                        lease_expires_at=None,
                        next_retry_at=None,
                        finished_at=now if next_status == knowledge.InvalidationJobStatus.FAILED else None,
                        gmt_updated=now,
                    )
                    .execution_options(synchronize_session=False)
                )
                if (result.rowcount or 0) == 1:
                    reclaimed_ids.append(job_id)

            if not reclaimed_ids:
                return []
            result = await session.execute(
                select(knowledge.NovelKnowledgeInvalidationJob)
                .where(knowledge.NovelKnowledgeInvalidationJob.id.in_(reclaimed_ids))
                .order_by(knowledge.NovelKnowledgeInvalidationJob.gmt_created.asc())
                .execution_options(populate_existing=True)
            )
            return list(result.scalars().all())

        return await self.execute_with_transaction(_operation)

    async def list_superseded_revision_ids(self, chapter_id: str, target_revision_number: int) -> List[str]:
        """List chapter revisions replaced by the target revision, by number not ID order."""

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(ChapterRevision.id)
                .where(
                    ChapterRevision.chapter_id == chapter_id,
                    ChapterRevision.revision_number < target_revision_number,
                )
                .order_by(ChapterRevision.revision_number.asc())
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)


class AsyncNovelImportJobRepositoryMixin(AsyncRepositoryProtocol):
    async def create_novel_import_job(self, job: NovelImportJob) -> NovelImportJob:
        async def _operation(session: AsyncSession):
            session.add(job)
            await session.flush()
            await session.refresh(job)
            return job

        return await self.execute_with_transaction(_operation)

    async def get_novel_import_job(self, job_id: str, project_id: Optional[str] = None) -> Optional[NovelImportJob]:
        async def _query(session: AsyncSession):
            conditions = [NovelImportJob.id == job_id]
            if project_id is not None:
                conditions.append(NovelImportJob.project_id == project_id)
            stmt = select(NovelImportJob).where(*conditions)
            result = await session.execute(stmt)
            return result.scalars().first()

        return await self._execute_query(_query)

    async def list_novel_import_jobs_by_project(
        self,
        project_id: str,
        status=None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[list[NovelImportJob], int]:
        async def _query(session: AsyncSession):
            conditions = [NovelImportJob.project_id == project_id]
            if status is not None:
                conditions.append(NovelImportJob.status == status)

            stmt = (
                select(NovelImportJob)
                .where(*conditions)
                .order_by(NovelImportJob.gmt_created.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            result = await session.execute(stmt)
            items = list(result.scalars().all())
            total = await session.scalar(select(func.count(NovelImportJob.id)).where(*conditions))
            return items, total

        return await self._execute_query(_query)

    async def list_stale_novel_import_jobs(
        self, statuses: List[str], older_than: datetime, limit: int = 100
    ) -> List[NovelImportJob]:
        """List import jobs still in one of ``statuses`` that were created before ``older_than``.

        Used by the periodic reconciler to reclaim jobs abandoned by a crashed
        worker. ``gmt_created`` is the reference so a job that never started
        (still ``PENDING``) is reclaimed too.
        """

        async def _query(session: AsyncSession):
            stmt = (
                select(NovelImportJob)
                .where(
                    NovelImportJob.status.in_(statuses),
                    NovelImportJob.gmt_created < older_than,
                )
                .order_by(NovelImportJob.gmt_created.asc())
                .limit(limit)
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def update_novel_import_job(self, job_id: str, values: Dict[str, object]) -> Optional[NovelImportJob]:
        async def _operation(session: AsyncSession):
            stmt = select(NovelImportJob).where(NovelImportJob.id == job_id)
            result = await session.execute(stmt)
            job = result.scalars().first()
            if job is None:
                return None

            for key, value in values.items():
                if value is not None:
                    setattr(job, key, value)

            await session.flush()
            await session.refresh(job)
            return job

        return await self.execute_with_transaction(_operation)
