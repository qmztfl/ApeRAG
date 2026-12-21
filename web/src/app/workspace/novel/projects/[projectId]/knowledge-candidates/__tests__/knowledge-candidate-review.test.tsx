import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelAliasCandidate,
  NovelCandidateQueryResult,
  NovelEntityCandidate,
} from '@/lib/api/novel-knowledge';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  review: vi.fn(),
}));

vi.mock('@/lib/api/novel-knowledge', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-knowledge')>();
  return {
    ...actual,
    listNovelKnowledgeCandidates: mocks.list,
    reviewNovelKnowledgeCandidate: mocks.review,
  };
});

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

import { KnowledgeCandidateReview } from '../knowledge-candidate-review';

const entityCandidate: NovelEntityCandidate = {
  candidate_type: 'entity',
  id: 'entity-1',
  review_status: 'CANDIDATE',
  row_version: 1,
  gmt_created: '2026-12-20T10:00:00Z',
  evidence_count: 1,
  evidence: [
    {
      evidence_id: 'evidence-1',
      chapter_id: 'chapter-1',
      chapter_title: 'Chapter One',
      revision_id: 'revision-1',
      revision_number: 1,
      evidence_type: 'QUOTE',
      analysis_source: 'AI',
      link_type: 'DIRECT',
      quote: 'Alpha appeared.',
      span_start: 0,
      span_end: 15,
      validity_status: 'VALID',
    },
  ],
  name: 'Alpha',
  entity_type: 'CHARACTER',
  description: null,
  confidence: 0.75,
  reviewed_by: null,
  reviewed_at: null,
  review_note: null,
};

const aliasCandidate: NovelAliasCandidate = {
  candidate_type: 'alias',
  id: 'alias-1',
  review_status: 'CANDIDATE',
  row_version: 1,
  gmt_created: '2026-12-20T11:00:00Z',
  evidence_count: 0,
  evidence: [],
  entity_id: 'entity-1',
  entity_name: 'Alpha',
  alias_text: 'Little A',
  alias_type: 'NICKNAME',
  description: null,
  context_hint: null,
  state: 'ACTIVE',
};

