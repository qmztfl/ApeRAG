import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelRevisionDiff,
  NovelRevisionItem,
  NovelRevisionListResult,
} from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  getContent: vi.fn(),
  getDiff: vi.fn(),
  restore: vi.fn(),
  success: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    listNovelChapterRevisions: mocks.list,
    getNovelChapterRevisionContent: mocks.getContent,
    getNovelChapterRevisionDiff: mocks.getDiff,
    restoreNovelChapterRevision: mocks.restore,
  };
});

vi.mock('sonner', () => ({
  toast: { success: mocks.success, error: vi.fn() },
}));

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

function diffResult(
  overrides: Partial<NovelRevisionDiff> = {},
): NovelRevisionDiff {
  return {
    old_label: 'revision:2',
    new_label: 'revision:1',
    unified_diff: '',
    added_lines: 0,
    removed_lines: 0,
    changed: false,
    hunks: [],
    ...overrides,
  };
}

describe('NovelChapterRevisions', () => {
  beforeEach(() => {
    mocks.list.mockReset();
    mocks.getContent.mockReset();
    mocks.getDiff.mockReset();
    mocks.restore.mockReset();
    mocks.success.mockReset();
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

  it('opens the historical body of the selected revision', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-1',
      revision_number: 1,
      content: '# Old scene\n\nOld body',
      content_format: 'markdown',
      word_count: 4,
      content_hash: 'hash',
      gmt_created: '2026-12-20T10:00:00Z',
    });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');

    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[1],
    );

    expect(
      await screen.findByRole('heading', { name: 'Old scene' }),
    ).toBeInTheDocument();
    expect(screen.getByText('Old body')).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.viewer.title:1'),
    ).toBeInTheDocument();
    expect(mocks.getContent).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      'cr-1',
      expect.any(AbortSignal),
    );
  });

  it('shows a viewer loading state', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent.mockReturnValue(new Promise(() => {}));

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');

    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );

    expect(screen.getByRole('status')).toHaveTextContent(
      'chapter_revisions.viewer.loading',
    );
  });

  it('shows a viewer error for the selected revision and retries only it', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        revision_id: 'cr-2',
        revision_number: 2,
        content: 'Recovered body',
        content_format: 'markdown',
        word_count: 2,
        content_hash: 'hash',
        gmt_created: '2026-12-22T10:00:00Z',
      });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );

    expect(
      await screen.findByText('chapter_revisions.viewer.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.viewer.error.retry',
      }),
    );

    expect(await screen.findByText('Recovered body')).toBeInTheDocument();
    expect(mocks.getContent).toHaveBeenCalledTimes(2);
    expect(mocks.getContent).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      expect.any(AbortSignal),
    );
  });

  it('shows an empty state for a blank historical body', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-2',
      revision_number: 2,
      content: '   ',
      content_format: 'markdown',
      word_count: 0,
      content_hash: 'hash',
      gmt_created: '2026-12-22T10:00:00Z',
    });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );

    expect(
      await screen.findByText('chapter_revisions.viewer.empty'),
    ).toBeInTheDocument();
  });

  it('reports a missing revision body without pretending it is empty', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent.mockRejectedValue({
      response: {
        status: 404,
        data: { error_code: 'NOVEL_REVISION_NOT_FOUND' },
      },
    });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );

    expect(
      await screen.findByText('chapter_revisions.viewer.error.not_found'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.viewer.empty'),
    ).not.toBeInTheDocument();
  });

  it('closes the viewer with the toggle', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-2',
      revision_number: 2,
      content: 'Body',
      content_format: 'markdown',
      word_count: 1,
      content_hash: 'hash',
      gmt_created: '2026-12-22T10:00:00Z',
    });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );
    await screen.findByText('Body');

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_revisions.hide' }),
    );

    expect(screen.queryByText('Body')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.viewer.title:2'),
    ).not.toBeInTheDocument();
  });

  it('switches to the body of the newly selected revision', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        revision_id: 'cr-2',
        revision_number: 2,
        content: 'Newest body',
        content_format: 'markdown',
        word_count: 2,
        content_hash: 'hash',
        gmt_created: '2026-12-22T10:00:00Z',
      })
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        revision_id: 'cr-1',
        revision_number: 1,
        content: 'Older body',
        content_format: 'markdown',
        word_count: 2,
        content_hash: 'hash',
        gmt_created: '2026-12-20T10:00:00Z',
      });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );
    expect(await screen.findByText('Newest body')).toBeInTheDocument();

    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );

    expect(await screen.findByText('Older body')).toBeInTheDocument();
    expect(screen.queryByText('Newest body')).not.toBeInTheDocument();
    expect(mocks.getContent).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      'cr-1',
      expect.any(AbortSignal),
    );
  });

  it('ignores a late response from a previously selected revision', async () => {
    mocks.list.mockResolvedValue(listResult());
    let resolveFirst: (value: unknown) => void = () => {};
    const firstRequest = new Promise((resolve) => {
      resolveFirst = resolve;
    });
    mocks.getContent.mockReturnValueOnce(firstRequest).mockResolvedValueOnce({
      chapter_id: 'chapter-1',
      revision_id: 'cr-1',
      revision_number: 1,
      content: 'Older body',
      content_format: 'markdown',
      word_count: 2,
      content_hash: 'hash',
      gmt_created: '2026-12-20T10:00:00Z',
    });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );
    expect(await screen.findByText('Older body')).toBeInTheDocument();

    await act(async () => {
      resolveFirst({
        chapter_id: 'chapter-1',
        revision_id: 'cr-2',
        revision_number: 2,
        content: 'Stale newest body',
        content_format: 'markdown',
        word_count: 2,
        content_hash: 'hash',
        gmt_created: '2026-12-22T10:00:00Z',
      });
    });

    expect(screen.queryByText('Stale newest body')).not.toBeInTheDocument();
    expect(screen.getByText('Older body')).toBeInTheDocument();
  });

  it('clears the viewer when the chapter changes', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-2',
      revision_number: 2,
      content: 'Chapter one body',
      content_format: 'markdown',
      word_count: 3,
      content_hash: 'hash',
      gmt_created: '2026-12-22T10:00:00Z',
    });

    const { rerender } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getAllByRole('button', { name: 'chapter_revisions.view' })[0],
    );
    expect(await screen.findByText('Chapter one body')).toBeInTheDocument();

    mocks.list.mockResolvedValue(
      listResult({ items: [], total: 0, total_pages: 1 }),
    );
    rerender(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-2"
        currentRevisionId={null}
      />,
    );

    await waitFor(() =>
      expect(screen.queryByText('Chapter one body')).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByText('chapter_revisions.empty'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.viewer.title:2'),
    ).not.toBeInTheDocument();
  });

  it('enters comparison mode and shows the selection hint', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );

    expect(
      screen.getByText('chapter_revisions.compare.title'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.hint'),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      }),
    ).toHaveLength(2);
    expect(mocks.getDiff).not.toHaveBeenCalled();
    expect(mocks.getContent).not.toHaveBeenCalled();
  });

  it('requests the diff only once both revisions are selected', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(
      screen.getByText('chapter_revisions.compare.hint'),
    ).toBeInTheDocument();
    expect(mocks.getDiff).not.toHaveBeenCalled();

    mocks.getDiff.mockResolvedValue(diffResult());
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    await waitFor(() =>
      expect(mocks.getDiff).toHaveBeenCalledWith(
        'project-1',
        'chapter-1',
        'cr-2',
        'cr-1',
        expect.any(AbortSignal),
      ),
    );
  });

  it('compares two revisions and renders added and removed lines', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        removed_lines: 1,
        unified_diff: '@@ -1,2 +1,2 @@\n same\n-old line\n+new line',
        hunks: [
          {
            header: '@@ -1,2 +1,2 @@',
            lines: [' same', '-old line', '+new line'],
          },
        ],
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
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(await screen.findByText('old line')).toBeInTheDocument();
    expect(screen.getByText('new line')).toBeInTheDocument();
    expect(screen.getByText('@@ -1,2 +1,2 @@')).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.legend.removed'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.legend.added'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.stats:1,1'),
    ).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      'cr-1',
      expect.any(AbortSignal),
    );
    // The comparison no longer downloads both full bodies.
    expect(mocks.getContent).not.toHaveBeenCalled();
  });

  it('cannot compare a revision with itself', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_revisions.compare.left' }),
    );

    expect(
      screen.getByText('chapter_revisions.compare.hint'),
    ).toBeInTheDocument();
    expect(mocks.getDiff).not.toHaveBeenCalled();
  });

  it('reports identical bodies instead of a diff', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(diffResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(
      await screen.findByText('chapter_revisions.compare.identical'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.legend.added'),
    ).not.toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      'cr-1',
      expect.any(AbortSignal),
    );
  });

  it('renders an empty diff without breaking the comparison panel', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({ changed: true, added_lines: 0, removed_lines: 0 }),
    );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(
      await screen.findByText('chapter_revisions.compare.empty'),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText('chapter_revisions.revision:2').length,
    ).toBeGreaterThan(1);
  });

  it('shows a comparison error and retries the same pair', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValue(diffResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(
      await screen.findByText('chapter_revisions.compare.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.error.retry',
      }),
    );

    expect(
      await screen.findByText('chapter_revisions.compare.identical'),
    ).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(2);
    expect(mocks.getDiff).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      'cr-1',
      expect.any(AbortSignal),
    );
  });

  it('maps unauthorized and missing diff revisions to clear messages', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockRejectedValueOnce({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });

    const { unmount } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    expect(
      await screen.findByText('chapter_revisions.compare.error.unauthorized'),
    ).toBeInTheDocument();
    unmount();

    mocks.getDiff.mockRejectedValueOnce({
      response: {
        status: 404,
        data: { error_code: 'NOVEL_REVISION_NOT_FOUND' },
      },
    });
    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    expect(
      await screen.findByText('chapter_revisions.compare.error.not_found'),
    ).toBeInTheDocument();
  });

  it('ignores a stale comparison pair after the selection changes', async () => {
    mocks.list.mockResolvedValue(
      listResult({
        items: [
          revision(),
          revision({ id: 'cr-1', revision_number: 1 }),
          revision({ id: 'cr-0', revision_number: 0 }),
        ],
        total: 3,
      }),
    );
    let resolveStale: (value: NovelRevisionDiff) => void = () => {};
    const stalePair = new Promise<NovelRevisionDiff>((resolve) => {
      resolveStale = resolve;
    });
    mocks.getDiff.mockReturnValueOnce(stalePair).mockResolvedValueOnce(
      diffResult({
        changed: true,
        added_lines: 1,
        hunks: [
          {
            header: '@@ -1 +1 @@',
            lines: ['-previous line', '+fresh line'],
          },
        ],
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
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    // Replace the right side while the first pair is still loading.
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(await screen.findByText('fresh line')).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      'cr-0',
      expect.any(AbortSignal),
    );

    await act(async () => {
      resolveStale(
        diffResult({
          changed: true,
          removed_lines: 1,
          hunks: [
            {
              header: '@@ -1 +1 @@',
              lines: ['-stale line', '+other line'],
            },
          ],
        }),
      );
    });

    expect(screen.queryByText('stale line')).not.toBeInTheDocument();
    expect(screen.getByText('fresh line')).toBeInTheDocument();
  });

  it('clears the selection and notifies when the page changes', async () => {
    mocks.list
      .mockResolvedValueOnce(
        listResult({ total: 21, total_pages: 2, has_next: true }),
      )
      .mockResolvedValue(
        listResult({
          page: 2,
          total: 21,
          total_pages: 2,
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
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.pagination.next',
      }),
    );

    expect(
      await screen.findByText('chapter_revisions.compare.reset'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'chapter_revisions.compare.left' }),
    ).not.toBeInTheDocument();
    expect(mocks.getDiff).not.toHaveBeenCalled();
    expect(mocks.list).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      { page: 2, page_size: 20 },
      expect.any(AbortSignal),
    );
  });

  it('exits comparison mode and clears the selection', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        hunks: [{ header: '@@ -1 +1 @@', lines: ['-old body', '+new body'] }],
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
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    expect(await screen.findByText('new body')).toBeInTheDocument();

    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.exit',
      })[0],
    );

    expect(
      screen.queryByText('chapter_revisions.compare.title'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('new body')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'chapter_revisions.compare.left' }),
    ).not.toBeInTheDocument();
  });

  it('leaves comparison mode when the chapter changes', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        hunks: [
          {
            header: '@@ -1 +1 @@',
            lines: ['-chapter one body', '+chapter one edit'],
          },
        ],
      }),
    );

    const { rerender } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.compare.button',
      }),
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );
    expect(await screen.findByText('chapter one edit')).toBeInTheDocument();

    rerender(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-2"
        currentRevisionId={null}
      />,
    );

    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.compare.title'),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByText('chapter one edit')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.hint'),
    ).not.toBeInTheDocument();
  });

  it('offers restore only for non-current revisions', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    await screen.findByText('chapter_revisions.revision:2');
    expect(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    ).toHaveLength(1);

    const row = screen
      .getByRole('button', { name: 'chapter_revisions.restore.button' })
      .closest('li');
    expect(row).toHaveTextContent('chapter_revisions.revision:1');
  });

  it('opens a confirmation dialog without calling the API', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );

    expect(
      screen.getByText('chapter_revisions.restore.title:1'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.restore.description:1'),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText('2026-12-20T10:00:00.000Z').length,
    ).toBeGreaterThan(0);
    expect(mocks.restore).not.toHaveBeenCalled();
  });

  it('cancelling the confirmation keeps everything untouched', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.cancel',
      }),
    );

    expect(mocks.restore).not.toHaveBeenCalled();
    expect(
      screen.queryByText('chapter_revisions.restore.title:1'),
    ).not.toBeInTheDocument();
  });

  it('restores the selected revision and notifies the parent', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.restore.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-3',
      revision_number: 3,
      current_revision_id: 'cr-3',
      word_count: 2,
      content_hash: 'hash',
      created_by: 'user-1',
      gmt_created: '2026-12-23T10:00:00Z',
      document_sync_status: null,
    });
    const onRestored = vi.fn();

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
        onRestored={onRestored}
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.confirm',
      }),
    );

    await waitFor(() =>
      expect(mocks.restore).toHaveBeenCalledWith(
        'project-1',
        'chapter-1',
        'cr-1',
      ),
    );
    await waitFor(() => expect(onRestored).toHaveBeenCalledTimes(1));
    expect(mocks.success).toHaveBeenCalledWith(
      'chapter_revisions.restore.success',
    );
    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.restore.title:1'),
      ).not.toBeInTheDocument(),
    );
  });

  it('disables the confirmation while the restore is running', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.restore.mockReturnValue(new Promise(() => {}));

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.confirm',
      }),
    );

    const pending = await screen.findByRole('button', {
      name: 'chapter_revisions.restore.restoring',
    });
    expect(pending).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'chapter_revisions.restore.cancel' }),
    ).toBeDisabled();

    fireEvent.click(pending);
    fireEvent.click(pending);
    expect(mocks.restore).toHaveBeenCalledTimes(1);
  });

  it('explains a concurrent modification without retrying automatically', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.restore.mockRejectedValue({
      response: {
        status: 409,
        data: { error_code: 'NOVEL_CONCURRENT_MODIFICATION' },
      },
    });
    const onRestored = vi.fn();

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
        onRestored={onRestored}
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.confirm',
      }),
    );

    expect(
      await screen.findByText('chapter_revisions.restore.error.conflict'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.restore.title:1'),
    ).toBeInTheDocument();
    expect(onRestored).not.toHaveBeenCalled();
    expect(mocks.restore).toHaveBeenCalledTimes(1);
  });

  it('maps unauthorized and missing revisions to clear messages', async () => {
    mocks.list.mockResolvedValue(listResult());

    const { unmount } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    mocks.restore.mockRejectedValueOnce({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.confirm',
      }),
    );
    expect(
      await screen.findByText('chapter_revisions.restore.error.unauthorized'),
    ).toBeInTheDocument();
    unmount();

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    mocks.restore.mockRejectedValueOnce({
      response: {
        status: 404,
        data: { error_code: 'NOVEL_REVISION_NOT_FOUND' },
      },
    });
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.confirm',
      }),
    );
    expect(
      await screen.findByText('chapter_revisions.restore.error.not_found'),
    ).toBeInTheDocument();
  });

  it('closes an open restore dialog when the chapter changes', async () => {
    mocks.list.mockResolvedValue(listResult());

    const { rerender } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await screen.findByText('chapter_revisions.revision:2');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    );

    rerender(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-2"
        currentRevisionId={null}
      />,
    );

    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.restore.title:1'),
      ).not.toBeInTheDocument(),
    );
  });
});
