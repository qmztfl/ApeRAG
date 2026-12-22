import { render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  get: vi.fn(),
  listChapters: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    listNovelProjects: mocks.list,
    getNovelProject: mocks.get,
    listNovelChapters: mocks.listChapters,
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

    render(
      await NovelProjectDetailPage({
        params: Promise.resolve({ projectId: 'np-route' }),
      }),
    );

    await waitFor(() =>
      expect(mocks.get).toHaveBeenCalledWith(
        'np-route',
        expect.any(AbortSignal),
      ),
    );
    expect(await screen.findByText('Routed project')).toBeInTheDocument();
  });

  it('exposes translated metadata for both pages', async () => {
    expect((await generateListMetadata()).title).toBe('metadata.title');
    expect((await generateDetailMetadata()).title).toBe(
      'detail.metadata.title',
    );
  });
});
