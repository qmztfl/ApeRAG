import { render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  get: vi.fn(),
  listChapters: vi.fn(),
  getChapter: vi.fn(),
  getChapterContent: vi.fn(),
  listRevisions: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    listNovelProjects: mocks.list,
    getNovelProject: mocks.get,
    listNovelChapters: mocks.listChapters,
    getNovelChapter: mocks.getChapter,
    getNovelChapterContent: mocks.getChapterContent,
    listNovelChapterRevisions: mocks.listRevisions,
  };
});

const translations = vi.hoisted(() => ({
  t: (key: string) => key,
  format: {
    dateTime: (value: Date | string) => new Date(value).toISOString(),
  },
}));

vi.mock('next-intl', () => ({
  useTranslations: () => translations.t,
  useFormatter: () => translations.format,
}));

vi.mock('next-intl/server', () => ({
  getTranslations: async () => translations.t,
}));

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock('@/components/page-container', () => ({
  PageContainer: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
  PageHeader: () => <div />,
  PageContent: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
  PageTitle: ({ children }: { children?: ReactNode }) => <h1>{children}</h1>,
  PageDescription: ({ children }: { children?: ReactNode }) => (
    <p>{children}</p>
  ),
}));

import { NovelProjectProvider } from '@/components/providers/novel-project-provider';
import NovelChapterDetailPage, {
  generateMetadata as generateChapterMetadata,
} from '../[projectId]/chapters/[chapterId]/page';
import NovelProjectDetailPage, {
  generateMetadata as generateDetailMetadata,
} from '../[projectId]/page';
import NovelProjectsPage, {
  generateMetadata as generateListMetadata,
} from '../page';

const project = {
  id: 'np-route',
  title: 'Routed project',
  description: null,
  genre: null,
  status: 'DRAFT',
  collection_id: null,
  gmt_created: '2026-12-20T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
  settings: {},
};

describe('novel project pages', () => {
  beforeEach(() => {
    mocks.list.mockReset();
    mocks.get.mockReset();
    mocks.listChapters.mockReset();
    mocks.listChapters.mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
      total_pages: 1,
      has_next: false,
      has_prev: false,
    });
    mocks.getChapter.mockReset();
    mocks.getChapter.mockResolvedValue({
      id: 'nc-route',
      project_id: 'np-route',
      volume_id: null,
      chapter_number: 1,
      title: 'Routed chapter',
      summary: null,
      status: 'DRAFT',
      current_revision_id: null,
      word_count: 0,
      sort_order: 1,
      gmt_created: '2026-12-20T10:00:00Z',
      gmt_updated: '2026-12-21T10:00:00Z',
    });
    mocks.getChapterContent.mockReset();
    mocks.getChapterContent.mockResolvedValue({
      chapter_id: 'nc-route',
      current_revision_id: null,
      content: null,
    });
    mocks.listRevisions.mockReset();
    mocks.listRevisions.mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
      total_pages: 1,
      has_next: false,
      has_prev: false,
    });
  });

  it('renders the list page and requests the first page', async () => {
    mocks.list.mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
      total_pages: 1,
      has_next: false,
      has_prev: false,
    });

    render(await NovelProjectsPage());

    expect(
      screen.getByRole('heading', { name: 'metadata.title' }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(mocks.list).toHaveBeenCalledWith(
        { page: 1, page_size: 20 },
        expect.any(AbortSignal),
      ),
    );
  });

  it('loads the detail page from the route project id', async () => {
    mocks.get.mockResolvedValue(project);

    const content = await NovelProjectDetailPage();
    render(
      <NovelProjectProvider projectId="np-route">
        {content}
      </NovelProjectProvider>,
    );

    await waitFor(() =>
      expect(mocks.get).toHaveBeenCalledWith(
        'np-route',
        expect.any(AbortSignal),
      ),
    );
    expect(await screen.findByText('Routed project')).toBeInTheDocument();
  });

  it('loads the chapter detail page from the route ids', async () => {
    render(
      await NovelChapterDetailPage({
        params: Promise.resolve({
          projectId: 'np-route',
          chapterId: 'nc-route',
        }),
      }),
    );

    await waitFor(() =>
      expect(mocks.getChapter).toHaveBeenCalledWith(
        'np-route',
        'nc-route',
        expect.any(AbortSignal),
      ),
    );
    expect(await screen.findByText('Routed chapter')).toBeInTheDocument();
  });

  it('exposes translated metadata for both pages', async () => {
    expect((await generateListMetadata()).title).toBe('metadata.title');
    expect((await generateDetailMetadata()).title).toBe(
      'detail.metadata.title',
    );
    expect((await generateChapterMetadata()).title).toBe(
      'chapter_detail.metadata.title',
    );
  });
});
