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

"""Synchronize chapter bodies into ApeRAG Documents.

A :class:`~aperag.novel.models.NovelChapter` owns exactly one ApeRAG
:class:`~aperag.db.models.Document`, and that Document always represents the
chapter's *current* body. Historical bodies live only as
:class:`~aperag.novel.models.ChapterRevision` rows in the object store, so the
Document is a small pointer (``doc_metadata.object_path`` -> the current
revision's object path) plus the index state used for retrieval.

The service never re-implements the object store or the indexing pipeline; it
reuses ``Document``/``DocumentIndex`` and ``document_index_manager`` exactly like
the regular upload flow (``UploadSource`` reads ``doc_metadata.object_path``).
"""

import json
import logging
from typing import List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.models import CollectionStatus, CollectionType, Document, DocumentIndexType
from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelInvalidOperationException,
    NovelProjectNotFoundException,
    NovelRevisionNotFoundException,
)
from aperag.index.manager import document_index_manager
from aperag.novel.content_store import NovelContentStore, content_extension, novel_content_store
from aperag.novel.models import ChapterRevision, NovelProject
from aperag.schema.utils import parseCollectionConfig

logger = logging.getLogger(__name__)

# Marks documents this module owns, so a chapter Document is distinguishable
# from an ordinary uploaded document in the same collection.
NOVEL_DOCUMENT_SOURCE = "novel"


def document_name_for_chapter(chapter_id: str, content_format: str = "markdown") -> str:
    """Stable, collection-unique, suffix-bearing Document name for a chapter.

    The name must be stable across revisions so that re-syncing rewrites the
    existing Document in place instead of tripping the ``(collection_id, name)``
    unique index. The suffix is kept because the parser relies on the extension.
    """
    return f"chapter-{chapter_id}.{content_extension(content_format)}"


def index_types_for_collection(collection_config: Optional[str]) -> List[DocumentIndexType]:
    """Resolve the index types to build for a collection (mirrors the upload flow)."""
    config = parseCollectionConfig(collection_config or "{}")
    index_types = [DocumentIndexType.VECTOR, DocumentIndexType.FULLTEXT]
    if config.enable_knowledge_graph:
        index_types.append(DocumentIndexType.GRAPH)
    if config.enable_summary:
        index_types.append(DocumentIndexType.SUMMARY)
    if config.enable_vision:
        index_types.append(DocumentIndexType.VISION)
    return index_types


def _trigger_index_reconciliation() -> None:
    """Nudge the index reconciler (reused from the document service)."""
    from aperag.service.document_service import _trigger_index_reconciliation as trigger

    trigger()


