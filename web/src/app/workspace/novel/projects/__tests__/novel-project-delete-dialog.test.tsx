import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  remove: vi.fn(),
  success: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    deleteNovelProject: mocks.remove,
  };
});

const translations = vi.hoisted(() => ({
  t: (key: string, values?: { title?: string }) =>
    values?.title ? `${key}:${values.title}` : key,
}));

vi.mock('next-intl', () => ({
  useTranslations: () => translations.t,
}));

vi.mock('sonner', () => ({
  toast: { success: mocks.success, error: vi.fn() },
}));

import { NovelProjectDeleteDialog } from '../novel-project-delete-dialog';

const project = { id: 'project-1', title: 'Alpha' };

function renderDialog() {
  const onOpenChange = vi.fn();
  const onDeleted = vi.fn();

  render(
    <NovelProjectDeleteDialog
      open
      onOpenChange={onOpenChange}
      project={project}
      onDeleted={onDeleted}
    />,
  );

  return { onOpenChange, onDeleted };
}

describe('NovelProjectDeleteDialog', () => {
  beforeEach(() => {
    mocks.remove.mockReset();
    mocks.success.mockReset();
  });

  it('names the project and explains the soft-delete impact', () => {
    renderDialog();

    expect(screen.getByText('delete.description:Alpha')).toBeInTheDocument();
    expect(screen.getByText('delete.impact')).toBeInTheDocument();
  });

  it('does not call the API when cancelled', () => {
    const { onOpenChange } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'delete.cancel' }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.remove).not.toHaveBeenCalled();
  });

  it('confirms deletion and reports success', async () => {
    mocks.remove.mockResolvedValue(undefined);
    const { onOpenChange, onDeleted } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith('project-1'));
    expect(mocks.success).toHaveBeenCalledWith('delete.success');
    expect(onDeleted).toHaveBeenCalledWith('project-1');
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('prevents duplicate submissions while deleting', async () => {
    let resolveDelete: (() => void) | undefined;
    mocks.remove.mockReturnValue(
      new Promise<void>((resolve) => {
        resolveDelete = resolve;
      }),
    );
    const { onDeleted } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    const deleting = await screen.findByRole('button', {
      name: 'delete.deleting',
    });
    expect(deleting).toBeDisabled();
    fireEvent.click(deleting);
    expect(mocks.remove).toHaveBeenCalledTimes(1);

    resolveDelete?.();
    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith('project-1'));
    expect(mocks.remove).toHaveBeenCalledTimes(1);
  });

  it('shows an error and keeps the dialog open when deletion fails', async () => {
    mocks.remove
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValueOnce(undefined);
    const { onOpenChange, onDeleted } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    expect(await screen.findByText('delete.error.title')).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalledWith(false);

    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith('project-1'));
    expect(mocks.remove).toHaveBeenCalledTimes(2);
  });

  it('shows a session expired message on 401', async () => {
    mocks.remove.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });
    renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    expect(
      await screen.findByText('delete.error.unauthorized'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('delete.error.not_found'),
    ).not.toBeInTheDocument();
  });

  it('shows a not found message on 404', async () => {
    mocks.remove.mockRejectedValue({
      response: {
        status: 404,
        data: { error_code: 'NOVEL_PROJECT_NOT_FOUND' },
      },
    });
    renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'delete.confirm' }));

    expect(
      await screen.findByText('delete.error.not_found'),
    ).toBeInTheDocument();
  });
});
