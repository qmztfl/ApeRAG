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

const REQUEST_TIMEOUT_MS = 15000;

export const NOVEL_PROJECTS_PAGE_SIZE = 20;

export function novelProjectsPath(): string {
  return '/novel/projects';
}

export function novelProjectPath(projectId: string): string {
  return `/novel/projects/${encodeURIComponent(projectId)}`;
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
