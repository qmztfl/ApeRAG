import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelChapterItem,
  NovelChapterListResult,
} from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    listNovelChapters: mocks.list,
  };
});

const translations = vi.hoisted(() => ({
  t: (key: string, values?: Record<string, string>) =>
    values ? `${key}:${Object.values(values).join(',')}` : key,
  format: {
    dateTime: (value: Date | string) => new Date(value).toISOString(),
  },
}));

vi.mock('next-intl', () => ({
  useTranslations: () => translations.t,
  useFormatter: () => translations.format,
}));

import { NovelChapterList } from '../novel-chapter-list';

const chapter: NovelChapterItem = {
  id: 'chapter-1',
  project_id: 'project-1',
  volume_id: null,
  chapter_number: 1,
  title: 'Opening',
  summary: 'It begins.',
  status: 'DRAFT',
  current_revision_id: null,
  word_count: 1250,
  sort_order: 1,
  gmt_created: '2026-12-20T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
};

function chapterResult(
  overrides: Partial<NovelChapterListResult> = {},
): NovelChapterListResult {
  return {
    items: [chapter],
    total: 1,
    page: 1,
    page_size: 20,
    total_pages: 1,
    has_next: false,
    has_prev: false,
    ...overrides,
  };
}

describe('NovelChapterList', () => {
  beforeEach(() => {
    mocks.list.mockReset();
  });

  it('shows a loading state while chapters are fetched', () => {
    mocks.list.mockReturnValue(new Promise(() => {}));

    render(<NovelChapterList projectId="project-1" />);

    expect(screen.getByRole('status')).toHaveTextContent('chapters.loading');
  });

  it('requests the first page and renders chapter fields', async () => {
    mocks.list.mockResolvedValue(chapterResult());

    render(<NovelChapterList projectId="project-1" />);

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledWith(
      'project-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
    expect(screen.getByRole('link', { name: 'Opening' })).toHaveAttribute(
      'href',
      '/workspace/novel/projects/project-1/chapters/chapter-1',
    );
    expect(screen.getByText('chapters.title')).toBeInTheDocument();
    expect(screen.getByText('It begins.')).toBeInTheDocument();
    expect(
      screen.getByText(/chapters\.fields\.chapter_number\s*1/),
    ).toBeInTheDocument();
    // One status seen in the filter group, one on the chapter badge.
    expect(screen.getAllByText('status.DRAFT')).toHaveLength(2);
    expect(
      screen.getByText(/chapters\.fields\.word_count: 1250/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/chapters\.fields\.volume: chapters\.volume_none/),
    ).toBeInTheDocument();
    expect(screen.getByText(/2026-12-21/)).toBeInTheDocument();
    expect(screen.getByText('chapters.total:1')).toBeInTheDocument();
  });

  it('shows a friendly empty state', async () => {
    mocks.list.mockResolvedValue(
      chapterResult({ items: [], total: 0, total_pages: 1 }),
    );

    render(<NovelChapterList projectId="project-1" />);

    expect(await screen.findByText('chapters.empty.title')).toBeInTheDocument();
    expect(screen.getByText('chapters.empty.description')).toBeInTheDocument();
  });

  it('shows an error and retries', async () => {
    mocks.list
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValue(chapterResult());

    render(<NovelChapterList projectId="project-1" />);

    expect(await screen.findByText('chapters.error.title')).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapters.error.retry' }),
    );

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledTimes(2);
  });

  it('shows a session expired message on 401', async () => {
    mocks.list.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });

    render(<NovelChapterList projectId="project-1" />);

    expect(
      await screen.findByText('chapters.error.unauthorized'),
    ).toBeInTheDocument();
  });

  it('paginates with the backend has_next / has_prev flags', async () => {
    let resolveSecond!: (value: NovelChapterListResult) => void;
    const second = { ...chapter, id: 'chapter-2', title: 'Climax' };
    mocks.list
      .mockResolvedValueOnce(
        chapterResult({ total: 21, total_pages: 2, has_next: true }),
      )
      .mockReturnValueOnce(
        new Promise<NovelChapterListResult>((resolve) => {
          resolveSecond = resolve;
        }),
      );

    render(<NovelChapterList projectId="project-1" />);
    await screen.findByText('Opening');

    const previous = screen.getByRole('button', {
      name: 'chapters.pagination.previous',
    });
    expect(previous).toBeDisabled();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapters.pagination.next' }),
    );

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'project-1',
        { page: 2, page_size: 20 },
        expect.any(AbortSignal),
      ),
    );
    expect(
      screen.getByRole('button', { name: 'chapters.pagination.next' }),
    ).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('chapters.loading');

    resolveSecond(
      chapterResult({
        items: [second],
        total: 21,
        page: 2,
        page_size: 20,
        total_pages: 2,
        has_prev: true,
      }),
    );

    expect(await screen.findByText('Climax')).toBeInTheDocument();
    expect(
      screen.getByText('chapters.pagination.summary:2,2,21'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'chapters.pagination.previous' }),
    ).toBeEnabled();
  });

  it('filters by chapter status and resets to the first page', async () => {
    mocks.list.mockResolvedValue(chapterResult());

    render(<NovelChapterList projectId="project-1" />);
    await screen.findByText('Opening');

    fireEvent.click(screen.getByRole('button', { name: 'status.ACTIVE' }));

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'project-1',
        { page: 1, page_size: 20, status: 'ACTIVE' },
        expect.any(AbortSignal),
      ),
    );
    expect(
      screen.getByRole('button', { name: 'status.ACTIVE' }),
    ).toHaveAttribute('aria-pressed', 'true');
  });

  it('keeps the current chapters when a later request fails', async () => {
    mocks.list
      .mockResolvedValueOnce(
        chapterResult({ total: 21, total_pages: 2, has_next: true }),
      )
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      });

    render(<NovelChapterList projectId="project-1" />);
    await screen.findByText('Opening');

    fireEvent.click(
      screen.getByRole('button', { name: 'chapters.pagination.next' }),
    );

    expect(await screen.findByText('chapters.error.title')).toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });

  it('renders a create button when the parent provides a handler', async () => {
    mocks.list.mockResolvedValue(chapterResult());
    const onCreate = vi.fn();

    render(<NovelChapterList projectId="project-1" onCreate={onCreate} />);

    fireEvent.click(
      await screen.findByRole('button', { name: 'chapters.create.button' }),
    );

    expect(onCreate).toHaveBeenCalledTimes(1);
  });

  it('refreshes the first unfiltered page when a creation is reported', async () => {
    mocks.list.mockResolvedValue(chapterResult());

    const { rerender } = render(
      <NovelChapterList projectId="project-1" refreshToken={0} />,
    );
    await screen.findByText('Opening');

    fireEvent.click(screen.getByRole('button', { name: 'status.ACTIVE' }));
    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'project-1',
        { page: 1, page_size: 20, status: 'ACTIVE' },
        expect.any(AbortSignal),
      ),
    );

    rerender(<NovelChapterList projectId="project-1" refreshToken={1} />);

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'project-1',
        { page: 1, page_size: 20 },
        expect.any(AbortSignal),
      ),
    );
  });
});
