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
from aperag.exceptions import (
    NovelInvalidationJobNotFoundException,
    NovelRevisionNotFoundException,
    NovelVolumeNotFoundException,
)
from aperag.service.chapter_document_sync_service import (
    ChapterDocumentSyncService,
    chapter_document_sync_service,
)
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
from aperag.service.novel_knowledge_extraction_run_service import (
    NovelKnowledgeExtractionRunService,
    novel_knowledge_extraction_run_service,
)
from aperag.service.novel_knowledge_invalidation_service import (
    NovelKnowledgeInvalidationService,
    novel_knowledge_invalidation_service,
)
from aperag.service.novel_knowledge_query_service import (
    DuplicateSuggestionResult,
    EntityMergeResult,
    FormalEntityDetail,
    FormalEntityListResult,
    FormalRelationshipListResult,
    MergeHistoryResult,
    NovelKnowledgeQueryService,
    ReviewLogListResult,
    novel_knowledge_query_service,
)
from aperag.service.novel_knowledge_review_service import (
    NovelKnowledgeReviewService,
    novel_knowledge_review_service,
)
from aperag.service.novel_project_service import (
    NovelProjectService,
    novel_project_service,
)
from aperag.service.novel_volume_service import (
    NovelVolumeService,
    novel_volume_service,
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
    #: Bind an existing empty Document collection instead of creating the
    #: project's dedicated collection automatically.
    collection_id: Optional[str] = None


class NovelProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=256)
    description: Optional[str] = None
    genre: Optional[str] = Field(default=None, max_length=64)
    settings: Optional[dict[str, Any]] = None
    #: Bind an existing empty Document collection. A project keeps its knowledge
    #: base once bound, so an explicit ``null`` is rejected instead of unbinding.
    collection_id: Optional[str] = None

    @model_validator(mode="after")
    def _reject_explicit_null_title(self):
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("title must be a string")
        if "collection_id" in self.model_fields_set and self.collection_id is None:
            raise ValueError("collection_id must not be null")
        return self


class NovelProjectCollectionResult(BaseModel):
    """Outcome of initializing (or re-reading) a project's dedicated collection."""

    project: "NovelProjectDetail"
    collection_id: Optional[str] = None
    created: bool = False


class NovelVolumeItem(BaseModel):
    id: str
    project_id: str
    title: str
    volume_number: int
    description: Optional[str] = None
    status: str
    sort_order: int
    gmt_created: datetime
    gmt_updated: datetime


class NovelVolumeListResult(BaseModel):
    items: list[NovelVolumeItem]
    total: int


class NovelVolumeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=256)
    volume_number: Optional[int] = Field(default=None, ge=1)
    description: Optional[str] = None
    sort_order: Optional[int] = Field(default=None, ge=0)


class NovelVolumeUpdate(BaseModel):
    """Partial volume update; omitted fields are left untouched."""

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=256)
    description: Optional[str] = None
    status: Optional[str] = None
    volume_number: Optional[int] = Field(default=None, ge=1)
    sort_order: Optional[int] = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _reject_null_for_required_fields(self):
        for field in ("title", "status", "volume_number", "sort_order"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} must not be null")
        return self


class NovelVolumeReorderRequest(BaseModel):
    """Full permutation of the project's volumes, in the wanted order."""

    model_config = ConfigDict(extra="forbid")

    ordered_ids: list[str] = Field(min_length=1)


class NovelReorderResult(BaseModel):
    total: int
    updated: int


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


class NovelChapterUpdate(BaseModel):
    """Partial chapter metadata update.

    Omitted fields are left untouched, while an explicit ``null`` clears a
    nullable field. ``volume_id: null`` is a real business operation ("move this
    chapter out of its volume"), not a skipped update; NOT NULL fields reject an
    explicit ``null`` instead of ignoring it.
    """

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=512)
    summary: Optional[str] = None
    status: Optional[str] = None
    chapter_number: Optional[int] = Field(default=None, ge=1)
    volume_id: Optional[str] = None
    sort_order: Optional[int] = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _reject_null_for_required_fields(self):
        for field in ("title", "status", "chapter_number", "sort_order"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} must not be null")
        return self


