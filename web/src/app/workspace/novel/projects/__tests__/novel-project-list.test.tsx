import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelProjectItem,
  NovelProjectListResult,
} from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  remove: vi.fn(),
  success: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    listNovelProjects: mocks.list,
    createNovelProject: mocks.create,
    deleteNovelProject: mocks.remove,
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

import { NovelProjectList } from '../novel-project-list';

const project: NovelProjectItem = {
  id: 'project-1',
  title: 'Alpha',
  description: 'A story about alpha.',
  genre: 'fantasy',
  status: 'DRAFT',
  collection_id: 'collection-1',
  gmt_created: '2026-12-20T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
};

function listResult(
  overrides: Partial<NovelProjectListResult> = {},
): NovelProjectListResult {
  return {
    items: [project],
    total: 1,
    page: 1,
    page_size: 20,
    total_pages: 1,
    has_next: false,
    has_prev: false,
    ...overrides,
  };
}

describe('NovelProjectList', () => {
  beforeEach(() => {
    mocks.list.mockReset();
    mocks.create.mockReset();
    mocks.remove.mockReset();
    mocks.success.mockReset();
  });

  it('shows a loading state while the request is pending', () => {
    mocks.list.mockReturnValue(new Promise(() => {}));

    render(<NovelProjectList />);

    expect(screen.getByRole('status')).toHaveTextContent('loading');
  });

  it('renders projects with fields and a link to the detail page', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(<NovelProjectList />);

    expect(await screen.findByText('Alpha')).toBeInTheDocument();
    expect(screen.getByText('A story about alpha.')).toBeInTheDocument();
    expect(screen.getByText('fantasy')).toBeInTheDocument();
    expect(screen.getAllByText('status.DRAFT')).toHaveLength(2);
    expect(screen.getByRole('link', { name: /Alpha/ })).toHaveAttribute(
      'href',
      '/workspace/novel/projects/project-1',
    );
    expect(
      screen.getByText(/fields.created_at: 2026-12-20/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/fields.updated_at: 2026-12-21/),
    ).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledWith(
      { page: 1, page_size: 20 },
      expect.any(AbortSignal),
    );
  });

  it('filters by status and resets to the first page', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(<NovelProjectList />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'status.ACTIVE' }));

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        { page: 1, page_size: 20, status: 'ACTIVE' },
        expect.any(AbortSignal),
      ),
    );
    expect(
      screen.getByRole('button', { name: 'status.ACTIVE' }),
    ).toHaveAttribute('aria-pressed', 'true');
  });

  it('paginates with the backend has_next / has_prev flags', async () => {
    mocks.list
      .mockResolvedValueOnce(
        listResult({ total: 21, total_pages: 2, has_next: true }),
      )
      .mockResolvedValue(
        listResult({ page: 2, total: 21, total_pages: 2, has_prev: true }),
      );

    render(<NovelProjectList />);
    await screen.findByText('Alpha');

    const previous = screen.getByRole('button', {
      name: 'pagination.previous',
    });
    expect(previous).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'pagination.next' }));

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        { page: 2, page_size: 20 },
        expect.any(AbortSignal),
      ),
    );
    expect(
      await screen.findByText('pagination.summary:2,2,21'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'pagination.previous' }),
    ).toBeEnabled();
  });

  it('shows the empty state', async () => {
    mocks.list.mockResolvedValue(
      listResult({ items: [], total: 0, total_pages: 1 }),
    );

    render(<NovelProjectList />);

    expect(await screen.findByText('empty.title')).toBeInTheDocument();
    expect(screen.getByText('empty.description')).toBeInTheDocument();
  });

  it('shows an error message and retries', async () => {
    mocks.list
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValue(listResult());

    render(<NovelProjectList />);

    expect(await screen.findByText('error.title')).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'error.retry' }));

    expect(await screen.findByText('Alpha')).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledTimes(2);
  });

  it('shows a session expired message on 401', async () => {
    mocks.list.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });

    render(<NovelProjectList />);

    expect(await screen.findByText('error.unauthorized')).toBeInTheDocument();
  });

  it('refreshes the first unfiltered page after creating a project', async () => {
    const created = {
      ...project,
      id: 'project-2',
      title: 'Gamma',
      gmt_created: '2026-12-21T11:00:00Z',
      gmt_updated: '2026-12-21T11:00:00Z',
    };
    mocks.list
      .mockResolvedValueOnce(listResult())
      .mockResolvedValueOnce(listResult())
      .mockResolvedValue(listResult({ items: [created, project], total: 2 }));
    mocks.create.mockResolvedValue(created);

    render(<NovelProjectList />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'status.ACTIVE' }));
    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        { page: 1, page_size: 20, status: 'ACTIVE' },
        expect.any(AbortSignal),
      ),
    );

    fireEvent.click(screen.getByRole('button', { name: 'create.button' }));
    fireEvent.change(screen.getByLabelText('create.fields.title'), {
      target: { value: 'Gamma' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    expect(await screen.findByText('Gamma')).toBeInTheDocument();
    expect(mocks.create).toHaveBeenCalledWith({
      title: 'Gamma',
      description: undefined,
      genre: undefined,
    });
    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        { page: 1, page_size: 20 },
        expect.any(AbortSignal),
      ),
    );
  });

  it('shows a delete action for each project', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(<NovelProjectList />);
    await screen.findByText('Alpha');

    expect(
      screen.getByRole('button', { name: 'delete.button: Alpha' }),
    ).toBeInTheDocument();
  });

  it('cancelling deletion does not call the API', async () => {
    mocks.list.mockResolvedValue(listResult());

    render(<NovelProjectList />);
    await screen.findByText('Alpha');

    fireEvent.click(
      screen.getByRole('button', { name: 'delete.button: Alpha' }),
    );
    expect(screen.getByText('delete.title')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'delete.cancel' }));

    expect(mocks.remove).not.toHaveBeenCalled();
    expect(screen.queryByText('delete.title')).not.toBeInTheDocument();
  });

  it('deletes a project and refreshes the list', async () => {
    mocks.list
      .mockResolvedValueOnce(listResult())
      .mockResolvedValue(listResult({ items: [], total: 0, total_pages: 1 }));
    mocks.remove.mockResolvedValue(undefined);

    render(<NovelProjectList />);
    await screen.findByText('Alpha');

    fireEvent.click(
      screen.getByRole('button', { name: 'delete.button: Alpha' }),
    );
    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith('project-1'));
    await waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('empty.title')).toBeInTheDocument();
    expect(mocks.success).toHaveBeenCalledWith('delete.success');
  });

  it('keeps the project when deletion fails', async () => {
    mocks.list.mockResolvedValue(listResult());
    mocks.remove.mockRejectedValue({
      response: { status: 500, data: { message: 'boom' } },
    });

    render(<NovelProjectList />);
    await screen.findByText('Alpha');

    fireEvent.click(
      screen.getByRole('button', { name: 'delete.button: Alpha' }),
    );
    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    expect(await screen.findByText('delete.error.title')).toBeInTheDocument();
    expect(screen.getAllByText('Alpha').length).toBeGreaterThan(0);
    expect(mocks.list).toHaveBeenCalledTimes(1);
  });
});
