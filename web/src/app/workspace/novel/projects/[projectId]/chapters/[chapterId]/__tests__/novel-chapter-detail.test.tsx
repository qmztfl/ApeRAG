import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NovelChapterItem } from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  getContent: vi.fn(),
  saveContent: vi.fn(),
  listRevisions: vi.fn(),
  restoreRevision: vi.fn(),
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
    mocks.restoreRevision.mockReset();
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
    expect(
      screen.queryByText('chapter_detail.content.error.title'),
    ).not.toBeInTheDocument();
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
      expect(mocks.saveContent).toHaveBeenCalledWith('project-1', 'chapter-1', {
        content: 'Edited body',
        base_revision_id: 'cr-1',
      }),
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
      expect(mocks.saveContent).toHaveBeenCalledWith('project-1', 'chapter-1', {
        content: 'First body',
        base_revision_id: null,
      }),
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
    mocks.get.mockResolvedValue(chapter);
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
    await waitFor(() =>
      expect(mocks.get.mock.calls.length).toBeGreaterThanOrEqual(2),
    );
    await waitFor(() =>
      expect(mocks.listRevisions.mock.calls.length).toBeGreaterThanOrEqual(2),
    );
    await waitFor(() =>
      expect(
        screen.getAllByRole('button', {
          name: 'chapter_revisions.restore.button',
        }),
      ).toHaveLength(2),
    );
    expect(mocks.restoreRevision).toHaveBeenCalledWith(
      'project-1',
      'chapter-1',
      'cr-2',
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
      expect(mocks.saveContent).toHaveBeenCalledWith('project-1', 'chapter-1', {
        content: 'Edited after restore',
        base_revision_id: 'cr-3',
      }),
    );
  });
});