class NovelChapterReorderRequest(BaseModel):
    """Full permutation of the chapters in scope, in the wanted order."""

    model_config = ConfigDict(extra="forbid")

    ordered_ids: list[str] = Field(min_length=1)
    volume_id: Optional[str] = Field(
        default=None,
        description="Restrict the reorder scope to the chapters of this volume",
    )


class NovelDocumentSyncRetryResult(BaseModel):
    """Per-project retry summary for the chapter Document mirror."""

    project_id: str
    candidates: int
    synced: int
    failed: int


class NovelChapterDocumentSyncResult(BaseModel):
    """Document synchronization state of a single chapter, for retry feedback."""

    chapter_id: str
    document_id: Optional[str] = None
    document_sync_status: str
    document_sync_error: Optional[str] = None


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
    # The body is already durable at this point; these two fields only describe
    # the (best-effort) mirror-Document synchronization.
    document_sync_status: Optional[str] = None
    document_sync_error: Optional[str] = None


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


def get_knowledge_query_service() -> NovelKnowledgeQueryService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_knowledge_query_service


def get_novel_project_service() -> NovelProjectService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_project_service


def get_novel_chapter_service() -> NovelChapterService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_chapter_service


def get_chapter_revision_service() -> ChapterRevisionService:
    """FastAPI dependency so tests can bind the service to their session."""
    return chapter_revision_service


def get_novel_volume_service() -> NovelVolumeService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_volume_service


def get_chapter_document_sync_service() -> ChapterDocumentSyncService:
    """FastAPI dependency so tests can bind the service to their session."""
    return chapter_document_sync_service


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


