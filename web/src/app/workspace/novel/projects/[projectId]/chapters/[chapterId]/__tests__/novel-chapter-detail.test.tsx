import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelChapterItem,
  NovelChapterRevisionResult,
  NovelRevisionItem,
} from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  getContent: vi.fn(),
  saveContent: vi.fn(),
  listRevisions: vi.fn(),
  getDiff: vi.fn(),
  restoreRevision: vi.fn(),
  toastSuccess: vi.fn(),
  format: {
    dateTime: (value: Date | string) => new Date(value).toISOString(),
  },
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    getNovelChapter: mocks.get,
    getNovelChapterContent: mocks.getContent,
    saveNovelChapterContent: mocks.saveContent,
    listNovelChapterRevisions: mocks.listRevisions,
    getNovelChapterRevisionDiff: mocks.getDiff,
    restoreNovelChapterRevision: mocks.restoreRevision,
  };
});

const translations = vi.hoisted(() => ({
  t: (key: string) => key,
}));

vi.mock('next-intl', () => ({
  useTranslations: () => translations.t,
  useFormatter: () => ({ dateTime: mocks.format.dateTime }),
}));

vi.mock('sonner', () => ({
  toast: { success: mocks.toastSuccess, error: vi.fn() },
}));

import { NovelChapterDetail } from '../novel-chapter-detail';

const chapter: NovelChapterItem = {
  id: 'chapter-1',
  project_id: 'project-1',
  volume_id: 'volume-1',
  chapter_number: 3,
  title: 'Opening',
  summary: 'It begins.',
  status: 'ACTIVE',
  current_revision_id: 'cr-1',
  word_count: 1250,
  sort_order: 7,
  gmt_created: '2026-12-20T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
};

const chapterB: NovelChapterItem = {
  ...chapter,
  id: 'chapter-2',
  title: 'Second chapter',
  current_revision_id: 'cr-9',
};

function revisionItem(
  overrides: Partial<NovelRevisionItem> = {},
): NovelRevisionItem {
  return {
    id: 'cr-2',
    chapter_id: 'chapter-1',
    revision_number: 2,
    content_hash: 'hash',
    content_format: 'markdown',
    word_count: 10,
    change_summary: 'Saved revision',
    source_type: 'MANUAL',
    created_by: 'user-1',
    gmt_created: '2026-12-22T10:00:00Z',
    ...overrides,
  };
}

function saveResult(
  overrides: Partial<NovelChapterRevisionResult> = {},
): NovelChapterRevisionResult {
  return {
    chapter_id: 'chapter-1',
    revision_id: 'cr-2',
    revision_number: 2,
    current_revision_id: 'cr-2',
    word_count: 2,
    content_hash: 'hash',
    created_by: 'user-1',
    gmt_created: '2026-12-23T11:00:00Z',
    document_sync_status: null,
    document_sync_error: null,
    ...overrides,
  };
}

function editButton() {
  return screen.getByRole('button', {
    name: 'chapter_detail.content.editor.edit',
  });
}

function saveButton() {
  return screen.getByRole('button', {
    name: 'chapter_detail.content.editor.save',
  });
}

function editorInput() {
  return screen.getByLabelText('chapter_detail.content.editor.label');
}

function editorInputOrNull() {
  return screen.queryByLabelText('chapter_detail.content.editor.label');
}