function queryResult<T>(
  items: T[],
  overrides: Partial<NovelCandidateQueryResult<T>> = {},
): NovelCandidateQueryResult<T> {
  return {
    candidate_type: 'entity',
    review_status: 'CANDIDATE',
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

describe('KnowledgeCandidateReview', () => {
  beforeEach(() => {
    mocks.list.mockReset();
    mocks.review.mockReset();
  });

  it('shows the loading state while the first request is pending', () => {
    mocks.list.mockReturnValue(new Promise(() => {}));

    render(<KnowledgeCandidateReview projectId="proj-1" />);

    expect(screen.getByText('loading')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveAttribute('aria-busy', 'true');
  });

  it('loads entities for the current project and renders the core fields', async () => {
    mocks.list.mockResolvedValue(queryResult([entityCandidate]));

    render(<KnowledgeCandidateReview projectId="proj-1" />);

    expect(await screen.findByText('Alpha')).toBeInTheDocument();
    expect(screen.getByText('CHARACTER')).toBeInTheDocument();
    expect(screen.getByText('75%')).toBeInTheDocument();
    expect(screen.getByText('Alpha appeared.')).toBeInTheDocument();
    expect(screen.getByText('Chapter One')).toBeInTheDocument();
    expect(
      screen.getAllByText('review_status.CANDIDATE').length,
    ).toBeGreaterThan(0);
    expect(mocks.list).toHaveBeenCalledWith(
      'proj-1',
      'entity',
      expect.objectContaining({
        review_status: 'CANDIDATE',
        page: 1,
        page_size: 20,
      }),
      expect.anything(),
    );
  });

  it('reloads the list when the candidate type changes', async () => {
    mocks.list.mockResolvedValue(queryResult([aliasCandidate]));

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Little A');

    fireEvent.mouseDown(screen.getByRole('tab', { name: 'tabs.alias' }), {
      button: 0,
    });

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'proj-1',
        'alias',
        expect.objectContaining({ page: 1 }),
        expect.anything(),
      ),
    );
  });

  it('reloads the list when the review status filter changes', async () => {
    mocks.list.mockResolvedValue(queryResult([entityCandidate]));

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(
      screen.getByRole('button', { name: 'review_status.REJECTED' }),
    );

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'proj-1',
        'entity',
        expect.objectContaining({ review_status: 'REJECTED', page: 1 }),
        expect.anything(),
      ),
    );
  });

  it('sends the chapter filter to the backend', async () => {
    mocks.list.mockResolvedValue(queryResult([entityCandidate]));

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.change(screen.getByLabelText('filters.chapter_id'), {
      target: { value: 'chapter-1' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'filters.apply' }));

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'proj-1',
        'entity',
        expect.objectContaining({ chapter_id: 'chapter-1', page: 1 }),
        expect.anything(),
      ),
    );
  });

  it('uses backend pagination when moving to the next page', async () => {
    mocks.list.mockResolvedValue(
      queryResult([entityCandidate], {
        total: 40,
        total_pages: 2,
        has_next: true,
      }),
    );

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'pagination.next' }));

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'proj-1',
        'entity',
        expect.objectContaining({ page: 2 }),
        expect.anything(),
      ),
    );
  });

  it('shows the empty state when no candidates match', async () => {
    mocks.list.mockResolvedValue(queryResult([]));

    render(<KnowledgeCandidateReview projectId="proj-1" />);

    expect(await screen.findByText('empty.title')).toBeInTheDocument();
    expect(screen.getByText('empty.description')).toBeInTheDocument();
  });

  it('shows an error and retries the request', async () => {
    mocks.list
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(queryResult([entityCandidate]));

    render(<KnowledgeCandidateReview projectId="proj-1" />);

    expect(await screen.findByText('error.title')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'error.retry' }));

    expect(await screen.findByText('Alpha')).toBeInTheDocument();
    expect(mocks.list).toHaveBeenCalledTimes(2);
  });

  it('hides review actions for candidates that are not CANDIDATE', async () => {
    mocks.list.mockResolvedValue(
      queryResult([{ ...entityCandidate, review_status: 'CONFIRMED' }]),
    );

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    expect(
      screen.queryByRole('button', { name: 'actions.confirm' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'actions.edit_confirm' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'actions.reject' }),
    ).not.toBeInTheDocument();
  });

  it('refreshes the list after a successful review', async () => {
    mocks.list.mockResolvedValue(queryResult([entityCandidate]));
    mocks.review.mockResolvedValue({
      candidate_type: 'entity',
      id: 'entity-1',
      project_id: 'proj-1',
      review_status: 'CONFIRMED',
      row_version: 2,
      decision: 'CONFIRM',
    });

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'actions.confirm' }));
    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    await waitFor(() => expect(mocks.review).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));
  });

  it('opens the detail dialog for candidates that are not CANDIDATE', async () => {
    mocks.list.mockResolvedValue(
      queryResult([{ ...entityCandidate, review_status: 'CONFIRMED' }]),
    );

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'actions.details' }));

    expect(screen.getByText('details.title')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'details.actions.confirm' }),
    ).not.toBeInTheDocument();
  });

  it('reviews from the detail dialog with the row version of the row snapshot', async () => {
    mocks.list.mockResolvedValue(queryResult([entityCandidate]));
    mocks.review.mockResolvedValue({
      candidate_type: 'entity',
      id: 'entity-1',
      project_id: 'proj-1',
      review_status: 'CONFIRMED',
      row_version: 2,
      decision: 'CONFIRM',
    });

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'actions.details' }));
    fireEvent.click(
      screen.getByRole('button', { name: 'details.actions.confirm' }),
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith(
        'proj-1',
        'entity',
        'entity-1',
        {
          decision: 'CONFIRM',
          expected_row_version: 1,
        },
      ),
    );
    await waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));

    // The detail dialog comes back and is kept in sync with the refreshed row.
    expect(await screen.findByText('details.title')).toBeInTheDocument();
  });

  it('shows the conflict prompt when reviewing from detail and refreshes', async () => {
    mocks.list.mockResolvedValue(queryResult([entityCandidate]));
    mocks.review.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          success: false,
          error_code: 'NOVEL_REVIEW_CONFLICT',
          message: 'concurrent review detected; reload and retry',
        },
      },
    });

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'actions.details' }));
    fireEvent.click(
      screen.getByRole('button', { name: 'details.actions.confirm' }),
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    expect(
      await screen.findByText('review.conflict_title'),
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'review.conflict_refresh' }),
    );

    expect(mocks.review).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('details.title')).toBeInTheDocument();
  });

  it('exposes the active review status filter state', async () => {
    mocks.list.mockResolvedValue(queryResult([entityCandidate]));

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    const candidateFilter = screen.getByRole('button', {
      name: 'review_status.CANDIDATE',
    });
    const allFilter = screen.getByRole('button', { name: 'review_status.all' });

    expect(candidateFilter).toHaveAttribute('aria-pressed', 'true');
    expect(allFilter).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(allFilter);

    await waitFor(() =>
      expect(allFilter).toHaveAttribute('aria-pressed', 'true'),
    );
    expect(candidateFilter).toHaveAttribute('aria-pressed', 'false');
  });

  it('resets to the first page when a filter changes', async () => {
    mocks.list
      .mockResolvedValueOnce(
        queryResult([entityCandidate], {
          total: 21,
          total_pages: 2,
          has_next: true,
        }),
      )
      .mockResolvedValue(
        queryResult([entityCandidate], {
          page: 2,
          total: 21,
          total_pages: 2,
          has_prev: true,
        }),
      );

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'pagination.next' }));
    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'proj-1',
        'entity',
        expect.objectContaining({ page: 2 }),
        expect.anything(),
      ),
    );

    fireEvent.click(
      screen.getByRole('button', { name: 'review_status.REJECTED' }),
    );

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'proj-1',
        'entity',
        expect.objectContaining({ page: 1, review_status: 'REJECTED' }),
        expect.anything(),
      ),
    );
  });

  it('falls back to the previous page when a review empties the last page', async () => {
    const pageTwoCandidate = {
      ...entityCandidate,
      id: 'entity-2',
      name: 'Beta',
    };
    mocks.list
      .mockResolvedValueOnce(
        queryResult([entityCandidate], {
          total: 21,
          total_pages: 2,
          has_next: true,
        }),
      )
      .mockResolvedValueOnce(
        queryResult([pageTwoCandidate], {
          page: 2,
          total: 21,
          total_pages: 2,
          has_prev: true,
        }),
      )
      .mockResolvedValueOnce(
        queryResult([], { page: 2, total: 20, total_pages: 1 }),
      )
      .mockResolvedValue(queryResult([entityCandidate], { total: 20 }));
    mocks.review.mockResolvedValue({
      candidate_type: 'entity',
      id: 'entity-2',
      project_id: 'proj-1',
      review_status: 'CONFIRMED',
      row_version: 2,
      decision: 'CONFIRM',
    });

    render(<KnowledgeCandidateReview projectId="proj-1" />);
    await screen.findByText('Alpha');

    fireEvent.click(screen.getByRole('button', { name: 'pagination.next' }));
    await screen.findByText('Beta');

    fireEvent.click(screen.getByRole('button', { name: 'actions.confirm' }));
    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    await waitFor(() =>
      expect(mocks.list).toHaveBeenLastCalledWith(
        'proj-1',
        'entity',
        expect.objectContaining({ page: 1 }),
        expect.anything(),
      ),
    );
    expect(await screen.findByText('Alpha')).toBeInTheDocument();
  });
});