def _volume_item(volume) -> NovelVolumeItem:
    return NovelVolumeItem(
        id=volume.id,
        project_id=volume.project_id,
        title=volume.title,
        volume_number=volume.volume_number,
        description=volume.description,
        status=_enum_value(volume.status),
        sort_order=volume.sort_order,
        gmt_created=volume.gmt_created,
        gmt_updated=volume.gmt_updated,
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
        collection_id=payload.collection_id,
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


@router.post(
    "/novel/projects/{project_id}/collection",
    tags=["novel"],
    summary="Initialize the dedicated Document collection of a project",
)
async def initialize_novel_project_collection_view(
    request: Request,
    project_id: str,
    user: User = Depends(required_user),
    service: NovelProjectService = Depends(get_novel_project_service),
) -> NovelProjectCollectionResult:
    """Give a legacy project (``collection_id IS NULL``) its knowledge base.

    Idempotent: an already bound project is returned unchanged with
    ``created=false`` and its existing collection id. For an already bound
    project the call also re-dispatches the idempotent physical initialization of
    the collection, so it doubles as the recovery entry point when the first
    initialization failed or never reached the task queue; existing indexes are
    never dropped or rebuilt.
    """
    project, created = await service.initialize_project_collection(project_id, str(user.id))
    item = _project_item(project)
    return NovelProjectCollectionResult(
        project=NovelProjectDetail(**item.model_dump(), settings=_project_settings(project)),
        collection_id=project.collection_id,
        created=created,
    )


# --------------------------------------------------------------------------- #
# Volumes (M2.6.3)
# --------------------------------------------------------------------------- #
@router.get(
    "/novel/projects/{project_id}/volumes",
    tags=["novel"],
    summary="List the volumes of a novel project",
)
async def list_novel_volumes_view(
    request: Request,
    project_id: str,
    user: User = Depends(required_user),
    service: NovelVolumeService = Depends(get_novel_volume_service),
) -> NovelVolumeListResult:
    volumes = await service.list_volumes(project_id, str(user.id))
    return NovelVolumeListResult(items=[_volume_item(volume) for volume in volumes], total=len(volumes))


@router.post(
    "/novel/projects/{project_id}/volumes",
    status_code=201,
    tags=["novel"],
    summary="Create a volume in a novel project",
)
async def create_novel_volume_view(
    request: Request,
    project_id: str,
    payload: NovelVolumeCreate,
    user: User = Depends(required_user),
    service: NovelVolumeService = Depends(get_novel_volume_service),
) -> NovelVolumeItem:
    volume = await service.create_volume(
        project_id,
        str(user.id),
        title=payload.title,
        volume_number=payload.volume_number,
        description=payload.description,
        sort_order=payload.sort_order,
    )
    return _volume_item(volume)


@router.patch(
    "/novel/projects/{project_id}/volumes/{volume_id}",
    tags=["novel"],
    summary="Update a volume",
)
async def update_novel_volume_view(
    request: Request,
    project_id: str,
    volume_id: str,
    payload: NovelVolumeUpdate,
    user: User = Depends(required_user),
    service: NovelVolumeService = Depends(get_novel_volume_service),
) -> NovelVolumeItem:
    # Ownership is resolved through the volume's project; a volume of another
    # project is reported exactly like a missing one (no cross-project access).
    existing = await service.get_volume(volume_id, str(user.id))
    if existing.project_id != project_id:
        raise NovelVolumeNotFoundException(volume_id)

    values = payload.model_dump(exclude_unset=True)
    volume = await service.update_volume(volume_id, str(user.id), **values)
    return _volume_item(volume)


@router.delete(
    "/novel/projects/{project_id}/volumes/{volume_id}",
    status_code=204,
    tags=["novel"],
    summary="Delete a volume (its chapters are moved out of it)",
)
async def delete_novel_volume_view(
    request: Request,
    project_id: str,
    volume_id: str,
    user: User = Depends(required_user),
    service: NovelVolumeService = Depends(get_novel_volume_service),
) -> None:
    existing = await service.get_volume(volume_id, str(user.id))
    if existing.project_id != project_id:
        raise NovelVolumeNotFoundException(volume_id)
    await service.delete_volume(volume_id, str(user.id))


@router.post(
    "/novel/projects/{project_id}/volumes/reorder",
    tags=["novel"],
    summary="Reorder all volumes of a novel project",
)
async def reorder_novel_volumes_view(
    request: Request,
    project_id: str,
    payload: NovelVolumeReorderRequest,
    user: User = Depends(required_user),
    service: NovelVolumeService = Depends(get_novel_volume_service),
) -> NovelReorderResult:
    updated = await service.reorder_volumes(project_id, str(user.id), payload.ordered_ids)
    return NovelReorderResult(total=len(payload.ordered_ids), updated=updated)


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


@router.patch(
    "/novel/projects/{project_id}/chapters/{chapter_id}",
    tags=["novel"],
    summary="Update chapter metadata",
)
async def update_novel_chapter_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    payload: NovelChapterUpdate,
    user: User = Depends(required_user),
    service: NovelChapterService = Depends(get_novel_chapter_service),
) -> NovelChapterItem:
    # The URL project scope is enforced first, so a chapter of another project
    # is reported exactly like a missing one.
    await service.get_project_chapter(project_id, chapter_id, str(user.id))

    # ``exclude_unset`` keeps "not provided" and "explicitly null" apart: only
    # the fields the client really sent are written, so ``volume_id: null``
    # detaches the chapter instead of being ignored.
    values = payload.model_dump(exclude_unset=True)
    chapter = await service.update_chapter(chapter_id, str(user.id), **values)
    return _chapter_item(chapter)


@router.delete(
    "/novel/projects/{project_id}/chapters/{chapter_id}",
    status_code=204,
    tags=["novel"],
    summary="Delete a chapter",
)
async def delete_novel_chapter_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    user: User = Depends(required_user),
    service: NovelChapterService = Depends(get_novel_chapter_service),
) -> None:
    await service.get_project_chapter(project_id, chapter_id, str(user.id))
    await service.delete_chapter(chapter_id, str(user.id))


