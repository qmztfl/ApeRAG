import axios from 'axios';

/**
 * Typed client for the read-only novel project API (M2.5.7).
 *
 * The endpoints live in `aperag/views/novel.py` and are not part of the
 * generated OpenAPI SDK yet, so this module mirrors the backend pydantic DTOs
 * instead of inventing a different shape. Authentication and ownership are
 * always derived from the session cookie on the server side.
 */

export type NovelProjectStatus = 'DRAFT' | 'ACTIVE' | 'ARCHIVED';

export interface NovelProjectItem {
  id: string;
  title: string;
  description: string | null;
  genre: string | null;
  status: NovelProjectStatus;
  collection_id: string | null;
  gmt_created: string;
  gmt_updated: string;
}

export interface NovelProjectListResult {
  items: NovelProjectItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  has_next: boolean;
  has_prev: boolean;
}

export interface NovelProjectDetail extends NovelProjectItem {
  settings: Record<string, unknown>;
}

export interface NovelProjectQuery {
  page?: number;
  page_size?: number;
  status?: NovelProjectStatus;
}

export interface NovelProjectCreatePayload {
  title: string;
  description?: string;
  genre?: string;
  settings?: Record<string, unknown>;
  /**
   * Bind an existing empty Document collection instead of letting the backend
   * create the project's dedicated collection automatically.
   */
  collection_id?: string;
}

export interface NovelProjectUpdatePayload {
  title?: string;
  description?: string | null;
  genre?: string | null;
  settings?: Record<string, unknown> | null;
  /**
   * Bind an existing empty Document collection. The backend rejects an explicit
   * `null`: a project keeps its knowledge base once bound.
   */
  collection_id?: string;
}

/** Result of initializing the dedicated collection of a legacy project. */
export interface NovelProjectCollectionResult {
  project: NovelProjectDetail;
  collection_id: string | null;
  /** `false` when the project already had a collection (idempotent call). */
  created: boolean;
}

export type NovelVolumeStatus = 'DRAFT' | 'ACTIVE' | 'ARCHIVED';

export interface NovelVolumeItem {
  id: string;
  project_id: string;
  title: string;
  volume_number: number;
  description: string | null;
  status: NovelVolumeStatus;
  sort_order: number;
  gmt_created: string;
  gmt_updated: string;
}

export interface NovelVolumeListResult {
  items: NovelVolumeItem[];
  total: number;
}

export interface NovelVolumeCreatePayload {
  title: string;
  volume_number?: number;
  description?: string;
  sort_order?: number;
}

/** Partial volume update: omitted fields are left untouched. */
export interface NovelVolumeUpdatePayload {
  title?: string;
  description?: string | null;
  status?: NovelVolumeStatus;
  volume_number?: number;
  sort_order?: number;
}

/** Full permutation of the project's volumes, in the wanted order. */
export interface NovelVolumeReorderPayload {
  ordered_ids: string[];
}

export interface NovelReorderResult {
  total: number;
  updated: number;
}

export type NovelChapterStatus = 'DRAFT' | 'ACTIVE' | 'ARCHIVED';

export interface NovelChapterItem {
  id: string;
  project_id: string;
  volume_id: string | null;
  chapter_number: number;
  title: string;
  summary: string | null;
  status: NovelChapterStatus;
  current_revision_id: string | null;
  word_count: number;
  sort_order: number;
  gmt_created: string;
  gmt_updated: string;
}

export interface NovelChapterListResult {
  items: NovelChapterItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  has_next: boolean;
  has_prev: boolean;
}

export interface NovelChapterQuery {
  page?: number;
  page_size?: number;
  volume_id?: string;
  status?: NovelChapterStatus;
}

export interface NovelChapterCreatePayload {
  title: string;
  chapter_number?: number;
  summary?: string;
  volume_id?: string;
  sort_order?: number;
}

/**
 * Partial chapter metadata update. Omitted fields stay untouched, while an
 * explicit `null` clears a nullable field. `volume_id: null` is a real
 * operation: it moves the chapter out of its volume.
 */
export interface NovelChapterUpdatePayload {
  title?: string;
  summary?: string | null;
  status?: NovelChapterStatus;
  chapter_number?: number;
  volume_id?: string | null;
  sort_order?: number;
}

/** Full permutation of the chapters in scope, in the wanted order. */
export interface NovelChapterReorderPayload {
  ordered_ids: string[];
  /** Restrict the reorder scope to the chapters of one volume. */
  volume_id?: string | null;
}

export type NovelDocumentSyncStatus = 'PENDING' | 'SYNCED' | 'FAILED';

/** Per-project result of retrying the chapter Document mirror. */
export interface NovelDocumentSyncRetryResult {
  project_id: string;
  candidates: number;
  synced: number;
  failed: number;
}

/** Document synchronization state of a single chapter. */
export interface NovelChapterDocumentSyncResult {
  chapter_id: string;
  document_id: string | null;
  document_sync_status: NovelDocumentSyncStatus;
  document_sync_error: string | null;
}

