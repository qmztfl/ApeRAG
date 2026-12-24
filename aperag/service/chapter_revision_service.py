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

"""Business service for chapter body revisions.

This is where the write concurrency rules live:

- ownership of the chapter's project is validated on every entry point;
- a client supplied ``base_revision_id`` is enforced (optimistic concurrency);
- identical content is not versioned twice;
- revision numbers are allocated under a chapter row lock inside the repository's
  atomic write;
- rolling back to an old revision always creates a *new* revision.
"""

from dataclasses import dataclass
from typing import Optional, Union

from sqlalchemy.ext.asyncio import AsyncSession

from aperag.db.ops import AsyncDatabaseOps, async_db_ops
from aperag.exceptions import (
    NovelChapterNotFoundException,
    NovelConcurrentModificationException,
    NovelInvalidOperationException,
    NovelRevisionNotFoundException,
    ValidationException,
)
from aperag.novel.content_store import NovelContentStore, novel_content_store
from aperag.novel.diff import compute_diff, count_words, sha256_hex
from aperag.novel.models import ChapterRevision, NovelChapter, RevisionSourceType
from aperag.novel.repositories import (
    REVISION_WRITE_CONFLICT,
    REVISION_WRITE_CREATED,
    REVISION_WRITE_NOT_FOUND,
)
from aperag.service.chapter_document_sync_service import ChapterDocumentSyncService, chapter_document_sync_service
from aperag.service.novel_knowledge_invalidation_service import dispatch_invalidation_job

DEFAULT_CONTENT_FORMAT = "markdown"
DEFAULT_REVISION_PAGE_SIZE = 20
MAX_REVISION_PAGE_SIZE = 100


@dataclass(frozen=True)
class ChapterRevisionPage:
    """One page of revision metadata plus the pagination metadata used by the API."""

    items: list[ChapterRevision]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class _UnspecifiedBaseline:
    """Sentinel meaning "the caller passed no concurrency baseline"."""

    def __repr__(self) -> str:
        return "UNSPECIFIED_BASELINE"


UNSPECIFIED_BASELINE = _UnspecifiedBaseline()


