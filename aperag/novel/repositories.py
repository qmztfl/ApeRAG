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

from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.models import Document, DocumentStatus
from aperag.db.repositories.base import AsyncRepositoryProtocol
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
