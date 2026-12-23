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

"""Novel knowledge candidate query API (M2.4.4).

Thin HTTP layer over :class:`NovelKnowledgeCandidateQueryService` (M2.4.3):

- identity comes from :func:`aperag.views.auth.required_user`, never from a
  request parameter;
- project access, chapter / revision / evidence ownership and pagination rules
  are enforced by the service, so no business rule is duplicated here;
- the response is the service's own ``CandidateQueryResult`` model, so the API
  cannot drift from the service contract.

Pagination values are validated by the service (``page >= 1``,
``1 <= page_size <= MAX_PAGE_SIZE``) which raises ``ValidationException``; the
project-wide handler turns that into the standard error envelope. This keeps
the error format identical for pagination and ``review_status`` mistakes.
"""

import logging
from datetime import datetime
from enum import Enum
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from aperag.db.models import User
from aperag.exceptions import NovelRevisionNotFoundException
from aperag.service.chapter_revision_service import (
    ChapterRevisionService,
    chapter_revision_service,
)
from aperag.service.novel_chapter_service import (
    NovelChapterService,
    novel_chapter_service,
)
from aperag.service.novel_knowledge_candidate_query_service import (
    AliasCandidateItem,
    CandidateQueryResult,
    EntityCandidateItem,
    NovelKnowledgeCandidateQueryService,
    RelationshipCandidateItem,
    novel_knowledge_candidate_query_service,
)
from aperag.service.novel_knowledge_review_service import (
    NovelKnowledgeReviewService,
    novel_knowledge_review_service,
)
from aperag.service.novel_project_service import (
    NovelProjectService,
    novel_project_service,
)
from aperag.views.auth import required_user

logger = logging.getLogger(__name__)

router = APIRouter()


class NovelProjectItem(BaseModel):
    id: str
    title: str
    description: Optional[str] = None
    genre: Optional[str] = None
    status: str
    collection_id: Optional[str] = None
    gmt_created: datetime
    gmt_updated: datetime


class NovelProjectListResult(BaseModel):
    items: list[NovelProjectItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NovelProjectDetail(NovelProjectItem):
    settings: dict[str, Any] = Field(default_factory=dict)


class NovelProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=256)
    description: Optional[str] = None
    genre: Optional[str] = Field(default=None, max_length=64)
    settings: Optional[dict[str, Any]] = None


class NovelProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=256)
    description: Optional[str] = None
    genre: Optional[str] = Field(default=None, max_length=64)
    settings: Optional[dict[str, Any]] = None

    @model_validator(mode="after")
    def _reject_explicit_null_title(self):
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("title must be a string")
        return self


class NovelChapterItem(BaseModel):
    id: str
    project_id: str
    volume_id: Optional[str] = None
    chapter_number: int
    title: str
    summary: Optional[str] = None
    status: str
    current_revision_id: Optional[str] = None
    word_count: int
    sort_order: int
    gmt_created: datetime
    gmt_updated: datetime