export interface NovelChapterContent {
  chapter_id: string;
  current_revision_id: string | null;
  content: string | null;
}

export interface NovelChapterContentSavePayload {
  content: string;
  base_revision_id: string | null;
  change_summary?: string;
}

export interface NovelChapterRevisionResult {
  chapter_id: string;
  revision_id: string;
  revision_number: number;
  current_revision_id: string | null;
  word_count: number;
  content_hash: string;
  created_by: string | null;
  gmt_created: string;
  /**
   * The body is already durable when this is returned; these two fields only
   * describe the best-effort mirror-Document synchronization.
   */
  document_sync_status: NovelDocumentSyncStatus | null;
  document_sync_error: string | null;
}

export interface NovelRevisionItem {
  id: string;
  chapter_id: string;
  revision_number: number;
  content_hash: string;
  content_format: string | null;
  word_count: number;
  change_summary: string | null;
  source_type: string | null;
  created_by: string | null;
  gmt_created: string;
}

export interface NovelRevisionListResult {
  items: NovelRevisionItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  has_next: boolean;
  has_prev: boolean;
}

export interface NovelRevisionQuery {
  page?: number;
  page_size?: number;
}

export interface NovelRevisionContent {
  chapter_id: string;
  revision_id: string;
  revision_number: number;
  content: string;
  content_format: string | null;
  word_count: number;
  content_hash: string;
  gmt_created: string;
}

export interface NovelChapterRevisionRestorePayload {
  change_summary?: string;
}

/**
 * One unified-diff hunk as returned by the backend diff endpoint. `lines` keep
 * the unified-diff prefixes (`" "`, `"-"`, `"+"`); the UI only maps them to
 * rows and never re-computes the difference.
 */
export interface NovelRevisionDiffHunk {
  header: string;
  lines: string[];
}

export interface NovelRevisionDiff {
  old_label: string;
  new_label: string;
  unified_diff: string;
  added_lines: number;
  removed_lines: number;
  changed: boolean;
  hunks: NovelRevisionDiffHunk[];
}

export const NOVEL_REVISIONS_PAGE_SIZE = 20;

const REQUEST_TIMEOUT_MS = 15000;

export const NOVEL_PROJECTS_PAGE_SIZE = 20;

export const NOVEL_CHAPTERS_PAGE_SIZE = 20;

export function novelProjectsPath(): string {
  return '/novel/projects';
}

export function novelProjectPath(projectId: string): string {
  return `/novel/projects/${encodeURIComponent(projectId)}`;
}

export function novelChaptersPath(projectId: string): string {
  return `${novelProjectPath(projectId)}/chapters`;
}

export function novelChapterPath(projectId: string, chapterId: string): string {
  return `${novelChaptersPath(projectId)}/${encodeURIComponent(chapterId)}`;
}

export function novelVolumesPath(projectId: string): string {
  return `${novelProjectPath(projectId)}/volumes`;
}

export function novelVolumePath(projectId: string, volumeId: string): string {
  return `${novelVolumesPath(projectId)}/${encodeURIComponent(volumeId)}`;
}

export function novelProjectCollectionPath(projectId: string): string {
  return `${novelProjectPath(projectId)}/collection`;
}