@router.post(
    "/novel/projects/{project_id}/chapters/reorder",
    tags=["novel"],
    summary="Reorder the chapters in scope",
)
async def reorder_novel_chapters_view(
    request: Request,
    project_id: str,
    payload: NovelChapterReorderRequest,
    user: User = Depends(required_user),
    service: NovelChapterService = Depends(get_novel_chapter_service),
) -> NovelReorderResult:
    updated = await service.reorder_chapters(
        project_id,
        str(user.id),
        payload.ordered_ids,
        volume_id=payload.volume_id,
    )
    return NovelReorderResult(total=len(payload.ordered_ids), updated=updated)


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
        document_sync_error=chapter.document_sync_error,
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
        document_sync_error=chapter.document_sync_error,
    )


@router.post(
    "/novel/projects/{project_id}/document-sync/retry",
    tags=["novel"],
    summary="Retry Document synchronization for the chapters of a project",
)
async def retry_novel_project_document_sync_view(
    request: Request,
    project_id: str,
    user: User = Depends(required_user),
    sync_service: ChapterDocumentSyncService = Depends(get_chapter_document_sync_service),
) -> NovelDocumentSyncRetryResult:
    """Re-sync every chapter whose mirror Document lags its current revision.

    Reuses :meth:`ChapterDocumentSyncService.retry_pending_sync` (bounded batch,
    no new task framework); a chapter that fails again keeps its body and stays
    ``FAILED`` with its error, so the operation can be retried later.
    """
    result = await sync_service.retry_pending_sync(project_id, str(user.id))
    return NovelDocumentSyncRetryResult(**result)


