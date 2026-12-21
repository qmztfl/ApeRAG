import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type {
  NovelAliasCandidate,
  NovelCandidateReviewResponse,
  NovelEntityCandidate,
  NovelRelationshipCandidate,
  NovelReviewDecision,
} from '@/lib/api/novel-knowledge';

const mocks = vi.hoisted(() => ({
  review: vi.fn(),
}));

vi.mock('@/lib/api/novel-knowledge', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/api/novel-knowledge')>();
  return {
    ...actual,
    reviewNovelKnowledgeCandidate: mocks.review,
  };
});

const translations = vi.hoisted(() => ({
  t: (key: string) => key,
}));

vi.mock('next-intl', () => ({
  useTranslations: () => translations.t,
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn() },
}));

import { CandidateReviewDialog } from '../candidate-review-dialog';

const entityCandidate: NovelEntityCandidate = {
  candidate_type: 'entity',
  id: 'entity-1',
  review_status: 'CANDIDATE',
  row_version: 3,
  gmt_created: '2026-12-20T10:00:00Z',
  evidence_count: 1,
  evidence: [],
  name: 'Alpha',
  entity_type: 'CHARACTER',
  description: 'Original description',
  confidence: 0.75,
  reviewed_by: null,
  reviewed_at: null,
  review_note: null,
};

const aliasCandidate: NovelAliasCandidate = {
  candidate_type: 'alias',
  id: 'alias-1',
  review_status: 'CANDIDATE',
  row_version: 2,
  gmt_created: '2026-12-20T11:00:00Z',
  evidence_count: 0,
  evidence: [],
  entity_id: 'entity-1',
  entity_name: 'Alpha',
  alias_text: 'Little A',
  alias_type: 'NICKNAME',
  description: null,
  context_hint: 'Used by friends',
  state: 'ACTIVE',
};

const relationshipCandidate: NovelRelationshipCandidate = {
  candidate_type: 'relationship',
  id: 'relationship-1',
  review_status: 'CANDIDATE',
  row_version: 4,
  gmt_created: '2026-12-20T12:00:00Z',
  evidence_count: 0,
  evidence: [],
  relationship_type: 'ALLY',
  source_entity_id: 'entity-1',
  source_entity_name: 'Alpha',
  target_entity_id: 'entity-2',
  target_entity_name: 'Beta',
  is_directed: true,
  description: null,
  confidence: 0.5,
  state: 'ACTIVE',
  narrative_from_chapter_id: null,
  narrative_from_revision_id: null,
};

function reviewResponse(
  candidate:
    | NovelEntityCandidate
    | NovelAliasCandidate
    | NovelRelationshipCandidate,
  decision: NovelReviewDecision = 'CONFIRM',
): NovelCandidateReviewResponse {
  return {
    candidate_type: candidate.candidate_type,
    id: candidate.id,
    project_id: 'proj-1',
    review_status: decision === 'CONFIRM' ? 'CONFIRMED' : 'REJECTED',
    row_version: candidate.row_version + 1,
    decision,
  };
}

function renderDialog(
  candidate:
    | NovelEntityCandidate
    | NovelAliasCandidate
    | NovelRelationshipCandidate,
  mode: 'confirm' | 'reject' | 'edit' = 'confirm',
) {
  const onOpenChange = vi.fn();
  const onReviewed = vi.fn();
  const onRefresh = vi.fn();

  render(
    <CandidateReviewDialog
      projectId="proj-1"
      candidate={candidate}
      mode={mode}
      onOpenChange={onOpenChange}
      onReviewed={onReviewed}
      onRefresh={onRefresh}
    />,
  );

  return { onOpenChange, onReviewed, onRefresh };
}

