import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NovelProjectDetail as NovelProjectDetailData } from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
  listChapters: vi.fn(),
  createChapter: vi.fn(),
  push: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    getNovelProject: mocks.get,
    updateNovelProject: mocks.update,
    deleteNovelProject: mocks.remove,
    listNovelChapters: mocks.listChapters,
    createNovelChapter: mocks.createChapter,
  };
});

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: mocks.push }),
}));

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

import { NovelProjectProvider } from '@/components/providers/novel-project-provider';
import { NovelProjectDetail } from '../novel-project-detail';

// The project is loaded by the project layout in production, so every test
// renders the page inside the provider (the single owner of project state).
function renderDetail(projectId: string) {
  return render(
    <NovelProjectProvider projectId={projectId}>
      <NovelProjectDetail />
    </NovelProjectProvider>,
  );
}

function rerenderDetail(
  rerender: (ui: React.ReactElement) => void,
  projectId: string,
) {
  rerender(
    <NovelProjectProvider projectId={projectId}>
      <NovelProjectDetail />
    </NovelProjectProvider>,
  );
}

const project: NovelProjectDetailData = {
  id: 'project-1',
  title: 'Alpha',
  description: 'A story about alpha.',
  genre: 'fantasy',
  status: 'ACTIVE',
  collection_id: 'collection-1',
  gmt_created: '2026-12-20T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
  settings: { tone: 'dark', nested: { level: 2 } },
};

const emptyChapters = {
  items: [],
  total: 0,
  page: 1,
  page_size: 20,
  total_pages: 1,
  has_next: false,
  has_prev: false,
};

const chapter = {
  id: 'chapter-1',
  project_id: 'project-1',
  volume_id: null,
  chapter_number: 1,
  title: 'Opening',
  summary: 'It begins.',
  status: 'DRAFT' as const,
  current_revision_id: null,
  word_count: 1250,
  sort_order: 1,
  gmt_created: '2026-12-20T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
};

