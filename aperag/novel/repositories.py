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

Two "rich" methods exist:

- :meth:`AsyncChapterRevisionRepositoryMixin.create_chapter_revision_atomic`
  encapsulates the row lock + append-only insert + compare-and-swap update that
  must happen atomically to keep revision numbers concurrency safe;
- :meth:`AsyncNovelEntityRepositoryMixin.merge_novel_entities_atomic`
  encapsulates the whole entity merge (lock, idempotency, knowledge migration
  and audit log) in one transaction;
- :meth:`AsyncNovelKnowledgeInvalidationJobRepositoryMixin.apply_invalidation_atomic`
  encapsulates lease fencing, the invalidation scope walk, the evidence
  downgrade, the knowledge recompute and the job completion in one transaction.
"""

import secrets
import socket
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from sqlalchemy import case, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from aperag.db.models import Collection, CollectionStatus, Document, DocumentStatus
from aperag.db.repositories.base import AsyncRepositoryProtocol
from aperag.novel import knowledge_models as knowledge
from aperag.novel.knowledge_resolution import (
    build_relationship_assertion_key,
    normalize_story_time,
    resolve_superseded_revision_ids,
)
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
    for the ``created`` and ``unchanged`` cases; ``invalidation_job_id`` is set
    only for ``created`` and names the job that was enqueued in the *same*
    transaction (the caller must dispatch it after the commit).
    """

    status: str
    revision: Optional[ChapterRevision] = None
    invalidation_job_id: Optional[str] = None


# --------------------------------------------------------------------------- #
# Entity merge result
# --------------------------------------------------------------------------- #

ENTITY_MERGE_MERGED = "merged"
ENTITY_MERGE_ALREADY_MERGED = "already_merged"
ENTITY_MERGE_NOT_FOUND = "not_found"
ENTITY_MERGE_SELF_MERGE = "self_merge"
ENTITY_MERGE_INVALID_STATE = "invalid_state"

#: Entity columns captured in the merge-log snapshots (append-only audit).
ENTITY_SNAPSHOT_FIELDS = (
    "id",
    "project_id",
    "entity_type",
    "name",
    "normalized_name",
    "description",
    "attributes",
    "assertion_kind",
    "analysis_source",
    "confidence",
    "review_status",
    "reviewed_by",
    "reviewed_at",
    "review_note",
    "first_appearance_chapter_id",
    "first_appearance_revision_id",
    "last_appearance_chapter_id",
    "last_appearance_revision_id",
    "merged_into_entity_id",
    "has_current_evidence",
    "row_version",
    "gmt_created",
    "gmt_updated",
    "gmt_deleted",
)


def _snapshot_value(value):
    """Convert a column value into something ``JSON`` can serialise.

    Only the three types the knowledge tables actually use are converted:
    ``Enum`` -> its value, ``Decimal`` -> string (no precision loss) and
    ``datetime`` -> ISO-8601. Containers are walked recursively.
    """
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _snapshot_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_snapshot_value(item) for item in value]
    return value


def _entity_snapshot(entity) -> Dict[str, object]:
    """Return a JSON-safe snapshot of an entity row."""
    return {field: _snapshot_value(getattr(entity, field)) for field in ENTITY_SNAPSHOT_FIELDS}


@dataclass
class EntityMergeResult:
    """Outcome of :meth:`merge_novel_entities_atomic`.

    ``status`` is one of the ``ENTITY_MERGE_*`` constants. ``source_entity`` /
    ``target_entity`` are set for every outcome that found both rows;
    ``merge_log`` is set for ``merged`` (the new log) and ``already_merged``
    (the existing log, which is *not* duplicated). The counters describe what
    the transaction moved, and are all zero for non-``merged`` outcomes.
    """

    status: str
    source_entity: Optional[knowledge.NovelEntity] = None
    target_entity: Optional[knowledge.NovelEntity] = None
    merge_log: Optional[knowledge.NovelEntityMergeLog] = None
    aliases_migrated: int = 0
    aliases_superseded: int = 0
    relationships_migrated: int = 0
    relationships_superseded: int = 0
    relationships_retracted: int = 0
    entity_evidence_migrated: int = 0
    entity_evidence_kept: int = 0


# --------------------------------------------------------------------------- #
# Knowledge invalidation result
# --------------------------------------------------------------------------- #

INVALIDATION_APPLY_DONE = "done"
INVALIDATION_APPLY_NOT_FOUND = "not_found"
INVALIDATION_APPLY_LEASE_LOST = "lease_lost"


@dataclass
class InvalidationApplyResult:
    """Outcome of :meth:`apply_invalidation_atomic`.

    ``status`` is one of the ``INVALIDATION_APPLY_*`` constants. Only ``done``
    carries a refreshed ``job`` and non-zero counters; ``not_found`` and
    ``lease_lost`` mean *nothing* was written (the caller lost the lease or the
    row vanished, so no knowledge state may be attributed to it).
    """

    status: str
    job: Optional[knowledge.NovelKnowledgeInvalidationJob] = None
    superseded_revision_ids: List[str] = field(default_factory=list)
    evidence_marked_stale: int = 0
    evidence_preserved: int = 0
    strategy: Optional[str] = None
    entities_recomputed: int = 0
    entities_flagged_current: int = 0
    entities_cleared: int = 0
    aliases_in_scope: int = 0
    relationships_in_scope: int = 0