@router.post(
    "/novel/projects/{project_id}/chapters/{chapter_id}/document-sync/retry",
    tags=["novel"],
    summary="Retry Document synchronization for one chapter",
)
async def retry_novel_chapter_document_sync_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    user: User = Depends(required_user),
    chapter_service: NovelChapterService = Depends(get_novel_chapter_service),
    sync_service: ChapterDocumentSyncService = Depends(get_chapter_document_sync_service),
) -> NovelChapterDocumentSyncResult:
    # Project scope first (same 404 semantics as the rest of the chapter APIs).
    await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))

    # The body is already stored; this only re-runs the mirror-Document write,
    # so a failure is reported (and stays retryable) instead of losing content.
    await sync_service.sync_chapter_document(chapter_id, str(user.id), raise_on_failure=True)

    chapter = await chapter_service.get_project_chapter(project_id, chapter_id, str(user.id))
    return NovelChapterDocumentSyncResult(
        chapter_id=chapter.id,
        document_id=chapter.document_id,
        document_sync_status=_enum_value(chapter.document_sync_status),
        document_sync_error=chapter.document_sync_error,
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


# --------------------------------------------------------------------------- #
# Knowledge extraction runs (M2.7.2)
# --------------------------------------------------------------------------- #
class ChapterKnowledgeExtractionRequest(BaseModel):
    """Single-chapter extraction request; defaults to the current revision."""

    model_config = ConfigDict(extra="forbid")

    revision_id: Optional[str] = Field(None, max_length=24)
    prompt_version: Optional[str] = Field(None, max_length=32)


class ProjectKnowledgeExtractionRequest(BaseModel):
    """Bounded project-wide extraction request."""

    model_config = ConfigDict(extra="forbid")

    chapter_ids: Optional[list[str]] = None
    limit: Optional[int] = Field(None, ge=1)
    prompt_version: Optional[str] = Field(None, max_length=32)


class ExtractionRunItem(BaseModel):
    """Observable state of one extraction run.

    Deliberately excludes the worker lease and every credential: the model /
    provider snapshots are persisted without API keys, secrets or base URLs.
    """

    id: str
    project_id: str
    chapter_id: str
    revision_id: str
    status: str
    attempt: int
    max_attempts: int
    prompt_version: str
    model_snapshot: Optional[Dict[str, Any]] = None
    provider_snapshot: Optional[Dict[str, Any]] = None
    result_counts: Optional[Dict[str, Any]] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    created_by: Optional[str] = None
    gmt_created: datetime
    gmt_updated: datetime


class ChapterKnowledgeExtractionResult(BaseModel):
    run: ExtractionRunItem
    created: bool


class ProjectKnowledgeExtractionSkipItem(BaseModel):
    chapter_id: str
    revision_id: Optional[str] = None
    reason: str


class ProjectKnowledgeExtractionResult(BaseModel):
    items: list[ExtractionRunItem]
    skipped: list[ProjectKnowledgeExtractionSkipItem]
    requested: int
    limit: int
    limited: bool
    created: int
    reused: int


class ExtractionRunListResult(BaseModel):
    items: list[ExtractionRunItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


def get_extraction_run_service() -> NovelKnowledgeExtractionRunService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_knowledge_extraction_run_service


def _extraction_run_item(run) -> ExtractionRunItem:
    return ExtractionRunItem(
        id=run.id,
        project_id=run.project_id,
        chapter_id=run.chapter_id,
        revision_id=run.revision_id,
        status=_enum_value(run.status),
        attempt=run.attempt,
        max_attempts=run.max_attempts,
        prompt_version=run.prompt_version,
        model_snapshot=run.model_snapshot,
        provider_snapshot=run.provider_snapshot,
        result_counts=run.result_counts,
        error_code=run.error_code,
        error_message=run.error_message,
        started_at=run.started_at,
        finished_at=run.finished_at,
        created_by=run.created_by,
        gmt_created=run.gmt_created,
        gmt_updated=run.gmt_updated,
    )


@router.post(
    "/novel/projects/{project_id}/chapters/{chapter_id}/knowledge/extract",
    tags=["novel"],
    summary="Queue knowledge extraction for one chapter revision",
)
async def extract_novel_chapter_knowledge_view(
    request: Request,
    project_id: str,
    chapter_id: str,
    payload: Optional[ChapterKnowledgeExtractionRequest] = None,
    user: User = Depends(required_user),
    service: NovelKnowledgeExtractionRunService = Depends(get_extraction_run_service),
) -> ChapterKnowledgeExtractionResult:
    result = await service.request_chapter_extraction(
        project_id,
        chapter_id,
        str(user.id),
        revision_id=payload.revision_id if payload else None,
        prompt_version=payload.prompt_version if payload else None,
    )
    return ChapterKnowledgeExtractionResult(run=_extraction_run_item(result.run), created=result.created)


@router.post(
    "/novel/projects/{project_id}/knowledge/extract",
    tags=["novel"],
    summary="Queue knowledge extraction for the chapters of a project",
)
async def extract_novel_project_knowledge_view(
    request: Request,
    project_id: str,
    payload: Optional[ProjectKnowledgeExtractionRequest] = None,
    user: User = Depends(required_user),
    service: NovelKnowledgeExtractionRunService = Depends(get_extraction_run_service),
) -> ProjectKnowledgeExtractionResult:
    result = await service.request_project_extraction(
        project_id,
        str(user.id),
        chapter_ids=payload.chapter_ids if payload else None,
        limit=payload.limit if payload else None,
        prompt_version=payload.prompt_version if payload else None,
    )
    return ProjectKnowledgeExtractionResult(
        items=[_extraction_run_item(run) for run in result.runs],
        skipped=[
            ProjectKnowledgeExtractionSkipItem(
                chapter_id=skip.chapter_id, revision_id=skip.revision_id, reason=skip.reason
            )
            for skip in result.skipped
        ],
        requested=result.requested,
        limit=result.limit,
        limited=result.limited,
        created=result.created,
        reused=result.reused,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/runs",
    tags=["novel"],
    summary="List novel knowledge extraction runs of a project",
)
async def list_novel_extraction_runs_view(
    request: Request,
    project_id: str,
    chapter_id: Optional[str] = Query(None, description="Only runs of this chapter"),
    status: Optional[str] = Query(None, description="PENDING / RUNNING / SUCCEEDED / FAILED / CANCELLED"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeExtractionRunService = Depends(get_extraction_run_service),
) -> ExtractionRunListResult:
    result = await service.list_runs(
        project_id,
        str(user.id),
        chapter_id=chapter_id,
        status=status,
        page=page,
        page_size=page_size,
    )
    total_pages = (result.total + result.page_size - 1) // result.page_size if result.total else 0
    return ExtractionRunListResult(
        items=[_extraction_run_item(run) for run in result.runs],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=total_pages,
        has_next=result.page < total_pages,
        has_prev=result.page > 1,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/runs/{run_id}",
    tags=["novel"],
    summary="Read one novel knowledge extraction run",
)
async def get_novel_extraction_run_view(
    request: Request,
    project_id: str,
    run_id: str,
    user: User = Depends(required_user),
    service: NovelKnowledgeExtractionRunService = Depends(get_extraction_run_service),
) -> ExtractionRunItem:
    run = await service.get_run(project_id, run_id, str(user.id))
    return _extraction_run_item(run)


# --------------------------------------------------------------------------- #
# Formal knowledge query & governance API (M2.7.4)
#
# The existing ``/knowledge/entities|aliases|relationships`` endpoints are the
# *candidate* review surface. The formal (confirmed) reads therefore live under
# ``/knowledge/formal/*`` so both contracts stay stable and cannot shadow each
# other, and ``/knowledge/review-logs`` is a separate read-only audit trail.
# --------------------------------------------------------------------------- #
class EntityMergePayload(BaseModel):
    """Merge request. ``extra="forbid"`` blocks forged identity fields."""

    model_config = ConfigDict(extra="forbid")

    target_entity_id: str = Field(..., min_length=1, max_length=24)
    note: Optional[str] = Field(None, max_length=2000)
    expected_source_version: Optional[int] = Field(None, ge=1)
    expected_target_version: Optional[int] = Field(None, ge=1)


@router.get(
    "/novel/projects/{project_id}/knowledge/formal/entities",
    tags=["novel"],
    summary="List confirmed novel knowledge entities",
)
async def list_formal_entities_view(
    request: Request,
    project_id: str,
    entity_type: Optional[str] = Query(None, description="Filter by entity type"),
    keyword: Optional[str] = Query(None, description="Match entity name or a confirmed alias"),
    chapter_id: Optional[str] = Query(None, description="Only entities with valid evidence in this chapter"),
    sort: str = Query("name_asc", description="name_asc / name_desc / created_asc / created_desc"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeQueryService = Depends(get_knowledge_query_service),
) -> FormalEntityListResult:
    return await service.list_entities(
        project_id,
        str(user.id),
        page=page,
        page_size=page_size,
        entity_type=entity_type,
        keyword=keyword,
        chapter_id=chapter_id,
        sort=sort,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/formal/entities/duplicate-suggestions",
    tags=["novel"],
    summary="Suggest possible duplicate entities for human review",
)
async def list_duplicate_entity_suggestions_view(
    request: Request,
    project_id: str,
    limit: Optional[int] = Query(None, description="Maximum number of suggestions (bounded)"),
    user: User = Depends(required_user),
    service: NovelKnowledgeQueryService = Depends(get_knowledge_query_service),
) -> DuplicateSuggestionResult:
    return await service.list_duplicate_suggestions(project_id, str(user.id), limit=limit)


@router.post(
    "/novel/projects/{project_id}/knowledge/formal/entities/{source_entity_id}/merge",
    tags=["novel"],
    summary="Merge a confirmed entity into another confirmed entity",
)
async def merge_formal_entity_view(
    request: Request,
    project_id: str,
    source_entity_id: str,
    payload: EntityMergePayload,
    user: User = Depends(required_user),
    service: NovelKnowledgeQueryService = Depends(get_knowledge_query_service),
) -> EntityMergeResult:
    return await service.merge_entities(
        project_id,
        str(user.id),
        source_entity_id,
        payload.target_entity_id,
        note=payload.note,
        expected_source_version=payload.expected_source_version,
        expected_target_version=payload.expected_target_version,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/formal/entities/{entity_id}/merge-history",
    tags=["novel"],
    summary="Read the append-only merge history of one entity",
)
async def list_entity_merge_history_view(
    request: Request,
    project_id: str,
    entity_id: str,
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeQueryService = Depends(get_knowledge_query_service),
) -> MergeHistoryResult:
    return await service.list_merge_history(project_id, entity_id, str(user.id), page=page, page_size=page_size)


@router.get(
    "/novel/projects/{project_id}/knowledge/formal/entities/{entity_id}",
    tags=["novel"],
    summary="Read one confirmed novel knowledge entity with its valid knowledge",
)
async def get_formal_entity_detail_view(
    request: Request,
    project_id: str,
    entity_id: str,
    user: User = Depends(required_user),
    service: NovelKnowledgeQueryService = Depends(get_knowledge_query_service),
) -> FormalEntityDetail:
    return await service.get_entity_detail(project_id, entity_id, str(user.id))


@router.get(
    "/novel/projects/{project_id}/knowledge/formal/relationships",
    tags=["novel"],
    summary="List confirmed novel knowledge relationships",
)
async def list_formal_relationships_view(
    request: Request,
    project_id: str,
    entity_id: Optional[str] = Query(None, description="Only relationships touching this entity"),
    relationship_type: Optional[str] = Query(None, description="Filter by relationship type"),
    chapter_id: Optional[str] = Query(None, description="Only relationships with valid evidence in this chapter"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeQueryService = Depends(get_knowledge_query_service),
) -> FormalRelationshipListResult:
    return await service.list_relationships(
        project_id,
        str(user.id),
        page=page,
        page_size=page_size,
        entity_id=entity_id,
        relationship_type=relationship_type,
        chapter_id=chapter_id,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/review-logs",
    tags=["novel"],
    summary="Read the append-only knowledge review history",
)
async def list_knowledge_review_logs_view(
    request: Request,
    project_id: str,
    entity_id: Optional[str] = Query(None),
    alias_id: Optional[str] = Query(None),
    relationship_id: Optional[str] = Query(None),
    decision: Optional[str] = Query(None, description="CONFIRM / REJECT"),
    reviewer_id: Optional[str] = Query(None),
    reviewed_from: Optional[datetime] = Query(None, description="Inclusive lower bound of reviewed_at"),
    reviewed_to: Optional[datetime] = Query(None, description="Inclusive upper bound of reviewed_at"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeQueryService = Depends(get_knowledge_query_service),
) -> ReviewLogListResult:
    return await service.list_review_logs(
        project_id,
        str(user.id),
        page=page,
        page_size=page_size,
        entity_id=entity_id,
        alias_id=alias_id,
        relationship_id=relationship_id,
        decision=decision,
        reviewer_id=reviewer_id,
        reviewed_from=reviewed_from,
        reviewed_to=reviewed_to,
    )


# --------------------------------------------------------------------------- #
# Knowledge invalidation jobs & incremental extraction (M2.7.5a)
#
# A body save creates (same transaction) one invalidation job; these endpoints
# are the read/retry surface of those jobs. They never expose the worker lease
# token (fencing is internal) and never accept an identity from the client.
# --------------------------------------------------------------------------- #
class InvalidationJobItem(BaseModel):
    """Observable state of one knowledge-invalidation job.

    ``lease_token`` / ``lease_expires_at`` are deliberately absent: the lease is
    the worker's fencing token and must never leak to a client.
    """

    id: str
    project_id: str
    chapter_id: str
    target_revision_id: str
    base_revision_id: Optional[str] = None
    status: str
    strategy: Optional[str] = None
    evidence_marked_stale: int
    evidence_preserved: int
    attempt_count: int
    max_attempts: int
    last_error: Optional[str] = None
    next_retry_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    gmt_created: datetime
    gmt_updated: datetime


class InvalidationJobListResult(BaseModel):
    items: list[InvalidationJobItem]
    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


class InvalidationExtractionRequest(BaseModel):
    """Optional prompt override of the incremental extraction trigger."""

    model_config = ConfigDict(extra="forbid")

    prompt_version: Optional[str] = Field(None, max_length=32)


def get_invalidation_service() -> NovelKnowledgeInvalidationService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_knowledge_invalidation_service


def _invalidation_job_item(job) -> InvalidationJobItem:
    return InvalidationJobItem(
        id=job.id,
        project_id=job.project_id,
        chapter_id=job.chapter_id,
        target_revision_id=job.target_revision_id,
        base_revision_id=job.base_revision_id,
        status=_enum_value(job.status),
        strategy=_enum_value(job.strategy),
        evidence_marked_stale=job.evidence_marked_stale or 0,
        evidence_preserved=job.evidence_preserved or 0,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        last_error=job.last_error,
        next_retry_at=job.next_retry_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        gmt_created=job.gmt_created,
        gmt_updated=job.gmt_updated,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/invalidation-jobs",
    tags=["novel"],
    summary="List the knowledge invalidation jobs of a project",
)
async def list_novel_invalidation_jobs_view(
    request: Request,
    project_id: str,
    status: Optional[str] = Query(None, description="PENDING / RUNNING / DONE / FAILED"),
    chapter_id: Optional[str] = Query(None, description="Only jobs of this chapter"),
    page: int = Query(1),
    page_size: int = Query(20),
    user: User = Depends(required_user),
    service: NovelKnowledgeInvalidationService = Depends(get_invalidation_service),
) -> InvalidationJobListResult:
    result = await service.list_jobs_page(
        project_id,
        str(user.id),
        status=status,
        chapter_id=chapter_id,
        page=page,
        page_size=page_size,
    )
    total_pages = (result.total + result.page_size - 1) // result.page_size if result.total else 0
    return InvalidationJobListResult(
        items=[_invalidation_job_item(job) for job in result.jobs],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=total_pages,
        has_next=result.page < total_pages,
        has_prev=result.page > 1,
    )


@router.get(
    "/novel/projects/{project_id}/knowledge/invalidation-jobs/{job_id}",
    tags=["novel"],
    summary="Read one knowledge invalidation job",
)
async def get_novel_invalidation_job_view(
    request: Request,
    project_id: str,
    job_id: str,
    user: User = Depends(required_user),
    service: NovelKnowledgeInvalidationService = Depends(get_invalidation_service),
) -> InvalidationJobItem:
    job = await service.get_job(job_id, str(user.id))
    if str(job.project_id) != project_id:
        # Cross-project reads look missing (same 404 semantics as every other
        # project-scoped novel endpoint).
        raise NovelInvalidationJobNotFoundException(job_id)
    return _invalidation_job_item(job)


@router.post(
    "/novel/projects/{project_id}/knowledge/invalidation-jobs/{job_id}/retry",
    tags=["novel"],
    summary="Requeue a FAILED knowledge invalidation job",
)
async def retry_novel_invalidation_job_view(
    request: Request,
    project_id: str,
    job_id: str,
    user: User = Depends(required_user),
    service: NovelKnowledgeInvalidationService = Depends(get_invalidation_service),
) -> InvalidationJobItem:
    job = await service.get_job(job_id, str(user.id))
    if str(job.project_id) != project_id:
        raise NovelInvalidationJobNotFoundException(job_id)
    retried = await service.retry_failed_job(job_id, str(user.id))
    return _invalidation_job_item(retried)


@router.post(
    "/novel/projects/{project_id}/knowledge/invalidation-jobs/{job_id}/extract",
    tags=["novel"],
    summary="Queue the incremental extraction that follows a finished invalidation",
)
async def extract_after_novel_invalidation_view(
    request: Request,
    project_id: str,
    job_id: str,
    payload: Optional[InvalidationExtractionRequest] = None,
    user: User = Depends(required_user),
    service: NovelKnowledgeInvalidationService = Depends(get_invalidation_service),
) -> ChapterKnowledgeExtractionResult:
    result = await service.trigger_incremental_extraction(
        project_id,
        job_id,
        str(user.id),
        prompt_version=payload.prompt_version if payload else None,
    )
    return ChapterKnowledgeExtractionResult(run=_extraction_run_item(result.run), created=result.created)
