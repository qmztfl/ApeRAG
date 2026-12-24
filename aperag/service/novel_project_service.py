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

"""Business service for novel projects.

A :class:`~aperag.novel.models.NovelProject` owns exactly one *dedicated*
Document Collection (``novel_project.collection_id``): chapter bodies are
mirrored into it as Documents, so without a collection a project can never be
indexed or retrieved. This module therefore owns the collection lifecycle of a
project:

- ``create_project`` creates the project and its dedicated collection in **one**
  transaction (plus quota consumption), so a project is never observable
  without a usable knowledge base;
- ``initialize_project_collection`` gives legacy projects (``collection_id IS
  NULL``) the same knowledge base, idempotently; on an already bound project it
  re-dispatches the (idempotent, non-destructive) initialization instead;
- the dedicated collection uses a novel specific config: knowledge graph
  extraction off, every other switch at the global default
  (see :func:`_build_dedicated_collection_config`);
- ``patch_project`` lets an advanced user bind an existing *empty* collection,
  guarded by the ``uq_novel_project_collection`` unique constraint;
- ``delete_project`` soft deletes the project and its dedicated collection in
  one transaction and releases the collection quota; the physical cleanup reuses
  the existing ``collection_delete_task`` background task.

The physical initialization/cleanup of the collection (vector store, fulltext
index, objects) is not transactional and is not attempted inline: it is
dispatched to the existing Celery tasks after the commit and, because the rows
are already committed at that point, an enqueue failure is logged instead of
turning a successful write into an error response.
"""

import logging
from dataclasses import dataclass
from typing import Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.models import Collection, CollectionStatus, CollectionType
from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelCollectionAlreadyLinkedException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    ValidationException,
)
from aperag.novel.models import NovelProject, NovelProjectStatus
from aperag.schema.utils import dumpCollectionConfig
from aperag.schema.view_models import CollectionConfig
from aperag.utils.constant import QuotaType

logger = logging.getLogger(__name__)

DEFAULT_PROJECT_PAGE_SIZE = 20
MAX_PROJECT_PAGE_SIZE = 100

#: ``collection_id`` is handled separately (it owns a validation + 1:1 rule), but
#: it is still a mutable project field for PATCH purposes.
PATCHABLE_PROJECT_FIELDS = {"title", "description", "genre", "settings", "collection_id"}


def _build_dedicated_collection_config() -> CollectionConfig:
    """Config of a novel project's dedicated collection.

    The novel collection is isolated from the global default on exactly one
    switch: knowledge graph extraction is disabled. Chapter bodies are long
    narrative text whose entity extraction is expensive and is superseded by the
    novel knowledge-candidate pipeline, so the collection graph index is dead
    weight. Every other switch keeps its global default, so vector/fulltext
    indexing, retrieval and chapter Document sync behave exactly like a
    user-created collection.

    The defaults of :class:`CollectionConfig` are intentionally **not** changed:
    user-created collections keep ``enable_knowledge_graph=True``.
    """
    return CollectionConfig(enable_knowledge_graph=False)


def _build_dedicated_collection(user_id: str, title: str) -> Collection:
    """Build (but do not persist) the dedicated collection of a project.

    The collection is a regular ACTIVE DOCUMENT collection with the novel
    specific config (see :func:`_build_dedicated_collection_config`), so the
    existing indexing/retrieval pipeline applies unchanged.
    """
    return Collection(
        user=user_id,
        title=title,
        description="Novel project knowledge base",
        type=CollectionType.DOCUMENT,
        status=CollectionStatus.ACTIVE,
        config=dumpCollectionConfig(_build_dedicated_collection_config()),
    )


def _dispatch_collection_initialization(collection_id: str, document_quota: Optional[int]) -> None:
    """Enqueue the physical (vector/fulltext) initialization of a collection.

    Reuses the very task the regular collection API uses. The database rows are
    already committed when this runs, so a broker problem must not fail the
    request: it is logged and the collection stays ``ACTIVE`` but physically
    uninitialized (chapter Document sync then reports ``FAILED`` with its
    error, which is visible and retryable).
    """
    try:
        from config.celery_tasks import collection_init_task

        # ``retry=False``: the row is already committed, so waiting on a broker
        # that is down would only delay (and possibly fail) a successful write.
        collection_init_task.apply_async(args=[collection_id, document_quota or 0], retry=False)
    except Exception as exc:  # pragma: no cover - depends on the broker
        logger.warning("Failed to enqueue initialization for collection %s: %s", collection_id, exc)


