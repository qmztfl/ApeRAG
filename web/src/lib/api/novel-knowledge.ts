import axios from 'axios';

/**
 * Typed client for the novel knowledge candidate query API (M2.4.4).
 *
 * The endpoints are served by `aperag/views/novel.py` and are intentionally
 * not part of the generated OpenAPI SDK yet, so this module mirrors the
 * backend `CandidateQueryResult` / `*CandidateItem` pydantic models instead of
 * inventing a different shape. `project_id` and the caller identity are always
 * derived from the current NovelProject route and the session cookie.
 */

export type NovelKnowledgeCandidateType = 'entity' | 'alias' | 'relationship';

export type NovelKnowledgeReviewStatus =
  | 'CANDIDATE'
  | 'CONFIRMED'
  | 'REJECTED'
  | 'MERGED';

export interface NovelEvidenceSummary {
  evidence_id: string;
  chapter_id: string | null;
  chapter_title: string | null;
  revision_id: string | null;
  revision_number: number | null;
  evidence_type: string;
  analysis_source: string;
  link_type: string;
  quote: string | null;
  span_start: number | null;
  span_end: number | null;
  validity_status: string;
}

export interface NovelCandidateBase {
  candidate_type: string;
  id: string;
  review_status: NovelKnowledgeReviewStatus;
  row_version: number;
  gmt_created: string;
  evidence_count: number;
  evidence: NovelEvidenceSummary[];
}

export interface NovelEntityCandidate extends NovelCandidateBase {
  candidate_type: 'entity';
  name: string;
  entity_type: string;
  description: string | null;
  confidence: number | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_note: string | null;
}

export interface NovelAliasCandidate extends NovelCandidateBase {
  candidate_type: 'alias';
  entity_id: string;
  entity_name: string | null;
  alias_text: string;
  alias_type: string;
  description: string | null;
  context_hint: string | null;
  state: string;
}

export interface NovelRelationshipCandidate extends NovelCandidateBase {
  candidate_type: 'relationship';
  relationship_type: string;
  source_entity_id: string;
  source_entity_name: string | null;
  target_entity_id: string;
  target_entity_name: string | null;
  is_directed: boolean;
  description: string | null;
  confidence: number | null;
  state: string;
  narrative_from_chapter_id: string | null;
  narrative_from_revision_id: string | null;
}

export interface NovelCandidateQueryResult<T> {
  candidate_type: NovelKnowledgeCandidateType;
  review_status: NovelKnowledgeReviewStatus | null;
  items: T[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  has_next: boolean;
  has_prev: boolean;
}

export interface NovelCandidateItemByType {
  entity: NovelEntityCandidate;
  alias: NovelAliasCandidate;
  relationship: NovelRelationshipCandidate;
}

export interface NovelCandidateQuery {
  review_status?: NovelKnowledgeReviewStatus;
  chapter_id?: string;
  revision_id?: string;
  evidence_id?: string;
  page?: number;
  page_size?: number;
}

const CANDIDATE_PATH_SEGMENTS: Record<NovelKnowledgeCandidateType, string> = {
  entity: 'entities',
  alias: 'aliases',
  relationship: 'relationships',
};

const DEFAULT_PAGE_SIZE = 20;
const REQUEST_TIMEOUT_MS = 1000 * 15;

export function novelKnowledgeCandidatePath(
  projectId: string,
  type: NovelKnowledgeCandidateType,
): string {
  return `/novel/projects/${encodeURIComponent(projectId)}/knowledge/${CANDIDATE_PATH_SEGMENTS[type]}`;
}

/**
 * Build the query object sent to the backend. Empty filters are omitted so the
 * request matches the API contract exactly (`review_status`, `chapter_id`,
 * `revision_id`, `evidence_id`, `page`, `page_size`).
 */
export function novelKnowledgeCandidateQuery(
  query: NovelCandidateQuery = {},
): Record<string, string | number> {
  const params: Record<string, string | number> = {};

  if (query.review_status) params.review_status = query.review_status;
  if (query.chapter_id) params.chapter_id = query.chapter_id;
  if (query.revision_id) params.revision_id = query.revision_id;
  if (query.evidence_id) params.evidence_id = query.evidence_id;

  params.page = query.page ?? 1;
  params.page_size = query.page_size ?? DEFAULT_PAGE_SIZE;

  return params;
}

export async function listNovelKnowledgeCandidates<
  T extends NovelKnowledgeCandidateType,
>(
  projectId: string,
  type: T,
  query: NovelCandidateQuery = {},
  signal?: AbortSignal,
): Promise<NovelCandidateQueryResult<NovelCandidateItemByType[T]>> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<
    NovelCandidateQueryResult<NovelCandidateItemByType[T]>
  >(`${basePath}/api/v1${novelKnowledgeCandidatePath(projectId, type)}`, {
    params: novelKnowledgeCandidateQuery(query),
    signal,
    timeout: REQUEST_TIMEOUT_MS,
  });
  return response.data;
}

/**
 * Extract the backend error envelope message (same shape the global axios
 * interceptor uses) without assuming the error is an axios error instance.
 */
export function getNovelApiErrorMessage(
  error: unknown,
  fallback: string,
): string {
  if (error && typeof error === 'object') {
    const data = (
      error as {
        response?: {
          data?: {
            detail?: string | { message?: string };
            message?: string;
          };
        };
      }
    ).response?.data;

    if (typeof data?.detail === 'string') return data.detail;
    if (typeof data?.detail?.message === 'string') return data.detail.message;
    if (typeof data?.message === 'string') return data.message;
  }

  if (error instanceof Error && error.message) return error.message;

  return fallback;
}
