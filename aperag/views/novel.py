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
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from aperag.db.models import User
from aperag.service.novel_knowledge_candidate_query_service import (
    AliasCandidateItem,
    CandidateQueryResult,
    EntityCandidateItem,
    NovelKnowledgeCandidateQueryService,
    RelationshipCandidateItem,
    novel_knowledge_candidate_query_service,
)
from aperag.views.auth import required_user

logger = logging.getLogger(__name__)

router = APIRouter()


def get_candidate_query_service() -> NovelKnowledgeCandidateQueryService:
    """FastAPI dependency so tests can bind the service to their session."""
    return novel_knowledge_candidate_query_service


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
