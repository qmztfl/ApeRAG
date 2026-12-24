import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelChapterRevisionResult,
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

/** Enter comparison mode and select the two listed revisions (cr-2, cr-1). */
async function selectBothRevisionsForCompare() {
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
}

function hunkBlock(header: string): HTMLElement {
  return screen.getByText(header).parentElement as HTMLElement;
}

function restoreResult(
  overrides: Partial<NovelChapterRevisionResult> = {},
): NovelChapterRevisionResult {
  return {
    chapter_id: 'chapter-1',
    revision_id: 'cr-3',
    revision_number: 3,
    current_revision_id: 'cr-3',
    word_count: 2,
    content_hash: 'hash',
    created_by: 'user-1',
    gmt_created: '2026-12-23T10:00:00Z',
    document_sync_status: null,
    document_sync_error: null,
    ...overrides,
  };
}

/** Open the restore dialog for the first restorable revision and confirm it. */
async function confirmRestore() {
  await screen.findByText('chapter_revisions.revision:2');
  fireEvent.click(
    screen.getAllByRole('button', {
      name: 'chapter_revisions.restore.button',
    })[0],
  );
  fireEvent.click(
    screen.getByRole('button', {
      name: 'chapter_revisions.restore.confirm',
    }),
  );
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
      diffResult({
        changed: true,
        added_lines: 0,
        removed_lines: 0,
        unified_diff: '',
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

    expect(
      await screen.findByText('chapter_revisions.compare.empty'),
    ).toBeInTheDocument();
    // ``changed=true`` with no hunks must not be shown as identical or as a
    // diff with rows/legend.
    expect(
      screen.queryByText('chapter_revisions.compare.identical'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.legend.added'),
    ).not.toBeInTheDocument();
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

  it('renders multiple hunks in API order with their own headers and lines', async () => {
    mocks.list.mockResolvedValue(listResult());
    const headers = ['@@ -1,2 +1,2 @@', '@@ -8,2 +8,3 @@'];
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 2,
        removed_lines: 1,
        hunks: [
          {
            header: headers[0],
            lines: [' first context', '-first old', '+first new'],
          },
          {
            header: headers[1],
            lines: ['-second old', '+second new', '+second extra'],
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
    await selectBothRevisionsForCompare();

    expect(await screen.findByText('first old')).toBeInTheDocument();
    expect(
      screen.getAllByText(/^@@ /).map((element) => element.textContent),
    ).toEqual(headers);

    const firstBlock = hunkBlock(headers[0]);
    // Context lines appear on both sides of the same row.
    expect(within(firstBlock).getAllByText('first context')).toHaveLength(2);
    expect(within(firstBlock).getByText('first old')).toBeInTheDocument();
    expect(
      within(firstBlock).queryByText('second old'),
    ).not.toBeInTheDocument();

    const secondBlock = hunkBlock(headers[1]);
    expect(within(secondBlock).getByText('second old')).toBeInTheDocument();
    expect(
      within(secondBlock).queryByText('first old'),
    ).not.toBeInTheDocument();
  });

  it('renders context, changed, added and removed rows of one hunk in order', async () => {
    mocks.list.mockResolvedValue(listResult());
    const header = '@@ -1,3 +1,3 @@';
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 2,
        removed_lines: 2,
        hunks: [
          {
            header,
            lines: [
              ' ctx',
              '-old',
              '+new',
              '+added only',
              '-removed only',
              ' tail',
            ],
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
    await selectBothRevisionsForCompare();
    await screen.findByText(header);

    const block = hunkBlock(header);
    expect(await within(block).findByText('old')).toBeInTheDocument();
    // Context lines are rendered on both sides.
    expect(within(block).getAllByText('ctx')).toHaveLength(2);
    expect(within(block).getAllByText('tail')).toHaveLength(2);
    expect(within(block).getByText('new')).toBeInTheDocument();
    expect(within(block).getByText('added only')).toBeInTheDocument();
    expect(within(block).getByText('removed only')).toBeInTheDocument();

    const ordered = ['ctx', 'old', 'new', 'added only', 'removed only', 'tail'];
    const nodes = ordered.map((text) => within(block).getAllByText(text)[0]);
    for (let index = 1; index < nodes.length; index += 1) {
      expect(
        nodes[index - 1].compareDocumentPosition(nodes[index]) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
  });

  it('keeps additions-only, removals-only and mixed hunks separate', async () => {
    mocks.list.mockResolvedValue(listResult());
    const addHeader = '@@ -1,0 +1,2 @@';
    const removeHeader = '@@ -5,2 +5,0 @@';
    const mixedHeader = '@@ -9 +9 @@';
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 3,
        removed_lines: 3,
        hunks: [
          { header: addHeader, lines: ['+add one', '+add two'] },
          { header: removeHeader, lines: ['-del one', '-del two'] },
          { header: mixedHeader, lines: ['-mix old', '+mix new'] },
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
    await selectBothRevisionsForCompare();
    await screen.findByText(addHeader);

    const addBlock = hunkBlock(addHeader);
    const removeBlock = hunkBlock(removeHeader);
    const mixedBlock = hunkBlock(mixedHeader);

    expect(await within(addBlock).findByText('add one')).toBeInTheDocument();
    expect(within(addBlock).getByText('add two')).toBeInTheDocument();
    expect(within(addBlock).queryByText('del one')).not.toBeInTheDocument();

    expect(within(removeBlock).getByText('del one')).toBeInTheDocument();
    expect(within(removeBlock).getByText('del two')).toBeInTheDocument();
    expect(within(removeBlock).queryByText('add one')).not.toBeInTheDocument();

    expect(within(mixedBlock).getByText('mix old')).toBeInTheDocument();
    expect(within(mixedBlock).getByText('mix new')).toBeInTheDocument();
  });

  it('skips an empty hunk without breaking the surrounding hunks', async () => {
    mocks.list.mockResolvedValue(listResult());
    const firstHeader = '@@ -1 +1 @@';
    const emptyHeader = '@@ -4,0 +4,0 @@';
    const lastHeader = '@@ -10 +11 @@';
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 2,
        removed_lines: 1,
        hunks: [
          { header: firstHeader, lines: ['-first old', '+first new'] },
          { header: emptyHeader, lines: [] },
          { header: lastHeader, lines: ['-last old', '+last new'] },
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
    await selectBothRevisionsForCompare();

    expect(await screen.findByText('first new')).toBeInTheDocument();
    expect(screen.getByText('last new')).toBeInTheDocument();
    expect(screen.queryByText(emptyHeader)).not.toBeInTheDocument();
    expect(
      screen.getAllByText(/^@@ /).map((element) => element.textContent),
    ).toEqual([firstHeader, lastHeader]);
  });

  it('never renders the end-of-file marker as body content', async () => {
    mocks.list.mockResolvedValue(listResult());
    const header = '@@ -1 +1 @@';
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        removed_lines: 1,
        hunks: [
          {
            header,
            lines: [
              '-old ending',
              '+new ending',
              '\\ No newline at end of file',
            ],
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
    await selectBothRevisionsForCompare();
    await screen.findByText(header);

    const block = hunkBlock(header);
    expect(await within(block).findByText('old ending')).toBeInTheDocument();
    expect(within(block).getByText('new ending')).toBeInTheDocument();
    expect(
      within(block).queryByText(/No newline at end of file/),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/^\\ No newline/)).not.toBeInTheDocument();
  });

  it('renders Chinese, punctuation, emoji, markdown and empty lines intact', async () => {
    mocks.list.mockResolvedValue(listResult());
    const header = '@@ -1,2 +1,2 @@';
    const specialLine = '**加粗** 🚀 “引号” `code` <tag> & #';
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        removed_lines: 1,
        hunks: [
          {
            header,
            lines: [' 第一章 雪夜', '-旧句。', '+', ` ${specialLine}`],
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
    await selectBothRevisionsForCompare();
    await screen.findByText(header);

    const block = hunkBlock(header);
    expect(await within(block).findByText('旧句。')).toBeInTheDocument();
    // The special-character context line is shown on both sides, intact.
    expect(within(block).getAllByText(specialLine)).toHaveLength(2);
    expect(within(block).getAllByText('第一章 雪夜')).toHaveLength(2);
    // An empty added line adds no visible prefix/content.
    expect(within(block).queryByText('+')).not.toBeInTheDocument();
    expect(within(block).queryByText('-')).not.toBeInTheDocument();
  });

  it('shows backend added/removed line counts instead of recomputed rows', async () => {
    mocks.list.mockResolvedValue(listResult());
    const header = '@@ -1 +1 @@';
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        // Deliberately different from the single paired row below.
        added_lines: 9,
        removed_lines: 4,
        hunks: [{ header, lines: ['-a', '+b'] }],
      }),
    );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await selectBothRevisionsForCompare();

    expect(
      await screen.findByText('chapter_revisions.compare.stats:9,4'),
    ).toBeInTheDocument();
  });

  it('requests the diff once for a multi-hunk comparison and no bodies', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 2,
        removed_lines: 1,
        hunks: [
          { header: '@@ -1 +1 @@', lines: ['-first old', '+first new'] },
          { header: '@@ -7 +7 @@', lines: ['-second old', '+second new'] },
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

    // One selected revision is not enough to start a comparison request.
    expect(mocks.getDiff).not.toHaveBeenCalled();

    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(await screen.findByText('first new')).toBeInTheDocument();
    expect(screen.getByText('second new')).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(1);
    expect(mocks.getDiff).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      'cr-1',
      expect.any(AbortSignal),
    );
    expect(mocks.getContent).not.toHaveBeenCalled();
  });

  it('renders every valid hunk header exactly once and no file markers', async () => {
    mocks.list.mockResolvedValue(listResult());
    const headers = ['@@ -1 +1 @@', '@@ -6 +6 @@', '@@ -12 +12 @@'];
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 3,
        removed_lines: 3,
        unified_diff: [
          '--- revision:2',
          '+++ revision:1',
          headers[0],
          '-one old',
          '+one new',
          headers[1],
          '-two old',
          '+two new',
          headers[2],
          '-three old',
          '+three new',
        ].join('\n'),
        hunks: [
          { header: headers[0], lines: ['-one old', '+one new'] },
          { header: headers[1], lines: ['-two old', '+two new'] },
          { header: headers[2], lines: ['-three old', '+three new'] },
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
    await selectBothRevisionsForCompare();

    expect(await screen.findByText('one new')).toBeInTheDocument();
    for (const header of headers) {
      expect(screen.getAllByText(header)).toHaveLength(1);
    }
    expect(screen.queryByText(/^--- revision:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/^\+\+\+ revision:/)).not.toBeInTheDocument();
    expect(
      screen.getAllByText(/^@@ /).map((element) => element.textContent),
    ).toEqual(headers);
  });

  it('styles removed, added and context cells distinctly', async () => {
    mocks.list.mockResolvedValue(listResult());
    const header = '@@ -1,2 +1,2 @@';
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 2,
        removed_lines: 1,
        hunks: [
          {
            header,
            lines: ['-removed text', '+paired new', '+added text', ' note'],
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
    await selectBothRevisionsForCompare();
    await screen.findByText(header);

    const block = hunkBlock(header);
    expect(await within(block).findByText('removed text')).toBeInTheDocument();
    expect(within(block).getByText('removed text').className).toContain(
      'bg-red-500/10',
    );
    expect(within(block).getByText('paired new').className).toContain(
      'bg-green-500/10',
    );
    expect(within(block).getByText('added text').className).toContain(
      'bg-green-500/10',
    );

    const contextCells = within(block).getAllByText('note');
    expect(contextCells).toHaveLength(2);
    for (const cell of contextCells) {
      expect(cell.className).not.toContain('bg-red-500/10');
      expect(cell.className).not.toContain('bg-green-500/10');
    }
  });

  it('shows the two compared revision labels in left/right order', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(diffResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await selectBothRevisionsForCompare();

    const leftLabels = await screen.findAllByText(
      'chapter_revisions.revision:2',
    );
    const rightLabels = screen.getAllByText('chapter_revisions.revision:1');
    // One label in the revision list, one in the comparison panel.
    expect(leftLabels).toHaveLength(2);
    expect(rightLabels).toHaveLength(2);
    expect(
      leftLabels[1].compareDocumentPosition(rightLabels[1]) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it('keeps the loading state until the diff resolves', async () => {
    mocks.list.mockResolvedValue(listResult());
    let resolveDiff: (value: NovelRevisionDiff) => void = () => {};
    const pendingDiff = new Promise<NovelRevisionDiff>((resolve) => {
      resolveDiff = resolve;
    });
    mocks.getDiff.mockReturnValue(pendingDiff);

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await selectBothRevisionsForCompare();

    expect(
      await screen.findByText('chapter_revisions.compare.loading'),
    ).toBeInTheDocument();

    await act(async () => {
      resolveDiff(diffResult());
    });

    expect(
      await screen.findByText('chapter_revisions.compare.identical'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.loading'),
    ).not.toBeInTheDocument();
  });

  it('drops the previous diff when the replacement pair fails', async () => {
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
    mocks.getDiff
      .mockResolvedValueOnce(
        diffResult({
          changed: true,
          added_lines: 1,
          hunks: [
            { header: '@@ -1 +1 @@', lines: ['-first old', '+first new'] },
          ],
        }),
      )
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      });

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await selectBothRevisionsForCompare();

    expect(await screen.findByText('first new')).toBeInTheDocument();

    // Replace the right side so the new pair request fails.
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(
      await screen.findByText('chapter_revisions.compare.error.title'),
    ).toBeInTheDocument();
    expect(screen.queryByText('first new')).not.toBeInTheDocument();
    expect(screen.queryByText('first old')).not.toBeInTheDocument();
  });

  it('sends from/to in the order the revisions were selected', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        hunks: [{ header: '@@ -1 +1 @@', lines: ['-left old', '+left new'] }],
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
    // Pick the older revision first so it becomes the "from" side.
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[1],
    );
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(await screen.findByText('left new')).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      'cr-1',
      'cr-2',
      expect.any(AbortSignal),
    );
  });

  it('does not request another diff after the chapter changes', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        hunks: [
          {
            header: '@@ -1 +1 @@',
            lines: ['-chapter one old', '+chapter one new'],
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
    await selectBothRevisionsForCompare();
    expect(await screen.findByText('chapter one new')).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(1);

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
    expect(screen.queryByText('chapter one new')).not.toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(1);
  });

  it('renders an additions-only hunk from an empty old body', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.getDiff.mockResolvedValue(
      diffResult({
        changed: true,
        added_lines: 1,
        removed_lines: 0,
        unified_diff:
          '--- revision:1\n+++ revision:2\n@@ -0,0 +1 @@\n+first line',
        hunks: [{ header: '@@ -0,0 +1 @@', lines: ['+first line'] }],
      }),
    );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await selectBothRevisionsForCompare();

    expect(await screen.findByText('first line')).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.stats:1,0'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.identical'),
    ).not.toBeInTheDocument();
  });

  it('keeps the newer pair result and stats when an older request resolves late', async () => {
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
    const staleDiff = new Promise<NovelRevisionDiff>((resolve) => {
      resolveStale = resolve;
    });
    mocks.getDiff.mockReturnValueOnce(staleDiff).mockResolvedValueOnce(
      diffResult({
        changed: true,
        added_lines: 7,
        removed_lines: 3,
        hunks: [
          { header: '@@ -1 +1 @@', lines: ['-previous line', '+newer only'] },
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
    await selectBothRevisionsForCompare();
    const staleSignal = mocks.getDiff.mock.calls[0][4] as AbortSignal;

    // Replace the right side while the first pair is still pending.
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(await screen.findByText('newer only')).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.stats:7,3'),
    ).toBeInTheDocument();
    expect(staleSignal.aborted).toBe(true);

    await act(async () => {
      resolveStale(
        diffResult({
          changed: true,
          added_lines: 9,
          removed_lines: 9,
          hunks: [
            { header: '@@ -5 +5 @@', lines: ['-stale line', '+stale only'] },
          ],
        }),
      );
    });

    expect(screen.queryByText('stale only')).not.toBeInTheDocument();
    expect(screen.queryByText('stale line')).not.toBeInTheDocument();
    expect(screen.queryByText('@@ -5 +5 @@')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.stats:9,9'),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.stats:7,3'),
    ).toBeInTheDocument();
  });

  it('clears the comparison when the project changes and uses the new project id', async () => {
    mocks.list.mockResolvedValue(listResult());
    let resolveOldProject: (value: NovelRevisionDiff) => void = () => {};
    const oldProjectDiff = new Promise<NovelRevisionDiff>((resolve) => {
      resolveOldProject = resolve;
    });
    mocks.getDiff
      .mockReturnValueOnce(oldProjectDiff)
      .mockResolvedValueOnce(diffResult());

    const { rerender } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await selectBothRevisionsForCompare();
    expect(
      await screen.findByText('chapter_revisions.compare.loading'),
    ).toBeInTheDocument();

    rerender(
      <NovelChapterRevisions
        projectId="project-2"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );

    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.compare.title'),
      ).not.toBeInTheDocument(),
    );
    expect(
      screen.queryByRole('button', {
        name: 'chapter_revisions.compare.left',
      }),
    ).not.toBeInTheDocument();
    // The stale project request never starts another one.
    expect(mocks.getDiff).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveOldProject(
        diffResult({
          changed: true,
          added_lines: 1,
          hunks: [
            {
              header: '@@ -1 +1 @@',
              lines: ['-old project', '+old project diff'],
            },
          ],
        }),
      );
    });

    expect(screen.queryByText('old project diff')).not.toBeInTheDocument();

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
    expect(mocks.getDiff).toHaveBeenLastCalledWith(
      'project-2',
      'chapter-1',
      'cr-2',
      'cr-1',
      expect.any(AbortSignal),
    );
  });

  it('drops a pending chapter diff and requests with the new chapter ids', async () => {
    mocks.list.mockResolvedValue(listResult());
    let resolveChapterOne: (value: NovelRevisionDiff) => void = () => {};
    const chapterOneDiff = new Promise<NovelRevisionDiff>((resolve) => {
      resolveChapterOne = resolve;
    });
    mocks.getDiff.mockReturnValueOnce(chapterOneDiff).mockResolvedValueOnce(
      diffResult({
        changed: true,
        added_lines: 1,
        hunks: [
          {
            header: '@@ -1 +1 @@',
            lines: ['-chapter two old', '+chapter two new'],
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
    await selectBothRevisionsForCompare();
    expect(
      await screen.findByText('chapter_revisions.compare.loading'),
    ).toBeInTheDocument();

    rerender(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-2"
        currentRevisionId="cr-2"
      />,
    );

    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.compare.title'),
      ).not.toBeInTheDocument(),
    );
    expect(mocks.getDiff).toHaveBeenCalledTimes(1);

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

    expect(await screen.findByText('chapter two new')).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-2',
      'cr-2',
      'cr-1',
      expect.any(AbortSignal),
    );

    await act(async () => {
      resolveChapterOne(
        diffResult({
          changed: true,
          added_lines: 1,
          hunks: [
            {
              header: '@@ -7 +7 @@',
              lines: ['-chapter one old', '+chapter one leak'],
            },
          ],
        }),
      );
    });

    expect(screen.queryByText('chapter one leak')).not.toBeInTheDocument();
    expect(screen.getByText('chapter two new')).toBeInTheDocument();
  });

  it('clears a pending comparison and allows a fresh pair afterwards', async () => {
    mocks.list.mockResolvedValue(listResult());
    let resolvePending: (value: NovelRevisionDiff) => void = () => {};
    const pendingDiff = new Promise<NovelRevisionDiff>((resolve) => {
      resolvePending = resolve;
    });
    mocks.getDiff.mockReturnValueOnce(pendingDiff).mockResolvedValueOnce(
      diffResult({
        changed: true,
        added_lines: 1,
        hunks: [{ header: '@@ -1 +1 @@', lines: ['-retry old', '+retry new'] }],
      }),
    );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
      />,
    );
    await selectBothRevisionsForCompare();
    const pendingSignal = mocks.getDiff.mock.calls[0][4] as AbortSignal;
    expect(
      await screen.findByText('chapter_revisions.compare.loading'),
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.clear',
      })[0],
    );

    expect(pendingSignal.aborted).toBe(true);
    expect(
      screen.getByText('chapter_revisions.compare.hint'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.loading'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.error.title'),
    ).not.toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolvePending(
        diffResult({
          changed: true,
          added_lines: 5,
          hunks: [
            { header: '@@ -1 +1 @@', lines: ['-late old', '+late result'] },
          ],
        }),
      );
    });

    expect(screen.queryByText('late result')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.stats:5,0'),
    ).not.toBeInTheDocument();

    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(await screen.findByText('retry new')).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(2);
  });

  it('recovers from a failed pair when a new pair succeeds', async () => {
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
    mocks.getDiff
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValueOnce(
        diffResult({
          changed: true,
          added_lines: 2,
          removed_lines: 0,
          hunks: [
            { header: '@@ -3 +3 @@', lines: ['-broken old', '+recovered new'] },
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
    await selectBothRevisionsForCompare();

    expect(
      await screen.findByText('chapter_revisions.compare.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    // Pick a different revision so a new pair is requested.
    fireEvent.click(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.compare.select',
      })[0],
    );

    expect(await screen.findByText('recovered new')).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.compare.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('boom')).not.toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.compare.stats:2,0'),
    ).toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(2);
    expect(mocks.getDiff).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      'cr-0',
      expect.any(AbortSignal),
    );
  });

  it('cancels and ignores a pending diff when the component unmounts', async () => {
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    mocks.list.mockResolvedValue(listResult());
    let resolvePending: (value: NovelRevisionDiff) => void = () => {};
    const pendingDiff = new Promise<NovelRevisionDiff>((resolve) => {
      resolvePending = resolve;
    });
    mocks.getDiff.mockReturnValue(pendingDiff);

    try {
      const { unmount } = render(
        <NovelChapterRevisions
          projectId="project-1"
          chapterId="chapter-1"
          currentRevisionId="cr-2"
        />,
      );
      await selectBothRevisionsForCompare();
      const pendingSignal = mocks.getDiff.mock.calls[0][4] as AbortSignal;
      expect(
        await screen.findByText('chapter_revisions.compare.loading'),
      ).toBeInTheDocument();

      unmount();

      expect(pendingSignal.aborted).toBe(true);

      await act(async () => {
        resolvePending(
          diffResult({
            changed: true,
            added_lines: 1,
            hunks: [
              {
                header: '@@ -1 +1 @@',
                lines: ['-unmounted old', '+unmounted new'],
              },
            ],
          }),
        );
      });

      expect(consoleError).not.toHaveBeenCalled();
      expect(screen.queryByText('unmounted new')).not.toBeInTheDocument();
    } finally {
      consoleError.mockRestore();
    }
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
        {},
        expect.any(AbortSignal),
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

  it('ignores a pending restore that succeeds after switching chapters', async () => {
    mocks.list.mockResolvedValue(listResult());
    const onRestored = vi.fn();
    let resolveRestore: (value: NovelChapterRevisionResult) => void = () => {};
    mocks.restore.mockReturnValue(
      new Promise<NovelChapterRevisionResult>((resolve) => {
        resolveRestore = resolve;
      }),
    );

    const { rerender } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
        onRestored={onRestored}
      />,
    );
    await confirmRestore();
    await waitFor(() => expect(mocks.restore).toHaveBeenCalledTimes(1));
    const restoreSignal = mocks.restore.mock.calls[0][4] as AbortSignal;

    rerender(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-2"
        currentRevisionId={null}
        onRestored={onRestored}
      />,
    );

    await waitFor(() => expect(restoreSignal.aborted).toBe(true));
    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.restore.title:1'),
      ).not.toBeInTheDocument(),
    );
    const listCalls = mocks.list.mock.calls.length;

    await act(async () => {
      resolveRestore(restoreResult());
    });

    expect(mocks.success).not.toHaveBeenCalled();
    expect(onRestored).not.toHaveBeenCalled();
    expect(
      screen.queryByText('chapter_revisions.restore.title:1'),
    ).not.toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledTimes(listCalls);
    for (const button of screen.getAllByRole('button', {
      name: 'chapter_revisions.restore.button',
    })) {
      expect(button).not.toBeDisabled();
    }
  });

  it('ignores a stale restore after switching projects with the same chapter id', async () => {
    mocks.list.mockResolvedValue(listResult());
    const onRestored = vi.fn();
    let resolveRestore: (value: NovelChapterRevisionResult) => void = () => {};
    mocks.restore.mockReturnValue(
      new Promise<NovelChapterRevisionResult>((resolve) => {
        resolveRestore = resolve;
      }),
    );

    const { rerender } = render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
        onRestored={onRestored}
      />,
    );
    await confirmRestore();
    await waitFor(() => expect(mocks.restore).toHaveBeenCalledTimes(1));
    const restoreSignal = mocks.restore.mock.calls[0][4] as AbortSignal;

    // Same chapterId, different project: the chapter id alone must not decide
    // whether the response is still valid.
    rerender(
      <NovelChapterRevisions
        projectId="project-2"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
        onRestored={onRestored}
      />,
    );

    await waitFor(() => expect(restoreSignal.aborted).toBe(true));
    const listCalls = mocks.list.mock.calls.length;

    await act(async () => {
      resolveRestore(restoreResult());
    });

    expect(mocks.success).not.toHaveBeenCalled();
    expect(onRestored).not.toHaveBeenCalled();
    expect(mocks.list).toHaveBeenCalledTimes(listCalls);
    for (const button of screen.getAllByRole('button', {
      name: 'chapter_revisions.restore.button',
    })) {
      expect(button).not.toBeDisabled();
    }
  });

  it('never surfaces a stale restore error on the next chapter', async () => {
    const cases = [
      {
        status: 500,
        data: { message: 'restore exploded' },
        texts: [
          'restore exploded',
          'chapter_revisions.restore.error.description',
        ],
      },
      {
        status: 409,
        data: { error_code: 'NOVEL_CONCURRENT_MODIFICATION' },
        texts: ['chapter_revisions.restore.error.conflict'],
      },
      {
        status: 401,
        data: { detail: 'Unauthorized' },
        texts: ['chapter_revisions.restore.error.unauthorized'],
      },
      {
        status: 404,
        data: { error_code: 'NOVEL_REVISION_NOT_FOUND' },
        texts: ['chapter_revisions.restore.error.not_found'],
      },
    ];

    for (const testCase of cases) {
      mocks.list.mockResolvedValue(listResult());
      let rejectRestore: (reason?: unknown) => void = () => {};
      mocks.restore.mockReset();
      mocks.restore.mockReturnValue(
        new Promise<NovelChapterRevisionResult>((_resolve, reject) => {
          rejectRestore = reject;
        }),
      );
      const onRestored = vi.fn();

      const { rerender, unmount } = render(
        <NovelChapterRevisions
          projectId="project-1"
          chapterId="chapter-1"
          currentRevisionId="cr-2"
          onRestored={onRestored}
        />,
      );
      await confirmRestore();
      const restoreSignal = mocks.restore.mock.calls[0][4] as AbortSignal;

      rerender(
        <NovelChapterRevisions
          projectId="project-1"
          chapterId="chapter-2"
          currentRevisionId={null}
          onRestored={onRestored}
        />,
      );
      await waitFor(() => expect(restoreSignal.aborted).toBe(true));

      await act(async () => {
        rejectRestore({
          response: { status: testCase.status, data: testCase.data },
        });
      });

      for (const text of testCase.texts) {
        expect(screen.queryByText(text)).not.toBeInTheDocument();
      }
      expect(mocks.success).not.toHaveBeenCalled();
      expect(onRestored).not.toHaveBeenCalled();
      unmount();
    }
  });

  it('cancels a pending restore on unmount and ignores its late outcome', async () => {
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    const onRestored = vi.fn();

    try {
      // Late success.
      let resolveRestore: (
        value: NovelChapterRevisionResult,
      ) => void = () => {};
      mocks.list.mockResolvedValue(listResult());
      mocks.restore.mockReset();
      mocks.restore.mockReturnValue(
        new Promise<NovelChapterRevisionResult>((resolve) => {
          resolveRestore = resolve;
        }),
      );
      const first = render(
        <NovelChapterRevisions
          projectId="project-1"
          chapterId="chapter-1"
          currentRevisionId="cr-2"
          onRestored={onRestored}
        />,
      );
      await confirmRestore();
      const successSignal = mocks.restore.mock.calls[0][4] as AbortSignal;
      first.unmount();
      expect(successSignal.aborted).toBe(true);

      await act(async () => {
        resolveRestore(restoreResult());
      });

      expect(mocks.success).not.toHaveBeenCalled();
      expect(onRestored).not.toHaveBeenCalled();

      // Late failure.
      let rejectRestore: (reason?: unknown) => void = () => {};
      mocks.restore.mockReset();
      mocks.restore.mockReturnValue(
        new Promise<NovelChapterRevisionResult>((_resolve, reject) => {
          rejectRestore = reject;
        }),
      );
      const second = render(
        <NovelChapterRevisions
          projectId="project-1"
          chapterId="chapter-1"
          currentRevisionId="cr-2"
          onRestored={onRestored}
        />,
      );
      await confirmRestore();
      const failureSignal = mocks.restore.mock.calls[0][4] as AbortSignal;
      second.unmount();
      expect(failureSignal.aborted).toBe(true);

      await act(async () => {
        rejectRestore({
          response: {
            status: 409,
            data: { error_code: 'NOVEL_CONCURRENT_MODIFICATION' },
          },
        });
      });

      expect(mocks.success).not.toHaveBeenCalled();
      expect(onRestored).not.toHaveBeenCalled();
      expect(consoleError).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('shows a generic restore error and allows retrying', async () => {
    mocks.list.mockResolvedValue(listResult());
    const onRestored = vi.fn();
    mocks.restore
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'restore exploded' } },
      })
      .mockResolvedValueOnce(restoreResult());

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
        onRestored={onRestored}
      />,
    );
    await confirmRestore();

    expect(await screen.findByText('restore exploded')).toBeInTheDocument();
    expect(
      screen.getByText('chapter_revisions.restore.title:1'),
    ).toBeInTheDocument();
    expect(onRestored).not.toHaveBeenCalled();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_revisions.restore.confirm',
      }),
    );

    await waitFor(() => expect(onRestored).toHaveBeenCalledTimes(1));
    expect(mocks.success).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('restore exploded')).not.toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.restore.title:1'),
      ).not.toBeInTheDocument(),
    );
  });

  it('sends a single restore request and notifies once when triggered twice', async () => {
    mocks.list.mockResolvedValue(listResult());
    const onRestored = vi.fn();
    let resolveRestore: (value: NovelChapterRevisionResult) => void = () => {};
    mocks.restore.mockReturnValue(
      new Promise<NovelChapterRevisionResult>((resolve) => {
        resolveRestore = resolve;
      }),
    );

    render(
      <NovelChapterRevisions
        projectId="project-1"
        chapterId="chapter-1"
        currentRevisionId="cr-2"
        onRestored={onRestored}
      />,
    );
    await confirmRestore();

    const confirm = await screen.findByRole('button', {
      name: 'chapter_revisions.restore.restoring',
    });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(mocks.restore).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveRestore(restoreResult());
    });

    await waitFor(() => expect(onRestored).toHaveBeenCalledTimes(1));
    expect(mocks.success).toHaveBeenCalledTimes(1);
    expect(mocks.restore).toHaveBeenCalledTimes(1);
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
