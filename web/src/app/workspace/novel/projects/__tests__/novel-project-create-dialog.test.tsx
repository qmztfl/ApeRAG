import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NovelProjectDetail } from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  create: vi.fn(),
  success: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    createNovelProject: mocks.create,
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

import { NovelProjectCreateDialog } from '../novel-project-create-dialog';

const project: NovelProjectDetail = {
  id: 'np-created',
  title: 'Alpha',
  description: null,
  genre: null,
  status: 'DRAFT',
  collection_id: null,
  gmt_created: '2026-12-21T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
  settings: {},
};

function renderDialog() {
  const onOpenChange = vi.fn();
  const onCreated = vi.fn();

  render(
    <NovelProjectCreateDialog
      open
      onOpenChange={onOpenChange}
      onCreated={onCreated}
    />,
  );

  return { onOpenChange, onCreated };
}

async function fillTitle(value = 'Alpha') {
  fireEvent.change(screen.getByLabelText('create.fields.title'), {
    target: { value },
  });
}

describe('NovelProjectCreateDialog', () => {
  beforeEach(() => {
    mocks.create.mockReset();
    mocks.success.mockReset();
  });

  it('validates that the title is required', async () => {
    renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    expect(
      await screen.findByText('create.validation.title_required'),
    ).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it('validates the title and genre lengths', async () => {
    renderDialog();

    await fillTitle('x'.repeat(257));
    fireEvent.change(screen.getByLabelText('create.fields.genre'), {
      target: { value: 'g'.repeat(65) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    expect(
      await screen.findByText('create.validation.title_too_long'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('create.validation.genre_too_long'),
    ).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it('creates a project with only the required title', async () => {
    mocks.create.mockResolvedValue(project);
    const { onOpenChange, onCreated } = renderDialog();

    await fillTitle('  Alpha  ');
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    await waitFor(() =>
      expect(mocks.create).toHaveBeenCalledWith({
        title: 'Alpha',
        description: undefined,
        genre: undefined,
      }),
    );
    expect(onCreated).toHaveBeenCalledWith(project);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.success).toHaveBeenCalledWith('create.success');
  });

  it('trims and forwards optional description and genre', async () => {
    mocks.create.mockResolvedValue(project);
    renderDialog();

    await fillTitle('Alpha');
    fireEvent.change(screen.getByLabelText('create.fields.description'), {
      target: { value: '  A story  ' },
    });
    fireEvent.change(screen.getByLabelText('create.fields.genre'), {
      target: { value: ' fantasy ' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    await waitFor(() =>
      expect(mocks.create).toHaveBeenCalledWith({
        title: 'Alpha',
        description: 'A story',
        genre: 'fantasy',
      }),
    );
  });

  it('prevents duplicate submissions while the request is pending', async () => {
    let resolveCreate: ((value: NovelProjectDetail) => void) | undefined;
    mocks.create.mockReturnValue(
      new Promise((resolve) => {
        resolveCreate = resolve;
      }),
    );
    const { onCreated } = renderDialog();

    await fillTitle('Alpha');
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    const submitting = await screen.findByRole('button', {
      name: 'create.submitting',
    });
    expect(submitting).toBeDisabled();
    fireEvent.click(submitting);
    expect(mocks.create).toHaveBeenCalledTimes(1);

    resolveCreate?.(project);
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(project));
    expect(mocks.create).toHaveBeenCalledTimes(1);
  });

  it('keeps the entered data and allows a retry after a failure', async () => {
    mocks.create
      .mockRejectedValueOnce({
        response: { status: 500, data: { message: 'boom' } },
      })
      .mockResolvedValueOnce(project);
    const { onCreated } = renderDialog();

    await fillTitle('Alpha');
    fireEvent.change(screen.getByLabelText('create.fields.description'), {
      target: { value: 'A story' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    expect(await screen.findByText('create.error.title')).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();
    expect(screen.getByLabelText('create.fields.title')).toHaveValue('Alpha');
    expect(screen.getByLabelText('create.fields.description')).toHaveValue(
      'A story',
    );

    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(project));
    expect(mocks.create).toHaveBeenCalledTimes(2);
  });

  it('shows a session expired message on 401', async () => {
    mocks.create.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });
    renderDialog();

    await fillTitle('Alpha');
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    expect(
      await screen.findByText('create.error.unauthorized'),
    ).toBeInTheDocument();
  });

  it('shows backend validation messages on 422', async () => {
    mocks.create.mockRejectedValue({
      response: {
        status: 422,
        data: { detail: [{ msg: 'title is invalid' }] },
      },
    });
    renderDialog();

    await fillTitle('Alpha');
    fireEvent.click(screen.getByRole('button', { name: 'create.submit' }));

    expect(await screen.findByText('title is invalid')).toBeInTheDocument();
  });

  it('does not submit when cancelled', () => {
    const { onOpenChange } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: 'create.cancel' }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.create).not.toHaveBeenCalled();
  });
});