export async function listNovelProjects(
  query: NovelProjectQuery = {},
  signal?: AbortSignal,
): Promise<NovelProjectListResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelProjectListResult>(
    `${basePath}/api/v1${novelProjectsPath()}`,
    {
      params: query,
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function getNovelProject(
  projectId: string,
  signal?: AbortSignal,
): Promise<NovelProjectDetail> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelProjectDetail>(
    `${basePath}/api/v1${novelProjectPath(projectId)}`,
    {
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function createNovelProject(
  payload: NovelProjectCreatePayload,
): Promise<NovelProjectDetail> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelProjectDetail>(
    `${basePath}/api/v1${novelProjectsPath()}`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function updateNovelProject(
  projectId: string,
  payload: NovelProjectUpdatePayload,
): Promise<NovelProjectDetail> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.patch<NovelProjectDetail>(
    `${basePath}/api/v1${novelProjectPath(projectId)}`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function deleteNovelProject(projectId: string): Promise<void> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  // The backend responds with 204 No Content, so the body must not be parsed.
  await axios.delete(`${basePath}/api/v1${novelProjectPath(projectId)}`, {
    timeout: REQUEST_TIMEOUT_MS,
  });
}

export async function listNovelChapters(
  projectId: string,
  query: NovelChapterQuery = {},
  signal?: AbortSignal,
): Promise<NovelChapterListResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelChapterListResult>(
    `${basePath}/api/v1${novelChaptersPath(projectId)}`,
    {
      params: query,
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function createNovelChapter(
  projectId: string,
  payload: NovelChapterCreatePayload,
): Promise<NovelChapterItem> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelChapterItem>(
    `${basePath}/api/v1${novelChaptersPath(projectId)}`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function getNovelChapter(
  projectId: string,
  chapterId: string,
  signal?: AbortSignal,
): Promise<NovelChapterItem> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelChapterItem>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}`,
    {
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function getNovelChapterContent(
  projectId: string,
  chapterId: string,
  signal?: AbortSignal,
): Promise<NovelChapterContent> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelChapterContent>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}/content`,
    {
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function saveNovelChapterContent(
  projectId: string,
  chapterId: string,
  payload: NovelChapterContentSavePayload,
  signal?: AbortSignal,
): Promise<NovelChapterRevisionResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelChapterRevisionResult>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}/content`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function listNovelChapterRevisions(
  projectId: string,
  chapterId: string,
  query: NovelRevisionQuery = {},
  signal?: AbortSignal,
): Promise<NovelRevisionListResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelRevisionListResult>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}/revisions`,
    {
      params: query,
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function getNovelChapterRevisionContent(
  projectId: string,
  chapterId: string,
  revisionId: string,
  signal?: AbortSignal,
): Promise<NovelRevisionContent> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelRevisionContent>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}/revisions/${encodeURIComponent(revisionId)}/content`,
    {
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function getNovelChapterRevisionDiff(
  projectId: string,
  chapterId: string,
  fromRevisionId: string,
  toRevisionId: string,
  signal?: AbortSignal,
): Promise<NovelRevisionDiff> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelRevisionDiff>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}/revisions/diff`,
    {
      params: {
        from_revision_id: fromRevisionId,
        to_revision_id: toRevisionId,
      },
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function restoreNovelChapterRevision(
  projectId: string,
  chapterId: string,
  revisionId: string,
  payload: NovelChapterRevisionRestorePayload = {},
  signal?: AbortSignal,
): Promise<NovelChapterRevisionResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelChapterRevisionResult>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}/revisions/${encodeURIComponent(revisionId)}/restore`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function initializeNovelProjectCollection(
  projectId: string,
): Promise<NovelProjectCollectionResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelProjectCollectionResult>(
    `${basePath}/api/v1${novelProjectCollectionPath(projectId)}`,
    {},
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function listNovelVolumes(
  projectId: string,
  signal?: AbortSignal,
): Promise<NovelVolumeListResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.get<NovelVolumeListResult>(
    `${basePath}/api/v1${novelVolumesPath(projectId)}`,
    {
      timeout: REQUEST_TIMEOUT_MS,
      signal,
    },
  );
  return response.data;
}

export async function createNovelVolume(
  projectId: string,
  payload: NovelVolumeCreatePayload,
): Promise<NovelVolumeItem> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelVolumeItem>(
    `${basePath}/api/v1${novelVolumesPath(projectId)}`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function updateNovelVolume(
  projectId: string,
  volumeId: string,
  payload: NovelVolumeUpdatePayload,
): Promise<NovelVolumeItem> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.patch<NovelVolumeItem>(
    `${basePath}/api/v1${novelVolumePath(projectId, volumeId)}`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function deleteNovelVolume(
  projectId: string,
  volumeId: string,
): Promise<void> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  // The backend responds with 204 No Content, so the body must not be parsed.
  // Its chapters are moved out of the volume, never deleted.
  await axios.delete(
    `${basePath}/api/v1${novelVolumePath(projectId, volumeId)}`,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
}

export async function reorderNovelVolumes(
  projectId: string,
  payload: NovelVolumeReorderPayload,
): Promise<NovelReorderResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelReorderResult>(
    `${basePath}/api/v1${novelVolumesPath(projectId)}/reorder`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function updateNovelChapter(
  projectId: string,
  chapterId: string,
  payload: NovelChapterUpdatePayload,
): Promise<NovelChapterItem> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.patch<NovelChapterItem>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function deleteNovelChapter(
  projectId: string,
  chapterId: string,
): Promise<void> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  // The backend responds with 204 No Content; revision history is preserved.
  await axios.delete(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}`,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
}

export async function reorderNovelChapters(
  projectId: string,
  payload: NovelChapterReorderPayload,
): Promise<NovelReorderResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelReorderResult>(
    `${basePath}/api/v1${novelChaptersPath(projectId)}/reorder`,
    payload,
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function retryNovelProjectDocumentSync(
  projectId: string,
): Promise<NovelDocumentSyncRetryResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelDocumentSyncRetryResult>(
    `${basePath}/api/v1${novelProjectPath(projectId)}/document-sync/retry`,
    {},
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}

export async function retryNovelChapterDocumentSync(
  projectId: string,
  chapterId: string,
): Promise<NovelChapterDocumentSyncResult> {
  const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
  const response = await axios.post<NovelChapterDocumentSyncResult>(
    `${basePath}/api/v1${novelChapterPath(projectId, chapterId)}/document-sync/retry`,
    {},
    {
      timeout: REQUEST_TIMEOUT_MS,
    },
  );
  return response.data;
}
