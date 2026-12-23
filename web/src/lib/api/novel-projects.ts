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
}

export interface NovelProjectUpdatePayload {
  title?: string;
  description?: string | null;
  genre?: string | null;
  settings?: Record<string, unknown> | null;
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
  document_sync_status: string | null;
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
