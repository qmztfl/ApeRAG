import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelRevisionItem,
  NovelRevisionListResult,
} from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    listNovelChapterRevisions: mocks.list,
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

import { NovelChapterRevisions } from '../novel-chapter-revisions';

function revision(
  overrides: Partial<NovelRevisionItem> = {},
): NovelRevisionItem {
  return {
    id: 'cr-2',
    chapter_id: 'chapter-1',
    revision_number: 2,
    content_hash: 'hash',
    content_format: 'markdown',
    word_count: 128,
    change_summary: 'Tightened prose',
    source_type: 'MANUAL',
    created_by: 'user-1',
    gmt_created: '2026-12-22T10:00:00Z',
    ...overrides,
  };
}

function listResult(
  overrides: Partial<NovelRevisionListResult> = {},
): NovelRevisionListResult {
  return {
    items: [
      revision(),
      revision({
        id: 'cr-1',
        revision_number: 1,
        change_summary: 'Initial draft',
        word_count: 64,
        created_by: null,
        source_type: 'IMPORT',
        gmt_created: '2026-12-20T10:00:00Z',
      }),
    ],
    total: 2,
    page: 1,
    page_size: 20,
    total_pages: 1,
    has_next: false,
    has_prev: false,
    ...overrides,
  };
}

describe('NovelChapterRevisions', () => {
  beforeEach(() => {
    mocks.list.mockReset();
  });

  it('shows a loading state while the history is fetched', () => {
    mocks.list.mockReturnValue(new Promise(() => {}));

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    expect(screen.getByRole('status')).toHaveTextContent(
      'chapter_revisions.loading',
    );
  });

  it('renders revisions newest first with their metadata', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    expect(
      await screen.findByText('chapter_revisions.revision:2'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.revision:1'),
    ).toBeInTheDocument();
    expect(screen.getByText('Tightened prose')).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.source.MANUAL'),
    ).toBeInTheDocument();
    expect(screen.getByText('128')).toBeInTheDocument();
    expect(screen.getByText('2026-12-22T10:00:00.000Z')).toBeInTheDocument();
    expect(screen.getByText('user-1')).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
  });

  it('marks only the current revision', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-1"
      />,
    );

    await screen.findByText('chapter_revisions.revision:2');
    expect(screen.getAllByText('chapter_revisions.current')).toHaveLength(1);

    const currentRow = screen
      .getByText('chapter_revisions.current')
      .closest('li');
    expect(currentRow).toHaveTextContent('chapter_revisions.revision:1');
  });

  it('shows no current badge without a current revision', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId={null}
      />,
    );

    await screen.findByText('chapter_revisions.revision:2');
    expect(
      screen.queryByText('chapter_revisions.current'),
    ).not.toBeInTheDocument();
  });

  it('falls back to an unknown source label and a summary placeholder', async () => {
    mocks.list.mockResolvedValue(
      listResult({
        items: [
          revision({ source_type: 'SOMETHING_ELSE', change_summary: null }),
        ],
        total: 1,
      }),
    );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    expect(
      await screen.findByText('chapter_revisions.source.unknown'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.no_summary'),
    ).toBeInTheDocument();
  });

  it('shows an empty state when the chapter has no history', async () => {
    mocks.list.mockResolvedValue(
      listResult({ items: [], total: 0, total_pages: 1 }),
    );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId={null}
      />,
    );

    expect(
      await screen.findByText('chapter_revisions.empty'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', {
        name: 'chapter_revisions.pagination.next',
      }),
    ).not.toBeInTheDocument();
  });

  it('paginates forwards and backwards with the backend flags', async () => {
    mocks.list
      .mockResolvedValueOnce(
        listResult({ total: 21, total_pages: 2, has_next: true }),
      )
      .mockResolvedValue(
        listResult({
          page: 2,
          total: 21,
          total_pages: 2,
          has_next: false,
          has_prev: true,
        }),
      );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    await screen.findByText('chapter_revisions.revision:2');
    expect(
      screen.getByRole('button', {
        name: 'chapter_revisions.pagination.previous',
      }),
    ).toBeDisabled();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_revisions.pagination.next' }),
    );

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'project-1',
        'chapter-1',
        { page: 2, page_size: 20 },
        expect.any(AbortSignal),
      ),
    );
    expect(
      await screen.findByText('chapter_revisions.pagination.summary:2,2,21'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', {
        name: 'chapter_revisions.pagination.previous',
      }),
    ).toBeEnabled();
    expect(
      screen.getByRole('button', { name: 'chapter_revisions.pagination.next' }),
    ).toBeDisabled();
  });

  it('shows an error and retries', async () => {
    mocks.list
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    expect(
      await screen.findByText('chapter_revisions.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_revisions.error.retry' }),
    );

    expect(
      await screen.findByText('chapter_revisions.revision:2'),
    ).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledTimes(2);
  });

  it('shows a session expired message on 401', async () => {
    mocks.list.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    expect(
      await screen.findByText('chapter_revisions.error.unauthorized'),
    ).toBeInTheDocument();
  });
});