async def _add_invalidation_job_row(
    session: AsyncSession,
    *,
    project_id: str,
    chapter_id: str,
    target_revision_id: str,
    base_revision_id: Optional[str],
) -> knowledge.NovelKnowledgeInvalidationJob:
    """Insert one ``PENDING`` invalidation job in the **caller's** transaction.

    The row is only flushed, never committed here: the revision write and its
    compensation job must become durable together (and a failure rolls both
    back). Uniqueness of ``(chapter_id, target_revision_id)`` is guaranteed by
    the partial unique index and, on the revision-save path, by the fact that
    ``target_revision_id`` was just created.
    """
    job = knowledge.NovelKnowledgeInvalidationJob(
        project_id=project_id,
        chapter_id=chapter_id,
        target_revision_id=target_revision_id,
        base_revision_id=base_revision_id,
        status=knowledge.InvalidationJobStatus.PENDING,
    )
    session.add(job)
    await session.flush()
    return job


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

    async def patch_novel_project(
        self, project_id: str, user_id: str, values: Dict[str, object]
    ) -> Optional[NovelProject]:
        """Patch mutable project fields, applying explicit ``None`` values.

        Unlike :meth:`update_novel_project`, every key present in ``values`` is
        applied, so callers can clear nullable fields with an explicit null.
        """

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

    # ------------------------------------------------------------------ #
    # Dedicated collection lifecycle
    # ------------------------------------------------------------------ #
    async def count_active_documents_in_collection(self, collection_id: str) -> int:
        """Count the documents still stored in a collection (soft-deleted excluded)."""

        async def _query(session: AsyncSession):
            stmt = select(func.count(Document.id)).where(
                Document.collection_id == collection_id,
                Document.status != DocumentStatus.DELETED,
                Document.gmt_deleted.is_(None),
            )
            return await session.scalar(stmt) or 0

        return await self._execute_query(_query)

    async def create_novel_project_with_collection(
        self,
        project: NovelProject,
        collection: Collection,
        on_create: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> NovelProject:
        """Insert a project and its dedicated collection in one transaction.

        Either both rows are committed or neither is, so a project can never be
        observable without the knowledge base it needs for Document sync.
        ``on_create`` (when provided) runs inside the same transaction, right
        before the rows are added, so the caller can consume quotas atomically.
        """

        async def _operation(session: AsyncSession):
            if on_create is not None:
                await on_create(session)

            session.add(collection)
            await session.flush()

            project.collection_id = collection.id
            session.add(project)
            await session.flush()
            await session.refresh(project)
            return project

        return await self.execute_with_transaction(_operation)

    async def bind_novel_project_collection(
        self,
        project_id: str,
        user_id: str,
        collection: Collection,
        on_create: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> Tuple[Optional[NovelProject], bool]:
        """Create a dedicated collection and bind it to a project that has none.

        Returns ``(project, created)``. ``(None, False)`` means the project does
        not exist / is not owned; ``(project, False)`` means it is already bound
        (the call is then a safe no-op, so repeated initialization is idempotent).
        The row is locked while its binding is read, so two concurrent
        initializations cannot create two collections.
        """

        async def _operation(session: AsyncSession):
            stmt = (
                select(NovelProject)
                .where(
                    NovelProject.id == project_id,
                    NovelProject.user_id == user_id,
                    NovelProject.gmt_deleted.is_(None),
                )
                .with_for_update()
            )
            project = (await session.execute(stmt)).scalars().first()
            if project is None:
                return None, False
            if project.collection_id is not None:
                return project, False

            if on_create is not None:
                await on_create(session)

            session.add(collection)
            await session.flush()

            project.collection_id = collection.id
            project.gmt_updated = utc_now()
            session.add(project)
            await session.flush()
            await session.refresh(project)
            return project, True

        return await self.execute_with_transaction(_operation)

    async def soft_delete_novel_project_with_collection(
        self,
        project_id: str,
        user_id: str,
        on_delete: Optional[Callable[[AsyncSession], Awaitable[None]]] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Soft delete a project and its dedicated collection in one transaction.

        Returns ``(deleted, collection_id)``. When the project owns a dedicated
        collection it is soft deleted in the same transaction (so it stops
        occupying the collection quota) and ``on_delete`` runs inside that
        transaction to release the quota. The physical cleanup of the collection
        (vector/fulltext indexes, objects) is a separate, pre-existing background
        task, dispatched by the caller *after* the commit.
        """

        async def _operation(session: AsyncSession):
            stmt = select(NovelProject).where(
                NovelProject.id == project_id,
                NovelProject.user_id == user_id,
                NovelProject.gmt_deleted.is_(None),
            )
            project = (await session.execute(stmt)).scalars().first()
            if project is None:
                return False, None

            now = utc_now()
            project.gmt_deleted = now
            collection_id = project.collection_id

            if collection_id:
                collection = (
                    (
                        await session.execute(
                            select(Collection).where(
                                Collection.id == collection_id,
                                Collection.user == user_id,
                                Collection.status != CollectionStatus.DELETED,
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if collection is not None:
                    collection.status = CollectionStatus.DELETED
                    collection.gmt_deleted = now
                    session.add(collection)
                    if on_delete is not None:
                        await on_delete(session)

            await session.flush()
            return True, collection_id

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
        """Apply ``values`` to a volume; keys absent from ``values`` are unchanged.

        Every key that *is* present is applied, so an explicit ``None`` clears a
        nullable column (``description``). Callers that only want to change some
        fields must omit the others instead of passing ``None``.
        """

        async def _operation(session: AsyncSession):
            stmt = select(NovelVolume).where(NovelVolume.id == volume_id, NovelVolume.project_id == project_id)
            result = await session.execute(stmt)
            volume = result.scalars().first()
            if volume is None:
                return None

            for key, value in values.items():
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
        """Apply ``values`` to a chapter; keys absent from ``values`` are unchanged.

        Every key that *is* present is applied, so ``{"volume_id": None}`` really
        moves the chapter out of its volume (and ``{"summary": None}`` clears the
        summary). This is the fix for the previous "``None`` means no change"
        behaviour, which made explicit detachment impossible; callers that only
        want a partial update must omit the untouched fields.
        """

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
                setattr(chapter, key, value)

            await session.flush()
            await session.refresh(chapter)
            return chapter

        return await self.execute_with_transaction(_operation)

    async def soft_delete_novel_chapter(self, chapter_id: str, project_id: str) -> bool:
        """Soft delete a chapter and retire its mirror Document.

        Chapter revisions are intentionally left untouched (append-only), and the
        revision body objects are **not** removed from the object store: a
        revision's ``content_path`` is immutable history and may be shared. Only
        the mirror Document (the retrieval pointer) is soft deleted, its indexes
        are marked for deletion and the document quota it holds is released, all
        in the same transaction — so a deleted chapter stops being retrievable
        without losing any historical body.
        """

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
            session.add(chapter)

            if chapter.document_id:
                document = (
                    (
                        await session.execute(
                            select(Document).where(
                                Document.id == chapter.document_id,
                                Document.gmt_deleted.is_(None),
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if document is not None:
                    # Imported lazily: the index manager pulls in the document
                    # pipeline, which imports this repository module.
                    from aperag.index.manager import document_index_manager
                    from aperag.service.quota_service import quota_service

                    await document_index_manager.delete_document_indexes(session=session, document_id=document.id)
                    now = utc_now()
                    document.status = DocumentStatus.DELETED
                    document.gmt_deleted = now
                    document.gmt_updated = now
                    session.add(document)
                    await quota_service.release_quota(document.user, "max_document_count", 1, session)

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

    async def list_chapter_revisions_for_chain(self, chapter_id: str) -> List[ChapterRevision]:
        """All revisions of one chapter, oldest first.

        Revisions are append-only (never updated, never deleted), so this is the
        complete input a ``base_revision_id`` chain walk needs.
        """

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(ChapterRevision)
                .where(ChapterRevision.chapter_id == chapter_id)
                .order_by(ChapterRevision.revision_number.asc(), ChapterRevision.id.asc())
                .execution_options(populate_existing=True)
            )
            return list(result.scalars().all())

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
           ``novel_chapter.current_revision_id``;
        6. insert the knowledge-invalidation job of this body change in the same
           transaction and return its id (M2.7.5a). A revision is therefore
           never durable without a recoverable invalidation job, and a failing
           job insert rolls the revision back.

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

            # Enqueue the compensation job in the same transaction (see the
            # docstring): it is committed with the revision, never before it.
            job = await _add_invalidation_job_row(
                session,
                project_id=project_id,
                chapter_id=chapter_id,
                target_revision_id=revision.id,
                base_revision_id=current_id,
            )

            # Keep the identity-mapped chapter in sync (a shared session may read
            # ``current_revision_id`` again right after this call).
            await session.refresh(chapter)
            await session.refresh(revision)
            return RevisionWriteResult(REVISION_WRITE_CREATED, revision, job.id)

        return await self.execute_with_transaction(_operation)


# --------------------------------------------------------------------------- #
# Novel knowledge repositories (M2.3.1)
# --------------------------------------------------------------------------- #


async def _create_row(repository, row):
    """Insert one row in a savepoint so a constraint violation stays local.

    The caller's transaction is *not* poisoned by an ``IntegrityError``: the
    savepoint is rolled back and the error re-raised, so a service that
    translates it into a business exception (for instance an ACTIVE-alias
    conflict) can keep using the same session/transaction afterwards.
    """

    async def _operation(session: AsyncSession):
        async with session.begin_nested():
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
        # The write runs in a savepoint for the same reason as ``_create_row``: a
        # unique-constraint violation (e.g. renaming an alias onto an existing
        # ACTIVE one) must not roll back — or poison — the caller's transaction.
        async with session.begin_nested():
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

    async def merge_novel_entities_atomic(
        self,
        project_id: str,
        source_entity_id: str,
        target_entity_id: str,
        *,
        merge_type: knowledge.MergeOperationType = knowledge.MergeOperationType.MANUAL_MERGE,
        reason: Optional[str] = None,
        operated_by: Optional[str] = None,
    ) -> EntityMergeResult:
        """Merge ``source_entity_id`` into ``target_entity_id`` in one transaction.

        Steps inside the single transaction:

        1. ``SELECT ... FOR UPDATE`` both entities in ascending id order (a fixed
           order keeps two concurrent merges from dead-locking);
        2. in-transaction idempotency: an existing ``source -> target`` merge log
           is returned as-is (``already_merged``), nothing is rewritten;
        3. re-validate the states *after* the locks (the service pre-check is
           never trusted): only ``ACTIVE``-ish entities are mergeable, i.e. neither
           side is ``MERGED`` and the source is not already pointed elsewhere;
        4. load the live knowledge to migrate (ACTIVE aliases, ACTIVE relationships
           in both directions, entity-evidence links) and capture the pre-merge
           source snapshot;
        5. migrate aliases (conflicts keep the target row, the source row becomes
           ``SUPERSEDED`` pointing at it), relationships (endpoints rewritten and
           the ``assertion_key`` recomputed with
           :func:`build_relationship_assertion_key`; a resulting self link is
           ``RETRACTED``, a duplicate ACTIVE key is ``SUPERSEDED`` and points at
           the existing row) and entity-evidence links (duplicates keep both rows,
           the source row is left untouched);
        6. merge the entity fields into the target (target identity fields are
           immutable, ``row_version`` is bumped);
        7. mark the source ``MERGED`` + ``merged_into_entity_id`` (never deleted,
           never renamed) and append the :class:`NovelEntityMergeLog` audit row.

        Historical (``SUPERSEDED`` / ``RETRACTED`` / soft-deleted) rows are never
        loaded, so neither their ownership nor their pointers are rewritten.
        ``IntegrityError`` is deliberately *not* caught: an unexpected constraint
        violation aborts (and rolls back) the whole merge instead of being masked.
        """

        if not project_id or not source_entity_id or not target_entity_id:
            raise ValueError("project_id, source_entity_id and target_entity_id are required")
        if not isinstance(merge_type, knowledge.MergeOperationType):
            raise ValueError("merge_type must be a MergeOperationType")
        if source_entity_id == target_entity_id:
            return EntityMergeResult(ENTITY_MERGE_SELF_MERGE)

        async def _operation(session: AsyncSession):
            # 1. Lock both rows in a fixed order, scoped to the project.
            locked: Dict[str, knowledge.NovelEntity] = {}
            for entity_id in sorted((source_entity_id, target_entity_id)):
                entity = (
                    (
                        await session.execute(
                            select(knowledge.NovelEntity)
                            .where(
                                knowledge.NovelEntity.id == entity_id,
                                knowledge.NovelEntity.project_id == project_id,
                                knowledge.NovelEntity.gmt_deleted.is_(None),
                            )
                            .with_for_update()
                        )
                    )
                    .scalars()
                    .first()
                )
                if entity is None:
                    return EntityMergeResult(ENTITY_MERGE_NOT_FOUND)
                locked[entity_id] = entity
            source = locked[source_entity_id]
            target = locked[target_entity_id]

            # 2. Idempotent replay: the log is written in the same transaction as
            #    the merge, so its presence means the merge already happened.
            existing_log = (
                (
                    await session.execute(
                        select(knowledge.NovelEntityMergeLog)
                        .where(
                            knowledge.NovelEntityMergeLog.project_id == project_id,
                            knowledge.NovelEntityMergeLog.source_entity_id == source.id,
                            knowledge.NovelEntityMergeLog.target_entity_id == target.id,
                        )
                        .order_by(
                            knowledge.NovelEntityMergeLog.gmt_created.asc(),
                            knowledge.NovelEntityMergeLog.id.asc(),
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing_log is not None:
                return EntityMergeResult(ENTITY_MERGE_ALREADY_MERGED, source, target, existing_log)

            # 3. Re-validate under the lock (a concurrent merge may have won).
            other_side_merged = (
                source.review_status == knowledge.KnowledgeReviewStatus.MERGED
                or source.merged_into_entity_id is not None
            )
            target_unusable = (
                target.review_status == knowledge.KnowledgeReviewStatus.MERGED
                or target.merged_into_entity_id is not None
            )
            if other_side_merged or target_unusable:
                return EntityMergeResult(ENTITY_MERGE_INVALID_STATE, source, target)

            # 4. Load the live knowledge to migrate, plus the pre-merge snapshot.
            source_snapshot = _entity_snapshot(source)
            active_aliases = list(
                (
                    await session.execute(
                        select(knowledge.NovelEntityAlias)
                        .where(
                            knowledge.NovelEntityAlias.project_id == project_id,
                            knowledge.NovelEntityAlias.entity_id == source.id,
                            knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
                            knowledge.NovelEntityAlias.gmt_deleted.is_(None),
                        )
                        .order_by(knowledge.NovelEntityAlias.id.asc())
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            active_relationships = list(
                (
                    await session.execute(
                        select(knowledge.NovelRelationship)
                        .where(
                            knowledge.NovelRelationship.project_id == project_id,
                            or_(
                                knowledge.NovelRelationship.source_entity_id == source.id,
                                knowledge.NovelRelationship.target_entity_id == source.id,
                            ),
                            knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                            knowledge.NovelRelationship.gmt_deleted.is_(None),
                        )
                        .order_by(knowledge.NovelRelationship.id.asc())
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            entity_links = list(
                (
                    await session.execute(
                        select(knowledge.NovelEntityEvidence)
                        .where(
                            knowledge.NovelEntityEvidence.project_id == project_id,
                            knowledge.NovelEntityEvidence.entity_id == source.id,
                        )
                        .order_by(knowledge.NovelEntityEvidence.id.asc())
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            source_snapshot["aliases"] = [
                {
                    "id": alias.id,
                    "alias_type": _snapshot_value(alias.alias_type),
                    "normalized_alias": alias.normalized_alias,
                    "state": _snapshot_value(alias.state),
                }
                for alias in active_aliases
            ]
            source_snapshot["relationships"] = [
                {
                    "id": relationship.id,
                    "relationship_type": relationship.relationship_type,
                    "source_entity_id": relationship.source_entity_id,
                    "target_entity_id": relationship.target_entity_id,
                    "assertion_key": relationship.assertion_key,
                    "state": _snapshot_value(relationship.state),
                }
                for relationship in active_relationships
            ]
            source_snapshot["entity_evidence"] = [
                {
                    "id": link.id,
                    "evidence_id": link.evidence_id,
                    "link_type": _snapshot_value(link.link_type),
                }
                for link in entity_links
            ]

            # 5a. Aliases: migrate ownership; a collision keeps the target's ACTIVE
            #     row and retires the source one *without* rewriting its history.
            aliases_migrated = 0
            aliases_superseded = 0
            for alias in active_aliases:
                conflicting_alias_id = (
                    (
                        await session.execute(
                            select(knowledge.NovelEntityAlias.id).where(
                                knowledge.NovelEntityAlias.project_id == project_id,
                                knowledge.NovelEntityAlias.entity_id == target.id,
                                knowledge.NovelEntityAlias.normalized_alias == alias.normalized_alias,
                                knowledge.NovelEntityAlias.alias_type == alias.alias_type,
                                knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
                                knowledge.NovelEntityAlias.gmt_deleted.is_(None),
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if conflicting_alias_id is not None:
                    alias.state = knowledge.AssertionState.SUPERSEDED
                    alias.superseded_by_alias_id = conflicting_alias_id
                    aliases_superseded += 1
                else:
                    alias.entity_id = target.id
                    aliases_migrated += 1
                alias.gmt_updated = utc_now()
                await session.flush()

            # 5b. Relationships: rewrite the endpoints and the fingerprint; a self
            #     link is retracted (ck_novel_relationship_endpoints) and a
            #     duplicate ACTIVE assertion is superseded in favour of the winner.
            relationships_migrated = 0
            relationships_superseded = 0
            relationships_retracted = 0
            for relationship in active_relationships:
                new_source_id = (
                    target.id if relationship.source_entity_id == source.id else relationship.source_entity_id
                )
                new_target_id = (
                    target.id if relationship.target_entity_id == source.id else relationship.target_entity_id
                )
                if new_source_id == new_target_id:
                    relationship.state = knowledge.AssertionState.RETRACTED
                    relationship.gmt_updated = utc_now()
                    relationships_retracted += 1
                    await session.flush()
                    continue

                new_assertion_key = build_relationship_assertion_key(
                    project_id=project_id,
                    source_entity_id=new_source_id,
                    target_entity_id=new_target_id,
                    relationship_type=relationship.relationship_type,
                    is_directed=bool(relationship.is_directed),
                    narrative_from_chapter_id=relationship.narrative_from_chapter_id,
                    story_time_start=relationship.story_time_start,
                )
                duplicate_relationship_id = (
                    (
                        await session.execute(
                            select(knowledge.NovelRelationship.id).where(
                                knowledge.NovelRelationship.project_id == project_id,
                                knowledge.NovelRelationship.assertion_key == new_assertion_key,
                                knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                                knowledge.NovelRelationship.gmt_deleted.is_(None),
                                knowledge.NovelRelationship.id != relationship.id,
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
                if duplicate_relationship_id is not None:
                    relationship.state = knowledge.AssertionState.SUPERSEDED
                    relationship.superseded_by_relationship_id = duplicate_relationship_id
                    relationship.gmt_updated = utc_now()
                    relationships_superseded += 1
                    await session.flush()
                    continue

                relationship.source_entity_id = new_source_id
                relationship.target_entity_id = new_target_id
                # Helper columns mirror the existing key-building rules (§3.3).
                relationship.narrative_from_key = (
                    relationship.narrative_from_chapter_id if relationship.narrative_from_chapter_id is not None else ""
                )
                normalized_story_time = normalize_story_time(relationship.story_time_start)
                relationship.story_time_key = normalized_story_time if normalized_story_time is not None else ""
                relationship.assertion_key = new_assertion_key
                relationship.gmt_updated = utc_now()
                relationships_migrated += 1
                await session.flush()

            # 5c. Entity-evidence links: a link the target already holds wins; the
            #     source row is kept (never deleted) so `uq_novel_entity_evidence`
            #     is never violated and the historical association survives.
            existing_target_links = {
                (row[0], row[1])
                for row in (
                    await session.execute(
                        select(
                            knowledge.NovelEntityEvidence.evidence_id,
                            knowledge.NovelEntityEvidence.link_type,
                        ).where(
                            knowledge.NovelEntityEvidence.project_id == project_id,
                            knowledge.NovelEntityEvidence.entity_id == target.id,
                        )
                    )
                ).all()
            }
            entity_evidence_migrated = 0
            entity_evidence_kept = 0
            for link in entity_links:
                link_key = (link.evidence_id, link.link_type)
                if link_key in existing_target_links:
                    entity_evidence_kept += 1
                    continue
                link.entity_id = target.id
                existing_target_links.add(link_key)
                entity_evidence_migrated += 1
            await session.flush()

            # 6. Merge the entity fields. Target name / normalized_name / type are
            #    immutable; nothing here compares chapter revisions.
            if not (target.description or "").strip() and (source.description or "").strip():
                target.description = source.description
            merged_attributes = dict(target.attributes or {})
            for key, value in (source.attributes or {}).items():
                if key not in merged_attributes:
                    merged_attributes[key] = value
            if merged_attributes != (target.attributes or {}):
                target.attributes = merged_attributes
            if target.first_appearance_chapter_id is None and source.first_appearance_chapter_id is not None:
                target.first_appearance_chapter_id = source.first_appearance_chapter_id
                target.first_appearance_revision_id = source.first_appearance_revision_id
            if target.last_appearance_chapter_id is None and source.last_appearance_chapter_id is not None:
                target.last_appearance_chapter_id = source.last_appearance_chapter_id
                target.last_appearance_revision_id = source.last_appearance_revision_id
            target.has_current_evidence = bool(target.has_current_evidence) or bool(source.has_current_evidence)
            target.row_version = (target.row_version or 0) + 1
            target.gmt_updated = utc_now()

            # 7. Retire the source (never physically deleted, never renamed) and
            #    append the audit row with the post-merge target snapshot.
            source.review_status = knowledge.KnowledgeReviewStatus.MERGED
            source.merged_into_entity_id = target.id
            source.row_version = (source.row_version or 0) + 1
            source.gmt_updated = utc_now()
            await session.flush()
            await session.refresh(target)
            await session.refresh(source)

            merge_log = knowledge.NovelEntityMergeLog(
                project_id=project_id,
                source_entity_id=source.id,
                target_entity_id=target.id,
                merge_type=merge_type,
                reason=reason,
                source_snapshot=source_snapshot,
                target_snapshot=_entity_snapshot(target),
                operated_by=operated_by,
            )
            session.add(merge_log)
            await session.flush()
            await session.refresh(merge_log)

            return EntityMergeResult(
                ENTITY_MERGE_MERGED,
                source_entity=source,
                target_entity=target,
                merge_log=merge_log,
                aliases_migrated=aliases_migrated,
                aliases_superseded=aliases_superseded,
                relationships_migrated=relationships_migrated,
                relationships_superseded=relationships_superseded,
                relationships_retracted=relationships_retracted,
                entity_evidence_migrated=entity_evidence_migrated,
                entity_evidence_kept=entity_evidence_kept,
            )

        return await self.execute_with_transaction(_operation)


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


def _current_evidence_exists(project_id: str):
    """``EXISTS`` expression: the entity still has VALID evidence on a live body.

    "Current" follows the precise definition of §10.1 step 5: a ``VALID`` evidence
    row whose ``revision_id`` is the *live* ``NovelChapter.current_revision_id``
    of a non-deleted chapter of the same project. Document-level evidence (no
    revision) can never anchor a current body version.
    """
    current_revision_ids = select(NovelChapter.current_revision_id).where(
        NovelChapter.project_id == project_id,
        NovelChapter.gmt_deleted.is_(None),
        NovelChapter.current_revision_id.isnot(None),
    )
    return (
        select(knowledge.NovelEntityEvidence.id)
        .join(knowledge.NovelEvidence, knowledge.NovelEvidence.id == knowledge.NovelEntityEvidence.evidence_id)
        .where(
            knowledge.NovelEntityEvidence.entity_id == knowledge.NovelEntity.id,
            knowledge.NovelEntityEvidence.project_id == project_id,
            knowledge.NovelEvidence.project_id == project_id,
            knowledge.NovelEvidence.gmt_deleted.is_(None),
            knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
            knowledge.NovelEvidence.revision_id.in_(current_revision_ids),
        )
        .correlate(knowledge.NovelEntity)
        .exists()
    )


async def _knowledge_ids_cited_by_chapter(session: AsyncSession, link_model, column_name: str, job) -> List[str]:
    """Ids of the knowledge rows cited by *any* evidence of the job's chapter.

    Read within the caller's transaction so the scope matches the rows the
    invalidation updates. Evidence links are read, never written: the evidence
    chain must stay intact.
    """
    column = getattr(link_model, column_name)
    result = await session.execute(
        select(column)
        .select_from(link_model)
        .join(knowledge.NovelEvidence, knowledge.NovelEvidence.id == link_model.evidence_id)
        .where(
            link_model.project_id == job.project_id,
            knowledge.NovelEvidence.project_id == job.project_id,
            knowledge.NovelEvidence.chapter_id == job.chapter_id,
        )
        .distinct()
    )
    return [row for row in result.scalars().all() if row]


async def _recompute_entity_evidence_flags(session: AsyncSession, project_id: str, entity_ids, now) -> Tuple[int, int]:
    """Recompute ``NovelEntity.has_current_evidence`` inside the caller's transaction.

    Only the denormalised flag (and ``row_version``) changes: ``review_status``,
    ``state``, merge pointers and every evidence link are left untouched, so a
    ``MERGED`` entity can never come back as ``ACTIVE`` and a human
    ``CONFIRMED`` / ``REJECTED`` decision survives a body revision. Rows already
    holding the right value are not written, which makes repeated executions
    idempotent. Returns ``(flagged, cleared)``.
    """
    ids = sorted({entity_id for entity_id in entity_ids if entity_id})
    if not ids:
        return 0, 0

    has_current = _current_evidence_exists(project_id)
    scoped = [
        knowledge.NovelEntity.project_id == project_id,
        knowledge.NovelEntity.id.in_(ids),
        knowledge.NovelEntity.gmt_deleted.is_(None),
    ]
    flagged = await session.execute(
        update(knowledge.NovelEntity)
        .where(*scoped, knowledge.NovelEntity.has_current_evidence.is_(False), has_current)
        .values(
            has_current_evidence=True,
            row_version=knowledge.NovelEntity.row_version + 1,
            gmt_updated=now,
        )
        .execution_options(synchronize_session=False)
    )
    cleared = await session.execute(
        update(knowledge.NovelEntity)
        .where(*scoped, knowledge.NovelEntity.has_current_evidence.is_(True), ~has_current)
        .values(
            has_current_evidence=False,
            row_version=knowledge.NovelEntity.row_version + 1,
            gmt_updated=now,
        )
        .execution_options(synchronize_session=False)
    )
    return (flagged.rowcount or 0), (cleared.rowcount or 0)


def _invalidation_strategy_value(job, strategy) -> knowledge.InvalidationStrategy:
    """Normalize the strategy recorded on a finished job.

    A first save replaced nothing, so it is always ``NONE`` regardless of what
    the caller passed. Otherwise the caller's own decision (``DIFF`` when the
    diff could map the change precisely, ``CHAPTER`` for the safe fallback) is
    kept; an unknown value degrades to ``CHAPTER`` instead of failing a whole
    invalidation run over a bookkeeping field.
    """
    if job.base_revision_id is None:
        return knowledge.InvalidationStrategy.NONE
    if strategy is None:
        return knowledge.InvalidationStrategy.CHAPTER
    if isinstance(strategy, knowledge.InvalidationStrategy):
        return strategy
    try:
        return knowledge.InvalidationStrategy(str(strategy).strip().upper())
    except ValueError:
        return knowledge.InvalidationStrategy.CHAPTER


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
        """Idempotently enqueue in the caller's transaction when a session is injected.

        ``base_revision_id`` must be the target revision's own
        ``ChapterRevision.base_revision_id``. The relation is re-checked here so
        that a caller bypassing the service cannot persist a job whose scope
        would be computed from a foreign base revision.
        """

        async def _operation(session: AsyncSession):
            target_base_revision_id = await session.scalar(
                select(ChapterRevision.base_revision_id).where(ChapterRevision.id == target_revision_id)
            )
            if target_base_revision_id != base_revision_id:
                raise ValueError(
                    f"base_revision_id {base_revision_id!r} is not the direct base of "
                    f"target revision {target_revision_id!r}"
                )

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

            try:
                async with session.begin_nested():
                    job = await _add_invalidation_job_row(
                        session,
                        project_id=project_id,
                        chapter_id=chapter_id,
                        target_revision_id=target_revision_id,
                        base_revision_id=base_revision_id,
                    )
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

    async def list_invalidation_jobs_by_project(
        self,
        project_id: str,
        *,
        status=None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[knowledge.NovelKnowledgeInvalidationJob]:
        """List a project's invalidation jobs, newest first (task observability)."""

        async def _query(session: AsyncSession):
            conditions = [knowledge.NovelKnowledgeInvalidationJob.project_id == project_id]
            if status is not None:
                conditions.append(knowledge.NovelKnowledgeInvalidationJob.status == status)
            stmt = (
                select(knowledge.NovelKnowledgeInvalidationJob)
                .where(*conditions)
                .order_by(
                    knowledge.NovelKnowledgeInvalidationJob.gmt_created.desc(),
                    knowledge.NovelKnowledgeInvalidationJob.id.desc(),
                )
            )
            if offset:
                stmt = stmt.offset(offset)
            if limit is not None:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_invalidation_jobs_page(
        self,
        project_id: str,
        *,
        status=None,
        chapter_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelKnowledgeInvalidationJob], int]:
        """One page of a project's invalidation jobs, newest first (stable order).

        The order is ``gmt_created DESC, id DESC``: ``id`` breaks ties so paging
        can never return the same job twice (or skip one) when several jobs share
        a timestamp.
        """

        async def _query(session: AsyncSession):
            conditions = [knowledge.NovelKnowledgeInvalidationJob.project_id == project_id]
            if status is not None:
                conditions.append(knowledge.NovelKnowledgeInvalidationJob.status == status)
            if chapter_id is not None:
                conditions.append(knowledge.NovelKnowledgeInvalidationJob.chapter_id == chapter_id)
            total = await session.scalar(
                select(func.count(knowledge.NovelKnowledgeInvalidationJob.id)).where(*conditions)
            )
            stmt = (
                select(knowledge.NovelKnowledgeInvalidationJob)
                .where(*conditions)
                .order_by(
                    knowledge.NovelKnowledgeInvalidationJob.gmt_created.desc(),
                    knowledge.NovelKnowledgeInvalidationJob.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            result = await session.execute(stmt)
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def list_stale_pending_invalidation_jobs(
        self, *, created_before: datetime, limit: int = 20
    ) -> List[knowledge.NovelKnowledgeInvalidationJob]:
        """``PENDING`` jobs that were never picked up (lost post-commit dispatch).

        Beat re-publishes them; the bound keeps one scan from flooding the queue.
        """

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.PENDING,
                    knowledge.NovelKnowledgeInvalidationJob.gmt_created <= created_before,
                )
                .order_by(
                    knowledge.NovelKnowledgeInvalidationJob.gmt_created.asc(),
                    knowledge.NovelKnowledgeInvalidationJob.id.asc(),
                )
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_valid_evidence_for_revisions(
        self, project_id: str, chapter_id: str, revision_ids: List[str]
    ) -> List[knowledge.NovelEvidence]:
        """``VALID`` evidence of a chapter anchored on the given revisions.

        Read-only scope input for the invalidation planner: it never writes, and
        the plan it produces is re-validated (and applied) inside the fenced
        transaction of :meth:`apply_invalidation_atomic`.
        """
        if not revision_ids:
            return []

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEvidence).where(
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.chapter_id == chapter_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                    knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
                    knowledge.NovelEvidence.revision_id.in_(revision_ids),
                )
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def renew_invalidation_job_lease(
        self,
        job_id: str,
        lease_token: str,
        *,
        lease_seconds: int = 300,
        now: Optional[datetime] = None,
    ) -> bool:
        """Extend a live lease; the token *and* the unexpired lease are CAS conditions.

        A lease that already expired is not renewable: the job may have been
        reclaimed by another worker, and extending it would let the stale worker
        overwrite the new one's result (fencing, §10.2).
        """
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                    knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                    knowledge.NovelKnowledgeInvalidationJob.lease_token == lease_token,
                    knowledge.NovelKnowledgeInvalidationJob.lease_expires_at.isnot(None),
                    knowledge.NovelKnowledgeInvalidationJob.lease_expires_at > now,
                )
                .values(
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    gmt_updated=now,
                )
                .execution_options(synchronize_session=False)
            )
            return (result.rowcount or 0) == 1

        return await self.execute_with_transaction(_operation)

    async def fail_invalidation_job_permanently(
        self, job_id: str, lease_token: str, error: str, *, now: Optional[datetime] = None
    ) -> bool:
        """Fail a RUNNING job without scheduling another retry (unrecoverable error).

        ``attempt_count`` is pinned to ``max_attempts`` in the same statement so
        that both scan predicates (``attempt_count < max_attempts``) and
        :meth:`claim_invalidation_job` reject the row: only an explicit manual
        retry, which resets ``attempt_count``, may run it again.
        """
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
                    status=knowledge.InvalidationJobStatus.FAILED,
                    attempt_count=knowledge.NovelKnowledgeInvalidationJob.max_attempts,
                    last_error=error,
                    next_retry_at=None,
                    finished_at=now,
                    lease_token=None,
                    lease_expires_at=None,
                    gmt_updated=now,
                )
                .execution_options(synchronize_session=False)
            )
            return (result.rowcount or 0) == 1

        return await self.execute_with_transaction(_operation)

    async def retry_invalidation_job_atomic(
        self, job_id: str, project_id: str, *, now: Optional[datetime] = None
    ) -> Optional[knowledge.NovelKnowledgeInvalidationJob]:
        """Requeue a ``FAILED`` job for exactly one more run (explicit manual retry).

        Only ``FAILED`` is accepted and no row is inserted, so a manual retry can
        never duplicate a job. ``attempt_count`` is reset (a ``FAILED`` row is
        pinned at ``max_attempts``) and the lease is cleared so the job is
        claimable again; ``last_error`` is kept as the failure record until the
        retried execution succeeds. Returns the refreshed job, or ``None`` when
        the job is missing / not ``FAILED`` (a losing race).
        """
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                    knowledge.NovelKnowledgeInvalidationJob.project_id == project_id,
                    knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.FAILED,
                )
                .values(
                    status=knowledge.InvalidationJobStatus.PENDING,
                    attempt_count=0,
                    next_retry_at=None,
                    finished_at=None,
                    lease_token=None,
                    lease_expires_at=None,
                    gmt_updated=now,
                )
                .execution_options(synchronize_session=False)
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

    async def apply_invalidation_atomic(
        self,
        job_id: str,
        lease_token: str,
        *,
        now: Optional[datetime] = None,
        preserve_evidence_ids: Optional[List[str]] = None,
        strategy: Optional[str] = None,
    ) -> InvalidationApplyResult:
        """Apply one job's invalidation and mark it ``DONE`` in a single transaction.

        Steps inside the one transaction (any failure rolls all of them back):

        1. lock the job row and fence it on ``status='RUNNING' AND
           lease_token=:token AND lease_expires_at > now`` — a reclaimed or
           expired lease is refused with ``lease_lost`` *before* any write;
        2. load the chapter and compute the superseded revision set by walking
           ``ChapterRevision.base_revision_id`` from the job's ``base_revision_id``
           (:func:`resolve_superseded_revision_ids`); a broken chain propagates
           ``RevisionChainError`` and aborts the transaction rather than guessing;
        3. mark the ``VALID`` evidence anchored on those revisions ``STALE`` — plus
           (only when a previous body actually existed) the chapter's version-less
           mirror-document evidence — writing ``stale_reason`` / ``stale_at`` only.
           Evidence rows, ``quote_hash`` and links are never deleted or rewritten,
           and later revisions are never touched. ``preserve_evidence_ids`` (the
           spans the revision diff proved unchanged, computed by the service
           outside this transaction) is excluded from the downgrade: those rows
           stay ``VALID`` because their quoted body text did not change;
        4. recompute ``NovelEntity.has_current_evidence`` for the entities cited by
           this chapter's evidence using the *live* ``current_revision_id``
           (:func:`_recompute_entity_evidence_flags`); aliases / relationships are
           only counted, never re-activated;
        5. mark the job ``DONE`` with the same lease CAS, recording the strategy
           actually used and both counters; a mismatch raises and rolls the whole
           transaction back, so a stale worker can never commit a partial result.
        """
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            job = (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeInvalidationJob)
                        .where(knowledge.NovelKnowledgeInvalidationJob.id == job_id)
                        .with_for_update()
                    )
                )
                .scalars()
                .first()
            )
            if job is None:
                return InvalidationApplyResult(INVALIDATION_APPLY_NOT_FOUND)

            fenced = (
                await session.execute(
                    select(knowledge.NovelKnowledgeInvalidationJob.id)
                    .where(
                        knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                        knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                        knowledge.NovelKnowledgeInvalidationJob.lease_token == lease_token,
                        knowledge.NovelKnowledgeInvalidationJob.lease_expires_at.isnot(None),
                        knowledge.NovelKnowledgeInvalidationJob.lease_expires_at > now,
                    )
                    .with_for_update()
                )
            ).first()
            if fenced is None:
                return InvalidationApplyResult(INVALIDATION_APPLY_LEASE_LOST)

            strategy_value = _invalidation_strategy_value(job, strategy)
            preserved_ids = sorted({evidence_id for evidence_id in (preserve_evidence_ids or []) if evidence_id})

            chapter = (
                (
                    await session.execute(
                        select(NovelChapter)
                        .where(NovelChapter.id == job.chapter_id)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .first()
            )
            if chapter is None:  # pragma: no cover - the job FK guarantees the chapter
                raise ValueError(f"chapter {job.chapter_id} is missing for invalidation job {job_id}")

            # ``populate_existing``: the scope walk must never read a stale
            # identity-map value (an expired ORM attribute would also raise a
            # lazy-load in the middle of the pure chain helper).
            revisions = list(
                (
                    await session.execute(
                        select(ChapterRevision)
                        .where(ChapterRevision.chapter_id == job.chapter_id)
                        .order_by(ChapterRevision.revision_number.asc(), ChapterRevision.id.asc())
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .all()
            )
            superseded = resolve_superseded_revision_ids(revisions, job.base_revision_id, chapter_id=job.chapter_id)

            stale_values = dict(
                validity_status=knowledge.EvidenceValidityStatus.STALE,
                stale_reason=f"superseded by revision {job.target_revision_id}",
                stale_at=now,
                gmt_updated=now,
            )
            stale_scope = [
                knowledge.NovelEvidence.project_id == job.project_id,
                knowledge.NovelEvidence.chapter_id == job.chapter_id,
                knowledge.NovelEvidence.gmt_deleted.is_(None),
                knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
            ]
            evidence_marked_stale = 0
            evidence_preserved = 0
            if superseded:
                superseded_scope = [*stale_scope, knowledge.NovelEvidence.revision_id.in_(superseded)]
                if preserved_ids:
                    # Count only rows that were really VALID in scope, so the
                    # counter describes this run and not the caller's input.
                    evidence_preserved = int(
                        await session.scalar(
                            select(func.count(knowledge.NovelEvidence.id)).where(
                                *superseded_scope, knowledge.NovelEvidence.id.in_(preserved_ids)
                            )
                        )
                        or 0
                    )
                conditions = list(superseded_scope)
                if preserved_ids:
                    conditions.append(knowledge.NovelEvidence.id.notin_(preserved_ids))
                result = await session.execute(
                    update(knowledge.NovelEvidence)
                    .where(*conditions)
                    .values(**stale_values)
                    .execution_options(synchronize_session=False)
                )
                evidence_marked_stale += result.rowcount or 0
            if job.base_revision_id is not None:
                # The chapter's mirror-document evidence anchors the body that was
                # just replaced. A first save replaces nothing, so it is skipped.
                result = await session.execute(
                    update(knowledge.NovelEvidence)
                    .where(
                        *stale_scope,
                        knowledge.NovelEvidence.revision_id.is_(None),
                        knowledge.NovelEvidence.document_id.isnot(None),
                    )
                    .values(**stale_values)
                    .execution_options(synchronize_session=False)
                )
                evidence_marked_stale += result.rowcount or 0

            entity_ids = await _knowledge_ids_cited_by_chapter(session, knowledge.NovelEntityEvidence, "entity_id", job)
            alias_ids = await _knowledge_ids_cited_by_chapter(
                session, knowledge.NovelEntityAliasEvidence, "alias_id", job
            )
            relationship_ids = await _knowledge_ids_cited_by_chapter(
                session, knowledge.NovelRelationshipEvidence, "relationship_id", job
            )
            flagged, cleared = await _recompute_entity_evidence_flags(session, job.project_id, entity_ids, now)

            completion = await session.execute(
                update(knowledge.NovelKnowledgeInvalidationJob)
                .where(
                    knowledge.NovelKnowledgeInvalidationJob.id == job_id,
                    knowledge.NovelKnowledgeInvalidationJob.status == knowledge.InvalidationJobStatus.RUNNING,
                    knowledge.NovelKnowledgeInvalidationJob.lease_token == lease_token,
                )
                .values(
                    status=knowledge.InvalidationJobStatus.DONE,
                    strategy=strategy_value,
                    evidence_marked_stale=evidence_marked_stale,
                    evidence_preserved=evidence_preserved,
                    finished_at=now,
                    last_error=None,
                    next_retry_at=None,
                    lease_token=None,
                    lease_expires_at=None,
                    gmt_updated=now,
                )
                .execution_options(synchronize_session=False)
            )
            if (completion.rowcount or 0) != 1:  # pragma: no cover - fenced above
                raise RuntimeError(f"invalidation job {job_id} lost its lease while applying; rolling back")
            await session.refresh(job)

            return InvalidationApplyResult(
                INVALIDATION_APPLY_DONE,
                job=job,
                superseded_revision_ids=superseded,
                evidence_marked_stale=evidence_marked_stale,
                evidence_preserved=evidence_preserved,
                strategy=strategy_value.value,
                entities_recomputed=len(set(entity_ids)),
                entities_flagged_current=flagged,
                entities_cleared=cleared,
                aliases_in_scope=len(set(alias_ids)),
                relationships_in_scope=len(set(relationship_ids)),
            )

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


# --------------------------------------------------------------------------- #
# Candidate review writes (M2.4.2)
# --------------------------------------------------------------------------- #
REVIEW_WRITE_UPDATED = "updated"
REVIEW_WRITE_NOT_FOUND = "not_found"
REVIEW_WRITE_STATE_CONFLICT = "state_conflict"
REVIEW_WRITE_VERSION_CONFLICT = "version_conflict"
REVIEW_WRITE_EVIDENCE_MISSING = "evidence_missing"
REVIEW_WRITE_ENDPOINT_CONFLICT = "endpoint_conflict"
REVIEW_WRITE_UNIQUE_CONFLICT = "unique_conflict"


@dataclass
class ReviewWriteResult:
    """Outcome of an atomic candidate review write.

    ``status`` is one of the ``REVIEW_WRITE_*`` constants. ``row`` is the
    re-read row for every outcome except ``not_found``; for a conflict it shows
    the state that caused the rejection. Nothing is written for any
    non-``updated`` outcome.
    """

    status: str
    row: Optional[object] = None


@dataclass
class ReviewLogContext:
    """Caller-supplied audit context for one review write (M2.7.2).

    The before/after snapshots and row versions are captured inside the review
    transaction, not by the caller, so they always describe the row the
    compare-and-swap actually transitioned.
    """

    decision: object  # ``knowledge.ReviewLogDecision`` or its string value
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    note: Optional[str] = None


def _review_row_snapshot(row) -> Dict[str, object]:
    """Full, JSON-safe business snapshot of one reviewed row."""
    if row is None:
        return {}
    return {column.name: _snapshot_value(getattr(row, column.name)) for column in row.__table__.columns}


@dataclass
class _ReviewRowState:
    """Frozen pre-review state.

    The snapshot and the row version are captured *before* the update: the
    ORM identity map would otherwise refresh the same instance in place when
    the row is re-read after the update, making a "before" snapshot show the
    after state.
    """

    snapshot: Dict[str, object]
    row_version: int


def _review_row_state(row) -> Optional[_ReviewRowState]:
    if row is None:
        return None
    return _ReviewRowState(snapshot=_review_row_snapshot(row), row_version=row.row_version)


async def _append_review_log(
    session: AsyncSession,
    *,
    project_id: str,
    context: ReviewLogContext,
    before: Optional[_ReviewRowState],
    after,
    entity_id: Optional[str] = None,
    alias_id: Optional[str] = None,
    relationship_id: Optional[str] = None,
) -> knowledge.NovelKnowledgeReviewLog:
    """Insert the append-only review log for a transition that just succeeded."""
    after_state = _review_row_state(after)
    log = knowledge.NovelKnowledgeReviewLog(
        project_id=project_id,
        entity_id=entity_id,
        alias_id=alias_id,
        relationship_id=relationship_id,
        decision=knowledge.ReviewLogDecision(getattr(context.decision, "value", context.decision)),
        before_snapshot=before.snapshot if before is not None else {},
        after_snapshot=after_state.snapshot if after_state is not None else {},
        row_version_before=before.row_version if before is not None else 0,
        row_version_after=after_state.row_version if after_state is not None else 0,
        reviewed_by=context.reviewed_by,
        reviewed_at=context.reviewed_at or utc_now(),
        note=context.note,
    )
    session.add(log)
    await session.flush()
    return log


def _valid_evidence_exists(project_id: str, link_model, target_column, target_expression):
    """``EXISTS`` a live VALID evidence row linked to the reviewed row.

    Evaluated inside the same ``UPDATE`` statement as the state transition, so a
    concurrent invalidation can never slip between "evidence looks valid" and
    "candidate is confirmed".
    """
    return exists(
        select(1)
        .select_from(link_model)
        .join(knowledge.NovelEvidence, knowledge.NovelEvidence.id == link_model.evidence_id)
        .where(
            target_column == target_expression,
            link_model.project_id == project_id,
            knowledge.NovelEvidence.project_id == project_id,
            knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
            knowledge.NovelEvidence.gmt_deleted.is_(None),
        )
    )


def _confirmed_entity_exists(project_id: str, entity_id_expression):
    """``EXISTS`` a live CONFIRMED entity (used to fence alias/relationship confirms)."""
    return exists(
        select(1)
        .select_from(knowledge.NovelEntity)
        .where(
            knowledge.NovelEntity.id == entity_id_expression,
            knowledge.NovelEntity.project_id == project_id,
            knowledge.NovelEntity.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
            knowledge.NovelEntity.gmt_deleted.is_(None),
        )
    )


async def _reload_review_row(session: AsyncSession, model, row_id: str, project_id: str):
    result = await session.execute(
        select(model)
        .where(model.id == row_id, model.project_id == project_id)
        .execution_options(populate_existing=True)
    )
    return result.scalars().first()


class AsyncNovelKnowledgeReviewRepositoryMixin(AsyncRepositoryProtocol):
    """Atomic, compare-and-swap candidate review writes.

    Every method applies the field changes, the review status, the audit fields
    and the ``row_version`` bump in **one** conditional ``UPDATE``:

    - ``review_status = 'CANDIDATE'`` (only a candidate may be reviewed);
    - ``row_version = expected_row_version`` (optimistic concurrency);
    - for a confirm, ``EXISTS`` a VALID evidence link and, for alias /
      relationship, an ``EXISTS`` CONFIRMED owning entity / endpoints, so the
      evidence and ownership checks are part of the same statement.

    A zero-row result is classified by re-reading the row. The update runs in a
    savepoint, so a uniqueness violation (alias text collision) leaves the
    caller's transaction usable.
    """

    async def review_novel_entity_atomic(
        self,
        project_id: str,
        entity_id: str,
        *,
        review_status,
        expected_row_version: int,
        reviewed_by: Optional[str] = None,
        reviewed_at=None,
        review_note: Optional[str] = None,
        changes: Optional[Dict[str, object]] = None,
        review_log: Optional[ReviewLogContext] = None,
    ) -> ReviewWriteResult:
        values: Dict[str, object] = dict(changes or {})
        values.update(
            review_status=review_status,
            reviewed_by=reviewed_by,
            reviewed_at=reviewed_at,
            review_note=review_note,
            row_version=knowledge.NovelEntity.row_version + 1,
            gmt_updated=utc_now(),
        )
        conditions = [
            knowledge.NovelEntity.id == entity_id,
            knowledge.NovelEntity.project_id == project_id,
            knowledge.NovelEntity.gmt_deleted.is_(None),
            knowledge.NovelEntity.review_status == knowledge.KnowledgeReviewStatus.CANDIDATE,
            knowledge.NovelEntity.row_version == expected_row_version,
        ]
        if review_status == knowledge.KnowledgeReviewStatus.CONFIRMED:
            conditions.append(
                _valid_evidence_exists(
                    project_id,
                    knowledge.NovelEntityEvidence,
                    knowledge.NovelEntityEvidence.entity_id,
                    knowledge.NovelEntity.id,
                )
            )

        async def _operation(session: AsyncSession):
            # Entity review never touches a unique constraint, so the update can
            # join the caller's transaction directly (no savepoint).
            before = None
            if review_log is not None:
                before = _review_row_state(
                    await _reload_review_row(session, knowledge.NovelEntity, entity_id, project_id)
                )
            result = await session.execute(update(knowledge.NovelEntity).where(*conditions).values(**values))
            row = await _reload_review_row(session, knowledge.NovelEntity, entity_id, project_id)
            if (result.rowcount or 0) == 1 and row is not None:
                if review_log is not None:
                    # Same transaction as the CAS: a failed review leaves no log.
                    await _append_review_log(
                        session,
                        project_id=project_id,
                        context=review_log,
                        before=before,
                        after=row,
                        entity_id=row.id,
                    )
                return ReviewWriteResult(REVIEW_WRITE_UPDATED, row)
            if row is None:
                return ReviewWriteResult(REVIEW_WRITE_NOT_FOUND)
            if row.row_version != expected_row_version:
                return ReviewWriteResult(REVIEW_WRITE_VERSION_CONFLICT, row)
            if row.review_status != knowledge.KnowledgeReviewStatus.CANDIDATE:
                return ReviewWriteResult(REVIEW_WRITE_STATE_CONFLICT, row)
            if review_status == knowledge.KnowledgeReviewStatus.CONFIRMED:
                return ReviewWriteResult(REVIEW_WRITE_EVIDENCE_MISSING, row)
            return ReviewWriteResult(REVIEW_WRITE_STATE_CONFLICT, row)

        return await self.execute_with_transaction(_operation)

    async def review_novel_entity_alias_atomic(
        self,
        project_id: str,
        alias_id: str,
        *,
        review_status,
        expected_row_version: int,
        changes: Optional[Dict[str, object]] = None,
        review_log: Optional[ReviewLogContext] = None,
    ) -> ReviewWriteResult:
        values: Dict[str, object] = dict(changes or {})
        values.update(
            review_status=review_status,
            row_version=knowledge.NovelEntityAlias.row_version + 1,
            gmt_updated=utc_now(),
        )
        conditions = [
            knowledge.NovelEntityAlias.id == alias_id,
            knowledge.NovelEntityAlias.project_id == project_id,
            knowledge.NovelEntityAlias.gmt_deleted.is_(None),
            knowledge.NovelEntityAlias.review_status == knowledge.KnowledgeReviewStatus.CANDIDATE,
            knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
            knowledge.NovelEntityAlias.row_version == expected_row_version,
        ]
        if review_status == knowledge.KnowledgeReviewStatus.CONFIRMED:
            conditions.append(_confirmed_entity_exists(project_id, knowledge.NovelEntityAlias.entity_id))
            conditions.append(
                _valid_evidence_exists(
                    project_id,
                    knowledge.NovelEntityAliasEvidence,
                    knowledge.NovelEntityAliasEvidence.alias_id,
                    knowledge.NovelEntityAlias.id,
                )
            )

        async def _operation(session: AsyncSession):
            before = None
            if review_log is not None:
                before = _review_row_state(
                    await _reload_review_row(session, knowledge.NovelEntityAlias, alias_id, project_id)
                )
            try:
                async with session.begin_nested():
                    result = await session.execute(
                        update(knowledge.NovelEntityAlias).where(*conditions).values(**values)
                    )
            except IntegrityError:
                # ACTIVE (entity, normalized_alias, alias_type) uniqueness. The
                # savepoint keeps the outer transaction (and session) usable.
                return ReviewWriteResult(REVIEW_WRITE_UNIQUE_CONFLICT)
            row = await _reload_review_row(session, knowledge.NovelEntityAlias, alias_id, project_id)
            if (result.rowcount or 0) == 1 and row is not None:
                if review_log is not None:
                    await _append_review_log(
                        session,
                        project_id=project_id,
                        context=review_log,
                        before=before,
                        after=row,
                        alias_id=row.id,
                    )
                return ReviewWriteResult(REVIEW_WRITE_UPDATED, row)
            if row is None:
                return ReviewWriteResult(REVIEW_WRITE_NOT_FOUND)
            if row.row_version != expected_row_version:
                return ReviewWriteResult(REVIEW_WRITE_VERSION_CONFLICT, row)
            if (
                row.review_status != knowledge.KnowledgeReviewStatus.CANDIDATE
                or row.state != knowledge.AssertionState.ACTIVE
            ):
                return ReviewWriteResult(REVIEW_WRITE_STATE_CONFLICT, row)
            if review_status == knowledge.KnowledgeReviewStatus.CONFIRMED:
                owning_entity = await session.get(knowledge.NovelEntity, row.entity_id)
                if (
                    owning_entity is None
                    or owning_entity.gmt_deleted is not None
                    or owning_entity.review_status != knowledge.KnowledgeReviewStatus.CONFIRMED
                ):
                    return ReviewWriteResult(REVIEW_WRITE_ENDPOINT_CONFLICT, row)
                return ReviewWriteResult(REVIEW_WRITE_EVIDENCE_MISSING, row)
            return ReviewWriteResult(REVIEW_WRITE_STATE_CONFLICT, row)

        return await self.execute_with_transaction(_operation)

    async def review_novel_relationship_atomic(
        self,
        project_id: str,
        relationship_id: str,
        *,
        review_status,
        expected_row_version: int,
        changes: Optional[Dict[str, object]] = None,
        review_log: Optional[ReviewLogContext] = None,
    ) -> ReviewWriteResult:
        values: Dict[str, object] = dict(changes or {})
        values.update(
            review_status=review_status,
            row_version=knowledge.NovelRelationship.row_version + 1,
            gmt_updated=utc_now(),
        )
        conditions = [
            knowledge.NovelRelationship.id == relationship_id,
            knowledge.NovelRelationship.project_id == project_id,
            knowledge.NovelRelationship.gmt_deleted.is_(None),
            knowledge.NovelRelationship.review_status == knowledge.KnowledgeReviewStatus.CANDIDATE,
            knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
            knowledge.NovelRelationship.row_version == expected_row_version,
        ]
        if review_status == knowledge.KnowledgeReviewStatus.CONFIRMED:
            conditions.append(_confirmed_entity_exists(project_id, knowledge.NovelRelationship.source_entity_id))
            conditions.append(_confirmed_entity_exists(project_id, knowledge.NovelRelationship.target_entity_id))
            conditions.append(
                _valid_evidence_exists(
                    project_id,
                    knowledge.NovelRelationshipEvidence,
                    knowledge.NovelRelationshipEvidence.relationship_id,
                    knowledge.NovelRelationship.id,
                )
            )

        async def _operation(session: AsyncSession):
            before = None
            if review_log is not None:
                before = _review_row_state(
                    await _reload_review_row(session, knowledge.NovelRelationship, relationship_id, project_id)
                )
            result = await session.execute(update(knowledge.NovelRelationship).where(*conditions).values(**values))
            row = await _reload_review_row(session, knowledge.NovelRelationship, relationship_id, project_id)
            if (result.rowcount or 0) == 1 and row is not None:
                if review_log is not None:
                    await _append_review_log(
                        session,
                        project_id=project_id,
                        context=review_log,
                        before=before,
                        after=row,
                        relationship_id=row.id,
                    )
                return ReviewWriteResult(REVIEW_WRITE_UPDATED, row)
            if row is None:
                return ReviewWriteResult(REVIEW_WRITE_NOT_FOUND)
            if row.row_version != expected_row_version:
                return ReviewWriteResult(REVIEW_WRITE_VERSION_CONFLICT, row)
            if (
                row.review_status != knowledge.KnowledgeReviewStatus.CANDIDATE
                or row.state != knowledge.AssertionState.ACTIVE
            ):
                return ReviewWriteResult(REVIEW_WRITE_STATE_CONFLICT, row)
            if review_status == knowledge.KnowledgeReviewStatus.CONFIRMED:
                for endpoint_id in (row.source_entity_id, row.target_entity_id):
                    endpoint = await session.get(knowledge.NovelEntity, endpoint_id)
                    if (
                        endpoint is None
                        or endpoint.gmt_deleted is not None
                        or endpoint.review_status != knowledge.KnowledgeReviewStatus.CONFIRMED
                    ):
                        return ReviewWriteResult(REVIEW_WRITE_ENDPOINT_CONFLICT, row)
                return ReviewWriteResult(REVIEW_WRITE_EVIDENCE_MISSING, row)
            return ReviewWriteResult(REVIEW_WRITE_STATE_CONFLICT, row)

        return await self.execute_with_transaction(_operation)


# --------------------------------------------------------------------------- #
# Candidate queries (M2.4.3)
# --------------------------------------------------------------------------- #
def _candidate_evidence_exists(
    project_id: str,
    link_model,
    target_column,
    *,
    evidence_id: Optional[str] = None,
    chapter_id: Optional[str] = None,
    revision_id: Optional[str] = None,
):
    """``EXISTS`` a project-scoped evidence link matching the optional filters.

    Used instead of a join so one candidate with several matching evidence rows
    is still returned once (no ``DISTINCT`` and no count/list mismatch).
    """
    stmt = select(1).select_from(link_model)
    conditions = [
        link_model.project_id == project_id,
        _correlated_target_condition(link_model, target_column),
    ]
    if evidence_id is not None:
        conditions.append(link_model.evidence_id == evidence_id)
    if chapter_id is not None or revision_id is not None:
        stmt = stmt.join(knowledge.NovelEvidence, knowledge.NovelEvidence.id == link_model.evidence_id)
        conditions.extend(
            [
                knowledge.NovelEvidence.project_id == project_id,
                knowledge.NovelEvidence.gmt_deleted.is_(None),
            ]
        )
        if chapter_id is not None:
            conditions.append(knowledge.NovelEvidence.chapter_id == chapter_id)
        if revision_id is not None:
            conditions.append(knowledge.NovelEvidence.revision_id == revision_id)
    return exists(stmt.where(*conditions))


def _correlated_target_condition(link_model, target_column):
    """Correlate the link table with the outer candidate row.

    ``target_column`` is the outer model column (e.g. ``NovelEntity.id``);
    the link column is derived from the link table name.
    """
    table = link_model.__table__
    if "entity_id" in table.c:
        return table.c.entity_id == target_column
    if "alias_id" in table.c:
        return table.c.alias_id == target_column
    return table.c.relationship_id == target_column


class AsyncNovelKnowledgeCandidateQueryRepositoryMixin(AsyncRepositoryProtocol):
    """Read-only candidate queries and evidence summaries (M2.4.3).

    Every method is scoped by ``project_id``; ownership is resolved by the
    service layer. Filters are optional and composable: ``review_status`` on the
    candidate, and an evidence-link ``EXISTS`` for ``chapter_id`` /
    ``revision_id`` / ``evidence_id``. Ordering is ``gmt_created ASC, id ASC`` so
    pagination is stable even when timestamps collide.
    """

    async def query_novel_entity_candidates(
        self,
        project_id: str,
        *,
        review_status: Optional[knowledge.KnowledgeReviewStatus] = None,
        evidence_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelEntity], int]:
        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelEntity.project_id == project_id,
                knowledge.NovelEntity.gmt_deleted.is_(None),
            ]
            if review_status is not None:
                conditions.append(knowledge.NovelEntity.review_status == review_status)
            if evidence_id is not None or chapter_id is not None or revision_id is not None:
                conditions.append(
                    _candidate_evidence_exists(
                        project_id,
                        knowledge.NovelEntityEvidence,
                        knowledge.NovelEntity.id,
                        evidence_id=evidence_id,
                        chapter_id=chapter_id,
                        revision_id=revision_id,
                    )
                )
            total = await session.scalar(select(func.count(knowledge.NovelEntity.id)).where(*conditions))
            result = await session.execute(
                select(knowledge.NovelEntity)
                .where(*conditions)
                .order_by(knowledge.NovelEntity.gmt_created.asc(), knowledge.NovelEntity.id.asc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def query_novel_entity_alias_candidates(
        self,
        project_id: str,
        *,
        review_status: Optional[knowledge.KnowledgeReviewStatus] = None,
        evidence_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelEntityAlias], int]:
        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelEntityAlias.project_id == project_id,
                knowledge.NovelEntityAlias.gmt_deleted.is_(None),
            ]
            if review_status is not None:
                conditions.append(knowledge.NovelEntityAlias.review_status == review_status)
            if evidence_id is not None or chapter_id is not None or revision_id is not None:
                conditions.append(
                    _candidate_evidence_exists(
                        project_id,
                        knowledge.NovelEntityAliasEvidence,
                        knowledge.NovelEntityAlias.id,
                        evidence_id=evidence_id,
                        chapter_id=chapter_id,
                        revision_id=revision_id,
                    )
                )
            total = await session.scalar(select(func.count(knowledge.NovelEntityAlias.id)).where(*conditions))
            result = await session.execute(
                select(knowledge.NovelEntityAlias)
                .where(*conditions)
                .order_by(
                    knowledge.NovelEntityAlias.gmt_created.asc(),
                    knowledge.NovelEntityAlias.id.asc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def query_novel_relationship_candidates(
        self,
        project_id: str,
        *,
        review_status: Optional[knowledge.KnowledgeReviewStatus] = None,
        evidence_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelRelationship], int]:
        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelRelationship.project_id == project_id,
                knowledge.NovelRelationship.gmt_deleted.is_(None),
            ]
            if review_status is not None:
                conditions.append(knowledge.NovelRelationship.review_status == review_status)
            if evidence_id is not None or chapter_id is not None or revision_id is not None:
                conditions.append(
                    _candidate_evidence_exists(
                        project_id,
                        knowledge.NovelRelationshipEvidence,
                        knowledge.NovelRelationship.id,
                        evidence_id=evidence_id,
                        chapter_id=chapter_id,
                        revision_id=revision_id,
                    )
                )
            total = await session.scalar(select(func.count(knowledge.NovelRelationship.id)).where(*conditions))
            result = await session.execute(
                select(knowledge.NovelRelationship)
                .where(*conditions)
                .order_by(
                    knowledge.NovelRelationship.gmt_created.asc(),
                    knowledge.NovelRelationship.id.asc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def list_novel_entities_by_ids(self, project_id: str, entity_ids: List[str]) -> List[knowledge.NovelEntity]:
        """Batch entity lookup used to resolve relationship / alias endpoints."""
        if not entity_ids:
            return []

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntity).where(
                    knowledge.NovelEntity.project_id == project_id,
                    knowledge.NovelEntity.id.in_(entity_ids),
                    knowledge.NovelEntity.gmt_deleted.is_(None),
                )
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_novel_candidate_evidence_summaries(
        self,
        project_id: str,
        link_model,
        target_ids: List[str],
        *,
        valid_only: bool = False,
    ) -> List[Dict[str, object]]:
        """Batch-load the evidence summaries of many candidates in one query.

        Returns one dict per (candidate, evidence) pair. The caller groups by
        ``target_id``; this is what keeps the query count independent of the
        number of candidates (no N+1). ``valid_only`` restricts the result to
        evidence that is still a current fact (formal knowledge reads).
        """
        if not target_ids:
            return []

        table = link_model.__table__
        if "entity_id" in table.c:
            target_column = table.c.entity_id
        elif "alias_id" in table.c:
            target_column = table.c.alias_id
        else:
            target_column = table.c.relationship_id

        async def _query(session: AsyncSession):
            conditions = [
                table.c.project_id == project_id,
                target_column.in_(target_ids),
                knowledge.NovelEvidence.project_id == project_id,
                knowledge.NovelEvidence.gmt_deleted.is_(None),
            ]
            if valid_only:
                conditions.append(knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID)
            stmt = (
                select(
                    target_column.label("target_id"),
                    knowledge.NovelEvidence.id.label("evidence_id"),
                    knowledge.NovelEvidence.chapter_id,
                    knowledge.NovelEvidence.revision_id,
                    knowledge.NovelEvidence.evidence_type,
                    knowledge.NovelEvidence.analysis_source,
                    knowledge.NovelEvidence.quote,
                    knowledge.NovelEvidence.span_start,
                    knowledge.NovelEvidence.span_end,
                    knowledge.NovelEvidence.validity_status,
                    table.c.link_type,
                    NovelChapter.title.label("chapter_title"),
                    ChapterRevision.revision_number,
                )
                .select_from(table)
                .join(knowledge.NovelEvidence, knowledge.NovelEvidence.id == table.c.evidence_id)
                .outerjoin(NovelChapter, NovelChapter.id == knowledge.NovelEvidence.chapter_id)
                .outerjoin(ChapterRevision, ChapterRevision.id == knowledge.NovelEvidence.revision_id)
                .where(*conditions)
                .order_by(
                    target_column.asc(),
                    knowledge.NovelEvidence.gmt_created.asc(),
                    knowledge.NovelEvidence.id.asc(),
                )
            )
            result = await session.execute(stmt)
            return [dict(row._mapping) for row in result.all()]

        return await self._execute_query(_query)

    # ------------------------------------------------------------------ #
    # Confirmed-knowledge context for extraction (M2.7.3)
    # ------------------------------------------------------------------ #
    async def list_confirmed_entities_with_current_evidence(
        self, project_id: str, *, limit: int = 200
    ) -> List[knowledge.NovelEntity]:
        """Confirmed, live, non-merged entities that still have valid evidence.

        This is the only entity set the extraction prompt may receive as
        cross-chapter context: candidates, rejected rows, soft-deleted rows,
        merged entities and rows whose evidence went stale are all excluded.
        """

        async def _query(session: AsyncSession):
            valid_evidence = exists(
                select(1)
                .select_from(knowledge.NovelEntityEvidence)
                .join(
                    knowledge.NovelEvidence,
                    knowledge.NovelEvidence.id == knowledge.NovelEntityEvidence.evidence_id,
                )
                .where(
                    knowledge.NovelEntityEvidence.entity_id == knowledge.NovelEntity.id,
                    knowledge.NovelEntityEvidence.project_id == project_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                    knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
                )
            )
            result = await session.execute(
                select(knowledge.NovelEntity)
                .where(
                    knowledge.NovelEntity.project_id == project_id,
                    knowledge.NovelEntity.gmt_deleted.is_(None),
                    knowledge.NovelEntity.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
                    knowledge.NovelEntity.merged_into_entity_id.is_(None),
                    knowledge.NovelEntity.has_current_evidence.is_(True),
                    valid_evidence,
                )
                .order_by(knowledge.NovelEntity.name.asc(), knowledge.NovelEntity.id.asc())
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_confirmed_aliases_for_entities(
        self, project_id: str, entity_ids: List[str], *, limit: int = 400
    ) -> List[knowledge.NovelEntityAlias]:
        """Confirmed, ACTIVE aliases (with valid evidence) of the given entities."""
        if not entity_ids:
            return []

        async def _query(session: AsyncSession):
            valid_evidence = exists(
                select(1)
                .select_from(knowledge.NovelEntityAliasEvidence)
                .join(
                    knowledge.NovelEvidence,
                    knowledge.NovelEvidence.id == knowledge.NovelEntityAliasEvidence.evidence_id,
                )
                .where(
                    knowledge.NovelEntityAliasEvidence.alias_id == knowledge.NovelEntityAlias.id,
                    knowledge.NovelEntityAliasEvidence.project_id == project_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                    knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
                )
            )
            result = await session.execute(
                select(knowledge.NovelEntityAlias)
                .where(
                    knowledge.NovelEntityAlias.project_id == project_id,
                    knowledge.NovelEntityAlias.entity_id.in_(entity_ids),
                    knowledge.NovelEntityAlias.gmt_deleted.is_(None),
                    knowledge.NovelEntityAlias.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
                    knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
                    valid_evidence,
                )
                .order_by(knowledge.NovelEntityAlias.alias_text.asc(), knowledge.NovelEntityAlias.id.asc())
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_confirmed_relationships_for_entities(
        self, project_id: str, entity_ids: List[str], *, limit: int = 200
    ) -> List[knowledge.NovelRelationship]:
        """Confirmed, ACTIVE relationships (with valid evidence) between the given entities."""
        if not entity_ids:
            return []

        async def _query(session: AsyncSession):
            valid_evidence = exists(
                select(1)
                .select_from(knowledge.NovelRelationshipEvidence)
                .join(
                    knowledge.NovelEvidence,
                    knowledge.NovelEvidence.id == knowledge.NovelRelationshipEvidence.evidence_id,
                )
                .where(
                    knowledge.NovelRelationshipEvidence.relationship_id == knowledge.NovelRelationship.id,
                    knowledge.NovelRelationshipEvidence.project_id == project_id,
                    knowledge.NovelEvidence.project_id == project_id,
                    knowledge.NovelEvidence.gmt_deleted.is_(None),
                    knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
                )
            )
            result = await session.execute(
                select(knowledge.NovelRelationship)
                .where(
                    knowledge.NovelRelationship.project_id == project_id,
                    knowledge.NovelRelationship.source_entity_id.in_(entity_ids),
                    knowledge.NovelRelationship.target_entity_id.in_(entity_ids),
                    knowledge.NovelRelationship.gmt_deleted.is_(None),
                    knowledge.NovelRelationship.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
                    knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
                    valid_evidence,
                )
                .order_by(
                    knowledge.NovelRelationship.relationship_type.asc(),
                    knowledge.NovelRelationship.id.asc(),
                )
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)


# --------------------------------------------------------------------------- #
# Formal knowledge reads (M2.7.4)
# --------------------------------------------------------------------------- #
#: Sorts accepted by :meth:`query_novel_formal_entities`.
FORMAL_ENTITY_SORTS = ("name_asc", "name_desc", "created_asc", "created_desc")


def _formal_entity_conditions(project_id: str, entity=knowledge.NovelEntity):
    """Conditions that make one entity row a *current formal fact*.

    Confirmed + not soft-deleted + not merged. Evidence validity is added by
    the caller because entity, alias and relationship reads each anchor it on a
    different link table.
    """
    return [
        entity.project_id == project_id,
        entity.gmt_deleted.is_(None),
        entity.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
        entity.merged_into_entity_id.is_(None),
    ]


def _valid_link_exists(project_id: str, link_model, link_target_column, target_column, *, chapter_id=None):
    """``EXISTS``: the target still has at least one valid, live evidence link.

    ``VALID`` is the current-fact marker maintained by the invalidation flow; a
    ``STALE`` / ``INVALIDATED`` evidence row is history and never qualifies.
    """
    statement = (
        select(1)
        .select_from(link_model)
        .join(knowledge.NovelEvidence, knowledge.NovelEvidence.id == link_model.evidence_id)
        .where(
            link_target_column == target_column,
            link_model.project_id == project_id,
            knowledge.NovelEvidence.project_id == project_id,
            knowledge.NovelEvidence.gmt_deleted.is_(None),
            knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
        )
    )
    if chapter_id is not None:
        statement = statement.where(knowledge.NovelEvidence.chapter_id == chapter_id)
    return exists(statement)


def _formal_endpoint_conditions(project_id: str, entity_id_column):
    """Conditions that make one relationship endpoint a *visible* formal entity.

    Confirmed, live, non-merged **and** still backed by valid evidence: a
    relationship must never surface an endpoint that the formal entity query
    itself would hide.
    """
    return [
        exists(
            select(1)
            .where(
                knowledge.NovelEntity.id == entity_id_column,
                knowledge.NovelEntity.project_id == project_id,
                knowledge.NovelEntity.gmt_deleted.is_(None),
                knowledge.NovelEntity.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
                knowledge.NovelEntity.merged_into_entity_id.is_(None),
            )
            .correlate(knowledge.NovelRelationship)
        ),
        _valid_link_exists(
            project_id,
            knowledge.NovelEntityEvidence,
            knowledge.NovelEntityEvidence.entity_id,
            entity_id_column,
        ),
    ]


class AsyncNovelKnowledgeQueryRepositoryMixin(AsyncRepositoryProtocol):
    """Project-scoped read queries for formal knowledge and its audit trails.

    Every method here is read-only and filtered to ``CONFIRMED``, live,
    non-merged rows with valid evidence; candidate rows can never leak into a
    formal read. Pagination is done in SQL with a stable tie-breaker.
    """

    async def query_novel_formal_entities(
        self,
        project_id: str,
        *,
        entity_type=None,
        keyword: Optional[str] = None,
        chapter_id: Optional[str] = None,
        sort: str = "name_asc",
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelEntity], int]:
        conditions = _formal_entity_conditions(project_id)
        if entity_type is not None:
            conditions.append(knowledge.NovelEntity.entity_type == entity_type)
        conditions.append(
            _valid_link_exists(
                project_id,
                knowledge.NovelEntityEvidence,
                knowledge.NovelEntityEvidence.entity_id,
                knowledge.NovelEntity.id,
                chapter_id=chapter_id,
            )
        )
        if keyword:
            pattern = f"%{keyword}%"
            conditions.append(
                or_(
                    knowledge.NovelEntity.name.ilike(pattern),
                    exists(
                        select(1)
                        .select_from(knowledge.NovelEntityAlias)
                        .where(
                            knowledge.NovelEntityAlias.entity_id == knowledge.NovelEntity.id,
                            knowledge.NovelEntityAlias.project_id == project_id,
                            knowledge.NovelEntityAlias.gmt_deleted.is_(None),
                            knowledge.NovelEntityAlias.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
                            knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
                            knowledge.NovelEntityAlias.alias_text.ilike(pattern),
                        )
                        .correlate(knowledge.NovelEntity)
                    ),
                )
            )

        orderings = {
            "name_asc": (knowledge.NovelEntity.name.asc(), knowledge.NovelEntity.id.asc()),
            "name_desc": (knowledge.NovelEntity.name.desc(), knowledge.NovelEntity.id.asc()),
            "created_asc": (knowledge.NovelEntity.gmt_created.asc(), knowledge.NovelEntity.id.asc()),
            "created_desc": (knowledge.NovelEntity.gmt_created.desc(), knowledge.NovelEntity.id.desc()),
        }
        ordering = orderings.get(sort, orderings["name_asc"])

        async def _query(session: AsyncSession):
            total = await session.scalar(select(func.count(knowledge.NovelEntity.id)).where(*conditions))
            result = await session.execute(
                select(knowledge.NovelEntity)
                .where(*conditions)
                .order_by(*ordering)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def get_novel_formal_entity(self, project_id: str, entity_id: str):
        conditions = _formal_entity_conditions(project_id) + [knowledge.NovelEntity.id == entity_id]
        conditions.append(
            _valid_link_exists(
                project_id,
                knowledge.NovelEntityEvidence,
                knowledge.NovelEntityEvidence.entity_id,
                knowledge.NovelEntity.id,
            )
        )

        async def _query(session: AsyncSession):
            result = await session.execute(select(knowledge.NovelEntity).where(*conditions))
            return result.scalars().first()

        return await self._execute_query(_query)

    async def count_novel_formal_entity_stats(
        self, project_id: str, entity_ids: List[str]
    ) -> Dict[str, Dict[str, int]]:
        """Alias / relationship / evidence counts of the given formal entities."""
        if not entity_ids:
            return {}

        formal_alias_conditions = [
            knowledge.NovelEntityAlias.project_id == project_id,
            knowledge.NovelEntityAlias.entity_id.in_(entity_ids),
            knowledge.NovelEntityAlias.gmt_deleted.is_(None),
            knowledge.NovelEntityAlias.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
            knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
            _valid_link_exists(
                project_id,
                knowledge.NovelEntityAliasEvidence,
                knowledge.NovelEntityAliasEvidence.alias_id,
                knowledge.NovelEntityAlias.id,
            ),
        ]
        formal_relationship_conditions = [
            knowledge.NovelRelationship.project_id == project_id,
            knowledge.NovelRelationship.gmt_deleted.is_(None),
            knowledge.NovelRelationship.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
            knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
            _valid_link_exists(
                project_id,
                knowledge.NovelRelationshipEvidence,
                knowledge.NovelRelationshipEvidence.relationship_id,
                knowledge.NovelRelationship.id,
            ),
            *_formal_endpoint_conditions(project_id, knowledge.NovelRelationship.source_entity_id),
            *_formal_endpoint_conditions(project_id, knowledge.NovelRelationship.target_entity_id),
        ]
        evidence_conditions = [
            knowledge.NovelEntityEvidence.project_id == project_id,
            knowledge.NovelEntityEvidence.entity_id.in_(entity_ids),
            knowledge.NovelEvidence.project_id == project_id,
            knowledge.NovelEvidence.gmt_deleted.is_(None),
            knowledge.NovelEvidence.validity_status == knowledge.EvidenceValidityStatus.VALID,
        ]

        async def _query(session: AsyncSession):
            stats: Dict[str, Dict[str, int]] = {
                entity_id: {"alias_count": 0, "relationship_count": 0, "evidence_count": 0} for entity_id in entity_ids
            }

            alias_rows = await session.execute(
                select(knowledge.NovelEntityAlias.entity_id, func.count(knowledge.NovelEntityAlias.id))
                .where(*formal_alias_conditions)
                .group_by(knowledge.NovelEntityAlias.entity_id)
            )
            for entity_id, count in alias_rows.all():
                stats.setdefault(entity_id, {})["alias_count"] = int(count or 0)

            for column in (
                knowledge.NovelRelationship.source_entity_id,
                knowledge.NovelRelationship.target_entity_id,
            ):
                rows = await session.execute(
                    select(column, func.count(knowledge.NovelRelationship.id))
                    .where(*formal_relationship_conditions, column.in_(entity_ids))
                    .group_by(column)
                )
                for entity_id, count in rows.all():
                    stats.setdefault(entity_id, {})["relationship_count"] = stats.get(entity_id, {}).get(
                        "relationship_count", 0
                    ) + int(count or 0)

            evidence_rows = await session.execute(
                select(knowledge.NovelEntityEvidence.entity_id, func.count(knowledge.NovelEvidence.id))
                .select_from(knowledge.NovelEntityEvidence)
                .join(knowledge.NovelEvidence, knowledge.NovelEvidence.id == knowledge.NovelEntityEvidence.evidence_id)
                .where(*evidence_conditions)
                .group_by(knowledge.NovelEntityEvidence.entity_id)
            )
            for entity_id, count in evidence_rows.all():
                stats.setdefault(entity_id, {})["evidence_count"] = int(count or 0)
            return stats

        return await self._execute_query(_query)

    async def list_novel_formal_aliases_for_entities(
        self, project_id: str, entity_ids: List[str], *, limit: int = 200
    ) -> List[knowledge.NovelEntityAlias]:
        if not entity_ids:
            return []
        conditions = [
            knowledge.NovelEntityAlias.project_id == project_id,
            knowledge.NovelEntityAlias.entity_id.in_(entity_ids),
            knowledge.NovelEntityAlias.gmt_deleted.is_(None),
            knowledge.NovelEntityAlias.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
            knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
            _valid_link_exists(
                project_id,
                knowledge.NovelEntityAliasEvidence,
                knowledge.NovelEntityAliasEvidence.alias_id,
                knowledge.NovelEntityAlias.id,
            ),
        ]

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelEntityAlias)
                .where(*conditions)
                .order_by(
                    knowledge.NovelEntityAlias.entity_id.asc(),
                    knowledge.NovelEntityAlias.alias_text.asc(),
                    knowledge.NovelEntityAlias.id.asc(),
                )
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def query_novel_formal_relationships(
        self,
        project_id: str,
        *,
        entity_id: Optional[str] = None,
        relationship_type: Optional[str] = None,
        chapter_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelRelationship], int]:
        conditions = [
            knowledge.NovelRelationship.project_id == project_id,
            knowledge.NovelRelationship.gmt_deleted.is_(None),
            knowledge.NovelRelationship.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
            knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
            _valid_link_exists(
                project_id,
                knowledge.NovelRelationshipEvidence,
                knowledge.NovelRelationshipEvidence.relationship_id,
                knowledge.NovelRelationship.id,
                chapter_id=chapter_id,
            ),
            *_formal_endpoint_conditions(project_id, knowledge.NovelRelationship.source_entity_id),
            *_formal_endpoint_conditions(project_id, knowledge.NovelRelationship.target_entity_id),
        ]
        if relationship_type:
            conditions.append(knowledge.NovelRelationship.relationship_type == relationship_type)
        if entity_id:
            conditions.append(
                or_(
                    knowledge.NovelRelationship.source_entity_id == entity_id,
                    knowledge.NovelRelationship.target_entity_id == entity_id,
                )
            )

        async def _query(session: AsyncSession):
            total = await session.scalar(select(func.count(knowledge.NovelRelationship.id)).where(*conditions))
            result = await session.execute(
                select(knowledge.NovelRelationship)
                .where(*conditions)
                .order_by(
                    knowledge.NovelRelationship.relationship_type.asc(),
                    knowledge.NovelRelationship.id.asc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def list_novel_formal_relationships_for_entities(
        self, project_id: str, entity_ids: List[str], *, limit: int = 200
    ) -> List[knowledge.NovelRelationship]:
        """Formal relationships that touch at least one of ``entity_ids``.

        Both endpoints are still verified as formal rows: the other side is
        never inlined unless its entity is confirmed, live and non-merged.
        """
        if not entity_ids:
            return []
        conditions = [
            knowledge.NovelRelationship.project_id == project_id,
            knowledge.NovelRelationship.gmt_deleted.is_(None),
            knowledge.NovelRelationship.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
            knowledge.NovelRelationship.state == knowledge.AssertionState.ACTIVE,
            or_(
                knowledge.NovelRelationship.source_entity_id.in_(entity_ids),
                knowledge.NovelRelationship.target_entity_id.in_(entity_ids),
            ),
            _valid_link_exists(
                project_id,
                knowledge.NovelRelationshipEvidence,
                knowledge.NovelRelationshipEvidence.relationship_id,
                knowledge.NovelRelationship.id,
            ),
            *_formal_endpoint_conditions(project_id, knowledge.NovelRelationship.source_entity_id),
            *_formal_endpoint_conditions(project_id, knowledge.NovelRelationship.target_entity_id),
        ]

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelRelationship)
                .where(*conditions)
                .order_by(
                    knowledge.NovelRelationship.relationship_type.asc(),
                    knowledge.NovelRelationship.id.asc(),
                )
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def query_novel_review_logs(
        self,
        project_id: str,
        *,
        entity_id: Optional[str] = None,
        alias_id: Optional[str] = None,
        relationship_id: Optional[str] = None,
        decision=None,
        reviewer_id: Optional[str] = None,
        reviewed_from=None,
        reviewed_to=None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelKnowledgeReviewLog], int]:
        conditions = [knowledge.NovelKnowledgeReviewLog.project_id == project_id]
        if entity_id is not None:
            conditions.append(knowledge.NovelKnowledgeReviewLog.entity_id == entity_id)
        if alias_id is not None:
            conditions.append(knowledge.NovelKnowledgeReviewLog.alias_id == alias_id)
        if relationship_id is not None:
            conditions.append(knowledge.NovelKnowledgeReviewLog.relationship_id == relationship_id)
        if decision is not None:
            conditions.append(knowledge.NovelKnowledgeReviewLog.decision == decision)
        if reviewer_id is not None:
            conditions.append(knowledge.NovelKnowledgeReviewLog.reviewed_by == reviewer_id)
        if reviewed_from is not None:
            conditions.append(knowledge.NovelKnowledgeReviewLog.reviewed_at >= reviewed_from)
        if reviewed_to is not None:
            conditions.append(knowledge.NovelKnowledgeReviewLog.reviewed_at <= reviewed_to)

        async def _query(session: AsyncSession):
            total = await session.scalar(select(func.count(knowledge.NovelKnowledgeReviewLog.id)).where(*conditions))
            result = await session.execute(
                select(knowledge.NovelKnowledgeReviewLog)
                .where(*conditions)
                .order_by(
                    knowledge.NovelKnowledgeReviewLog.reviewed_at.desc(),
                    knowledge.NovelKnowledgeReviewLog.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def query_novel_merge_logs_for_entity(
        self, project_id: str, entity_id: str, *, page: int = 1, page_size: int = 20
    ) -> Tuple[List[knowledge.NovelEntityMergeLog], int]:
        conditions = [
            knowledge.NovelEntityMergeLog.project_id == project_id,
            or_(
                knowledge.NovelEntityMergeLog.source_entity_id == entity_id,
                knowledge.NovelEntityMergeLog.target_entity_id == entity_id,
            ),
        ]

        async def _query(session: AsyncSession):
            total = await session.scalar(select(func.count(knowledge.NovelEntityMergeLog.id)).where(*conditions))
            result = await session.execute(
                select(knowledge.NovelEntityMergeLog)
                .where(*conditions)
                .order_by(
                    knowledge.NovelEntityMergeLog.gmt_created.desc(),
                    knowledge.NovelEntityMergeLog.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def query_novel_duplicate_name_groups(self, project_id: str, *, limit: int) -> List[Dict[str, object]]:
        """Pairs of formal entities sharing the same normalized name."""
        left = aliased(knowledge.NovelEntity)
        right = aliased(knowledge.NovelEntity)
        conditions = (
            _formal_entity_conditions(project_id, left)
            + _formal_entity_conditions(project_id, right)
            + [
                left.id < right.id,
                left.normalized_name == right.normalized_name,
                _valid_link_exists(
                    project_id,
                    knowledge.NovelEntityEvidence,
                    knowledge.NovelEntityEvidence.entity_id,
                    left.id,
                ),
                _valid_link_exists(
                    project_id,
                    knowledge.NovelEntityEvidence,
                    knowledge.NovelEntityEvidence.entity_id,
                    right.id,
                ),
            ]
        )

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(
                    left.id.label("left_id"),
                    left.name.label("left_name"),
                    left.entity_type.label("left_type"),
                    right.id.label("right_id"),
                    right.name.label("right_name"),
                    right.entity_type.label("right_type"),
                )
                .where(*conditions)
                .order_by(left.normalized_name.asc(), left.id.asc(), right.id.asc())
                .limit(limit)
            )
            return [dict(row._mapping) for row in result.all()]

        return await self._execute_query(_query)

    async def query_novel_name_alias_matches(self, project_id: str, *, limit: int) -> List[Dict[str, object]]:
        """Pairs where one formal entity's confirmed alias equals another's name."""
        owner = aliased(knowledge.NovelEntity)
        conditions = (
            [
                knowledge.NovelEntityAlias.project_id == project_id,
                knowledge.NovelEntityAlias.gmt_deleted.is_(None),
                knowledge.NovelEntityAlias.review_status == knowledge.KnowledgeReviewStatus.CONFIRMED,
                knowledge.NovelEntityAlias.state == knowledge.AssertionState.ACTIVE,
                knowledge.NovelEntity.normalized_name == knowledge.NovelEntityAlias.normalized_alias,
                knowledge.NovelEntity.id != owner.id,
                _valid_link_exists(
                    project_id,
                    knowledge.NovelEntityAliasEvidence,
                    knowledge.NovelEntityAliasEvidence.alias_id,
                    knowledge.NovelEntityAlias.id,
                ),
                _valid_link_exists(
                    project_id,
                    knowledge.NovelEntityEvidence,
                    knowledge.NovelEntityEvidence.entity_id,
                    knowledge.NovelEntity.id,
                ),
            ]
            + _formal_entity_conditions(project_id)
            + _formal_entity_conditions(project_id, owner)
        )

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(
                    knowledge.NovelEntity.id.label("left_id"),
                    knowledge.NovelEntity.name.label("left_name"),
                    knowledge.NovelEntity.entity_type.label("left_type"),
                    owner.id.label("right_id"),
                    owner.name.label("right_name"),
                    owner.entity_type.label("right_type"),
                    knowledge.NovelEntityAlias.alias_text.label("alias_text"),
                )
                .select_from(knowledge.NovelEntityAlias)
                .join(
                    knowledge.NovelEntity,
                    knowledge.NovelEntity.normalized_name == knowledge.NovelEntityAlias.normalized_alias,
                )
                .join(owner, owner.id == knowledge.NovelEntityAlias.entity_id)
                .where(*conditions)
                .order_by(
                    knowledge.NovelEntity.normalized_name.asc(),
                    knowledge.NovelEntity.id.asc(),
                    owner.id.asc(),
                )
                .limit(limit)
            )
            return [dict(row._mapping) for row in result.all()]

        return await self._execute_query(_query)


# --------------------------------------------------------------------------- #
# Knowledge extraction runs (M2.7.2)
# --------------------------------------------------------------------------- #
EXTRACTION_RUN_FINALIZE_SUCCEEDED = "succeeded"
EXTRACTION_RUN_FINALIZE_LEASE_LOST = "lease_lost"
EXTRACTION_RUN_FINALIZE_NOT_FOUND = "not_found"


@dataclass
class ExtractionRunFinalizeResult:
    """Outcome of :meth:`finalize_extraction_run_atomic`.

    ``status`` is one of the ``EXTRACTION_RUN_FINALIZE_*`` constants. Only
    ``succeeded`` committed knowledge writes and counters; ``lease_lost`` and
    ``not_found`` mean **nothing** was written (the worker no longer holds the
    lease, so no knowledge may be attributed to it).
    """

    status: str
    run: Optional[knowledge.NovelKnowledgeExtractionRun] = None
    counts: Optional[Dict[str, object]] = None


class AsyncNovelKnowledgeExtractionRunRepositoryMixin(AsyncRepositoryProtocol):
    """Persistence and compare-and-swap state transitions of extraction runs.

    All transitions are single conditional ``UPDATE`` statements keyed by
    ``(id, status, lease_owner)`` so they are safe under duplicate Celery
    delivery and under a stale worker whose lease was reclaimed:

    - claim: ``PENDING -> RUNNING`` (attempt + 1, lease stamped);
    - finalize: fenced on ``RUNNING`` + a live lease, persists the knowledge
      plan and marks ``SUCCEEDED`` in the *same* transaction;
    - fail: ``RUNNING -> FAILED`` with the error, only for the lease holder;
    - reclaim: expired ``RUNNING -> PENDING`` (or ``FAILED`` when exhausted).
    """

    async def get_extraction_run(
        self, run_id: str, project_id: Optional[str] = None
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        async def _query(session: AsyncSession):
            conditions = [knowledge.NovelKnowledgeExtractionRun.id == run_id]
            if project_id is not None:
                conditions.append(knowledge.NovelKnowledgeExtractionRun.project_id == project_id)
            result = await session.execute(
                select(knowledge.NovelKnowledgeExtractionRun)
                .where(*conditions)
                .execution_options(populate_existing=True)
            )
            return result.scalars().first()

        return await self._execute_query(_query)

    async def get_extraction_run_by_idempotency_key(
        self, project_id: str, idempotency_key: str
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.project_id == project_id,
                    knowledge.NovelKnowledgeExtractionRun.idempotency_key == idempotency_key,
                )
                .execution_options(populate_existing=True)
            )
            return result.scalars().first()

        return await self._execute_query(_query)

    async def find_active_extraction_run(
        self, project_id: str, chapter_id: str, revision_id: str
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        """Return the single ``PENDING`` / ``RUNNING`` run of a revision, if any."""
        active = [knowledge.ExtractionRunStatus.PENDING, knowledge.ExtractionRunStatus.RUNNING]

        async def _query(session: AsyncSession):
            result = await session.execute(
                select(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.project_id == project_id,
                    knowledge.NovelKnowledgeExtractionRun.chapter_id == chapter_id,
                    knowledge.NovelKnowledgeExtractionRun.revision_id == revision_id,
                    knowledge.NovelKnowledgeExtractionRun.status.in_(active),
                )
                .order_by(knowledge.NovelKnowledgeExtractionRun.gmt_created.asc())
                .execution_options(populate_existing=True)
            )
            return result.scalars().first()

        return await self._execute_query(_query)

    async def create_extraction_run(
        self, run: knowledge.NovelKnowledgeExtractionRun
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        """Insert a run; ``None`` means a uniqueness constraint rejected it.

        The insert runs in a savepoint so the caller's transaction (and session)
        stays usable and can classify the conflict by re-reading the row.
        """

        async def _operation(session: AsyncSession):
            try:
                async with session.begin_nested():
                    session.add(run)
                    await session.flush()
            except IntegrityError:
                return None
            await session.refresh(run)
            return run

        return await self.execute_with_transaction(_operation)

    async def requeue_extraction_run(
        self, run_id: str, project_id: str
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        """Explicitly requeue a ``FAILED`` / ``CANCELLED`` run as ``PENDING``.

        Only terminal rows are accepted (never an active one), so a retry can
        never duplicate a running execution. ``attempt`` is reset because this
        is an explicit retry of the same configuration; the previous error is
        kept as the failure record until the next terminal transition.
        """

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.id == run_id,
                    knowledge.NovelKnowledgeExtractionRun.project_id == project_id,
                    knowledge.NovelKnowledgeExtractionRun.status.in_(
                        [knowledge.ExtractionRunStatus.FAILED, knowledge.ExtractionRunStatus.CANCELLED]
                    ),
                )
                .values(
                    status=knowledge.ExtractionRunStatus.PENDING,
                    attempt=0,
                    started_at=None,
                    finished_at=None,
                    lease_owner=None,
                    lease_expires_at=None,
                    gmt_updated=utc_now(),
                )
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) != 1:
                return None
            return (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeExtractionRun)
                        .where(knowledge.NovelKnowledgeExtractionRun.id == run_id)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .first()
            )

        return await self.execute_with_transaction(_operation)

    async def claim_extraction_run(
        self, run_id: str, *, lease_seconds: int = 900, now: Optional[datetime] = None
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        """Atomically claim a ``PENDING`` run for one worker.

        The lease owner is a random fencing token (host + nonce). ``None`` means
        another worker already claimed it (duplicate delivery), the attempt
        budget is exhausted, or the row is not claimable.
        """
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = now or utc_now()
        token = f"{socket.gethostname()[:40]}:{secrets.token_hex(8)}"[:64]

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.id == run_id,
                    knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.PENDING,
                    knowledge.NovelKnowledgeExtractionRun.attempt < knowledge.NovelKnowledgeExtractionRun.max_attempts,
                )
                .values(
                    status=knowledge.ExtractionRunStatus.RUNNING,
                    attempt=knowledge.NovelKnowledgeExtractionRun.attempt + 1,
                    started_at=now,
                    lease_owner=token,
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    gmt_updated=now,
                )
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) != 1:
                return None
            return (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeExtractionRun)
                        .where(knowledge.NovelKnowledgeExtractionRun.id == run_id)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .first()
            )

        return await self.execute_with_transaction(_operation)

    async def renew_extraction_run_lease(
        self,
        run_id: str,
        lease_token: str,
        *,
        lease_seconds: int = 900,
        now: Optional[datetime] = None,
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        """Extend the lease of the *current* holder (``RUNNING`` + live lease).

        Only the worker that still owns an unexpired lease can renew, so a stale
        worker can never revive itself after Beat reclaimed the run, and Beat can
        never reclaim a run whose lease was just renewed (the reclaim predicate
        requires ``lease_expires_at <= now``).
        """
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.id == run_id,
                    knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.RUNNING,
                    knowledge.NovelKnowledgeExtractionRun.lease_owner == lease_token,
                    knowledge.NovelKnowledgeExtractionRun.lease_expires_at.isnot(None),
                    knowledge.NovelKnowledgeExtractionRun.lease_expires_at > now,
                )
                .values(
                    lease_expires_at=now + timedelta(seconds=lease_seconds),
                    gmt_updated=now,
                )
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) != 1:
                return None
            return (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeExtractionRun)
                        .where(knowledge.NovelKnowledgeExtractionRun.id == run_id)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .first()
            )

        return await self.execute_with_transaction(_operation)

    async def finalize_extraction_run_atomic(
        self,
        run_id: str,
        lease_token: str,
        persist: Optional[Callable[[AsyncSession], Awaitable[Dict[str, object]]]] = None,
        *,
        result_counts: Optional[Dict[str, object]] = None,
        model_snapshot: Optional[Dict[str, object]] = None,
        provider_snapshot: Optional[Dict[str, object]] = None,
        now: Optional[datetime] = None,
    ) -> ExtractionRunFinalizeResult:
        """Persist the knowledge plan and mark the run ``SUCCEEDED`` atomically.

        1. fence the run on ``status='RUNNING'`` + ``lease_owner`` + an
           unexpired lease (a reclaimed lease is refused before any write);
        2. run ``persist(session)`` — the entity / alias / relationship /
           evidence writes — inside the same transaction;
        3. mark the run ``SUCCEEDED`` with the returned counters, fenced again
           on the same lease; a lost lease raises and rolls everything back.
        """
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            fenced = (
                await session.execute(
                    select(knowledge.NovelKnowledgeExtractionRun.id)
                    .where(
                        knowledge.NovelKnowledgeExtractionRun.id == run_id,
                        knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.RUNNING,
                        knowledge.NovelKnowledgeExtractionRun.lease_owner == lease_token,
                        knowledge.NovelKnowledgeExtractionRun.lease_expires_at.isnot(None),
                        knowledge.NovelKnowledgeExtractionRun.lease_expires_at > now,
                    )
                    .with_for_update()
                )
            ).first()
            if fenced is None:
                run = (
                    (
                        await session.execute(
                            select(knowledge.NovelKnowledgeExtractionRun)
                            .where(knowledge.NovelKnowledgeExtractionRun.id == run_id)
                            .execution_options(populate_existing=True)
                        )
                    )
                    .scalars()
                    .first()
                )
                status = EXTRACTION_RUN_FINALIZE_NOT_FOUND if run is None else EXTRACTION_RUN_FINALIZE_LEASE_LOST
                return ExtractionRunFinalizeResult(status, run)

            counts = await persist(session) if persist is not None else dict(result_counts or {})

            values: Dict[str, object] = dict(
                status=knowledge.ExtractionRunStatus.SUCCEEDED,
                result_counts=counts,
                error_code=None,
                error_message=None,
                finished_at=now,
                lease_owner=None,
                lease_expires_at=None,
                gmt_updated=now,
            )
            if model_snapshot is not None:
                values["model_snapshot"] = model_snapshot
            if provider_snapshot is not None:
                values["provider_snapshot"] = provider_snapshot
            completion = await session.execute(
                update(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.id == run_id,
                    knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.RUNNING,
                    knowledge.NovelKnowledgeExtractionRun.lease_owner == lease_token,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            if (completion.rowcount or 0) != 1:  # pragma: no cover - fenced just above
                raise RuntimeError(f"extraction run {run_id} lost its lease while finalizing; rolling back")
            run = (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeExtractionRun)
                        .where(knowledge.NovelKnowledgeExtractionRun.id == run_id)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .first()
            )
            return ExtractionRunFinalizeResult(EXTRACTION_RUN_FINALIZE_SUCCEEDED, run, counts)

        return await self.execute_with_transaction(_operation)

    async def fail_extraction_run(
        self,
        run_id: str,
        lease_token: str,
        *,
        error_code: str,
        error_message: Optional[str] = None,
        model_snapshot: Optional[Dict[str, object]] = None,
        provider_snapshot: Optional[Dict[str, object]] = None,
        now: Optional[datetime] = None,
    ) -> bool:
        """``RUNNING -> FAILED`` for the lease holder only (no knowledge writes)."""
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            values: Dict[str, object] = dict(
                status=knowledge.ExtractionRunStatus.FAILED,
                error_code=error_code,
                error_message=error_message,
                finished_at=now,
                lease_owner=None,
                lease_expires_at=None,
                gmt_updated=now,
            )
            if model_snapshot is not None:
                values["model_snapshot"] = model_snapshot
            if provider_snapshot is not None:
                values["provider_snapshot"] = provider_snapshot
            result = await session.execute(
                update(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.id == run_id,
                    knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.RUNNING,
                    knowledge.NovelKnowledgeExtractionRun.lease_owner == lease_token,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            return (result.rowcount or 0) == 1

        return await self.execute_with_transaction(_operation)

    async def cancel_extraction_run(
        self,
        run_id: str,
        project_id: str,
        *,
        reason: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Optional[knowledge.NovelKnowledgeExtractionRun]:
        """Cancel a run that has not started yet (``PENDING -> CANCELLED``).

        Used when a newer extraction configuration supersedes a queued run: the
        queued row is cancelled first so the partial unique active index keeps
        holding. A ``RUNNING`` run is never cancelled here (its worker owns the
        transition).
        """
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            result = await session.execute(
                update(knowledge.NovelKnowledgeExtractionRun)
                .where(
                    knowledge.NovelKnowledgeExtractionRun.id == run_id,
                    knowledge.NovelKnowledgeExtractionRun.project_id == project_id,
                    knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.PENDING,
                )
                .values(
                    status=knowledge.ExtractionRunStatus.CANCELLED,
                    error_code="superseded",
                    error_message=reason,
                    finished_at=now,
                    lease_owner=None,
                    lease_expires_at=None,
                    gmt_updated=now,
                )
                .execution_options(synchronize_session=False)
            )
            if (result.rowcount or 0) != 1:
                return None
            return (
                (
                    await session.execute(
                        select(knowledge.NovelKnowledgeExtractionRun)
                        .where(knowledge.NovelKnowledgeExtractionRun.id == run_id)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .first()
            )

        return await self.execute_with_transaction(_operation)

    async def reclaim_expired_extraction_runs(
        self, *, now: Optional[datetime] = None, limit: int = 50
    ) -> List[knowledge.NovelKnowledgeExtractionRun]:
        """Release the leases of crashed workers (bounded batch).

        An expired ``RUNNING`` row becomes ``PENDING`` again while its attempt
        budget lasts, otherwise ``FAILED``. The lease owner is cleared in the
        same statement, so the crashed worker's late finalize is fenced out.
        """
        now = now or utc_now()

        async def _operation(session: AsyncSession):
            candidates = (
                await session.execute(
                    select(
                        knowledge.NovelKnowledgeExtractionRun.id,
                        knowledge.NovelKnowledgeExtractionRun.attempt,
                        knowledge.NovelKnowledgeExtractionRun.max_attempts,
                    )
                    .where(
                        knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.RUNNING,
                        knowledge.NovelKnowledgeExtractionRun.lease_expires_at.isnot(None),
                        knowledge.NovelKnowledgeExtractionRun.lease_expires_at <= now,
                    )
                    .order_by(knowledge.NovelKnowledgeExtractionRun.lease_expires_at.asc())
                    .limit(limit)
                )
            ).all()

            reclaimed_ids = []
            for run_id, attempts, max_attempts in candidates:
                exhausted = attempts >= max_attempts
                values: Dict[str, object] = dict(
                    status=(
                        knowledge.ExtractionRunStatus.FAILED if exhausted else knowledge.ExtractionRunStatus.PENDING
                    ),
                    lease_owner=None,
                    lease_expires_at=None,
                    finished_at=now if exhausted else None,
                    gmt_updated=now,
                )
                if exhausted:
                    values["error_code"] = "lease_expired"
                    values["error_message"] = "worker lease expired after the last allowed attempt"
                result = await session.execute(
                    update(knowledge.NovelKnowledgeExtractionRun)
                    .where(
                        knowledge.NovelKnowledgeExtractionRun.id == run_id,
                        knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.RUNNING,
                        knowledge.NovelKnowledgeExtractionRun.lease_expires_at.isnot(None),
                        knowledge.NovelKnowledgeExtractionRun.lease_expires_at <= now,
                    )
                    .values(**values)
                    .execution_options(synchronize_session=False)
                )
                if (result.rowcount or 0) == 1:
                    reclaimed_ids.append(run_id)

            if not reclaimed_ids:
                return []
            result = await session.execute(
                select(knowledge.NovelKnowledgeExtractionRun)
                .where(knowledge.NovelKnowledgeExtractionRun.id.in_(reclaimed_ids))
                .order_by(knowledge.NovelKnowledgeExtractionRun.gmt_created.asc())
                .execution_options(populate_existing=True)
            )
            return list(result.scalars().all())

        return await self.execute_with_transaction(_operation)

    async def list_stale_pending_extraction_runs(
        self,
        *,
        created_before: datetime,
        limit: int = 50,
        exclude_ids: Optional[List[str]] = None,
    ) -> List[knowledge.NovelKnowledgeExtractionRun]:
        """List ``PENDING`` runs older than ``created_before`` (lost dispatch recovery)."""

        async def _query(session: AsyncSession):
            conditions = [
                knowledge.NovelKnowledgeExtractionRun.status == knowledge.ExtractionRunStatus.PENDING,
                knowledge.NovelKnowledgeExtractionRun.gmt_created <= created_before,
            ]
            if exclude_ids:
                conditions.append(knowledge.NovelKnowledgeExtractionRun.id.notin_(exclude_ids))
            result = await session.execute(
                select(knowledge.NovelKnowledgeExtractionRun)
                .where(*conditions)
                .order_by(knowledge.NovelKnowledgeExtractionRun.gmt_created.asc())
                .limit(limit)
            )
            return list(result.scalars().all())

        return await self._execute_query(_query)

    async def list_project_chapters_with_body(
        self, project_id: str, *, limit: int, offset: int = 0
    ) -> Tuple[List[NovelChapter], int]:
        """List a project's chapters that have a body (current revision set)."""

        async def _query(session: AsyncSession):
            conditions = [
                NovelChapter.project_id == project_id,
                NovelChapter.gmt_deleted.is_(None),
                NovelChapter.current_revision_id.isnot(None),
            ]
            total = await session.scalar(select(func.count(NovelChapter.id)).where(*conditions))
            result = await session.execute(
                select(NovelChapter)
                .where(*conditions)
                .order_by(NovelChapter.sort_order.asc(), NovelChapter.chapter_number.asc(), NovelChapter.id.asc())
                .offset(offset)
                .limit(limit)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)

    async def list_extraction_runs(
        self,
        project_id: str,
        *,
        chapter_id: Optional[str] = None,
        status=None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[knowledge.NovelKnowledgeExtractionRun], int]:
        async def _query(session: AsyncSession):
            conditions = [knowledge.NovelKnowledgeExtractionRun.project_id == project_id]
            if chapter_id is not None:
                conditions.append(knowledge.NovelKnowledgeExtractionRun.chapter_id == chapter_id)
            if status is not None:
                conditions.append(knowledge.NovelKnowledgeExtractionRun.status == status)
            total = await session.scalar(
                select(func.count(knowledge.NovelKnowledgeExtractionRun.id)).where(*conditions)
            )
            result = await session.execute(
                select(knowledge.NovelKnowledgeExtractionRun)
                .where(*conditions)
                .order_by(
                    knowledge.NovelKnowledgeExtractionRun.gmt_created.desc(),
                    knowledge.NovelKnowledgeExtractionRun.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(result.scalars().all()), int(total or 0)

        return await self._execute_query(_query)