class NovelChapterListResult(BaseModel):
    items: list[NovelChapterItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NovelChapterCreate(BaseModel):
    """Client-supplied chapter fields; ids, timestamps and revisions are server owned."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=512)
    chapter_number: Optional[int] = Field(default=None, ge=1)
    summary: Optional[str] = None
    volume_id: Optional[str] = None
    sort_order: Optional[int] = Field(default=None, ge=0)


class NovelChapterContent(BaseModel):
    """Current body of a chapter; the storage path is never exposed."""

    chapter_id: str
    current_revision_id: Optional[str] = None
    content: Optional[str] = None


class NovelChapterContentSave(BaseModel):
    """Body save request.

    ``base_revision_id`` is mandatory (``null`` means "I started from no
    revision") so the optimistic concurrency check can never be skipped.
    """

    model_config = ConfigDict(extra="forbid")

    content: str
    base_revision_id: Optional[str]
    change_summary: Optional[str] = None


class NovelChapterRevisionResult(BaseModel):
    chapter_id: str
    revision_id: str
    revision_number: int
    current_revision_id: Optional[str] = None
    word_count: int
    content_hash: str
    created_by: Optional[str] = None
    gmt_created: datetime
    document_sync_status: Optional[str] = None


class NovelRevisionItem(BaseModel):
    id: str
    chapter_id: str
    revision_number: int
    content_hash: str
    content_format: Optional[str] = None
    word_count: int
    change_summary: Optional[str] = None
    source_type: Optional[str] = None
    created_by: Optional[str] = None
    gmt_created: datetime


class NovelRevisionListResult(BaseModel):
    items: list[NovelRevisionItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NovelRevisionContent(BaseModel):
    """Body of one historical revision; storage internals are never exposed."""

    chapter_id: str
    revision_id: str
    revision_number: int
    content: str
    content_format: Optional[str] = None
    word_count: int
    content_hash: str
    gmt_created: datetime


class NovelRevisionRestoreRequest(BaseModel):
    """Restore request; the body is optional and only carries a summary."""

    model_config = ConfigDict(extra="forbid")

    change_summary: Optional[str] = None


def get_candidate_query_service() -> NovelKnowledgeCandidateQueryService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_knowledge_candidate_query_service


def get_novel_project_service() -> NovelProjectService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_project_service


def get_novel_chapter_service() -> NovelChapterService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_chapter_service


def get_chapter_revision_service() -> ChapterRevisionService:
    """FastAPI dependency so tests can bind the service to their session."""
    return chapter_revision_service


def _project_status_value(project) -> str:
    status = project.status
    return status.value if isinstance(status, Enum) else str(status)


def _project_item(project) -> NovelProjectItem:
    return NovelProjectItem(
        id=project.id,
        title=project.title,
        description=project.description,
        genre=project.genre,
        status=_project_status_value(project),
        collection_id=project.collection_id,
        gmt_created=project.gmt_created,
        gmt_updated=project.gmt_updated,
    )


def _project_settings(project) -> dict[str, Any]:
    """Normalize historical NULL / non-object settings to an empty object."""
    settings = project.settings
    return dict(settings) if isinstance(settings, dict) else {}


def _chapter_item(chapter) -> NovelChapterItem:
    return NovelChapterItem(
        id=chapter.id,
        project_id=chapter.project_id,
        volume_id=chapter.volume_id,
        chapter_number=chapter.chapter_number,
        title=chapter.title,
        summary=chapter.summary,
        status=_enum_value(chapter.status),
        current_revision_id=chapter.current_revision_id,
        word_count=chapter.word_count,
        sort_order=chapter.sort_order,
        gmt_created=chapter.gmt_created,
        gmt_updated=chapter.gmt_updated,
    )


def _revision_item(revision) -> NovelRevisionItem:
    # ``content_path`` and other storage internals are intentionally omitted.
    return NovelRevisionItem(
        id=revision.id,
        chapter_id=revision.chapter_id,
        revision_number=revision.revision_number,
        content_hash=revision.content_hash,
        content_format=revision.content_format,
        word_count=revision.word_count,
        change_summary=revision.change_summary,
        source_type=_enum_value(revision.source_type),
        created_by=revision.created_by,
        gmt_created=revision.gmt_created,
    )


@router.post(
    "/novel/projects",
    tags=["novel"],
    summary="Create a novel project",
)
async def create_novel_project_view(
    request: Request,
    payload: NovelProjectCreate,
    user: User = Depends(required_user),
    service: NovelProjectService = Depends(get_novel_project_service),
) -> NovelProjectDetail:
    project = await service.create_project(
        user_id=str(user.id),
        title=payload.title,
        description=payload.description,
        genre=payload.genre,
        settings=payload.settings,
    )
    item = _project_item(project)
    return NovelProjectDetail(
        **item.model_dump(),
        settings=_project_settings(project),
    )


@router.get(
    "/novel/projects",
    tags=["novel"],
    summary="List novel projects",
)
async def list_novel_projects_view(
    request: Request,
    page: int = Query(1),
    page_size: int = Query(20),
    status: Optional[str] = Query(None, description="DRAFT / ACTIVE / ARCHIVED"),
    user: User = Depends(required_user),
    service: NovelProjectService = Depends(get_novel_project_service),
) -> NovelProjectListResult:
    result = await service.list_projects_page(
        str(user.id),
        status=status,
        page=page,
        page_size=page_size,
    )
    return NovelProjectListResult(
        items=[_project_item(project) for project in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=result.total_pages,
        has_next=result.has_next,
        has_prev=result.has_prev,
    )


@router.get(
    "/novel/projects/{project_id}",
    tags=["novel"],
    summary="Get a novel project",
)
async def get_novel_project_view(
    request: Request,
    project_id: str,
    user: User = Depends(required_user),
    service: NovelProjectService = Depends(get_novel_project_service),
) -> NovelProjectDetail:
    project = await service.get_project(project_id, str(user.id))
    item = _project_item(project)
    return NovelProjectDetail(
        **item.model_dump(),
        settings=_project_settings(project),
    )


@router.patch(
    "/novel/projects/{project_id}",
    tags=["novel"],
    summary="Update a novel project",
)
async def update_novel_project_view(
    request: Request,
    project_id: str,
    payload: NovelProjectUpdate,
    user: User = Depends(required_user),
    service: NovelProjectService = Depends(get_novel_project_service),
) -> NovelProjectDetail:
    values = payload.model_dump(exclude_unset=True)
    project = await service.patch_project(project_id, str(user.id), values)
    item = _project_item(project)
    return NovelProjectDetail(
        **item.model_dump(),
        settings=_project_settings(project),
    )


@router.delete(
    "/novel/projects/{project_id}",
    status_code=204,
    tags=["novel"],
    summary="Delete a novel project",
)
async def delete_novel_project_view(
    request: Request,
    project_id: str,
    user: User = Depends(required_user),
    service: NovelProjectService = Depends(get_novel_project_service),
) -> None:
    await service.delete_project(project_id, str(user.id))


@router.get(
    "/novel/projects/{project_id}/chapters",
    tags=["novel"],
    summary="List novel chapters",
)
async def list_novel_chapters_view(
    request: Request,
    project_id: str,
    volume_id: Optional[str] = Query(None, description="Only chapters in this volume"),
    status: Optional[str] = Query(None, description="DRAFT / ACTIVE / ARCHIVED"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelChapterService = Depends(get_novel_chapter_service),
) -> NovelChapterListResult:
    result = await service.list_chapters_page(
        project_id,
        str(user.id),
        volume_id=volume_id,
        status=status,
        page=page,
        page_size=page_size,
    )
    return NovelChapterListResult(
        items=[_chapter_item(chapter) for chapter in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=result.total_pages,
        has_next=result.has_next,
        has_prev=result.has_prev,
    )


@router.post(
    "/novel/projects/{project_id}/chapters",
    status_code=201,
    tags=["novel"],
    summary="Create a novel chapter",
)
async def create_novel_chapter_view(
    request: Request,
    project_id: str,
    payload: NovelChapterCreate,
    user: User = Depends(required_user),
    service: NovelChapterService = Depends(get_novel_chapter_service),
) -> NovelChapterItem:
    chapter = await service.create_chapter(
        project_id,
        str(user.id),
        title=payload.title,
        chapter_number=payload.chapter_number,
        volume_id=payload.volume_id,
        summary=payload.summary,
        sort_order=payload.sort_order,
    )
    return _chapter_item(chapter)


@router.get(
    "/novel/projects/{project_id}/chapters/{chapter_id}",
    tags=["novel"],
    summary="Get a novel chapter",
)
async def get_novel_chapter_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    user: User = Depends(required_user),
    service: NovelChapterService = Depends(get_novel_chapter_service),
) -> NovelChapterItem:
    chapter = await service.get_project_chapter(project_id, chapter_id, str(user.id))
    return _chapter_item(chapter)


@router.get(
    "/novel/projects/{project_id}/chapters/{chapter_id}/content",
    tags=["novel"],
    summary="Get the current body of a novel chapter",
)
async def get_novel_chapter_content_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    user: User = Depends(required_user),
    chapter_service: NovelChapterService = Depends(get_novel_chapter_service),
    revision_service: ChapterRevisionService = Depends(get_chapter_revision_service),
) -> NovelChapterContent:
    # The project scope and chapter ownership are validated first, so a
    # foreign / missing project or chapter is reported with the usual 404.
    chapter = await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))

    content = await revision_service.get_current_content(chapter_id, str(user.id))
    if content is None:
        if chapter.current_revision_id is not None:
            # A dangling pointer is a data problem, not an empty chapter; it
            # must not be reported as "no body yet".
            raise NovelRevisionNotFoundException(chapter.current_revision_id)
        return NovelChapterContent(chapter_id=chapter.id)

    return NovelChapterContent(
        chapter_id=chapter.id,
        current_revision_id=chapter.current_revision_id,
        content=content,
    )


@router.post(
    "/novel/projects/{project_id}/chapters/{chapter_id}/content",
    tags=["novel"],
    summary="Save the body of a novel chapter as a new revision",
)
async def save_novel_chapter_content_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    payload: NovelChapterContentSave,
    user: User = Depends(required_user),
    chapter_service: NovelChapterService = Depends(get_novel_chapter_service),
    revision_service: ChapterRevisionService = Depends(get_chapter_revision_service),
) -> NovelChapterRevisionResult:
    # Validate the project scope / ownership first, then let save_revision
    # re-check ownership and enforce the concurrency baseline inside its
    # atomic write (the baseline is never checked only here).
    await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))

    revision = await revision_service.save_revision(
        chapter_id=chapter_id,
        user_id=str(user.id),
        content=payload.content,
        base_revision_id=payload.base_revision_id,
        change_summary=payload.change_summary,
        created_by=str(user.id),
    )

    chapter = await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))
    return NovelChapterRevisionResult(
        chapter_id=chapter.id,
        revision_id=revision.id,
        revision_number=revision.revision_number,
        current_revision_id=revision.id,
        word_count=revision.word_count,
        content_hash=revision.content_hash,
        created_by=revision.created_by,
        gmt_created=revision.gmt_created,
        document_sync_status=_enum_value(chapter.document_sync_status),
    )


@router.get(
    "/novel/projects/{project_id}/chapters/{chapter_id}/revisions",
    tags=["novel"],
    summary="List the revisions of a novel chapter",
)
async def list_novel_chapter_revisions_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    chapter_service: NovelChapterService = Depends(get_novel_chapter_service),
    revision_service: ChapterRevisionService = Depends(get_chapter_revision_service),
) -> NovelRevisionListResult:
    # Enforce the URL project scope first (same 404 semantics as the chapter APIs).
    await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))

    result = await revision_service.list_revisions_page(
        chapter_id,
        str(user.id),
        page=page,
        page_size=page_size,
    )
    return NovelRevisionListResult(
        items=[_revision_item(revision) for revision in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=result.total_pages,
        has_next=result.has_next,
        has_prev=result.has_prev,
    )


@router.get(
    "/novel/projects/{project_id}/chapters/{chapter_id}/revisions/diff",
    tags=["novel"],
    summary="Diff two historical revisions of a novel chapter",
)
async def diff_novel_chapter_revisions_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    from_revision_id: str = Query(..., min_length=1),
    to_revision_id: str = Query(..., min_length=1),
    user: User = Depends(required_user),
    chapter_service: NovelChapterService = Depends(get_novel_chapter_service),
    revision_service: ChapterRevisionService = Depends(get_chapter_revision_service),
) -> Dict[str, Any]:
    # Project scope / chapter ownership first, so a foreign or missing project
    # or chapter keeps the usual 404 semantics.
    await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))

    # Both revisions must belong to the chapter in the URL; a revision from
    # another chapter is reported exactly like a missing one, so revision ids
    # cannot be used to read across chapters.
    for revision_id in (from_revision_id, to_revision_id):
        revision = await revision_service.get_revision(revision_id, str(user.id))
        if revision.chapter_id != chapter_id:
            raise NovelRevisionNotFoundException(revision_id)

    # The response is the service's own diff structure (old/new label, unified
    # diff, line statistics and hunks); no duplicate DTO is defined here.
    return await revision_service.diff_revisions(from_revision_id, to_revision_id, str(user.id))


@router.get(
    "/novel/projects/{project_id}/chapters/{chapter_id}/revisions/{revision_id}/content",
    tags=["novel"],
    summary="Read the body of one historical chapter revision",
)
async def get_novel_revision_content_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    user: User = Depends(required_user),
    chapter_service: NovelChapterService = Depends(get_novel_chapter_service),
    revision_service: ChapterRevisionService = Depends(get_chapter_revision_service),
) -> NovelRevisionContent:
    # Project scope and chapter ownership first, so a foreign / missing
    # project or chapter keeps the usual 404 semantics.
    await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))

    revision = await revision_service.get_revision(revision_id, str(user.id))
    if revision.chapter_id != chapter_id:
        # A revision from another chapter must look exactly like a missing one.
        raise NovelRevisionNotFoundException(revision_id)

    content = await revision_service.get_revision_content(revision_id, str(user.id))
    return NovelRevisionContent(
        chapter_id=chapter_id,
        revision_id=revision.id,
        revision_number=revision.revision_number,
        content=content,
        content_format=revision.content_format,
        word_count=revision.word_count,
        content_hash=revision.content_hash,
        gmt_created=revision.gmt_created,
    )


@router.post(
    "/novel/projects/{project_id}/chapters/{chapter_id}/revisions/{revision_id}/restore",
    tags=["novel"],
    summary="Restore a historical revision as a new current revision",
)
async def restore_novel_chapter_revision_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    payload: Optional[NovelRevisionRestoreRequest] = None,
    user: User = Depends(required_user),
    chapter_service: NovelChapterService = Depends(get_novel_chapter_service),
    revision_service: ChapterRevisionService = Depends(get_chapter_revision_service),
) -> NovelChapterRevisionResult:
    # Project scope / ownership first, then let rollback_to_revision re-check
    # ownership and reuse save_revision's atomic write (including its
    # optimistic concurrency check) instead of duplicating that logic here.
    await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))

    revision = await revision_service.rollback_to_revision(
        chapter_id=chapter_id,
        user_id=str(user.id),
        target_revision_id=revision_id,
        change_summary=payload.change_summary if payload else None,
    )

    chapter = await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))
    return NovelChapterRevisionResult(
        chapter_id=chapter.id,
        revision_id=revision.id,
        revision_number=revision.revision_number,
        current_revision_id=revision.id,
        word_count=revision.word_count,
        content_hash=revision.content_hash,
        created_by=revision.created_by,
        gmt_created=revision.gmt_created,
        document_sync_status=_enum_value(chapter.document_sync_status),
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/entities",
    tags=["novel"],
    summary="List novel entity knowledge candidates",
)
async def list_entity_candidates_view(
    request: Request,
    project_id: str,
    review_status: Optional[str] = Query(None, description="CANDIDATE / CONFIRMED / REJECTED / MERGED"),
    chapter_id: Optional[str] = Query(None, description="Only candidates evidenced by this chapter"),
    revision_id: Optional[str] = Query(None, description="Only candidates evidenced by this revision"),
    evidence_id: Optional[str] = Query(None, description="Only candidates linked to this evidence"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeCandidateQueryService = Depends(get_candidate_query_service),
) -> CandidateQueryResult[EntityCandidateItem]:
    return await service.list_entity_candidates(
        project_id,
        str(user.id),
        review_status=review_status,
        chapter_id=chapter_id,
        revision_id=revision_id,
        evidence_id=evidence_id,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/aliases",
    tags=["novel"],
    summary="List novel alias knowledge candidates",
)
async def list_alias_candidates_view(
    request: Request,
    project_id: str,
    review_status: Optional[str] = Query(None, description="CANDIDATE / CONFIRMED / REJECTED / MERGED"),
    chapter_id: Optional[str] = Query(None, description="Only candidates evidenced by this chapter"),
    revision_id: Optional[str] = Query(None, description="Only candidates evidenced by this revision"),
    evidence_id: Optional[str] = Query(None, description="Only candidates linked to this evidence"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeCandidateQueryService = Depends(get_candidate_query_service),
) -> CandidateQueryResult[AliasCandidateItem]:
    return await service.list_alias_candidates(
        project_id,
        str(user.id),
        review_status=review_status,
        chapter_id=chapter_id,
        revision_id=revision_id,
        evidence_id=evidence_id,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/relationships",
    tags=["novel"],
    summary="List novel relationship knowledge candidates",
)
async def list_relationship_candidates_view(
    request: Request,
    project_id: str,
    review_status: Optional[str] = Query(None, description="CANDIDATE / CONFIRMED / REJECTED / MERGED"),
    chapter_id: Optional[str] = Query(None, description="Only candidates evidenced by this chapter"),
    revision_id: Optional[str] = Query(None, description="Only candidates evidenced by this revision"),
    evidence_id: Optional[str] = Query(None, description="Only candidates linked to this evidence"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeCandidateQueryService = Depends(get_candidate_query_service),
) -> CandidateQueryResult[RelationshipCandidateItem]:
    return await service.list_relationship_candidates(
        project_id,
        str(user.id),
        review_status=review_status,
        chapter_id=chapter_id,
        revision_id=revision_id,
        evidence_id=evidence_id,
        page=page,
        page_size=page_size,
    )


# --------------------------------------------------------------------------- #
# Review API (M2.4.5)
# --------------------------------------------------------------------------- #
class ReviewDecisionPayload(str, Enum):
    """Explicit review action. Reviewer identity always comes from auth."""

    CONFIRM = "CONFIRM"
    REJECT = "REJECT"


class EntityCandidateReviewChanges(BaseModel):
    """Editable entity fields; mirrors ``ENTITY_REVIEW_CHANGE_FIELDS``."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, min_length=1, max_length=512)
    entity_type: Optional[str] = None
    description: Optional[str] = None
    attributes: Optional[Dict[str, Any]] = None
    confidence: Optional[float] = Field(None, ge=0, le=1)


class AliasCandidateReviewChanges(BaseModel):
    """Editable alias fields; mirrors ``ALIAS_REVIEW_CHANGE_FIELDS``."""

    model_config = ConfigDict(extra="forbid")

    alias_text: Optional[str] = Field(None, min_length=1, max_length=512)
    alias_type: Optional[str] = None
    description: Optional[str] = None
    context_hint: Optional[str] = None


class RelationshipCandidateReviewChanges(BaseModel):
    """Editable relationship fields; mirrors ``RELATIONSHIP_REVIEW_CHANGE_FIELDS``."""

    model_config = ConfigDict(extra="forbid")

    description: Optional[str] = None
    properties: Optional[Dict[str, Any]] = None
    confidence: Optional[float] = Field(None, ge=0, le=1)
    story_time_end: Optional[str] = None
    story_time_note: Optional[str] = None


class EntityCandidateReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecisionPayload
    changes: Optional[EntityCandidateReviewChanges] = None
    review_note: Optional[str] = Field(None, max_length=4000)
    expected_row_version: Optional[int] = Field(None, ge=1)


class AliasCandidateReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecisionPayload
    changes: Optional[AliasCandidateReviewChanges] = None
    expected_row_version: Optional[int] = Field(None, ge=1)


class RelationshipCandidateReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecisionPayload
    changes: Optional[RelationshipCandidateReviewChanges] = None
    expected_row_version: Optional[int] = Field(None, ge=1)


class CandidateReviewResponse(BaseModel):
    """Review outcome; reviewer identity is echoed from the authenticated user."""

    candidate_type: Literal["entity", "alias", "relationship"]
    id: str
    project_id: str
    review_status: str
    row_version: int
    decision: str
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_note: Optional[str] = None


def _enum_value(value):
    return getattr(value, "value", value)


def get_review_service() -> NovelKnowledgeReviewService:
    """FastAPI dependency so tests can bind the review service to their session."""
    return novel_knowledge_review_service


@router.post(
    "/novel/projects/{project_id}/knowledge/entities/{candidate_id}/review",
    tags=["novel"],
    summary="Confirm or reject a novel entity knowledge candidate",
)
async def review_entity_candidate_view(
    request: Request,
    project_id: str,
    candidate_id: str,
    payload: EntityCandidateReviewRequest,
    user: User = Depends(required_user),
    service: NovelKnowledgeReviewService = Depends(get_review_service),
) -> CandidateReviewResponse:
    entity = await service.review_entity(
        candidate_id,
        str(user.id),
        decision=payload.decision.value,
        changes=payload.changes.model_dump(exclude_unset=True) if payload.changes else None,
        review_note=payload.review_note,
        expected_row_version=payload.expected_row_version,
        project_id=project_id,
    )
    return CandidateReviewResponse(
        candidate_type="entity",
        id=entity.id,
        project_id=entity.project_id,
        review_status=_enum_value(entity.review_status),
        row_version=entity.row_version,
        decision=payload.decision.value,
        reviewed_by=entity.reviewed_by,
        reviewed_at=entity.reviewed_at,
        review_note=entity.review_note,
    )


@router.post(
    "/novel/projects/{project_id}/knowledge/aliases/{candidate_id}/review",
    tags=["novel"],
    summary="Confirm or reject a novel alias knowledge candidate",
)
async def review_alias_candidate_view(
    request: Request,
    project_id: str,
    candidate_id: str,
    payload: AliasCandidateReviewRequest,
    user: User = Depends(required_user),
    service: NovelKnowledgeReviewService = Depends(get_review_service),
) -> CandidateReviewResponse:
    alias = await service.review_alias(
        candidate_id,
        str(user.id),
        decision=payload.decision.value,
        changes=payload.changes.model_dump(exclude_unset=True) if payload.changes else None,
        expected_row_version=payload.expected_row_version,
        project_id=project_id,
    )
    return CandidateReviewResponse(
        candidate_type="alias",
        id=alias.id,
        project_id=alias.project_id,
        review_status=_enum_value(alias.review_status),
        row_version=alias.row_version,
        decision=payload.decision.value,
    )


@router.post(
    "/novel/projects/{project_id}/knowledge/relationships/{candidate_id}/review",
    tags=["novel"],
    summary="Confirm or reject a novel relationship knowledge candidate",
)
async def review_relationship_candidate_view(
    request: Request,
    project_id: str,
    candidate_id: str,
    payload: RelationshipCandidateReviewRequest,
    user: User = Depends(required_user),
    service: NovelKnowledgeReviewService = Depends(get_review_service),
) -> CandidateReviewResponse:
    relationship = await service.review_relationship(
        candidate_id,
        str(user.id),
        decision=payload.decision.value,
        changes=payload.changes.model_dump(exclude_unset=True) if payload.changes else None,
        expected_row_version=payload.expected_row_version,
        project_id=project_id,
    )
    return CandidateReviewResponse(
        candidate_type="relationship",
        id=relationship.id,
        project_id=relationship.project_id,
        review_status=_enum_value(relationship.review_status),
        row_version=relationship.row_version,
        decision=payload.decision.value,
    )
