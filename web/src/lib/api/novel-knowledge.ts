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

export type NovelReviewDecision = 'CONFIRM' | 'REJECT';

/**
 * Editable fields of `EntityCandidateReviewChanges` (M2.4.5). The backend
 * forbids unknown keys, so only fields the reviewer actually changed may be
 * sent.
 */
export interface NovelEntityReviewChanges {
  name?: string;
  entity_type?: string;
  description?: string | null;
  attributes?: Record<string, unknown>;
  confidence?: number | null;
}

/** Editable fields of `AliasCandidateReviewChanges` (M2.4.5). */
export interface NovelAliasReviewChanges {
  alias_text?: string;
  alias_type?: string;
  description?: string | null;
  context_hint?: string | null;
}

/** Editable fields of `RelationshipCandidateReviewChanges` (M2.4.5). */
export interface NovelRelationshipReviewChanges {
  description?: string | null;
  properties?: Record<string, unknown>;
  confidence?: number | null;
  story_time_end?: string | null;
  story_time_note?: string | null;
}

export interface NovelEntityReviewPayload {
  decision: NovelReviewDecision;
  changes?: NovelEntityReviewChanges;
  review_note?: string | null;
  expected_row_version?: number;
}

export interface NovelAliasReviewPayload {
  decision: NovelReviewDecision;
  changes?: NovelAliasReviewChanges;
  expected_row_version?: number;
}

export interface NovelRelationshipReviewPayload {
  decision: NovelReviewDecision;
  changes?: NovelRelationshipReviewChanges;
  expected_row_version?: number;
}

export interface NovelCandidateReviewPayloadByType {
  entity: NovelEntityReviewPayload;
  alias: NovelAliasReviewPayload;
  relationship: NovelRelationshipReviewPayload;
}

export interface NovelCandidateReviewResponse {
  candidate_type: NovelKnowledgeCandidateType;
  id: string;
  project_id: string;
  review_status: NovelKnowledgeReviewStatus;
  row_version: number;
  decision: NovelReviewDecision;
  reviewed_by?: string | null;
  reviewed_at?: string | null;
  review_note?: string | null;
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

export function novelKnowledgeReviewPath(
  projectId: string,
  type: NovelKnowledgeCandidateType,
  candidateId: string,
): string {
  return `${novelKnowledgeCandidatePath(projectId, type)}/${encodeURIComponent(candidateId)}/review`;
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
 * Submit one review decision (confirm / reject, optionally with changes).
 *
 * Reviewer identity is never part of the payload: the backend derives it from
 * the authenticated session. `expected_row_version` comes from the row the
 * reviewer is looking at and guards against overwriting a concurrent review.
 */
export async function reviewNovelKnowledgeCandidate<
  T extends NovelKnowledgeCandidateType,
>(
  projectId: string,
  type: T,
  candidateId: string,
  payload: NovelCandidateReviewPayloadByType[T],
): Promise<NovelCandidateReviewResponse> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelCandidateReviewResponse>(
    `${basePath}/api/v1${novelKnowledgeReviewPath(projectId, type, candidateId)}`,
    payload,
    { timeout: REQUEST_TIMEOUT_MS },
  );
  return response.data;
}

export interface NovelApiErrorInfo {
  status?: number;
  errorCode?: string;
  message: string;
  details?: unknown;
}

/**
 * Normalize the two error envelopes the API can produce:
 *
 * - business exceptions: `{ success: false, error_code, message, details }`
 * - FastAPI HTTP / validation errors: `{ detail: string | object | array }`
 *
 * The HTTP status is preserved so the UI can react to 401 / 403 / 404 / 409
 * differently from ordinary validation failures.
 */
export function getNovelApiErrorInfo(
  error: unknown,
  fallback: string,
): NovelApiErrorInfo {
  if (error && typeof error === 'object') {
    const response = (
      error as { response?: { status?: number; data?: unknown } }
    ).response;
    const data = response?.data as
      | {
          detail?:
            | string
            | { message?: string }
            | Array<{ msg?: string } | null>
            | null;
          message?: string;
          error_code?: string;
          details?: unknown;
        }
      | undefined;

    let message: string | undefined;

    if (typeof data?.detail === 'string') {
      message = data.detail;
    } else if (Array.isArray(data?.detail)) {
      const parts = data.detail
        .map((item) =>
          item && typeof item.msg === 'string' ? item.msg : undefined,
        )
        .filter((item): item is string => Boolean(item));
      if (parts.length > 0) message = parts.join('; ');
    } else if (
      data?.detail &&
      typeof data.detail === 'object' &&
      typeof data.detail.message === 'string'
    ) {
      message = data.detail.message;
    } else if (typeof data?.message === 'string' && data.message) {
      message = data.message;
    }

    if (!message && error instanceof Error && error.message) {
      message = error.message;
    }

    return {
      status: response?.status,
      errorCode:
        typeof data?.error_code === 'string' ? data.error_code : undefined,
      message: message || fallback,
      details: data?.details,
    };
  }

  if (error instanceof Error && error.message) {
    return { message: error.message };
  }

  return { message: fallback };
}

/**
 * Extract the backend error envelope message (same shape the global axios
 * interceptor uses) without assuming the error is an axios error instance.
 */
export function getNovelApiErrorMessage(
  error: unknown,
  fallback: string,
): string {
  return getNovelApiErrorInfo(error, fallback).message;
}
