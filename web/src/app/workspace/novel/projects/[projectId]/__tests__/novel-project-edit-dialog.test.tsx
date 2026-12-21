import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NovelProjectDetail } from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  update: vi.fn(),
  success: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    updateNovelProject: mocks.update,
  };
});

const translations = vi.hoisted(() => ({
  t: (key: string) => key,
}));

vi.mock('next-intl', () => ({
  useTranslations: () => translations.t,
}));

vi.mock('sonner', () => ({
  toast: { success: mocks.success, error: vi.fn() },
}));

import { NovelProjectEditDialog } from '../novel-project-edit-dialog';

const project: NovelProjectDetail = {
  id: 'project-1',
  title: 'Alpha',
  description: 'Old description',
  genre: 'fantasy',
  status: 'DRAFT',
  collection_id: null,
  gmt_created: '2026-12-20T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
  settings: {},
};

function renderDialog(current: NovelProjectDetail = project) {
  const onOpenChange = vi.fn();
  const onUpdated = vi.fn();

  render(
    <NovelProjectEditDialog
      open
      onOpenChange={onOpenChange}
      project={current}
      onUpdated={onUpdated}
    />,
  );

  return { onOpenChange, onUpdated };
}

describe('NovelProjectEditDialog', () => {
  beforeEach(() => {
    mocks.update.mockReset();
    mocks.success.mockReset();
  });

  it('initializes the form with the current project values', () => {
    renderDialog();

    expect(screen.getByLabelText('edit.fields.title')).toHaveValue('Alpha');
    expect(screen.getByLabelText('edit.fields.description')).toHaveValue(
      'Old description',
    );
    expect(screen.getByLabelText('edit.fields.genre')).toHaveValue('fantasy');
  });

  it('validates that the title is required', async () => {
    renderDialog();

    fireEvent.change(screen.getByLabelText('edit.fields.title'), {
      target: { value: '   ' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    expect(
      await screen.findByText('edit.validation.title_required'),
    ).toBeInTheDocument();
    expect(mocks.update).not.toHaveBeenCalled();
  });

  it('validates the genre length', async () => {
    renderDialog();

    fireEvent.change(screen.getByLabelText('edit.fields.genre'), {
      target: { value: 'g'.repeat(65) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    expect(
      await screen.findByText('edit.validation.genre_too_long'),
    ).toBeInTheDocument();
    expect(mocks.update).not.toHaveBeenCalled();
  });

  it('submits a PATCH payload and reports the updated project', async () => {
    const updated = { ...project, title: 'Beta', genre: 'mystery' };
    mocks.update.mockResolvedValue(updated);
    const { onOpenChange, onUpdated } = renderDialog();

    fireEvent.change(screen.getByLabelText('edit.fields.title'), {
      target: { value: '  Beta  ' },
    });
    fireEvent.change(screen.getByLabelText('edit.fields.description'), {
      target: { value: '' },
    });
    fireEvent.change(screen.getByLabelText('edit.fields.genre'), {
      target: { value: 'mystery' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    await waitFor(() =>
      expect(mocks.update).toHaveBeenCalledWith('project-1', {
        title: 'Beta',
        description: null,
        genre: 'mystery',
      }),
    );
    expect(onUpdated).toHaveBeenCalledWith(updated);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.success).toHaveBeenCalledWith('edit.success');
  });

  it('prevents duplicate submissions while saving', async () => {
    let resolveUpdate: ((value: NovelProjectDetail) => void) | undefined;
    mocks.update.mockReturnValue(
      new Promise((resolve) => {
        resolveUpdate = resolve;
      }),
    );
    const { onUpdated } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    const saving = await screen.findByRole('button', { name: 'edit.saving' });
    expect(saving).toBeDisabled();
    fireEvent.click(saving);
    expect(mocks.update).toHaveBeenCalledTimes(1);

    resolveUpdate?.(project);
    await waitFor(() => expect(onUpdated).toHaveBeenCalledWith(project));
    expect(mocks.update).toHaveBeenCalledTimes(1);
  });

  it('keeps the entered values and allows retry after a failure', async () => {
    mocks.update
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValueOnce({ ...project, title: 'Beta' });
    const { onUpdated } = renderDialog();

    fireEvent.change(screen.getByLabelText('edit.fields.title'), {
      target: { value: 'Beta' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    expect(await screen.findByText('edit.error.title')).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();
    expect(screen.getByLabelText('edit.fields.title')).toHaveValue('Beta');

    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    await waitFor(() => expect(onUpdated).toHaveBeenCalled());
    expect(mocks.update).toHaveBeenCalledTimes(2);
  });

  it('shows a session expired message on 401', async () => {
    mocks.update.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });
    renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    expect(
      await screen.findByText('edit.error.unauthorized'),
    ).toBeInTheDocument();
  });

  it('shows backend validation messages on 422', async () => {
    mocks.update.mockRejectedValue({
      response: {
        status: 422,
        data: { detail: [{ msg: 'title is invalid' }] },
      },
    });
    renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'edit.save' }));

    expect(await screen.findByText('title is invalid')).toBeInTheDocument();
  });

  it('does not submit when cancelled', () => {
    const { onOpenChange } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'edit.cancel' }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.update).not.toHaveBeenCalled();
  });
});
