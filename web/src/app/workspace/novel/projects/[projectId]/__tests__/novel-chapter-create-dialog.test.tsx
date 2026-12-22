import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NovelChapterItem } from '@/lib/api/novel-projects';

const mocks = vi.hoisted(() => ({
  create: vi.fn(),
  success: vi.fn(),
}));

vi.mock('@/lib/api/novel-projects', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-projects')>();
  return {
    ...actual,
    createNovelChapter: mocks.create,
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

import { NovelChapterCreateDialog } from '../novel-chapter-create-dialog';

const chapter: NovelChapterItem = {
  id: 'nc-created',
  project_id: 'project-1',
  volume_id: null,
  chapter_number: 1,
  title: 'Opening',
  summary: null,
  status: 'DRAFT',
  current_revision_id: null,
  word_count: 0,
  sort_order: 1,
  gmt_created: '2026-12-21T10:00:00Z',
  gmt_updated: '2026-12-21T10:00:00Z',
};

function renderDialog() {
  const onOpenChange = vi.fn();
  const onCreated = vi.fn();

  render(
    <NovelChapterCreateDialog
      open
      onOpenChange={onOpenChange}
      projectId="project-1"
      onCreated={onCreated}
    />,
  );

  return { onOpenChange, onCreated };
}

function fillTitle(value: string) {
  fireEvent.change(screen.getByLabelText('chapters.create.fields.title'), {
    target: { value },
  });
}

function submit() {
  fireEvent.click(
    screen.getByRole('button', { name: 'chapters.create.submit' }),
  );
}

describe('NovelChapterCreateDialog', () => {
  beforeEach(() => {
    mocks.create.mockReset();
    mocks.success.mockReset();
  });

  it('renders every chapter field', () => {
    renderDialog();

    expect(
      screen.getByLabelText('chapters.create.fields.title'),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText('chapters.create.fields.chapter_number'),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText('chapters.create.fields.sort_order'),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText('chapters.create.fields.summary'),
    ).toBeInTheDocument();
  });

  it('requires a title', async () => {
    renderDialog();

    submit();

    expect(
      await screen.findByText('chapters.create.validation.title_required'),
    ).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it('rejects a title longer than the backend limit', async () => {
    renderDialog();

    fillTitle('x'.repeat(513));
    submit();

    expect(
      await screen.findByText('chapters.create.validation.title_too_long'),
    ).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it('rejects invalid numeric fields', async () => {
    renderDialog();

    fillTitle('Chapter');
    fireEvent.change(
      screen.getByLabelText('chapters.create.fields.chapter_number'),
      { target: { value: '0' } },
    );
    fireEvent.change(
      screen.getByLabelText('chapters.create.fields.sort_order'),
      { target: { value: '-1' } },
    );
    submit();

    expect(
      await screen.findByText(
        'chapters.create.validation.chapter_number_invalid',
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText('chapters.create.validation.sort_order_invalid'),
    ).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it('omits empty optional fields from the payload', async () => {
    mocks.create.mockResolvedValue(chapter);
    const { onCreated, onOpenChange } = renderDialog();

    fillTitle('  Opening  ');
    fireEvent.change(screen.getByLabelText('chapters.create.fields.summary'), {
      target: { value: '   ' },
    });
    submit();

    await waitFor(() =>
      expect(mocks.create).toHaveBeenCalledWith('project-1', {
        title: 'Opening',
      }),
    );
    expect(mocks.success).toHaveBeenCalledWith('chapters.create.success');
    expect(onCreated).toHaveBeenCalledWith(chapter);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('sends optional numbers when they are filled in', async () => {
    mocks.create.mockResolvedValue(chapter);
    renderDialog();

    fillTitle('Opening');
    fireEvent.change(
      screen.getByLabelText('chapters.create.fields.chapter_number'),
      { target: { value: '3' } },
    );
    fireEvent.change(
      screen.getByLabelText('chapters.create.fields.sort_order'),
      { target: { value: '0' } },
    );
    fireEvent.change(screen.getByLabelText('chapters.create.fields.summary'), {
      target: { value: ' It begins. ' },
    });
    submit();

    await waitFor(() =>
      expect(mocks.create).toHaveBeenCalledWith('project-1', {
        title: 'Opening',
        summary: 'It begins.',
        chapter_number: 3,
        sort_order: 0,
      }),
    );
  });

  it('prevents duplicate submissions while the request is pending', async () => {
    mocks.create.mockReturnValue(new Promise(() => {}));
    renderDialog();

    fillTitle('Opening');
    submit();

    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    const pendingSubmit = screen.getByRole('button', {
      name: 'chapters.create.submitting',
    });
    expect(pendingSubmit).toBeDisabled();

    fireEvent.click(pendingSubmit);

    expect(mocks.create).toHaveBeenCalledTimes(1);
  });

  it('keeps the form values and shows the error when creation fails', async () => {
    mocks.create.mockRejectedValue({
      response: { status: 500, data: { message: 'boom' } },
    });
    const { onOpenChange } = renderDialog();

    fillTitle('Opening');
    submit();

    expect(
      await screen.findByText('chapters.create.error.title'),
    ).toBeInTheDocument();
    expect(screen.getByText('boom')).toBeInTheDocument();
    expect(screen.getByLabelText('chapters.create.fields.title')).toHaveValue(
      'Opening',
    );
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
    expect(mocks.success).not.toHaveBeenCalled();
  });

  it('shows a session expired message on 401', async () => {
    mocks.create.mockRejectedValue({
      response: { status: 401, data: { detail: 'Unauthorized' } },
    });
    renderDialog();

    fillTitle('Opening');
    submit();

    expect(
      await screen.findByText('chapters.create.error.unauthorized'),
    ).toBeInTheDocument();
  });

  it('closes without calling the API when cancelled', () => {
    const { onOpenChange } = renderDialog();

    fireEvent.click(
      screen.getByRole('button', { name: 'chapters.create.cancel' }),
    );

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.create).not.toHaveBeenCalled();
  });
});