function openFirstRestoreDialog() {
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

function revisionListResponse(
  items: NovelRevisionItem[],
  overrides: Record<string, unknown> = {},
) {
  return {
    items,
    total: items.length,
    page: 1,
    page_size: 20,
    total_pages: 1,
    has_next: false,
    has_prev: false,
    ...overrides,
  };
}

describe('NovelChapterDetail', () => {
  beforeEach(() => {
    mocks.get.mockReset();
    mocks.getContent.mockReset();
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: null,
      content: null,
    });
    mocks.saveContent.mockReset();
    mocks.listRevisions.mockReset();
    mocks.getDiff.mockReset();
    mocks.restoreRevision.mockReset();
    mocks.toastSuccess.mockReset();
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

  it('shows a loading state while the chapter is fetched', () => {
    mocks.get.mockReturnValue(new Promise(() => {}));

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(screen.getByRole('status')).toHaveTextContent(
      'chapter_detail.loading',
    );
  });

  it('requests the chapter from the route ids and renders its metadata', async () => {
    mocks.get.mockResolvedValue(chapter);

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      expect.any(AbortSignal),
    );
    expect(screen.getByText('It begins.')).toBeInTheDocument();
    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByText('project-1')).toBeInTheDocument();
    expect(screen.getByText('volume-1')).toBeInTheDocument();
    expect(screen.getByText('1250')).toBeInTheDocument();
    expect(screen.getByText('7')).toBeInTheDocument();
    expect(screen.getByText('cr-1')).toBeInTheDocument();
    expect(screen.getByText(/2026-12-20/)).toBeInTheDocument();
    expect(screen.getByText(/2026-12-21/)).toBeInTheDocument();
    // One badge next to the title, one value in the field grid.
    expect(screen.getAllByText('status.ACTIVE')).toHaveLength(2);
  });

  it('uses the shared empty placeholders for nullable fields', async () => {
    mocks.get.mockResolvedValue({
      ...chapter,
      summary: null,
      volume_id: null,
      current_revision_id: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(await screen.findByText('chapters.no_summary')).toBeInTheDocument();
    expect(screen.getByText('chapters.volume_none')).toBeInTheDocument();
    expect(
      screen.getByText('chapter_detail.revision_none'),
    ).toBeInTheDocument();
  });

  it('links back to the project detail page', async () => {
    mocks.get.mockResolvedValue(chapter);

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Opening');

    expect(
      screen.getByRole('link', { name: 'chapter_detail.back' }),
    ).toHaveAttribute('href', '/workspace/novel/projects/project-1');
  });

  it('shows a dedicated not found state on 404', async () => {
    mocks.get.mockRejectedValue({
      response: {
        status: 404,
        data: { error_code: 'NOVEL_CHAPTER_NOT_FOUND' },
      },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="missing" />);

    expect(
      await screen.findByText('chapter_detail.not_found.title'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.error.title'),
    ).not.toBeInTheDocument();
  });

  it('shows a session expired message on 401', async () => {
    mocks.get.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.error.unauthorized'),
    ).toBeInTheDocument();
  });

  it('shows an error and retries', async () => {
    mocks.get
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValue(chapter);

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledTimes(2);
  });

  it('refetches when the route chapter id changes', async () => {
    mocks.get.mockResolvedValue(chapter);

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Opening');

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );

    await waitFor(() =>
      expect(mocks.get).toHaveBeenLastCalledWith(
        'project-1',
        'chapter-2',
        expect.any(AbortSignal),
      ),
    );
  });

  it('loads the body separately and renders markdown', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: '# Scene\n\nA **bold** opening.\n\n- one\n- two',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByRole('heading', { name: 'Scene' }),
    ).toBeInTheDocument();
    expect(screen.getByText('bold')).toBeInTheDocument();
    expect(screen.getByText('one')).toBeInTheDocument();
    expect(screen.getByText('two')).toBeInTheDocument();
    expect(mocks.getContent).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      expect.any(AbortSignal),
    );
  });

  it('shows an empty body message when content is null', async () => {
    mocks.get.mockResolvedValue(chapter);

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.content.empty'),
    ).toBeInTheDocument();
    expect(screen.getAllByText('chapter_detail.content.empty')).toHaveLength(1);
    expect(
      screen.queryByText('chapter_detail.content.loading'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });

  it('treats a blank body as empty instead of an error', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: '   \n  ',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.content.empty'),
    ).toBeInTheDocument();
    // A whitespace-only body must never be rendered as markdown content.
    expect(screen.getAllByText('chapter_detail.content.empty')).toHaveLength(1);
    expect(
      screen.queryByText('chapter_detail.content.loading'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });

  it('shows a body loading state without hiding the metadata', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockReturnValue(new Promise(() => {}));

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(
      screen
        .getAllByRole('status')
        .some((element) =>
          element.textContent?.includes('chapter_detail.content.loading'),
        ),
    ).toBe(true);
  });

  it('keeps the metadata when the body request returns 404', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockRejectedValue({
      response: {
        status: 404,
        data: { error_code: 'NOVEL_CHAPTER_NOT_FOUND' },
      },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.content.error.not_found'),
    ).toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });

  it('reports a 400 body error and retries', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent
      .mockRejectedValueOnce({
        response: {
          status: 400,
          data: { message: 'revision content is not available' },
        },
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Recovered body',
      });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.content.error.title'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('revision content is not available'),
    ).toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );

    expect(await screen.findByText('Recovered body')).toBeInTheDocument();
    expect(mocks.getContent).toHaveBeenCalledTimes(2);
  });

  it('retries after a network error and keeps the metadata', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent
      .mockRejectedValueOnce(new Error('Network Error'))
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: null,
        content: null,
      });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.content.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );

    expect(
      await screen.findByText('chapter_detail.content.empty'),
    ).toBeInTheDocument();
    expect(mocks.getContent).toHaveBeenCalledTimes(2);
  });

  it('shows a session expired message for the body on 401', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.content.error.unauthorized'),
    ).toBeInTheDocument();
  });

  it('initializes the editor with the loaded body', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );

    expect(
      screen.getByLabelText('chapter_detail.content.editor.label'),
    ).toHaveValue('Original body');
  });

  it('allows editing a chapter that has no body yet', async () => {
    mocks.get.mockResolvedValue(chapter);

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('chapter_detail.content.empty');

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );

    expect(
      screen.getByLabelText('chapter_detail.content.editor.label'),
    ).toHaveValue('');
  });

  it('saves the draft with the baseline revision and refreshes the page', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });
    mocks.saveContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-2',
      revision_number: 2,
      current_revision_id: 'cr-2',
      word_count: 2,
      content_hash: 'hash',
      created_by: 'user-1',
      gmt_created: '2026-12-22T10:00:00Z',
      document_sync_status: 'SYNCED',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.change(
      screen.getByLabelText('chapter_detail.content.editor.label'),
      { target: { value: 'Edited body' } },
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.save',
      }),
    );

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenCalledWith(
        'project-1',
        'chapter-1',
        {
          content: 'Edited body',
          base_revision_id: 'cr-1',
        },
        expect.any(AbortSignal),
      ),
    );
    // Both the metadata and the body are re-fetched after a successful save.
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));
    expect(
      screen.queryByLabelText('chapter_detail.content.editor.label'),
    ).not.toBeInTheDocument();
  });

  it('sends an explicit null baseline when the chapter had no revision', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.saveContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-1',
      revision_number: 1,
      current_revision_id: 'cr-1',
      word_count: 1,
      content_hash: 'hash',
      created_by: 'user-1',
      gmt_created: '2026-12-22T10:00:00Z',
      document_sync_status: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('chapter_detail.content.empty');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.change(
      screen.getByLabelText('chapter_detail.content.editor.label'),
      { target: { value: 'First body' } },
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.save',
      }),
    );

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenCalledWith(
        'project-1',
        'chapter-1',
        {
          content: 'First body',
          base_revision_id: null,
        },
        expect.any(AbortSignal),
      ),
    );
  });

  it('cancelling the editor does not call the save API', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.change(
      screen.getByLabelText('chapter_detail.content.editor.label'),
      { target: { value: 'Discarded draft' } },
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.cancel',
      }),
    );

    expect(mocks.saveContent).not.toHaveBeenCalled();
    expect(
      screen.queryByLabelText('chapter_detail.content.editor.label'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Original body')).toBeInTheDocument();
  });

  it('prevents duplicate saves while the request is pending', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });
    mocks.saveContent.mockReturnValue(new Promise(() => {}));

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.save',
      }),
    );

    await waitFor(() => expect(mocks.saveContent).toHaveBeenCalledTimes(1));
    const pendingSave = screen.getByRole('button', {
      name: 'chapter_detail.content.editor.saving',
    });
    expect(pendingSave).toBeDisabled();

    fireEvent.click(pendingSave);

    expect(mocks.saveContent).toHaveBeenCalledTimes(1);
  });

  it('keeps the draft on a 409 conflict and reloads on demand', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });
    mocks.saveContent.mockRejectedValue({
      response: {
        status: 409,
        data: { error_code: 'NOVEL_CONCURRENT_MODIFICATION' },
      },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.change(
      screen.getByLabelText('chapter_detail.content.editor.label'),
      { target: { value: 'My unsaved draft' } },
    );
    const contentCalls = mocks.getContent.mock.calls.length;
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.save',
      }),
    );

    expect(
      await screen.findByText('chapter_detail.content.editor.conflict.title'),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText('chapter_detail.content.editor.label'),
    ).toHaveValue('My unsaved draft');
    // No automatic re-fetch or retry while the draft is kept.
    expect(mocks.getContent.mock.calls.length).toBe(contentCalls);

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.conflict.reload',
      }),
    );

    await waitFor(() =>
      expect(mocks.getContent.mock.calls.length).toBe(contentCalls + 1),
    );
    expect(
      screen.queryByLabelText('chapter_detail.content.editor.label'),
    ).not.toBeInTheDocument();
  });

  it('shows a save error and keeps the draft for non-conflict failures', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });
    mocks.saveContent.mockRejectedValue({
      response: { status: 500, data: { message: 'boom' } },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.change(
      screen.getByLabelText('chapter_detail.content.editor.label'),
      { target: { value: 'Draft kept' } },
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.save',
      }),
    );

    expect(
      await screen.findByText('chapter_detail.content.editor.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();
    expect(
      screen.getByLabelText('chapter_detail.content.editor.label'),
    ).toHaveValue('Draft kept');
    expect(
      screen.queryByText('chapter_detail.content.editor.conflict.title'),
    ).not.toBeInTheDocument();
  });

  it('leaves the editor when the route chapter changes', async () => {
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Original body');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );

    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-2',
      current_revision_id: null,
      content: 'Other body',
    });
    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );

    expect(await screen.findByText('Other body')).toBeInTheDocument();
    expect(
      screen.queryByLabelText('chapter_detail.content.editor.label'),
    ).not.toBeInTheDocument();
  });

  it('shows the revision history and marks the current revision', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.listRevisions.mockResolvedValue({
      items: [
        {
          id: 'cr-1',
          chapter_id: 'chapter-1',
          revision_number: 2,
          content_hash: 'hash',
          content_format: 'markdown',
          word_count: 10,
          change_summary: 'Tightened prose',
          source_type: 'MANUAL',
          created_by: 'user-1',
          gmt_created: '2026-12-22T10:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
      total_pages: 1,
      has_next: false,
      has_prev: false,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_revisions.title'),
    ).toBeInTheDocument();
    expect(
      await screen.findByText('chapter_revisions.revision'),
    ).toBeInTheDocument();
    expect(screen.getByText('Tightened prose')).toBeInTheDocument();
    expect(screen.getByText('chapter_revisions.current')).toBeInTheDocument();
    expect(mocks.listRevisions).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
  });

  it('refreshes the revision history first page after saving', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });
    mocks.saveContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-2',
      revision_number: 2,
      current_revision_id: 'cr-2',
      word_count: 2,
      content_hash: 'hash',
      created_by: 'user-1',
      gmt_created: '2026-12-22T10:00:00Z',
      document_sync_status: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    expect(mocks.listRevisions).toHaveBeenCalledTimes(1);

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.save',
      }),
    );

    await waitFor(() => expect(mocks.saveContent).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(mocks.listRevisions).toHaveBeenCalledTimes(2));
    expect(mocks.listRevisions).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
  });

  it('loads only the newly selected chapter history', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.listRevisions.mockResolvedValue({
      items: [
        {
          id: 'cr-1',
          chapter_id: 'chapter-1',
          revision_number: 1,
          content_hash: 'hash',
          content_format: 'markdown',
          word_count: 1,
          change_summary: null,
          source_type: 'MANUAL',
          created_by: null,
          gmt_created: '2026-12-22T10:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
      total_pages: 1,
      has_next: false,
      has_prev: false,
    });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('chapter_revisions.current');

    mocks.get.mockResolvedValue({
      ...chapter,
      id: 'chapter-2',
      title: 'Second',
      current_revision_id: null,
    });
    mocks.listRevisions.mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
      total_pages: 1,
      has_next: false,
      has_prev: false,
    });
    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );

    await waitFor(() =>
      expect(mocks.listRevisions).toHaveBeenLastCalledWith(
        'project-1',
        'chapter-2',
        { page: 1, page_size: 20 },
        expect.any(AbortSignal),
      ),
    );
    expect(
      await screen.findByText('chapter_revisions.empty'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_revisions.current'),
    ).not.toBeInTheDocument();
  });

  it('reloads the body, metadata and history after restoring a revision', async () => {
    const revision = (id: string, number: number) => ({
      id,
      chapter_id: 'chapter-1',
      revision_number: number,
      content_hash: 'hash',
      content_format: 'markdown',
      word_count: 2,
      change_summary: null,
      source_type: 'MANUAL',
      created_by: 'user-1',
      gmt_created: '2026-12-22T10:00:00Z',
    });
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Current body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-3',
        content: 'Restored body',
      });
    mocks.listRevisions
      .mockResolvedValueOnce({
        items: [revision('cr-2', 2), revision('cr-1', 1)],
        total: 2,
        page: 1,
        page_size: 20,
        total_pages: 1,
        has_next: false,
        has_prev: false,
      })
      .mockResolvedValue({
        items: [revision('cr-3', 3), revision('cr-2', 2), revision('cr-1', 1)],
        total: 3,
        page: 1,
        page_size: 20,
        total_pages: 1,
        has_next: false,
        has_prev: false,
      });
    mocks.restoreRevision.mockResolvedValue({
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

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Current body');
    expect(
      screen.getAllByRole('button', {
        name: 'chapter_revisions.restore.button',
      }),
    ).toHaveLength(1);

    mocks.get.mockResolvedValue({
      ...chapter,
      current_revision_id: 'cr-3',
      word_count: 2,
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

    expect(await screen.findByText('Restored body')).toBeInTheDocument();
    expect(screen.queryByText('Current body')).not.toBeInTheDocument();
    expect(mocks.toastSuccess).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(mocks.listRevisions.mock.calls.length).toBeGreaterThanOrEqual(2),
    );
    expect(mocks.listRevisions).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
    await waitFor(() =>
      expect(
        screen.getAllByRole('button', {
          name: 'chapter_revisions.restore.button',
        }),
      ).toHaveLength(2),
    );
    expect(screen.getAllByText('chapter_revisions.current')).toHaveLength(1);
    // metadata.current_revision_id, the body response and the newest history
    // entry all point at the same restored revision (cr-3): the metadata panel
    // shows it, the body text only exists in the cr-3 response and the single
    // "current" badge belongs to the newest history row.
    expect(screen.getByText('cr-3')).toBeInTheDocument();
    expect(screen.getAllByText('chapter_revisions.revision')).toHaveLength(3);
    expect(mocks.restoreRevision).toHaveBeenCalledTimes(1);
    expect(mocks.restoreRevision).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
      {},
      expect.any(AbortSignal),
    );
  });

  it('edits against the restored revision after a restore', async () => {
    const revision = (id: string, number: number) => ({
      id,
      chapter_id: 'chapter-1',
      revision_number: number,
      content_hash: 'hash',
      content_format: 'markdown',
      word_count: 2,
      change_summary: null,
      source_type: 'MANUAL',
      created_by: 'user-1',
      gmt_created: '2026-12-22T10:00:00Z',
    });
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Current body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-3',
        content: 'Restored body',
      });
    mocks.listRevisions.mockResolvedValue({
      items: [revision('cr-3', 3), revision('cr-2', 2), revision('cr-1', 1)],
      total: 3,
      page: 1,
      page_size: 20,
      total_pages: 1,
      has_next: false,
      has_prev: false,
    });
    mocks.restoreRevision.mockResolvedValue({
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
    mocks.saveContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-4',
      revision_number: 4,
      current_revision_id: 'cr-4',
      word_count: 2,
      content_hash: 'hash',
      created_by: 'user-1',
      gmt_created: '2026-12-23T11:00:00Z',
      document_sync_status: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Current body');

    // Restore one of the historical revisions shown in the history list.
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

    expect(await screen.findByText('Restored body')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    );
    fireEvent.change(
      screen.getByLabelText('chapter_detail.content.editor.label'),
      { target: { value: 'Edited after restore' } },
    );
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.save',
      }),
    );

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenCalledWith(
        'project-1',
        'chapter-1',
        {
          content: 'Edited after restore',
          base_revision_id: 'cr-3',
        },
        expect.any(AbortSignal),
      ),
    );
  });

  it('ignores a save that resolves after switching chapters', async () => {
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent.mockImplementation(
      (_projectId: string, chapterId: string) =>
        Promise.resolve({
          chapter_id: chapterId,
          current_revision_id: chapterId === 'chapter-2' ? 'cr-9' : 'cr-1',
          content: chapterId === 'chapter-2' ? 'Body of B' : 'Body of A',
        }),
    );
    let resolveSave: (value: NovelChapterRevisionResult) => void = () => {};
    mocks.saveContent.mockReturnValueOnce(
      new Promise<NovelChapterRevisionResult>((resolve) => {
        resolveSave = resolve;
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Body of A');
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Chapter A draft' } });
    fireEvent.click(saveButton());

    await waitFor(() => expect(mocks.saveContent).toHaveBeenCalledTimes(1));
    const staleSignal = mocks.saveContent.mock.calls[0][3] as AbortSignal;
    expect(mocks.saveContent).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      { content: 'Chapter A draft', base_revision_id: 'cr-1' },
      expect.any(AbortSignal),
    );

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    await screen.findByText('Body of B');
    expect(staleSignal.aborted).toBe(true);
    const getCalls = mocks.get.mock.calls.length;
    const contentCalls = mocks.getContent.mock.calls.length;
    const historyCalls = mocks.listRevisions.mock.calls.length;

    await act(async () => {
      resolveSave(saveResult());
    });

    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(mocks.get).toHaveBeenCalledTimes(getCalls);
    expect(mocks.getContent).toHaveBeenCalledTimes(contentCalls);
    expect(mocks.listRevisions).toHaveBeenCalledTimes(historyCalls);
    expect(screen.getByText('Body of B')).toBeInTheDocument();
    expect(screen.queryByText('Chapter A draft')).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText('chapter_detail.content.editor.label'),
    ).not.toBeInTheDocument();

    // The replacement chapter can still be edited and saved with its own ids.
    mocks.saveContent.mockResolvedValueOnce(
      saveResult({
        chapter_id: 'chapter-2',
        revision_id: 'cr-10',
        current_revision_id: 'cr-10',
      }),
    );
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Chapter B draft' } });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenLastCalledWith(
        'project-1',
        'chapter-2',
        { content: 'Chapter B draft', base_revision_id: 'cr-9' },
        expect.any(AbortSignal),
      ),
    );
  });

  it('ignores a save that resolves after switching projects', async () => {
    mocks.get.mockImplementation((projectId: string) =>
      Promise.resolve(
        projectId === 'project-2'
          ? { ...chapter, project_id: 'project-2', current_revision_id: 'cr-9' }
          : chapter,
      ),
    );
    mocks.getContent.mockImplementation((projectId: string) =>
      Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: projectId === 'project-2' ? 'cr-9' : 'cr-1',
        content:
          projectId === 'project-2' ? 'New project body' : 'Old project body',
      }),
    );
    let resolveSave: (value: NovelChapterRevisionResult) => void = () => {};
    mocks.saveContent.mockReturnValueOnce(
      new Promise<NovelChapterRevisionResult>((resolve) => {
        resolveSave = resolve;
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Old project body');
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Old project draft' } });
    fireEvent.click(saveButton());
    await waitFor(() => expect(mocks.saveContent).toHaveBeenCalledTimes(1));

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );
    await screen.findByText('New project body');
    const getCalls = mocks.get.mock.calls.length;
    const contentCalls = mocks.getContent.mock.calls.length;
    const historyCalls = mocks.listRevisions.mock.calls.length;

    await act(async () => {
      resolveSave(saveResult());
    });

    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(mocks.get).toHaveBeenCalledTimes(getCalls);
    expect(mocks.getContent).toHaveBeenCalledTimes(contentCalls);
    expect(mocks.listRevisions).toHaveBeenCalledTimes(historyCalls);
    expect(screen.getByText('New project body')).toBeInTheDocument();
    expect(screen.queryByText('Old project draft')).not.toBeInTheDocument();

    mocks.saveContent.mockResolvedValueOnce(
      saveResult({
        chapter_id: 'chapter-1',
        revision_id: 'cr-10',
        current_revision_id: 'cr-10',
      }),
    );
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'New project draft' } });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenLastCalledWith(
        'project-2',
        'chapter-1',
        { content: 'New project draft', base_revision_id: 'cr-9' },
        expect.any(AbortSignal),
      ),
    );
  });

  it('does not leak a failed save from the previous chapter', async () => {
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent.mockImplementation(
      (_projectId: string, chapterId: string) =>
        Promise.resolve({
          chapter_id: chapterId,
          current_revision_id: chapterId === 'chapter-2' ? 'cr-9' : 'cr-1',
          content: chapterId === 'chapter-2' ? 'Body of B' : 'Body of A',
        }),
    );
    let rejectSave: (reason?: unknown) => void = () => {};
    mocks.saveContent.mockReturnValueOnce(
      new Promise<NovelChapterRevisionResult>((_resolve, reject) => {
        rejectSave = reject;
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Body of A');
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Conflicting draft' } });
    fireEvent.click(saveButton());
    await waitFor(() => expect(mocks.saveContent).toHaveBeenCalledTimes(1));

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    await screen.findByText('Body of B');

    await act(async () => {
      rejectSave({
        response: {
          status: 409,
          data: { error_code: 'NOVEL_CONCURRENT_MODIFICATION' },
        },
      });
    });

    expect(
      screen.queryByText('chapter_detail.content.editor.conflict.title'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.editor.error.title'),
    ).not.toBeInTheDocument();
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(screen.getByText('Body of B')).toBeInTheDocument();

    // Chapter B is unaffected and can save normally.
    mocks.saveContent.mockResolvedValueOnce(
      saveResult({
        chapter_id: 'chapter-2',
        revision_id: 'cr-10',
        current_revision_id: 'cr-10',
      }),
    );
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Chapter B saved' } });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenLastCalledWith(
        'project-1',
        'chapter-2',
        { content: 'Chapter B saved', base_revision_id: 'cr-9' },
        expect.any(AbortSignal),
      ),
    );
    expect(mocks.toastSuccess).toHaveBeenCalledTimes(1);
  });

  it('cancels a pending save when the component unmounts', async () => {
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    let resolveSave: (value: NovelChapterRevisionResult) => void = () => {};
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Original body',
    });
    mocks.saveContent.mockReturnValue(
      new Promise<NovelChapterRevisionResult>((resolve) => {
        resolveSave = resolve;
      }),
    );

    try {
      const { unmount } = render(
        <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
      );
      await screen.findByText('Original body');
      fireEvent.click(editButton());
      fireEvent.change(editorInput(), { target: { value: 'Unmounted draft' } });
      fireEvent.click(saveButton());
      await waitFor(() => expect(mocks.saveContent).toHaveBeenCalledTimes(1));
      const saveSignal = mocks.saveContent.mock.calls[0][3] as AbortSignal;

      unmount();

      expect(saveSignal.aborted).toBe(true);

      await act(async () => {
        resolveSave(saveResult());
      });

      expect(mocks.toastSuccess).not.toHaveBeenCalled();
      expect(consoleError).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('saves against the reloaded revision after a conflict', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Original body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Remote body',
      });
    mocks.saveContent
      .mockRejectedValueOnce({
        response: {
          status: 409,
          data: { error_code: 'NOVEL_CONCURRENT_MODIFICATION' },
        },
      })
      .mockResolvedValueOnce(saveResult({ revision_id: 'cr-3' }));

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'My unsaved draft' } });
    fireEvent.click(saveButton());

    expect(
      await screen.findByText('chapter_detail.content.editor.conflict.title'),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.editor.conflict.reload',
      }),
    );

    expect(await screen.findByText('Remote body')).toBeInTheDocument();
    expect(editorInputOrNull()).not.toBeInTheDocument();

    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Merged body' } });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenLastCalledWith(
        'project-1',
        'chapter-1',
        { content: 'Merged body', base_revision_id: 'cr-2' },
        expect.any(AbortSignal),
      ),
    );
  });

  it('refreshes metadata, body and history with the new revision after saving', async () => {
    mocks.get.mockResolvedValueOnce(chapter).mockResolvedValue({
      ...chapter,
      current_revision_id: 'cr-2',
      word_count: 3,
    });
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Original body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Saved body',
      });
    mocks.listRevisions
      .mockResolvedValueOnce({
        items: [],
        total: 0,
        page: 1,
        page_size: 20,
        total_pages: 1,
        has_next: false,
        has_prev: false,
      })
      .mockResolvedValue({
        items: [revisionItem()],
        total: 1,
        page: 1,
        page_size: 20,
        total_pages: 1,
        has_next: false,
        has_prev: false,
      });
    mocks.saveContent.mockResolvedValue(saveResult());

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    expect(mocks.listRevisions).toHaveBeenCalledTimes(1);

    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Saved body' } });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(screen.getByText('Saved body')).toBeInTheDocument(),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));
    // The history is remounted/refreshed after the save; the metadata reload
    // may remount it once more, so only require at least one refresh.
    await waitFor(() =>
      expect(mocks.listRevisions.mock.calls.length).toBeGreaterThanOrEqual(2),
    );
    expect(mocks.listRevisions).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
    await waitFor(() =>
      expect(screen.getByText('Saved revision')).toBeInTheDocument(),
    );
    expect(screen.getByText('chapter_revisions.current')).toBeInTheDocument();
    expect(mocks.toastSuccess).toHaveBeenCalledTimes(1);
  });

  it('clears the comparison state and reloads page 1 after a restore', async () => {
    const revisions = [
      revisionItem({
        id: 'cr-3',
        revision_number: 3,
        change_summary: 'Newest',
      }),
      revisionItem({
        id: 'cr-2',
        revision_number: 2,
        change_summary: 'Middle',
      }),
      revisionItem({
        id: 'cr-1',
        revision_number: 1,
        change_summary: 'Oldest',
      }),
    ];
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Current body',
    });
    mocks.listRevisions.mockResolvedValue(revisionListResponse(revisions));
    mocks.getDiff.mockResolvedValue({
      old_label: 'revision:3',
      new_label: 'revision:2',
      unified_diff: '',
      added_lines: 1,
      removed_lines: 1,
      changed: true,
      hunks: [
        {
          header: '@@ -1 +1 @@',
          lines: ['-stale diff line', '+stale diff line 2'],
        },
      ],
    });
    mocks.restoreRevision.mockResolvedValue({
      chapter_id: 'chapter-1',
      revision_id: 'cr-4',
      revision_number: 4,
      current_revision_id: 'cr-4',
      word_count: 2,
      content_hash: 'hash',
      created_by: 'user-1',
      gmt_created: '2026-12-23T10:00:00Z',
      document_sync_status: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Current body');

    // Enter comparison mode and pick two revisions.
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
    expect(await screen.findByText('stale diff line')).toBeInTheDocument();

    mocks.get.mockResolvedValue({ ...chapter, current_revision_id: 'cr-4' });
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-4',
      content: 'Restored body',
    });
    mocks.listRevisions.mockResolvedValue(
      revisionListResponse([
        revisionItem({
          id: 'cr-4',
          revision_number: 4,
          change_summary: 'Restored',
        }),
        ...revisions,
      ]),
    );

    openFirstRestoreDialog();

    expect(await screen.findByText('Restored body')).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.queryByText('chapter_revisions.compare.title'),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByText('stale diff line')).not.toBeInTheDocument();
    expect(screen.queryByText('@@ -1 +1 @@')).not.toBeInTheDocument();
    expect(mocks.getDiff).toHaveBeenCalledTimes(1);
    expect(mocks.listRevisions).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
    expect(mocks.restoreRevision).toHaveBeenCalledTimes(1);
  });

  it('keeps the body and data untouched when a restore fails', async () => {
    const cases = [
      {
        status: 409,
        data: { error_code: 'NOVEL_CONCURRENT_MODIFICATION' },
        text: 'chapter_revisions.restore.error.conflict',
      },
      {
        status: 401,
        data: { detail: 'Unauthorized' },
        text: 'chapter_revisions.restore.error.unauthorized',
      },
      {
        status: 404,
        data: { error_code: 'NOVEL_REVISION_NOT_FOUND' },
        text: 'chapter_revisions.restore.error.not_found',
      },
      {
        status: 500,
        data: { message: 'restore exploded' },
        text: 'restore exploded',
      },
    ];

    for (const testCase of cases) {
      mocks.get.mockReset();
      mocks.getContent.mockReset();
      mocks.listRevisions.mockReset();
      mocks.restoreRevision.mockReset();
      mocks.toastSuccess.mockReset();
      mocks.get.mockResolvedValue(chapter);
      mocks.getContent.mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Stable body',
      });
      mocks.listRevisions.mockResolvedValue(
        revisionListResponse([
          revisionItem({ id: 'cr-2', revision_number: 2 }),
          revisionItem({ id: 'cr-1', revision_number: 1 }),
        ]),
      );
      mocks.restoreRevision.mockRejectedValue({
        response: { status: testCase.status, data: testCase.data },
      });

      const { unmount } = render(
        <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
      );
      await screen.findByText('Stable body');
      await screen.findAllByRole('button', {
        name: 'chapter_revisions.restore.button',
      });
      const getCalls = mocks.get.mock.calls.length;
      const contentCalls = mocks.getContent.mock.calls.length;
      const historyCalls = mocks.listRevisions.mock.calls.length;

      openFirstRestoreDialog();

      expect(await screen.findByText(testCase.text)).toBeInTheDocument();
      expect(
        screen.getByText('chapter_revisions.restore.title'),
      ).toBeInTheDocument();
      expect(screen.getByText('Stable body')).toBeInTheDocument();
      expect(mocks.get).toHaveBeenCalledTimes(getCalls);
      expect(mocks.getContent).toHaveBeenCalledTimes(contentCalls);
      expect(mocks.listRevisions).toHaveBeenCalledTimes(historyCalls);
      expect(mocks.toastSuccess).not.toHaveBeenCalled();
      expect(mocks.restoreRevision).toHaveBeenCalledTimes(1);
      // The dialog stays open so the user can retry.
      expect(
        screen.getByRole('button', {
          name: 'chapter_revisions.restore.confirm',
        }),
      ).not.toBeDisabled();
      unmount();
    }
  });

  it('ignores a restore that succeeds after switching chapters', async () => {
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent.mockImplementation(
      (_projectId: string, chapterId: string) =>
        Promise.resolve({
          chapter_id: chapterId,
          current_revision_id: chapterId === 'chapter-2' ? 'cr-9' : 'cr-1',
          content: chapterId === 'chapter-2' ? 'Body of B' : 'Body of A',
        }),
    );
    mocks.listRevisions.mockResolvedValue(
      revisionListResponse([
        revisionItem({ id: 'cr-2', revision_number: 2 }),
        revisionItem({ id: 'cr-1', revision_number: 1 }),
      ]),
    );
    let resolveRestore: (value: {
      chapter_id: string;
      revision_id: string;
      revision_number: number;
      current_revision_id: string;
      word_count: number;
      content_hash: string;
      created_by: string;
      gmt_created: string;
      document_sync_status: null;
    }) => void = () => {};
    mocks.restoreRevision.mockReturnValue(
      new Promise((resolve) => {
        resolveRestore = resolve;
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Body of A');
    openFirstRestoreDialog();
    await waitFor(() => expect(mocks.restoreRevision).toHaveBeenCalledTimes(1));
    const restoreSignal = mocks.restoreRevision.mock.calls[0][4] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    await screen.findByText('Body of B');
    await screen.findAllByText('chapter_revisions.revision');
    await waitFor(() => expect(restoreSignal.aborted).toBe(true));
    const getCalls = mocks.get.mock.calls.length;
    const contentCalls = mocks.getContent.mock.calls.length;
    const historyCalls = mocks.listRevisions.mock.calls.length;

    await act(async () => {
      resolveRestore({
        chapter_id: 'chapter-1',
        revision_id: 'cr-5',
        revision_number: 5,
        current_revision_id: 'cr-5',
        word_count: 2,
        content_hash: 'hash',
        created_by: 'user-1',
        gmt_created: '2026-12-23T12:00:00Z',
        document_sync_status: null,
      });
    });

    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(mocks.get).toHaveBeenCalledTimes(getCalls);
    expect(mocks.getContent).toHaveBeenCalledTimes(contentCalls);
    expect(mocks.listRevisions).toHaveBeenCalledTimes(historyCalls);
    expect(screen.getByText('Body of B')).toBeInTheDocument();
    expect(screen.queryByText('Body of A')).not.toBeInTheDocument();
  });

  it('ignores a restore from another project with the same chapter id', async () => {
    mocks.get.mockImplementation((projectId: string) =>
      Promise.resolve(
        projectId === 'project-2'
          ? { ...chapter, project_id: 'project-2', current_revision_id: 'cr-9' }
          : chapter,
      ),
    );
    mocks.getContent.mockImplementation((projectId: string) =>
      Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: projectId === 'project-2' ? 'cr-9' : 'cr-1',
        content:
          projectId === 'project-2' ? 'New project body' : 'Old project body',
      }),
    );
    mocks.listRevisions.mockResolvedValue(
      revisionListResponse([
        revisionItem({ id: 'cr-2', revision_number: 2 }),
        revisionItem({ id: 'cr-1', revision_number: 1 }),
      ]),
    );
    let resolveRestore: (value: unknown) => void = () => {};
    mocks.restoreRevision.mockReturnValue(
      new Promise((resolve) => {
        resolveRestore = resolve;
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Old project body');
    openFirstRestoreDialog();
    await waitFor(() => expect(mocks.restoreRevision).toHaveBeenCalledTimes(1));
    const restoreSignal = mocks.restoreRevision.mock.calls[0][4] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );
    await screen.findByText('New project body');
    await screen.findAllByText('chapter_revisions.revision');
    await waitFor(() => expect(restoreSignal.aborted).toBe(true));
    const getCalls = mocks.get.mock.calls.length;
    const contentCalls = mocks.getContent.mock.calls.length;
    const historyCalls = mocks.listRevisions.mock.calls.length;

    await act(async () => {
      resolveRestore({
        chapter_id: 'chapter-1',
        revision_id: 'cr-10',
        revision_number: 10,
        current_revision_id: 'cr-10',
        word_count: 2,
        content_hash: 'hash',
        created_by: 'user-1',
        gmt_created: '2026-12-23T12:00:00Z',
        document_sync_status: null,
      });
    });

    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(mocks.get).toHaveBeenCalledTimes(getCalls);
    expect(mocks.getContent).toHaveBeenCalledTimes(contentCalls);
    expect(mocks.listRevisions).toHaveBeenCalledTimes(historyCalls);
    expect(screen.getByText('New project body')).toBeInTheDocument();
  });

  it('saves against the restored revision and keeps refreshing afterwards', async () => {
    mocks.get
      .mockResolvedValueOnce({ ...chapter, current_revision_id: 'cr-2' })
      .mockResolvedValueOnce({ ...chapter, current_revision_id: 'cr-3' })
      .mockResolvedValue({ ...chapter, current_revision_id: 'cr-4' });
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Current body',
      })
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-3',
        content: 'Restored body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-4',
        content: 'Saved after restore',
      });
    mocks.listRevisions
      .mockResolvedValueOnce(
        revisionListResponse([
          revisionItem({ id: 'cr-2', revision_number: 2 }),
          revisionItem({ id: 'cr-1', revision_number: 1 }),
        ]),
      )
      .mockResolvedValueOnce(
        revisionListResponse([
          revisionItem({
            id: 'cr-3',
            revision_number: 3,
            change_summary: 'Restored',
          }),
          revisionItem({ id: 'cr-2', revision_number: 2 }),
          revisionItem({ id: 'cr-1', revision_number: 1 }),
        ]),
      )
      .mockResolvedValue(
        revisionListResponse([
          revisionItem({
            id: 'cr-4',
            revision_number: 4,
            change_summary: 'Post restore save',
          }),
          revisionItem({
            id: 'cr-3',
            revision_number: 3,
            change_summary: 'Restored',
          }),
          revisionItem({ id: 'cr-2', revision_number: 2 }),
        ]),
      );
    mocks.restoreRevision.mockResolvedValue({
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
    mocks.saveContent.mockResolvedValue(
      saveResult({
        revision_id: 'cr-4',
        revision_number: 4,
        current_revision_id: 'cr-4',
      }),
    );

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Current body');
    openFirstRestoreDialog();

    expect(await screen.findByText('Restored body')).toBeInTheDocument();

    fireEvent.click(editButton());
    fireEvent.change(editorInput(), {
      target: { value: 'Edited after restore' },
    });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenCalledWith(
        'project-1',
        'chapter-1',
        { content: 'Edited after restore', base_revision_id: 'cr-3' },
        expect.any(AbortSignal),
      ),
    );
    expect(await screen.findByText('Saved after restore')).toBeInTheDocument();
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(3));
    await waitFor(() =>
      expect(screen.getByText('Post restore save')).toBeInTheDocument(),
    );
    expect(mocks.listRevisions).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
    expect(mocks.toastSuccess).toHaveBeenCalledTimes(2);
  });

  it('ignores chapter-1 metadata that resolves after switching chapters', async () => {
    let resolveFirst: (value: NovelChapterItem) => void = () => {};
    mocks.get
      .mockReturnValueOnce(
        new Promise<NovelChapterItem>((resolve) => {
          resolveFirst = resolve;
        }),
      )
      .mockResolvedValueOnce(chapterB);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-2',
      current_revision_id: 'cr-9',
      content: 'Body of B',
    });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(1));
    const firstSignal = mocks.get.mock.calls[0][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );

    expect(await screen.findByText('Second chapter')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);

    await act(async () => {
      resolveFirst(chapter);
    });

    expect(screen.getByText('Second chapter')).toBeInTheDocument();
    expect(screen.getByText('It begins.')).toBeInTheDocument();
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
  });

  it('ignores a chapter-1 metadata failure after switching chapters', async () => {
    let rejectFirst: (reason?: unknown) => void = () => {};
    mocks.get
      .mockReturnValueOnce(
        new Promise<NovelChapterItem>((_resolve, reject) => {
          rejectFirst = reject;
        }),
      )
      .mockResolvedValueOnce(chapterB);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-2',
      current_revision_id: 'cr-9',
      content: 'Body of B',
    });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(1));
    const firstSignal = mocks.get.mock.calls[0][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    expect(await screen.findByText('Second chapter')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);

    await act(async () => {
      rejectFirst({
        response: { status: 500, data: { message: 'stale metadata boom' } },
      });
    });

    expect(screen.queryByText('stale metadata boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Second chapter')).toBeInTheDocument();
  });

  it('ignores chapter-1 body content that resolves after switching chapters', async () => {
    let resolveFirstBody: (value: {
      chapter_id: string;
      current_revision_id: string;
      content: string;
    }) => void = () => {};
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveFirstBody = resolve;
        }),
      )
      .mockResolvedValueOnce({
        chapter_id: 'chapter-2',
        current_revision_id: 'cr-9',
        content: 'Body of B',
      });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(1));
    const firstSignal = mocks.getContent.mock.calls[0][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );

    expect(await screen.findByText('Body of B')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);

    await act(async () => {
      resolveFirstBody({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Body of A',
      });
    });

    expect(screen.queryByText('Body of A')).not.toBeInTheDocument();
    expect(screen.getByText('Body of B')).toBeInTheDocument();
    expect(screen.getByText('Second chapter')).toBeInTheDocument();
  });

  it('ignores a chapter-1 body failure after switching chapters', async () => {
    let rejectFirstBody: (reason?: unknown) => void = () => {};
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent
      .mockReturnValueOnce(
        new Promise((_resolve, reject) => {
          rejectFirstBody = reject;
        }),
      )
      .mockResolvedValueOnce({
        chapter_id: 'chapter-2',
        current_revision_id: 'cr-9',
        content: 'Body of B',
      });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(1));
    const firstSignal = mocks.getContent.mock.calls[0][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    expect(await screen.findByText('Body of B')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);

    await act(async () => {
      rejectFirstBody({
        response: { status: 500, data: { message: 'stale body boom' } },
      });
    });

    expect(screen.queryByText('stale body boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Body of B')).toBeInTheDocument();
  });

  it('keeps project-2 data when project-1 loads resolve or fail late', async () => {
    let resolveOldChapter: (value: NovelChapterItem) => void = () => {};
    let rejectOldBody: (reason?: unknown) => void = () => {};
    mocks.get.mockImplementation((projectId: string) => {
      if (projectId === 'project-1') {
        return new Promise<NovelChapterItem>((resolve) => {
          resolveOldChapter = resolve;
        });
      }
      return Promise.resolve({
        ...chapter,
        project_id: 'project-2',
        title: 'Project two chapter',
        summary: 'Belongs to project two.',
        current_revision_id: 'cr-9',
      });
    });
    mocks.getContent.mockImplementation((projectId: string) => {
      if (projectId === 'project-1') {
        return new Promise((_resolve, reject) => {
          rejectOldBody = reject;
        });
      }
      return Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-9',
        content: 'Project two body',
      });
    });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await waitFor(() => {
      expect(mocks.get).toHaveBeenCalledTimes(1);
      expect(mocks.getContent).toHaveBeenCalledTimes(1);
    });
    const oldChapterSignal = mocks.get.mock.calls[0][2] as AbortSignal;
    const oldBodySignal = mocks.getContent.mock.calls[0][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );

    expect(await screen.findByText('Project two chapter')).toBeInTheDocument();
    expect(await screen.findByText('Project two body')).toBeInTheDocument();
    expect(oldChapterSignal.aborted).toBe(true);
    expect(oldBodySignal.aborted).toBe(true);

    await act(async () => {
      resolveOldChapter(chapter);
      rejectOldBody({
        response: { status: 500, data: { message: 'old project body boom' } },
      });
    });

    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.queryByText('old project body boom')).not.toBeInTheDocument();
    expect(screen.getByText('Project two chapter')).toBeInTheDocument();
    expect(screen.getByText('Project two body')).toBeInTheDocument();
  });

  it('cancels pending metadata and body requests on unmount', async () => {
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation(() => {});

    try {
      let resolveChapter: (value: NovelChapterItem) => void = () => {};
      let rejectBody: (reason?: unknown) => void = () => {};
      mocks.get.mockReturnValue(
        new Promise<NovelChapterItem>((resolve) => {
          resolveChapter = resolve;
        }),
      );
      mocks.getContent.mockReturnValue(
        new Promise((_resolve, reject) => {
          rejectBody = reject;
        }),
      );

      const { unmount } = render(
        <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
      );
      await waitFor(() => {
        expect(mocks.get).toHaveBeenCalledTimes(1);
        expect(mocks.getContent).toHaveBeenCalledTimes(1);
      });
      const chapterSignal = mocks.get.mock.calls[0][2] as AbortSignal;
      const bodySignal = mocks.getContent.mock.calls[0][2] as AbortSignal;

      unmount();

      expect(chapterSignal.aborted).toBe(true);
      expect(bodySignal.aborted).toBe(true);

      await act(async () => {
        resolveChapter(chapter);
        rejectBody({
          response: { status: 500, data: { message: 'late body boom' } },
        });
      });

      expect(consoleError).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('does not let a successful body hide a metadata failure', async () => {
    mocks.get.mockRejectedValue({
      response: { status: 500, data: { message: 'metadata exploded' } },
    });
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Body still here',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(await screen.findByText('metadata exploded')).toBeInTheDocument();
    expect(screen.getByText('chapter_detail.error.title')).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Body still here')).not.toBeInTheDocument();
  });

  it('retries metadata and ignores the superseded attempt', async () => {
    mocks.get
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'first metadata boom' } },
      })
      .mockResolvedValueOnce({
        ...chapter,
        title: 'Retried chapter',
        summary: 'Retried summary.',
      });
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    expect(
      await screen.findByText('chapter_detail.error.title'),
    ).toBeInTheDocument();
    const firstSignal = mocks.get.mock.calls[0][2] as AbortSignal;

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );

    expect(await screen.findByText('Retried chapter')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);
    expect(screen.queryByText('first metadata boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Retried summary.')).toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledTimes(2);
    expect((mocks.get.mock.calls[1][2] as AbortSignal).aborted).toBe(false);
  });

  it('shows only the latest metadata retry state across repeated attempts', async () => {
    let resolveThird: (value: NovelChapterItem) => void = () => {};
    mocks.get
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'first metadata boom' } },
      })
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'second metadata boom' } },
      })
      .mockReturnValueOnce(
        new Promise<NovelChapterItem>((resolve) => {
          resolveThird = resolve;
        }),
      );
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('first metadata boom');
    const firstSignal = mocks.get.mock.calls[0][2] as AbortSignal;

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    expect(await screen.findByText('second metadata boom')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);
    const secondSignal = mocks.get.mock.calls[1][2] as AbortSignal;

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(3));
    const thirdSignal = mocks.get.mock.calls[2][2] as AbortSignal;

    expect(secondSignal.aborted).toBe(true);
    expect(thirdSignal.aborted).toBe(false);
    expect(screen.getByRole('status')).toHaveTextContent(
      'chapter_detail.loading',
    );
    expect(
      screen.queryByRole('button', { name: 'chapter_detail.error.retry' }),
    ).not.toBeInTheDocument();

    await act(async () => {
      resolveThird({ ...chapter, title: 'Final chapter' });
    });

    expect(await screen.findByText('Final chapter')).toBeInTheDocument();
    expect(screen.queryByText('second metadata boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.error.title'),
    ).not.toBeInTheDocument();
  });

  it('retries the body while keeping the loaded metadata', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'first body boom' } },
      })
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Fresh body',
      });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(
      await screen.findByText('chapter_detail.content.error.title'),
    ).toBeInTheDocument();
    const firstSignal = mocks.getContent.mock.calls[0][2] as AbortSignal;

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );

    expect(await screen.findByText('Fresh body')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);
    expect(screen.queryByText('first body boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledTimes(1);
  });

  it('lets only the latest body retry update the content area', async () => {
    let resolveThird: (value: {
      chapter_id: string;
      current_revision_id: string;
      content: string;
    }) => void = () => {};
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'first body boom' } },
      })
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'second body boom' } },
      })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveThird = resolve;
        }),
      );

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('first body boom');
    const firstSignal = mocks.getContent.mock.calls[0][2] as AbortSignal;

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    expect(await screen.findByText('second body boom')).toBeInTheDocument();
    expect(firstSignal.aborted).toBe(true);
    const secondSignal = mocks.getContent.mock.calls[1][2] as AbortSignal;

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(3));
    const thirdSignal = mocks.getContent.mock.calls[2][2] as AbortSignal;

    expect(secondSignal.aborted).toBe(true);
    expect(thirdSignal.aborted).toBe(false);
    expect(
      screen.queryByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();

    await act(async () => {
      resolveThird({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Final body',
      });
    });

    expect(await screen.findByText('Final body')).toBeInTheDocument();
    expect(screen.queryByText('second body boom')).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });

  it('drops a metadata retry that resolves after switching chapters', async () => {
    let resolveRetry: (value: NovelChapterItem) => void = () => {};
    mocks.get
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'metadata boom' } },
      })
      .mockReturnValueOnce(
        new Promise<NovelChapterItem>((resolve) => {
          resolveRetry = resolve;
        }),
      )
      .mockResolvedValueOnce(chapterB);
    mocks.getContent.mockImplementation(
      (_projectId: string, chapterId: string) =>
        Promise.resolve({
          chapter_id: chapterId,
          current_revision_id: 'cr-9',
          content: 'Body of B',
        }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('metadata boom');
    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    const retrySignal = mocks.get.mock.calls[1][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    expect(await screen.findByText('Second chapter')).toBeInTheDocument();
    expect(retrySignal.aborted).toBe(true);

    await act(async () => {
      resolveRetry(chapter);
    });

    expect(screen.getByText('Second chapter')).toBeInTheDocument();
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.queryByText('metadata boom')).not.toBeInTheDocument();
  });

  it('drops a body retry that resolves after switching chapters', async () => {
    let resolveRetry: (value: {
      chapter_id: string;
      current_revision_id: string;
      content: string;
    }) => void = () => {};
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'body boom' } },
      })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveRetry = resolve;
        }),
      )
      .mockResolvedValueOnce({
        chapter_id: 'chapter-2',
        current_revision_id: 'cr-9',
        content: 'Body of B',
      });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Opening');
    await screen.findByText('body boom');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));
    const retrySignal = mocks.getContent.mock.calls[1][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    expect(await screen.findByText('Body of B')).toBeInTheDocument();
    expect(retrySignal.aborted).toBe(true);

    await act(async () => {
      resolveRetry({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Late body of A',
      });
    });

    expect(screen.queryByText('Late body of A')).not.toBeInTheDocument();
    expect(screen.getByText('Body of B')).toBeInTheDocument();
    expect(screen.getByText('Second chapter')).toBeInTheDocument();
    expect(screen.queryByText('body boom')).not.toBeInTheDocument();
  });

  it('drops a metadata retry that resolves after switching projects', async () => {
    const projectTwoChapter: NovelChapterItem = {
      ...chapter,
      project_id: 'project-2',
      title: 'Project two chapter',
      summary: 'Project two summary.',
      current_revision_id: 'cr-9',
    };
    let projectOneCalls = 0;
    let resolveOldRetry: (value: NovelChapterItem) => void = () => {};
    mocks.get.mockImplementation((projectId: string) => {
      if (projectId === 'project-2') {
        return Promise.resolve(projectTwoChapter);
      }
      projectOneCalls += 1;
      if (projectOneCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'project one boom' } },
        });
      }
      return new Promise<NovelChapterItem>((resolve) => {
        resolveOldRetry = resolve;
      });
    });
    mocks.getContent.mockImplementation((projectId: string) =>
      Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: projectId === 'project-2' ? 'cr-9' : 'cr-1',
        content:
          projectId === 'project-2' ? 'Project two body' : 'Project one body',
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('project one boom');
    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    const retrySignal = mocks.get.mock.calls[1][2] as AbortSignal;

    // Same chapterId, different project: only projectId+chapterId matches count.
    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );

    expect(await screen.findByText('Project two chapter')).toBeInTheDocument();
    expect(await screen.findByText('Project two body')).toBeInTheDocument();
    expect(retrySignal.aborted).toBe(true);
    expect(mocks.get).toHaveBeenLastCalledWith(
      'project-2',
      'chapter-1',
      expect.any(AbortSignal),
    );

    await act(async () => {
      resolveOldRetry(chapter);
    });

    expect(screen.getByText('Project two chapter')).toBeInTheDocument();
    expect(screen.getByText('Project two summary.')).toBeInTheDocument();
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.queryByText('project one boom')).not.toBeInTheDocument();
  });

  it('drops a metadata retry failure that lands after switching projects', async () => {
    const projectTwoChapter: NovelChapterItem = {
      ...chapter,
      project_id: 'project-2',
      title: 'Project two chapter',
      summary: 'Project two summary.',
      current_revision_id: 'cr-9',
    };
    let projectOneCalls = 0;
    let rejectOldRetry: (reason?: unknown) => void = () => {};
    mocks.get.mockImplementation((projectId: string) => {
      if (projectId === 'project-2') {
        return Promise.resolve(projectTwoChapter);
      }
      projectOneCalls += 1;
      if (projectOneCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'project one boom' } },
        });
      }
      return new Promise<NovelChapterItem>((_resolve, reject) => {
        rejectOldRetry = reject;
      });
    });
    mocks.getContent.mockImplementation((projectId: string) =>
      Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: projectId === 'project-2' ? 'cr-9' : 'cr-1',
        content:
          projectId === 'project-2' ? 'Project two body' : 'Project one body',
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('project one boom');
    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    const retrySignal = mocks.get.mock.calls[1][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );
    expect(await screen.findByText('Project two chapter')).toBeInTheDocument();
    expect(retrySignal.aborted).toBe(true);

    await act(async () => {
      rejectOldRetry({
        response: {
          status: 500,
          data: { message: 'project one retry boom' },
        },
      });
    });

    expect(
      screen.queryByText('project one retry boom'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Project two chapter')).toBeInTheDocument();
  });

  it('keeps the new project retry usable after an old project request is dropped', async () => {
    const projectTwoChapter: NovelChapterItem = {
      ...chapter,
      project_id: 'project-2',
      title: 'Project two chapter',
      summary: 'Project two summary.',
      current_revision_id: 'cr-9',
    };
    let projectOneCalls = 0;
    let projectTwoCalls = 0;
    let resolveOldProject: (value: NovelChapterItem) => void = () => {};
    mocks.get.mockImplementation((projectId: string) => {
      if (projectId === 'project-2') {
        projectTwoCalls += 1;
        if (projectTwoCalls === 1) {
          return Promise.reject({
            response: { status: 500, data: { message: 'project two boom' } },
          });
        }
        return Promise.resolve(projectTwoChapter);
      }
      projectOneCalls += 1;
      if (projectOneCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'project one boom' } },
        });
      }
      return new Promise<NovelChapterItem>((resolve) => {
        resolveOldProject = resolve;
      });
    });
    mocks.getContent.mockImplementation((projectId: string) =>
      Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: projectId === 'project-2' ? 'cr-9' : 'cr-1',
        content:
          projectId === 'project-2' ? 'Project two body' : 'Project one body',
      }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('project one boom');
    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );

    expect(await screen.findByText('project two boom')).toBeInTheDocument();
    expect(screen.queryByText('project one boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.loading'),
    ).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );

    expect(await screen.findByText('Project two chapter')).toBeInTheDocument();
    expect(await screen.findByText('Project two body')).toBeInTheDocument();

    await act(async () => {
      resolveOldProject(chapter);
    });

    expect(screen.getByText('Project two chapter')).toBeInTheDocument();
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.queryByText('project one boom')).not.toBeInTheDocument();
  });

  it('drops a body retry that resolves after switching projects', async () => {
    const projectTwoChapter: NovelChapterItem = {
      ...chapter,
      project_id: 'project-2',
      title: 'Project two chapter',
      summary: 'Project two summary.',
      current_revision_id: 'cr-9',
    };
    let projectOneBodyCalls = 0;
    let resolveOldBody: (value: {
      chapter_id: string;
      current_revision_id: string;
      content: string;
    }) => void = () => {};
    mocks.get.mockImplementation((projectId: string) =>
      Promise.resolve(projectId === 'project-2' ? projectTwoChapter : chapter),
    );
    mocks.getContent.mockImplementation((projectId: string) => {
      if (projectId === 'project-2') {
        return Promise.resolve({
          chapter_id: 'chapter-1',
          current_revision_id: 'cr-9',
          content: 'Project two body',
        });
      }
      projectOneBodyCalls += 1;
      if (projectOneBodyCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'project one body boom' } },
        });
      }
      return new Promise((resolve) => {
        resolveOldBody = resolve;
      });
    });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Opening');
    await screen.findByText('project one body boom');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));
    const retrySignal = mocks.getContent.mock.calls[1][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );
    expect(await screen.findByText('Project two body')).toBeInTheDocument();
    expect(retrySignal.aborted).toBe(true);

    await act(async () => {
      resolveOldBody({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Project one late body',
      });
    });

    expect(screen.queryByText('Project one late body')).not.toBeInTheDocument();
    expect(screen.getByText('Project two body')).toBeInTheDocument();
    expect(screen.getByText('Project two chapter')).toBeInTheDocument();
    expect(screen.queryByText('project one body boom')).not.toBeInTheDocument();
  });

  it('drops a body retry failure that lands after switching projects', async () => {
    const projectTwoChapter: NovelChapterItem = {
      ...chapter,
      project_id: 'project-2',
      title: 'Project two chapter',
      summary: 'Project two summary.',
      current_revision_id: 'cr-9',
    };
    let projectOneBodyCalls = 0;
    let rejectOldBody: (reason?: unknown) => void = () => {};
    mocks.get.mockImplementation((projectId: string) =>
      Promise.resolve(projectId === 'project-2' ? projectTwoChapter : chapter),
    );
    mocks.getContent.mockImplementation((projectId: string) => {
      if (projectId === 'project-2') {
        return Promise.resolve({
          chapter_id: 'chapter-1',
          current_revision_id: 'cr-9',
          content: 'Project two body',
        });
      }
      projectOneBodyCalls += 1;
      if (projectOneBodyCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'project one body boom' } },
        });
      }
      return new Promise((_resolve, reject) => {
        rejectOldBody = reject;
      });
    });

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Opening');
    await screen.findByText('project one body boom');
    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));
    const retrySignal = mocks.getContent.mock.calls[1][2] as AbortSignal;

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );
    expect(await screen.findByText('Project two body')).toBeInTheDocument();
    expect(retrySignal.aborted).toBe(true);

    await act(async () => {
      rejectOldBody({
        response: {
          status: 500,
          data: { message: 'project one retry body boom' },
        },
      });
    });

    expect(
      screen.queryByText('project one retry body boom'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Project two body')).toBeInTheDocument();
  });

  it('cancels a pending metadata retry on unmount', async () => {
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation(() => {});

    try {
      let resolveRetry: (value: NovelChapterItem) => void = () => {};
      let metadataCalls = 0;
      mocks.get.mockImplementation(() => {
        metadataCalls += 1;
        if (metadataCalls === 1) {
          return Promise.reject({
            response: { status: 500, data: { message: 'metadata boom' } },
          });
        }
        return new Promise<NovelChapterItem>((resolve) => {
          resolveRetry = resolve;
        });
      });
      mocks.getContent.mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: null,
      });

      const { unmount } = render(
        <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
      );
      await screen.findByText('metadata boom');
      fireEvent.click(
        screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
      );
      await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
      const retrySignal = mocks.get.mock.calls[1][2] as AbortSignal;

      unmount();

      expect(retrySignal.aborted).toBe(true);

      await act(async () => {
        resolveRetry(chapter);
      });

      expect(consoleError).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('cancels a pending body retry on unmount', async () => {
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation(() => {});

    try {
      let rejectRetry: (reason?: unknown) => void = () => {};
      let bodyCalls = 0;
      mocks.get.mockResolvedValue(chapter);
      mocks.getContent.mockImplementation(() => {
        bodyCalls += 1;
        if (bodyCalls === 1) {
          return Promise.reject({
            response: { status: 500, data: { message: 'body boom' } },
          });
        }
        return new Promise((_resolve, reject) => {
          rejectRetry = reject;
        });
      });

      const { unmount } = render(
        <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
      );
      await screen.findByText('Opening');
      await screen.findByText('body boom');
      fireEvent.click(
        screen.getByRole('button', {
          name: 'chapter_detail.content.error.retry',
        }),
      );
      await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));
      const retrySignal = mocks.getContent.mock.calls[1][2] as AbortSignal;

      unmount();

      expect(retrySignal.aborted).toBe(true);

      await act(async () => {
        rejectRetry({
          response: { status: 409, data: { message: 'late body failure' } },
        });
      });

      expect(consoleError).not.toHaveBeenCalled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('hides the previous chapter immediately while the next one is pending', async () => {
    let resolveMetadata: (value: NovelChapterItem) => void = () => {};
    let resolveBody: (value: {
      chapter_id: string;
      current_revision_id: string;
      content: string;
    }) => void = () => {};
    mocks.get.mockResolvedValueOnce(chapter).mockReturnValueOnce(
      new Promise<NovelChapterItem>((resolve) => {
        resolveMetadata = resolve;
      }),
    );
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: '# Markdown A',
      })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveBody = resolve;
        }),
      );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    expect(await screen.findByText('Markdown A')).toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );

    // Synchronously after the route change nothing from chapter-1 may remain.
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.queryByText('It begins.')).not.toBeInTheDocument();
    expect(screen.queryByText('Markdown A')).not.toBeInTheDocument();
    expect(screen.queryByText('cr-1')).not.toBeInTheDocument();
    expect(
      screen
        .getAllByRole('status')
        .some((element) =>
          element.textContent?.includes('chapter_detail.loading'),
        ),
    ).toBe(true);

    await act(async () => {
      resolveMetadata(chapterB);
      resolveBody({
        chapter_id: 'chapter-2',
        current_revision_id: 'cr-9',
        content: '# Markdown B',
      });
    });

    expect(await screen.findByText('Markdown B')).toBeInTheDocument();
    expect(screen.getByText('Second chapter')).toBeInTheDocument();
    expect(screen.queryByText('Markdown A')).not.toBeInTheDocument();
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.getByText('cr-9')).toBeInTheDocument();
  });

  it('hides the previous project data immediately with the same chapter id', async () => {
    const projectTwoChapter: NovelChapterItem = {
      ...chapter,
      project_id: 'project-2',
      title: 'Project two chapter',
      summary: 'Project two summary.',
      current_revision_id: 'cr-9',
    };
    let resolveMetadata: (value: NovelChapterItem) => void = () => {};
    let resolveBody: (value: {
      chapter_id: string;
      current_revision_id: string;
      content: string;
    }) => void = () => {};
    mocks.get.mockResolvedValueOnce(chapter).mockReturnValueOnce(
      new Promise<NovelChapterItem>((resolve) => {
        resolveMetadata = resolve;
      }),
    );
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Project one body',
      })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveBody = resolve;
        }),
      );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    expect(await screen.findByText('Project one body')).toBeInTheDocument();

    rerender(
      <NovelChapterDetail projectId="project-2" chapterId="chapter-1" />,
    );

    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.queryByText('Project one body')).not.toBeInTheDocument();
    expect(screen.queryByText('cr-1')).not.toBeInTheDocument();

    await act(async () => {
      resolveMetadata(projectTwoChapter);
      resolveBody({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-9',
        content: 'Project two body',
      });
    });

    expect(await screen.findByText('Project two body')).toBeInTheDocument();
    expect(screen.getByText('Project two chapter')).toBeInTheDocument();
    expect(screen.queryByText('Project one body')).not.toBeInTheDocument();
    expect(screen.getByText('cr-9')).toBeInTheDocument();
  });

  it('renders metadata first and the body afterwards without mixing', async () => {
    let resolveBody: (value: {
      chapter_id: string;
      current_revision_id: string;
      content: string;
    }) => void = () => {};
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockReturnValue(
      new Promise((resolve) => {
        resolveBody = resolve;
      }),
    );

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(screen.getByText('It begins.')).toBeInTheDocument();
    expect(screen.getByText('project-1')).toBeInTheDocument();
    expect(
      screen
        .getAllByRole('status')
        .some((element) =>
          element.textContent?.includes('chapter_detail.content.loading'),
        ),
    ).toBe(true);

    await act(async () => {
      resolveBody({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Body arrives second',
      });
    });

    expect(await screen.findByText('Body arrives second')).toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
    expect(screen.getByText('project-1')).toBeInTheDocument();
  });

  it('renders the body that arrived before the metadata', async () => {
    let resolveMetadata: (value: NovelChapterItem) => void = () => {};
    mocks.get.mockReturnValue(
      new Promise<NovelChapterItem>((resolve) => {
        resolveMetadata = resolve;
      }),
    );
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Body arrives first',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('Body arrives first')).not.toBeInTheDocument();

    await act(async () => {
      resolveMetadata(chapter);
    });

    expect(await screen.findByText('Body arrives first')).toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
    expect(screen.getByText('project-1')).toBeInTheDocument();
  });

  it('shows only the metadata error when both requests fail', async () => {
    mocks.get.mockRejectedValue({
      response: { status: 500, data: { message: 'metadata bad' } },
    });
    mocks.getContent.mockRejectedValue({
      response: { status: 500, data: { message: 'body bad' } },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(await screen.findByText('metadata bad')).toBeInTheDocument();
    expect(screen.getByText('chapter_detail.error.title')).toBeInTheDocument();
    expect(screen.queryByText('body bad')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
  });

  it('clears the old body error while retrying and reports only the newest', async () => {
    let rejectSecond: (reason?: unknown) => void = () => {};
    let bodyCalls = 0;
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockImplementation(() => {
      bodyCalls += 1;
      if (bodyCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'first body boom' } },
        });
      }
      if (bodyCalls === 2) {
        return new Promise((_resolve, reject) => {
          rejectSecond = reject;
        });
      }
      if (bodyCalls === 3) {
        return Promise.reject({
          response: { status: 500, data: { message: 'fresh body boom' } },
        });
      }
      return Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Recovered body',
      });
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    expect(await screen.findByText('first body boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(2));

    // While the retry is pending the previous error is cleared.
    expect(screen.queryByText('first body boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();

    await act(async () => {
      rejectSecond({
        response: { status: 500, data: { message: 'second body boom' } },
      });
    });
    expect(await screen.findByText('second body boom')).toBeInTheDocument();
    expect(screen.queryByText('first body boom')).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    await waitFor(() => expect(mocks.getContent).toHaveBeenCalledTimes(3));

    await waitFor(() =>
      expect(screen.getByText('fresh body boom')).toBeInTheDocument(),
    );
    expect(screen.queryByText('second body boom')).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });

  it('clears the old metadata error while retrying', async () => {
    let resolveRetry: (value: NovelChapterItem) => void = () => {};
    let metadataCalls = 0;
    mocks.get.mockImplementation(() => {
      metadataCalls += 1;
      if (metadataCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'first metadata boom' } },
        });
      }
      return new Promise<NovelChapterItem>((resolve) => {
        resolveRetry = resolve;
      });
    });
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: null,
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    expect(await screen.findByText('first metadata boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));

    expect(screen.queryByText('first metadata boom')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(
      'chapter_detail.loading',
    );

    await act(async () => {
      resolveRetry({
        ...chapter,
        title: 'Recovered chapter',
        summary: 'Recovered summary.',
      });
    });

    expect(await screen.findByText('Recovered chapter')).toBeInTheDocument();
    expect(screen.getByText('Recovered summary.')).toBeInTheDocument();
    expect(screen.getByText('project-1')).toBeInTheDocument();
  });

  it('shows the empty body hint for an empty string after a retry', async () => {
    let bodyCalls = 0;
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockImplementation(() => {
      bodyCalls += 1;
      if (bodyCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'body boom' } },
        });
      }
      return Promise.resolve({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: '',
      });
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    expect(await screen.findByText('body boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );

    expect(
      await screen.findByText('chapter_detail.content.empty'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('body boom')).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });

  it('refreshes after a restore without showing the previous body during loading', async () => {
    let resolveMetadata: (value: NovelChapterItem) => void = () => {};
    mocks.get
      .mockResolvedValueOnce({ ...chapter, current_revision_id: 'cr-2' })
      .mockReturnValueOnce(
        new Promise<NovelChapterItem>((resolve) => {
          resolveMetadata = resolve;
        }),
      );
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Original body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-3',
        content: 'Restored body',
      });
    mocks.listRevisions.mockResolvedValue(
      revisionListResponse([
        revisionItem({ id: 'cr-2', revision_number: 2 }),
        revisionItem({ id: 'cr-1', revision_number: 1 }),
      ]),
    );
    mocks.restoreRevision.mockResolvedValue({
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

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    openFirstRestoreDialog();

    // The metadata refresh is silent: the page never falls back to its first
    // load skeleton, and the old body is never shown again. The refreshed body
    // may already be visible before the metadata refresh lands.
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    expect(screen.queryByText('Original body')).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.loading'),
    ).not.toBeInTheDocument();

    await act(async () => {
      resolveMetadata({
        ...chapter,
        title: 'Restored chapter',
        current_revision_id: 'cr-3',
      });
    });

    expect(await screen.findByText('Restored body')).toBeInTheDocument();
    expect(screen.getByText('Restored chapter')).toBeInTheDocument();
    expect(screen.queryByText('Original body')).not.toBeInTheDocument();
  });

  it('keeps the metadata visible next to a separate body error', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockRejectedValue({
      response: { status: 500, data: { message: 'body failed' } },
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(screen.getByText('It begins.')).toBeInTheDocument();
    expect(screen.getByText('cr-1')).toBeInTheDocument();
    expect(
      await screen.findByText('chapter_detail.content.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('body failed')).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.error.title'),
    ).not.toBeInTheDocument();
  });

  it('shows only the newest metadata error without an orphan body', async () => {
    let metadataCalls = 0;
    let rejectRetry: (reason?: unknown) => void = () => {};
    mocks.get.mockImplementation(() => {
      metadataCalls += 1;
      if (metadataCalls === 1) {
        return Promise.reject({
          response: { status: 500, data: { message: 'first metadata boom' } },
        });
      }
      return new Promise<NovelChapterItem>((_resolve, reject) => {
        rejectRetry = reject;
      });
    });
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-1',
      current_revision_id: 'cr-1',
      content: 'Orphan body',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    expect(await screen.findByText('first metadata boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapter_detail.error.retry' }),
    );
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    expect(screen.queryByText('first metadata boom')).not.toBeInTheDocument();

    await act(async () => {
      rejectRetry({
        response: { status: 500, data: { message: 'latest metadata boom' } },
      });
    });

    expect(await screen.findByText('latest metadata boom')).toBeInTheDocument();
    expect(screen.queryByText('first metadata boom')).not.toBeInTheDocument();
    expect(screen.queryByText('Orphan body')).not.toBeInTheDocument();
    expect(screen.queryByText('cr-1')).not.toBeInTheDocument();
  });

  it('keeps the body and revision id from the same retry response', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.listRevisions.mockResolvedValue(revisionListResponse([]));
    mocks.getContent
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'body boom' } },
      })
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-7',
        content: 'Recovered body',
      });
    mocks.saveContent.mockResolvedValue(
      saveResult({
        revision_id: 'cr-8',
        revision_number: 8,
        current_revision_id: 'cr-8',
      }),
    );

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    expect(await screen.findByText('body boom')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', {
        name: 'chapter_detail.content.error.retry',
      }),
    );
    expect(await screen.findByText('Recovered body')).toBeInTheDocument();

    // Editing right after the retry must use the revision id returned by that
    // same response, proving the body and id are stored together.
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), {
      target: { value: 'Edited after retry' },
    });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(mocks.saveContent).toHaveBeenCalledWith(
        'project-1',
        'chapter-1',
        { content: 'Edited after retry', base_revision_id: 'cr-7' },
        expect.any(AbortSignal),
      ),
    );
  });

  it('does not confuse an empty body with markdown after switching chapters', async () => {
    mocks.get.mockImplementation((_projectId: string, chapterId: string) =>
      Promise.resolve(chapterId === 'chapter-2' ? chapterB : chapter),
    );
    mocks.getContent.mockImplementation(
      (_projectId: string, chapterId: string) =>
        Promise.resolve({
          chapter_id: chapterId,
          current_revision_id: chapterId === 'chapter-2' ? 'cr-9' : 'cr-1',
          content: chapterId === 'chapter-2' ? '# Markdown B' : '',
        }),
    );

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );

    expect(
      await screen.findByText('chapter_detail.content.empty'),
    ).toBeInTheDocument();

    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );

    expect(await screen.findByText('Markdown B')).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.empty'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Second chapter')).toBeInTheDocument();
  });

  it('does not render metadata whose ids do not match the route', async () => {
    // The API answers with another chapter: the render-time scope guard must
    // refuse it instead of showing a stale/mismatched chapter.
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-2',
      current_revision_id: 'cr-9',
      content: 'Body of B',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-2" />);

    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
    expect(screen.queryByText('It begins.')).not.toBeInTheDocument();
    expect(screen.queryByText('cr-1')).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(
      'chapter_detail.loading',
    );
  });

  it('refreshes silently after saving without a skeleton or duplicate history load', async () => {
    let resolveMetadata: (value: NovelChapterItem) => void = () => {};
    mocks.get.mockResolvedValueOnce(chapter).mockReturnValueOnce(
      new Promise<NovelChapterItem>((resolve) => {
        resolveMetadata = resolve;
      }),
    );
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Original body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Saved body',
      });
    mocks.listRevisions.mockResolvedValue(revisionListResponse([]));
    mocks.saveContent.mockResolvedValue(saveResult());

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);
    await screen.findByText('Original body');
    expect(mocks.listRevisions).toHaveBeenCalledTimes(1);

    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Saved body' } });
    fireEvent.click(saveButton());

    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));

    // Background refresh: no first-load skeleton, chapter body stays mounted
    // and the history is remounted exactly once (page 1).
    expect(screen.getByText('Opening')).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.loading'),
    ).not.toBeInTheDocument();
    expect(mocks.listRevisions).toHaveBeenCalledTimes(2);
    expect(mocks.listRevisions).toHaveBeenLastCalledWith(
      'project-1',
      'chapter-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );

    await act(async () => {
      resolveMetadata({ ...chapter, current_revision_id: 'cr-2' });
    });

    expect(await screen.findByText('Saved body')).toBeInTheDocument();
    expect(screen.getByText('cr-2')).toBeInTheDocument();
    expect(mocks.listRevisions).toHaveBeenCalledTimes(2);
  });

  it('keeps the chapter visible when the background refresh fails', async () => {
    mocks.get
      .mockResolvedValueOnce(chapter)
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'refresh boom' } },
      })
      .mockResolvedValueOnce(chapterB);
    mocks.getContent
      .mockResolvedValueOnce({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-1',
        content: 'Original body',
      })
      .mockResolvedValue({
        chapter_id: 'chapter-1',
        current_revision_id: 'cr-2',
        content: 'Saved body',
      });
    mocks.listRevisions.mockResolvedValue(revisionListResponse([]));
    mocks.saveContent.mockResolvedValue(saveResult());

    const { rerender } = render(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-1" />,
    );
    await screen.findByText('Original body');
    fireEvent.click(editButton());
    fireEvent.change(editorInput(), { target: { value: 'Saved body' } });
    fireEvent.click(saveButton());

    expect(await screen.findByText('refresh boom')).toBeInTheDocument();
    // The chapter itself is preserved; only the refresh failure is surfaced.
    expect(screen.getByText('Opening')).toBeInTheDocument();
    expect(screen.getByText('Saved body')).toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.loading'),
    ).not.toBeInTheDocument();

    // Switching the route clears the failed refresh of the previous chapter.
    rerender(
      <NovelChapterDetail projectId="project-1" chapterId="chapter-2" />,
    );
    expect(await screen.findByText('Second chapter')).toBeInTheDocument();
    expect(screen.queryByText('refresh boom')).not.toBeInTheDocument();
    expect(screen.queryByText('Opening')).not.toBeInTheDocument();
  });

  it('rejects a body that belongs to another chapter', async () => {
    mocks.get.mockResolvedValue(chapter);
    mocks.getContent.mockResolvedValue({
      chapter_id: 'chapter-9',
      current_revision_id: 'cr-9',
      content: 'Body of another chapter',
    });

    render(<NovelChapterDetail projectId="project-1" chapterId="chapter-1" />);

    expect(
      await screen.findByText('chapter_detail.content.error.title'),
    ).toBeInTheDocument();
    // Neither the mismatched text nor its revision may become the current text
    // or the save baseline, and editing stays unavailable.
    expect(
      screen.queryByText('Body of another chapter'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('cr-9')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', {
        name: 'chapter_detail.content.editor.edit',
      }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText('chapter_detail.content.loading'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('Opening')).toBeInTheDocument();
  });
});