class ChapterRevisionService:
    def __init__(
        self,
        session: AsyncSession = None,
        content_store: Optional[NovelContentStore] = None,
        document_sync_service: Optional[ChapterDocumentSyncService] = None,
    ):
        if session is None:
            self.db_ops = async_db_ops
        else:
            self.db_ops = AsyncDatabaseOps(session)
        self.content_store = content_store or novel_content_store
        # Injectable so the sync integration can be exercised without the
        # process-wide engine (the default talks to the shared services).
        self.document_sync_service = document_sync_service or chapter_document_sync_service

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    async def _resolve_chapter(self, chapter_id: str, user_id: str) -> NovelChapter:
        """Load a chapter and verify the user owns its project."""
        chapter = await self.db_ops.get_novel_chapter(chapter_id)
        if chapter is None:
            raise NovelChapterNotFoundException(chapter_id)
        project = await self.db_ops.get_novel_project_by_id(chapter.project_id, user_id)
        if project is None:
            raise NovelChapterNotFoundException(chapter_id)
        return chapter

    async def _load_revision_content(self, revision: ChapterRevision) -> str:
        content = await self.content_store.load_content(revision.content_path)
        if content is None:
            raise NovelInvalidOperationException("revision content is not available", {"revision_id": revision.id})
        return content

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #
    async def save_revision(
        self,
        chapter_id: str,
        user_id: str,
        content: str,
        content_format: str = DEFAULT_CONTENT_FORMAT,
        change_summary: Optional[str] = None,
        source_type: RevisionSourceType = RevisionSourceType.MANUAL,
        base_revision_id: Union[str, None, _UnspecifiedBaseline] = UNSPECIFIED_BASELINE,
        import_job_id: Optional[str] = None,
        created_by: Optional[str] = None,
    ) -> ChapterRevision:
        """Persist a new body revision for a chapter.

        ``base_revision_id`` is the revision the caller edited from:

        - omitted (sentinel): legacy behaviour, the chapter's current revision at
          read time is used as the expected value, so a concurrent writer still
          triggers a conflict;
        - ``None``: the caller explicitly expects the chapter to have *no* current
          revision; any existing revision is a conflict;
        - a revision id: the chapter's current revision must match it.

        The expectation is enforced again inside the repository's atomic write,
        not only by the read below.

        Creating a revision also enqueues the chapter's knowledge-invalidation
        job **in the same transaction** (M2.7.5a), and dispatches it only after
        that commit. An unchanged body short-circuits above, so it creates
        neither a revision nor a job, and every body-writing entry point
        (manual save, import, restore/rollback) goes through this method.
        """
        if content is None:
            content = ""

        chapter = await self._resolve_chapter(chapter_id, user_id)
        project_id = chapter.project_id
        current_id = chapter.current_revision_id

        expected_revision_id: Optional[str]
        if isinstance(base_revision_id, _UnspecifiedBaseline):
            expected_revision_id = current_id
        else:
            expected_revision_id = base_revision_id
            if expected_revision_id != current_id:
                raise NovelConcurrentModificationException(chapter_id, expected_revision_id)

        new_hash = sha256_hex(content)
        if current_id is not None:
            current_revision = await self.db_ops.get_chapter_revision(current_id)
            if current_revision is not None and current_revision.content_hash == new_hash:
                # Constraint: never create a version when the body is unchanged.
                return current_revision

        word_count = count_words(content)
        # The body object is content-addressed and written *before* the
        # transaction. When the transaction later fails the freshly written
        # object may be left unreferenced; it is reclaimed by the periodic
        # ``gc_orphan_contents`` sweep rather than deleted inline here. Inline
        # deletion is unsafe: a concurrent writer saving identical content reuses
        # the same content-addressed object, and deleting it while that writer's
        # transaction is still uncommitted would destroy a live revision's body.
        content_path, _ = await self.content_store.save_content_if_absent(
            project_id=project_id,
            chapter_id=chapter_id,
            content_hash=new_hash,
            content_format=content_format,
            content=content,
        )

        def _revision_factory(revision_number: int) -> ChapterRevision:
            return ChapterRevision(
                revision_number=revision_number,
                content_hash=new_hash,
                content_path=content_path,
                content_format=content_format,
                word_count=word_count,
                change_summary=change_summary,
                source_type=source_type,
                import_job_id=import_job_id,
                created_by=created_by or user_id,
            )

        try:
            result = await self.db_ops.create_chapter_revision_atomic(
                chapter_id=chapter_id,
                project_id=project_id,
                revision_factory=_revision_factory,
                content_hash=new_hash,
                expected_revision_id=expected_revision_id,
            )
        except Exception:
            # The body object may now be unreferenced; ``gc_orphan_contents``
            # reclaims it (see the note above on why inline deletion is unsafe).
            raise

        if result.status != REVISION_WRITE_CREATED:
            # No new revision was persisted (missing chapter, lost the optimistic
            # race, or the body was already current): the freshly written object,
            # if any, is unreferenced and will be reclaimed by the GC sweep.
            if result.status == REVISION_WRITE_NOT_FOUND:
                raise NovelChapterNotFoundException(chapter_id)
            if result.status == REVISION_WRITE_CONFLICT:
                raise NovelConcurrentModificationException(chapter_id, expected_revision_id)
            return result.revision

        # The revision and its knowledge-invalidation job are committed together
        # (see ``create_chapter_revision_atomic``). Only now is a worker allowed
        # to look at the job; a broker failure keeps it ``PENDING`` and the Beat
        # recovery pass re-publishes it.
        if result.invalidation_job_id:
            dispatch_invalidation_job(result.invalidation_job_id)

        # The body is durably saved; now best-effort mirrors it into the ApeRAG
        # Document. A failure here must not lose the revision, so the sync marks
        # the chapter FAILED (retryable) instead of raising.
        await self.document_sync_service.sync_chapter_document(
            chapter_id=chapter_id,
            user_id=user_id,
            revision=result.revision,
            raise_on_failure=False,
        )
        return result.revision

    async def rollback_to_revision(
        self,
        chapter_id: str,
        user_id: str,
        target_revision_id: str,
        change_summary: Optional[str] = None,
    ) -> ChapterRevision:
        """Restore an old body as a *new* revision (never rewrites history)."""
        chapter = await self._resolve_chapter(chapter_id, user_id)

        target = await self.db_ops.get_chapter_revision(target_revision_id)
        if target is None or target.chapter_id != chapter.id:
            raise NovelRevisionNotFoundException(target_revision_id)

        content = await self._load_revision_content(target)

        return await self.save_revision(
            chapter_id=chapter_id,
            user_id=user_id,
            content=content,
            content_format=target.content_format,
            change_summary=change_summary or f"Rollback to revision {target.revision_number}",
            source_type=RevisionSourceType.RESTORE,
            base_revision_id=chapter.current_revision_id,
            created_by=user_id,
        )

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    async def get_current_revision(self, chapter_id: str, user_id: str) -> Optional[ChapterRevision]:
        chapter = await self._resolve_chapter(chapter_id, user_id)
        if chapter.current_revision_id is None:
            return None
        return await self.db_ops.get_chapter_revision(chapter.current_revision_id)

    async def get_current_content(self, chapter_id: str, user_id: str) -> Optional[str]:
        revision = await self.get_current_revision(chapter_id, user_id)
        if revision is None:
            return None
        return await self._load_revision_content(revision)

    async def get_revision(self, revision_id: str, user_id: str) -> ChapterRevision:
        revision = await self.db_ops.get_chapter_revision(revision_id)
        if revision is None:
            raise NovelRevisionNotFoundException(revision_id)
        # Ownership check via the owning chapter/project.
        await self._resolve_chapter(revision.chapter_id, user_id)
        return revision

    async def get_revision_content(self, revision_id: str, user_id: str) -> str:
        revision = await self.get_revision(revision_id, user_id)
        return await self._load_revision_content(revision)

    async def list_revisions(
        self, chapter_id: str, user_id: str, page: int = 1, page_size: int = 20
    ) -> tuple[list[ChapterRevision], int]:
        await self._resolve_chapter(chapter_id, user_id)
        return await self.db_ops.list_chapter_revisions_by_chapter(chapter_id, page=page, page_size=page_size)

    async def list_revisions_page(
        self,
        chapter_id: str,
        user_id: str,
        page: int = 1,
        page_size: int = DEFAULT_REVISION_PAGE_SIZE,
    ) -> ChapterRevisionPage:
        """Page through revision metadata (newest first) with validated pagination.

        This is additive: :meth:`list_revisions` keeps its existing
        ``(items, total)`` contract for current callers.
        """
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValidationException("page must be a positive integer", {"page": page})
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise ValidationException("page_size must be a positive integer", {"page_size": page_size})
        if page_size > MAX_REVISION_PAGE_SIZE:
            raise ValidationException(
                "page_size exceeds the maximum",
                {"page_size": page_size, "max": MAX_REVISION_PAGE_SIZE},
            )

        items, total = await self.list_revisions(chapter_id, user_id, page=page, page_size=page_size)
        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        return ChapterRevisionPage(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            has_next=page < total_pages,
            has_prev=page > 1,
        )

    async def diff_revisions(self, from_revision_id: str, to_revision_id: str, user_id: str) -> dict:
        """Return a unified diff between two revisions of the same chapter."""
        from_revision = await self.get_revision(from_revision_id, user_id)
        to_revision = await self.get_revision(to_revision_id, user_id)
        if from_revision.chapter_id != to_revision.chapter_id:
            raise NovelInvalidOperationException(
                "revisions belong to different chapters",
                {"from_revision_id": from_revision_id, "to_revision_id": to_revision_id},
            )

        old_text = await self._load_revision_content(from_revision)
        new_text = await self._load_revision_content(to_revision)

        diff = compute_diff(
            old_text,
            new_text,
            old_label=f"revision:{from_revision.revision_number}",
            new_label=f"revision:{to_revision.revision_number}",
        )
        return diff.to_dict()


chapter_revision_service = ChapterRevisionService()