describe('NovelProjectDetail', () => {
  beforeEach(() => {
    mocks.get.mockReset();
    mocks.update.mockReset();
    mocks.remove.mockReset();
    mocks.push.mockReset();
    mocks.listChapters.mockReset();
    mocks.listChapters.mockResolvedValue(emptyChapters);
    mocks.createChapter.mockReset();
  });

  it('shows a loading state before the project is fetched', () => {
    mocks.get.mockReturnValue(new Promise(() => {}));

    renderDetail('project-1');

    expect(screen.getByRole('status')).toHaveTextContent('detail.loading');
  });

  it('loads the project from the URL project id and renders its fields', async () => {
    mocks.get.mockResolvedValue(project);

    renderDetail('project-1');

    expect(await screen.findByText('Alpha')).toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledWith(
      'project-1',
      expect.any(AbortSignal),
    );
    expect(screen.getByText('A story about alpha.')).toBeInTheDocument();
    expect(screen.getByText('fantasy')).toBeInTheDocument();
    expect(screen.getByText('collection-1')).toBeInTheDocument();
    expect(screen.getByText(/2026-12-20/)).toBeInTheDocument();
    expect(screen.getByText(/2026-12-21/)).toBeInTheDocument();
    expect(screen.getByText(/tone/)).toBeInTheDocument();
    expect(screen.getByText(/nested/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'detail.back' })).toHaveAttribute(
      'href',
      '/workspace/novel/projects',
    );
    expect(
      screen.getByRole('link', { name: 'detail.knowledge_candidates' }),
    ).toHaveAttribute(
      'href',
      '/workspace/novel/projects/project-1/knowledge-candidates',
    );
  });

  it('does not render the previous project while the next one is pending', async () => {
    let resolveNext: (value: NovelProjectDetailData) => void = () => {};
    mocks.get.mockResolvedValueOnce(project).mockReturnValueOnce(
      new Promise<NovelProjectDetailData>((resolve) => {
        resolveNext = resolve;
      }),
    );

    const { rerender } = renderDetail('project-1');
    expect(await screen.findByText('Alpha')).toBeInTheDocument();

    rerenderDetail(rerender, 'project-2');

    expect(screen.queryByText('Alpha')).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('detail.loading');

    await act(async () => {
      resolveNext({
        ...project,
        id: 'project-2',
        title: 'Beta',
        description: 'A story about beta.',
      });
    });

    expect(await screen.findByText('Beta')).toBeInTheDocument();
    expect(screen.queryByText('Alpha')).not.toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'detail.knowledge_candidates' }),
    ).toHaveAttribute(
      'href',
      '/workspace/novel/projects/project-2/knowledge-candidates',
    );
  });

  it('shows an explicit state when settings are empty', async () => {
    mocks.get.mockResolvedValue({ ...project, settings: {} });

    renderDetail('project-1');

    expect(
      await screen.findByText('detail.settings_empty'),
    ).toBeInTheDocument();
  });

  it('shows a dedicated not found state on 404', async () => {
    mocks.get.mockRejectedValue({
      response: {
        status: 404,
        data: { error_code: 'NOVEL_PROJECT_NOT_FOUND' },
      },
    });

    renderDetail('missing');

    expect(
      await screen.findByText('detail.not_found.title'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('detail.not_found.description'),
    ).toBeInTheDocument();
    expect(screen.queryByText('detail.error.title')).not.toBeInTheDocument();
  });

  it('shows a session expired message on 401', async () => {
    mocks.get.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });

    renderDetail('project-1');

    expect(
      await screen.findByText('detail.error.unauthorized'),
    ).toBeInTheDocument();
  });

  it('retries after a transient error', async () => {
    mocks.get
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValue(project);

    renderDetail('project-1');

    expect(await screen.findByText('detail.error.title')).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'detail.error.retry' }));

    expect(await screen.findByText('Alpha')).toBeInTheDocument();
    expect(mocks.get).toHaveBeenCalledTimes(2);
  });

  it('refetches when the route project id changes', async () => {
    mocks.get.mockResolvedValue(project);

    const { rerender } = renderDetail('project-1');
    await screen.findByText('Alpha');

    rerenderDetail(rerender, 'project-2');

    await waitFor(() =>
      expect(mocks.get).toHaveBeenLastCalledWith(
        'project-2',
        expect.any(AbortSignal),
      ),
    );
  });

  it('opens the edit dialog and shows the saved project data', async () => {
    mocks.get.mockResolvedValue(project);
    mocks.update.mockResolvedValue({ ...project, title: 'Beta' });

    renderDetail('project-1');
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'edit.button' }));

    expect(screen.getByLabelText('edit.fields.title')).toHaveValue('Alpha');

    fireEvent.change(screen.getByLabelText('edit.fields.title'), {
      target: { value: 'Beta' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    await waitFor(() =>
      expect(mocks.update).toHaveBeenCalledWith('project-1', {
        title: 'Beta',
        description: 'A story about alpha.',
        genre: 'fantasy',
      }),
    );
    expect(await screen.findByText('Beta')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('deletes the project and navigates back to the list', async () => {
    mocks.get.mockResolvedValue(project);
    mocks.remove.mockResolvedValue(undefined);

    renderDetail('project-1');
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'delete.button' }));
    expect(screen.getByText('delete.title')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith('project-1'));
    await waitFor(() =>
      expect(mocks.push).toHaveBeenCalledWith('/workspace/novel/projects'),
    );
  });

  it('stays on the detail page when deletion fails', async () => {
    mocks.get.mockResolvedValue(project);
    mocks.remove.mockRejectedValue({
      response: { status: 500, data: { message: 'boom' } },
    });

    renderDetail('project-1');
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'delete.button' }));
    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    expect(await screen.findByText('delete.error.title')).toBeInTheDocument();
    expect(mocks.push).not.toHaveBeenCalled();
    expect(screen.getAllByText('Alpha').length).toBeGreaterThan(0);
  });

  it('renders the chapter list of the loaded project', async () => {
    mocks.get.mockResolvedValue(project);
    mocks.listChapters.mockResolvedValue({
      ...emptyChapters,
      items: [chapter],
      total: 1,
    });

    renderDetail('project-1');

    expect(await screen.findByText('Opening')).toBeInTheDocument();
    expect(screen.getByText('chapters.title')).toBeInTheDocument();
    expect(mocks.listChapters).toHaveBeenCalledWith(
      'project-1',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
  });

  it('does not reuse chapter data when the route project id changes', async () => {
    mocks.get.mockImplementation((projectId: string) =>
      Promise.resolve({
        ...project,
        id: projectId,
        title: projectId === 'project-1' ? 'Alpha' : 'Beta',
      }),
    );
    mocks.listChapters.mockImplementation((projectId: string) =>
      Promise.resolve({
        ...emptyChapters,
        items: [
          {
            ...chapter,
            id: `chapter-${projectId}`,
            project_id: projectId,
            title: projectId === 'project-1' ? 'Alpha chapter' : 'Beta chapter',
          },
        ],
        total: 1,
      }),
    );

    const { rerender } = renderDetail('project-1');
    expect(await screen.findByText('Alpha chapter')).toBeInTheDocument();

    rerenderDetail(rerender, 'project-2');

    expect(await screen.findByText('Beta chapter')).toBeInTheDocument();
    expect(screen.queryByText('Alpha chapter')).not.toBeInTheDocument();
    expect(mocks.listChapters).toHaveBeenLastCalledWith(
      'project-2',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
  });

  it('creates a chapter from the chapter section and refreshes the list', async () => {
    mocks.get.mockResolvedValue(project);
    mocks.createChapter.mockResolvedValue(chapter);

    renderDetail('project-1');
    await screen.findByText('chapters.empty.title');
    expect(mocks.listChapters).toHaveBeenCalledTimes(1);

    fireEvent.click(
      screen.getByRole('button', { name: 'chapters.create.button' }),
    );
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('chapters.create.fields.title'), {
      target: { value: 'Opening' },
    });
    fireEvent.click(
      screen.getByRole('button', { name: 'chapters.create.submit' }),
    );

    await waitFor(() =>
      expect(mocks.createChapter).toHaveBeenCalledWith('project-1', {
        title: 'Opening',
      }),
    );
    await waitFor(() => expect(mocks.listChapters).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('closes the create chapter dialog when the route project changes', async () => {
    mocks.get.mockImplementation((projectId: string) =>
      Promise.resolve({
        ...project,
        id: projectId,
        title: projectId === 'project-1' ? 'Alpha' : 'Beta',
      }),
    );

    const { rerender } = renderDetail('project-1');
    await screen.findByText('chapters.empty.title');

    fireEvent.click(
      screen.getByRole('button', { name: 'chapters.create.button' }),
    );
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    rerenderDetail(rerender, 'project-2');
    await screen.findByText('chapters.empty.title');

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mocks.listChapters).toHaveBeenLastCalledWith(
      'project-2',
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
  });
});
