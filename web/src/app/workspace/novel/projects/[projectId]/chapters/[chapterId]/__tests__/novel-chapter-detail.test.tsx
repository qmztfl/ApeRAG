import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NovelChapterItem } from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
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
});