def _dispatch_collection_cleanup(collection_id: str) -> None:
    """Enqueue the physical cleanup of a soft-deleted collection.

    Same background task the regular collection API uses; see
    :func:`_dispatch_collection_initialization` for why failures are logged.
    """
    try:
        from config.celery_tasks import collection_delete_task

        collection_delete_task.apply_async(args=[collection_id], retry=False)
    except Exception as exc:  # pragma: no cover - depends on the broker
        logger.warning("Failed to enqueue cleanup for collection %s: %s", collection_id, exc)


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

    async def _ensure_collection_is_bindable(self, collection_id: str) -> None:
        """A collection can back at most one project and must be empty first."""
        existing = await self.db_ops.get_novel_project_by_collection_id(collection_id)
        if existing is not None:
            raise NovelCollectionAlreadyLinkedException(collection_id)

        document_count = await self.db_ops.count_active_documents_in_collection(collection_id)
        if document_count:
            raise NovelInvalidOperationException(
                "collection must be empty before it can be bound to a novel project",
                {"collection_id": collection_id, "document_count": document_count},
            )

    async def _validate_binding_for_project(self, project_id: str, collection_id: Optional[str], user_id: str) -> None:
        """Validate a binding change of an **existing** project.

        A project keeps its dedicated collection once bound: re-pointing it at
        another collection would silently swap the knowledge base (and orphan
        the previously mirrored Documents), so only "no collection -> a
        collection" (or a no-op re-bind to the same collection) is accepted.
        """
        if collection_id is None:
            raise ValidationException("collection_id must not be null")

        await self._validate_collection(collection_id, user_id)

        existing = await self.db_ops.get_novel_project_by_collection_id(collection_id)
        if existing is not None and existing.id != project_id:
            raise NovelCollectionAlreadyLinkedException(collection_id)

        project = await self.get_project(project_id, user_id)
        if project.collection_id is not None and project.collection_id != collection_id:
            raise NovelInvalidOperationException(
                "project already has a dedicated collection",
                {"project_id": project_id, "collection_id": project.collection_id},
            )
        if project.collection_id is None:
            document_count = await self.db_ops.count_active_documents_in_collection(collection_id)
            if document_count:
                raise NovelInvalidOperationException(
                    "collection must be empty before it can be bound to a novel project",
                    {"collection_id": collection_id, "document_count": document_count},
                )

    async def create_project(
        self,
        user_id: str,
        title: str,
        description: Optional[str] = None,
        genre: Optional[str] = None,
        settings: Optional[dict] = None,
        collection_id: Optional[str] = None,
        with_dedicated_collection: bool = True,
    ) -> NovelProject:
        """Create a novel project owned by ``user_id``.

        ``with_dedicated_collection`` defaults to ``True``: the project and its
        dedicated Document Collection are created in a single transaction. Pass
        ``False`` only for legacy/import scenarios that must keep
        ``collection_id`` empty (such a project can be initialized later with
        :meth:`initialize_project_collection`).
        """
        if not title or not title.strip():
            raise ValidationException("title is required")

        if collection_id:
            await self._validate_collection(collection_id, user_id)
            await self._ensure_collection_is_bindable(collection_id)

        project = NovelProject(
            user_id=user_id,
            title=title.strip(),
            description=description,
            genre=genre,
            settings=settings if settings is not None else {},
            collection_id=collection_id,
        )

        if collection_id or not with_dedicated_collection:
            try:
                return await self.db_ops.create_novel_project(project)
            except IntegrityError as exc:
                # Unique constraint on collection_id; only reachable under a race.
                if collection_id:
                    raise NovelCollectionAlreadyLinkedException(collection_id) from exc
                raise

        collection = _build_dedicated_collection(user_id, project.title)
        try:
            project = await self.db_ops.create_novel_project_with_collection(
                project,
                collection,
                on_create=self._collection_quota_consumer(user_id),
            )
        except IntegrityError as exc:  # pragma: no cover - fresh ids cannot collide
            raise NovelCollectionAlreadyLinkedException(collection.id) from exc

        await self._enqueue_collection_initialization(collection.id, user_id)
        return project

    def _collection_quota_consumer(self, user_id: str):
        """Build the in-transaction callback that consumes one collection quota."""

        async def _consume(session: AsyncSession) -> None:
            from aperag.service.quota_service import quota_service

            await quota_service.check_and_consume_quota(user_id, QuotaType.MAX_COLLECTION_COUNT, 1, session)

        return _consume

    async def _enqueue_collection_initialization(self, collection_id: str, user_id: str) -> None:
        """Dispatch the physical initialization of a collection.

        The task is idempotent and non-destructive, so this is also the recovery
        path of a collection whose first initialization failed or was never
        enqueued: it inspects the existing indexes and only creates what is
        missing instead of re-creating anything.
        """
        document_quota = await self.db_ops.query_user_quota(user_id, QuotaType.MAX_DOCUMENT_COUNT)
        _dispatch_collection_initialization(collection_id, document_quota)

    async def initialize_project_collection(self, project_id: str, user_id: str) -> Tuple[NovelProject, bool]:
        """Give a project its dedicated collection, or repair an existing one.

        Returns ``(project, created)``. When the project has no collection yet it
        is created and bound in one transaction with the quota consumed, so a
        failure can never leave a half-bound project. When it already owns a
        collection nothing is created or overwritten (``created`` is ``False``)
        and the physical initialization is re-dispatched instead: the task is
        idempotent, so this is the safe recovery path for an initialization that
        previously failed or never reached the broker.
        """
        project = await self.get_project(project_id, user_id)
        if project.collection_id is not None:
            await self._enqueue_collection_initialization(project.collection_id, user_id)
            return project, False

        collection = _build_dedicated_collection(user_id, project.title)
        bound_project, created = await self.db_ops.bind_novel_project_collection(
            project_id,
            user_id,
            collection,
            on_create=self._collection_quota_consumer(user_id),
        )
        if bound_project is None:
            raise NovelProjectNotFoundException(project_id)

        if created:
            await self._enqueue_collection_initialization(collection.id, user_id)
        return bound_project, created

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
        ``None`` clears the corresponding nullable column. ``collection_id`` is
        accepted (bind an existing empty collection) but never cleared: a
        project's knowledge base is not detachable once bound.
        """
        unknown = set(values) - PATCHABLE_PROJECT_FIELDS
        if unknown:
            raise ValidationException("unsupported project fields", {"fields": sorted(unknown)})

        if "title" in values:
            title = values["title"]
            if title is None or not title.strip():
                raise ValidationException("title must not be empty")
            values = {**values, "title": title.strip()}

        if "collection_id" in values:
            await self._validate_binding_for_project(project_id, values["collection_id"], user_id)

        try:
            project = await self.db_ops.patch_novel_project(project_id, user_id, values)
        except IntegrityError as exc:
            # Only ``uq_novel_project_collection`` can be violated here (a
            # concurrent bind of the same collection); never leak the SQL detail.
            if "collection_id" in values:
                raise NovelCollectionAlreadyLinkedException(values["collection_id"]) from exc
            raise

        if project is None:
            raise NovelProjectNotFoundException(project_id)
        return project

    async def delete_project(self, project_id: str, user_id: str) -> None:
        """Soft delete a project, its dedicated collection and its quota.

        Chapters and revisions are retained. The collection is soft deleted in
        the same transaction (so it stops holding the collection quota) and its
        physical cleanup is dispatched to the existing background task
        afterwards. A collection that is still referenced by another resource is
        never touched: the dedicated collection is 1:1 with its project, which
        ``uq_novel_project_collection`` guarantees.
        """

        async def _release_collection_quota(session: AsyncSession) -> None:
            from aperag.service.quota_service import quota_service

            await quota_service.release_quota(user_id, QuotaType.MAX_COLLECTION_COUNT, 1, session)

        deleted, collection_id = await self.db_ops.soft_delete_novel_project_with_collection(
            project_id, user_id, on_delete=_release_collection_quota
        )
        if not deleted:
            raise NovelProjectNotFoundException(project_id)

        if collection_id:
            _dispatch_collection_cleanup(collection_id)


novel_project_service = NovelProjectService()