describe('CandidateReviewDialog', () => {
  beforeEach(() => {
    mocks.review.mockReset();
  });

  it('confirms an entity with the row version from the list', async () => {
    mocks.review.mockResolvedValueOnce(reviewResponse(entityCandidate));
    const { onReviewed, onOpenChange } = renderDialog(entityCandidate);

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
          expected_row_version: 3,
        },
      ),
    );
    await waitFor(() => expect(onReviewed).toHaveBeenCalledTimes(1));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('rejects an entity and sends the optional review note', async () => {
    mocks.review.mockResolvedValueOnce(
      reviewResponse(entityCandidate, 'REJECT'),
    );
    renderDialog(entityCandidate, 'reject');

    fireEvent.change(screen.getByLabelText('review.note_label'), {
      target: { value: 'duplicated candidate' },
    });
    fireEvent.click(
      screen.getByRole('button', { name: 'review.reject_submit' }),
    );

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith(
        'proj-1',
        'entity',
        'entity-1',
        {
          decision: 'REJECT',
          expected_row_version: 3,
          review_note: 'duplicated candidate',
        },
      ),
    );
  });

  it('submits only the edited entity fields in one confirm request', async () => {
    mocks.review.mockResolvedValueOnce(reviewResponse(entityCandidate));
    renderDialog(entityCandidate, 'edit');

    fireEvent.change(screen.getByLabelText('fields.name'), {
      target: { value: 'Alpha Prime' },
    });
    fireEvent.change(screen.getByLabelText('fields.description'), {
      target: { value: 'Updated description' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'review.edit_submit' }));

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith(
        'proj-1',
        'entity',
        'entity-1',
        {
          decision: 'CONFIRM',
          expected_row_version: 3,
          changes: {
            name: 'Alpha Prime',
            description: 'Updated description',
          },
        },
      ),
    );
  });

  it('does not submit when nothing was edited', async () => {
    renderDialog(entityCandidate, 'edit');

    fireEvent.click(screen.getByRole('button', { name: 'review.edit_submit' }));

    expect(await screen.findByText('review.no_changes')).toBeInTheDocument();
    expect(mocks.review).not.toHaveBeenCalled();
  });

  it('validates the JSON attributes before submitting', async () => {
    renderDialog(entityCandidate, 'edit');

    fireEvent.change(screen.getByLabelText('fields.attributes'), {
      target: { value: 'not-json' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'review.edit_submit' }));

    expect(
      await screen.findByText('validation.json_object'),
    ).toBeInTheDocument();
    expect(mocks.review).not.toHaveBeenCalled();
  });

  it('requires a non-empty entity name', async () => {
    renderDialog(entityCandidate, 'edit');

    fireEvent.change(screen.getByLabelText('fields.name'), {
      target: { value: '   ' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'review.edit_submit' }));

    expect(await screen.findByText('validation.required')).toBeInTheDocument();
    expect(mocks.review).not.toHaveBeenCalled();
  });

  it('confirms an alias through the alias endpoint without a review note', async () => {
    mocks.review.mockResolvedValueOnce(reviewResponse(aliasCandidate));
    renderDialog(aliasCandidate);

    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith('proj-1', 'alias', 'alias-1', {
        decision: 'CONFIRM',
        expected_row_version: 2,
      }),
    );
  });

  it('rejects an alias through the alias endpoint', async () => {
    mocks.review.mockResolvedValueOnce(
      reviewResponse(aliasCandidate, 'REJECT'),
    );
    renderDialog(aliasCandidate, 'reject');

    fireEvent.click(
      screen.getByRole('button', { name: 'review.reject_submit' }),
    );

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith('proj-1', 'alias', 'alias-1', {
        decision: 'REJECT',
        expected_row_version: 2,
      }),
    );
  });

  it('edits and confirms an alias with only changed fields', async () => {
    mocks.review.mockResolvedValueOnce(reviewResponse(aliasCandidate));
    renderDialog(aliasCandidate, 'edit');

    fireEvent.change(screen.getByLabelText('fields.alias_text'), {
      target: { value: 'Little Alpha' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'review.edit_submit' }));

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith('proj-1', 'alias', 'alias-1', {
        decision: 'CONFIRM',
        expected_row_version: 2,
        changes: { alias_text: 'Little Alpha' },
      }),
    );
  });

  it('confirms a relationship through the relationship endpoint', async () => {
    mocks.review.mockResolvedValueOnce(reviewResponse(relationshipCandidate));
    renderDialog(relationshipCandidate);

    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith(
        'proj-1',
        'relationship',
        'relationship-1',
        {
          decision: 'CONFIRM',
          expected_row_version: 4,
        },
      ),
    );
  });

  it('rejects a relationship through the relationship endpoint', async () => {
    mocks.review.mockResolvedValueOnce(
      reviewResponse(relationshipCandidate, 'REJECT'),
    );
    renderDialog(relationshipCandidate, 'reject');

    fireEvent.click(
      screen.getByRole('button', { name: 'review.reject_submit' }),
    );

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith(
        'proj-1',
        'relationship',
        'relationship-1',
        {
          decision: 'REJECT',
          expected_row_version: 4,
        },
      ),
    );
  });

  it('edits and confirms a relationship with only changed fields', async () => {
    mocks.review.mockResolvedValueOnce(reviewResponse(relationshipCandidate));
    renderDialog(relationshipCandidate, 'edit');

    fireEvent.change(screen.getByLabelText('fields.description'), {
      target: { value: 'They trust each other' },
    });
    fireEvent.change(screen.getByLabelText('fields.confidence'), {
      target: { value: '0.9' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'review.edit_submit' }));

    await waitFor(() =>
      expect(mocks.review).toHaveBeenCalledWith(
        'proj-1',
        'relationship',
        'relationship-1',
        {
          decision: 'CONFIRM',
          expected_row_version: 4,
          changes: {
            description: 'They trust each other',
            confidence: 0.9,
          },
        },
      ),
    );
  });

  it('shows a conflict message and refreshes instead of retrying on 409', async () => {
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
    const { onRefresh } = renderDialog(entityCandidate);

    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    expect(
      await screen.findByText('review.conflict_title'),
    ).toBeInTheDocument();
    expect(screen.getByText('review.conflict_description')).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'review.conflict_refresh' }),
    );

    expect(onRefresh).toHaveBeenCalledTimes(1);
    expect(mocks.review).toHaveBeenCalledTimes(1);
  });

  it('shows the backend business error message on 400', async () => {
    mocks.review.mockRejectedValueOnce({
      response: {
        status: 400,
        data: {
          success: false,
          error_code: 'NOVEL_INVALID_OPERATION',
          message: 'entity cannot be confirmed without valid evidence',
        },
      },
    });
    renderDialog(entityCandidate);

    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    expect(
      await screen.findByText(
        'entity cannot be confirmed without valid evidence',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('review.error_title')).toBeInTheDocument();
  });

  it('shows a session-expired message on 401', async () => {
    mocks.review.mockRejectedValueOnce({
      response: { status: 401, data: { detail: 'Not authenticated' } },
    });
    renderDialog(entityCandidate);

    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    expect(
      await screen.findByText('review.unauthorized_title'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('review.unauthorized_description'),
    ).toBeInTheDocument();
  });

  it('prevents duplicate submissions while the request is pending', async () => {
    let resolveReview:
      | ((value: NovelCandidateReviewResponse) => void)
      | undefined;
    mocks.review.mockReturnValue(
      new Promise((resolve) => {
        resolveReview = resolve;
      }),
    );
    renderDialog(entityCandidate);

    const submit = screen.getByRole('button', {
      name: 'review.confirm_submit',
    });
    fireEvent.click(submit);
    fireEvent.click(submit);

    expect(mocks.review).toHaveBeenCalledTimes(1);

    resolveReview?.(reviewResponse(entityCandidate));
    await waitFor(() => expect(mocks.review).toHaveBeenCalledTimes(1));
  });

  it('does not send a request when the dialog is cancelled', () => {
    const { onOpenChange } = renderDialog(entityCandidate);

    fireEvent.click(screen.getByRole('button', { name: 'review.cancel' }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.review).not.toHaveBeenCalled();
  });

  it('keeps the dialog open while the review request is pending', async () => {
    let resolveReview:
      | ((value: NovelCandidateReviewResponse) => void)
      | undefined;
    mocks.review.mockReturnValue(
      new Promise((resolve) => {
        resolveReview = resolve;
      }),
    );
    const { onOpenChange } = renderDialog(entityCandidate);

    fireEvent.click(
      screen.getByRole('button', { name: 'review.confirm_submit' }),
    );

    const cancel = screen.getByRole('button', { name: 'review.cancel' });
    expect(cancel).toBeDisabled();
    fireEvent.click(cancel);
    expect(onOpenChange).not.toHaveBeenCalledWith(false);

    resolveReview?.(reviewResponse(entityCandidate));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });
});