class ChapterDocumentSyncService:
    """Creates/updates the mirror Document of a chapter and keeps it indexed."""

    def __init__(self, session: AsyncSession = None, content_store: Optional[NovelContentStore] = None):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)
        self.content_store = content_store or novel_content_store

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    async def _resolve_chapter_and_project(self, chapter_id: str, user_id: str):
        chapter = await self.db_ops.get_novel_chapter(chapter_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)
        project = await self.db_ops.get_novel_project_by_id(chapter.project_id, user_id)
        if project is None:
            raise NovelChapterNotFoundException(chapter_id)
        return chapter, project

    async def _resolve_collection(self, project: NovelProject, user_id: str):
        collection_id = project.collection_id
        if not collection_id:
            raise NovelInvalidOperationException(
                "project has no dedicated collection to sync documents into",
                {"project_id": project.id},
            )
        # Scope the lookup to the owner so a project can never mirror documents
        # into a collection owned by another user.
        collection = await self.db_ops.query_collection(user_id, collection_id)
        if collection is None:
            raise NovelInvalidOperationException(
                "project dedicated collection not found",
                {"project_id": project.id, "collection_id": collection_id},
            )
        if collection.type != CollectionType.DOCUMENT or collection.status != CollectionStatus.ACTIVE:
            raise NovelInvalidOperationException(
                "project dedicated collection is not an active document collection",
                {
                    "project_id": project.id,
                    "collection_id": collection_id,
                    "collection_type": collection.type,
                    "collection_status": collection.status,
                },
            )
        return collection

    async def _apply_sync(
        self, project: NovelProject, chapter_id: str, revision: ChapterRevision, user_id: str
    ) -> Optional[Document]:
        """Rewrite the chapter's Document to point at ``revision`` (one transaction).

        Returns ``None`` when the chapter has moved on to a newer revision (the
        write is intentionally dropped so a stale body can never win).
        """
        collection = await self._resolve_collection(project, user_id)
        index_types = index_types_for_collection(collection.config)
        document_name = document_name_for_chapter(chapter_id, revision.content_format)

        # The body object was written before this transaction; a missing object
        # means the revision is unusable. Fail loudly instead of mirroring a
        # zero-byte Document that would silently hide the data loss.
        size = await self.content_store.store.get_obj_size(revision.content_path)
        if size is None:
            raise NovelInvalidOperationException(
                "revision content object is missing from the object store",
                {"revision_id": revision.id, "content_path": revision.content_path},
            )
        metadata = json.dumps(
            {
                "object_path": revision.content_path,
                "chapter_id": chapter_id,
                "revision_id": revision.id,
                "content_format": revision.content_format,
                "word_count": revision.word_count,
                "content_hash": revision.content_hash,
                "source": NOVEL_DOCUMENT_SOURCE,
            }
        )

        async def _consume_quota(session: AsyncSession) -> None:
            # A mirror Document counts against the same quotas as a regular
            # upload, so route creation through the document service check
            # instead of bypassing it.
            from aperag.service.document_service import document_service

            await document_service._check_document_quotas(session, user_id, collection.id, 1)

        async def _operation(session: AsyncSession):
            session_ops = AsyncDatabaseOps(session)
            document = await session_ops.upsert_chapter_document(
                chapter_id=chapter_id,
                project_id=project.id,
                revision_id=revision.id,
                user=user_id,
                collection_id=collection.id,
                document_name=document_name,
                content_hash=revision.content_hash,
                size=size,
                object_path=revision.content_path,
                metadata=metadata,
                on_create=_consume_quota,
            )
            if document is None:
                # Superseded by a newer revision; nothing to index.
                return None
            await document_index_manager.create_or_update_document_indexes(session, document.id, index_types)
            return document

        return await self.db_ops.execute_with_transaction(_operation)

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    async def sync_chapter_document(
        self,
        chapter_id: str,
        user_id: str,
        revision: Optional[ChapterRevision] = None,
        *,
        raise_on_failure: bool = True,
    ) -> Optional[Document]:
        """Create/update the mirror Document for a chapter.

        When ``revision`` is omitted the chapter's current revision is used. On
        failure the chapter is marked ``FAILED`` (with the error) and, unless
        ``raise_on_failure`` is set, the error is swallowed so a caller that has
        already persisted the body (``save_revision``) is not rolled back.
        """
        chapter, project = await self._resolve_chapter_and_project(chapter_id, user_id)

        if revision is None:
            if chapter.current_revision_id is None:
                return None
            revision = await self.db_ops.get_chapter_revision(chapter.current_revision_id)
            if revision is None:
                raise NovelRevisionNotFoundException(chapter.current_revision_id)

        try:
            document = await self._apply_sync(project, chapter.id, revision, user_id)
        except Exception as exc:
            await self.db_ops.mark_novel_chapter_document_sync_failed(chapter.id, project.id, str(exc))
            if raise_on_failure:
                raise
            logger.warning("Failed to sync document for chapter %s: %s", chapter.id, exc)
            return None

        if document is not None:
            _trigger_index_reconciliation()
        return document

    async def retry_pending_sync(self, project_id: str, user_id: str, limit: int = 100) -> dict:
        """Retry Document synchronization for every chapter that lags behind."""
        project = await self.db_ops.get_novel_project_by_id(project_id, user_id)
        if project is None:
            raise NovelProjectNotFoundException(project_id)

        chapters = await self.db_ops.list_novel_chapters_pending_document_sync(project_id, limit=limit)
        synced = 0
        failed = 0
        for chapter in chapters:
            if chapter.current_revision_id is None:
                continue
            revision = await self.db_ops.get_chapter_revision(chapter.current_revision_id)
            if revision is None:
                continue
            try:
                document = await self._apply_sync(project, chapter.id, revision, user_id)
            except Exception as exc:
                await self.db_ops.mark_novel_chapter_document_sync_failed(chapter.id, project.id, str(exc))
                failed += 1
                continue
            if document is not None:
                synced += 1
                _trigger_index_reconciliation()

        return {"project_id": project_id, "candidates": len(chapters), "synced": synced, "failed": failed}

    async def retry_chapter_document_indexes(self, chapter_id: str, user_id: str) -> dict:
        """Re-queue index building for a chapter's Document.

        Used to recover from a failed index task: marking the indexes ``PENDING``
        again makes the reconciler pick them up (the same mechanism the regular
        ``rebuild_document_indexes`` uses).
        """
        chapter, project = await self._resolve_chapter_and_project(chapter_id, user_id)
        if chapter.document_id is None:
            return {"chapter_id": chapter_id, "retriggered": False, "reason": "chapter has no document"}

        collection = await self._resolve_collection(project, user_id)
        index_types = index_types_for_collection(collection.config)

        async def _operation(session: AsyncSession):
            await document_index_manager.create_or_update_document_indexes(session, chapter.document_id, index_types)

        await self.db_ops.execute_with_transaction(_operation)
        _trigger_index_reconciliation()
        return {"chapter_id": chapter_id, "document_id": chapter.document_id, "retriggered": True}

    async def gc_orphan_contents(self, project_id: Optional[str] = None, user_id: Optional[str] = None) -> dict:
        """Delete orphaned body objects left behind by a failed DB transaction.

        Objects are content-addressed under ``novel/`` so any object whose path is
        not referenced by a :class:`ChapterRevision` row is unreachable and safe
        to remove. This is the crash-safe backstop for the immediate cleanup done
        by ``ChapterRevisionService.save_revision``.

        The scan can be scoped, from narrowest to widest:

        - ``project_id``: only that project's object prefix;
        - ``user_id``: every project owned by the user;
        - neither: the whole ``novel/`` namespace.

        A per-user (or per-project) scan matters on a shared deployment: a full
        sweep touches every tenant's objects, while a scoped sweep keeps the work
        bounded and respects a user's request to only clean its own data.
        """
        if project_id is not None:
            scope_project_ids: List[Optional[str]] = [project_id]
        elif user_id is not None:
            scope_project_ids = list(await self.db_ops.list_novel_project_ids_by_user(user_id))
        else:
            scope_project_ids = [None]

        root = f"{NovelContentStore.PREFIX}/"
        store = self.content_store.store

        scanned = 0
        referenced_total = 0
        orphans_total = 0
        deleted = 0
        errors = 0
        for pid in scope_project_ids:
            referenced = set(await self.db_ops.list_all_revision_content_paths(pid))
            prefix = f"{root}{pid}/" if pid else root
            paths = await store.list_objects_by_prefix(prefix)
            orphans = [path for path in paths if path not in referenced]
            scanned += len(paths)
            referenced_total += len(referenced)
            orphans_total += len(orphans)

            for path in orphans:
                try:
                    await store.delete(path)
                    deleted += 1
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("Failed to delete orphan object %s: %s", path, exc)
                    errors += 1

        return {
            "project_id": project_id,
            "user_id": user_id,
            "projects_scanned": len(scope_project_ids),
            "scanned": scanned,
            "referenced": referenced_total,
            "orphans": orphans_total,
            "deleted": deleted,
            "errors": errors,
        }


chapter_document_sync_service = ChapterDocumentSyncService()
