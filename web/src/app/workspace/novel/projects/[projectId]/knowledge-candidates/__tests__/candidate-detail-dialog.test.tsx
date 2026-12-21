import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type {
  NovelAliasCandidate,
  NovelEntityCandidate,
  NovelEvidenceSummary,
  NovelRelationshipCandidate,
} from '@/lib/api/novel-knowledge';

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

import { CandidateDetailDialog } from '../candidate-detail-dialog';

function evidence(
  overrides: Partial<NovelEvidenceSummary> = {},
): NovelEvidenceSummary {
  return {
    evidence_id: 'evidence-1',
    chapter_id: 'chapter-1',
    chapter_title: 'Chapter One',
    revision_id: 'revision-1',
    revision_number: 1,
    evidence_type: 'QUOTE',
    analysis_source: 'LLM',
    link_type: 'DIRECT',
    quote: 'First evidence quote.',
    span_start: 10,
    span_end: 25,
    validity_status: 'VALID',
    ...overrides,
  };
}

const entityCandidate: NovelEntityCandidate = {
  candidate_type: 'entity',
  id: 'entity-1',
  review_status: 'CANDIDATE',
  row_version: 7,
  gmt_created: '2026-12-20T10:00:00Z',
  evidence_count: 2,
  evidence: [
    evidence(),
    evidence({
      evidence_id: 'evidence-2',
      chapter_id: 'chapter-2',
      chapter_title: 'Chapter Two',
      revision_id: 'revision-2',
      revision_number: 2,
      quote: 'Second evidence quote.',
      span_start: 30,
      span_end: 40,
    }),
  ],
  name: 'Alpha',
  entity_type: 'CHARACTER',
  description: 'The protagonist of the story.',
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
  context_hint: 'Used by close friends',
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
  description: 'They trust each other.',
  confidence: 0.5,
  state: 'ACTIVE',
  narrative_from_chapter_id: 'chapter-9',
  narrative_from_revision_id: 'revision-9',
};

function renderDetail(
  candidate:
    | NovelEntityCandidate
    | NovelAliasCandidate
    | NovelRelationshipCandidate,
  actionsDisabled = false,
) {
  const onOpenChange = vi.fn();
  const onReview = vi.fn();

  render(
    <CandidateDetailDialog
      candidate={candidate}
      actionsDisabled={actionsDisabled}
      onOpenChange={onOpenChange}
      onReview={onReview}
    />,
  );

  return { onOpenChange, onReview };
}

describe('CandidateDetailDialog', () => {
  it('renders the entity detail fields and review metadata', () => {
    renderDetail(entityCandidate);

    expect(screen.getByText('details.title')).toBeInTheDocument();
    expect(screen.getAllByText('Alpha').length).toBeGreaterThan(0);
    expect(screen.getByText('CHARACTER')).toBeInTheDocument();
    expect(
      screen.getByText('The protagonist of the story.'),
    ).toBeInTheDocument();
    expect(screen.getByText('75%')).toBeInTheDocument();
    expect(screen.getByText('review_status.CANDIDATE')).toBeInTheDocument();
    expect(screen.getByText('details.row_version')).toBeInTheDocument();
    expect(screen.getByText('7')).toBeInTheDocument();
    expect(screen.getByText('2026-12-20T10:00:00.000Z')).toBeInTheDocument();
  });

  it('renders the alias detail fields', () => {
    renderDetail(aliasCandidate);

    expect(screen.getAllByText('Little A').length).toBeGreaterThan(0);
    expect(screen.getByText('NICKNAME')).toBeInTheDocument();
    expect(screen.getByText('Alpha')).toBeInTheDocument();
    expect(screen.getByText('entity-1')).toBeInTheDocument();
    expect(screen.getByText('Used by close friends')).toBeInTheDocument();
    expect(screen.getByText('ACTIVE')).toBeInTheDocument();
  });

  it('renders the relationship detail fields', () => {
    renderDetail(relationshipCandidate);

    expect(screen.getByText('ALLY')).toBeInTheDocument();
    expect(screen.getByText('Alpha (entity-1)')).toBeInTheDocument();
    expect(screen.getByText('Beta (entity-2)')).toBeInTheDocument();
    expect(screen.getByText('details.yes')).toBeInTheDocument();
    expect(screen.getByText('They trust each other.')).toBeInTheDocument();
    expect(screen.getByText('50%')).toBeInTheDocument();
    expect(screen.getByText('chapter-9')).toBeInTheDocument();
    expect(screen.getByText('revision-9')).toBeInTheDocument();
  });

  it('renders every evidence item with its metadata', () => {
    renderDetail(entityCandidate);

    expect(screen.getByText('First evidence quote.')).toBeInTheDocument();
    expect(screen.getByText('Second evidence quote.')).toBeInTheDocument();
    expect(screen.getByText('Chapter One (chapter-1)')).toBeInTheDocument();
    expect(screen.getByText('Chapter Two (chapter-2)')).toBeInTheDocument();
    expect(screen.getByText('#1 (revision-1)')).toBeInTheDocument();
    expect(screen.getByText('#2 (revision-2)')).toBeInTheDocument();
    expect(screen.getAllByText('LLM').length).toBe(2);
    expect(screen.getAllByText('VALID').length).toBe(2);
    expect(screen.getByText('10 - 25')).toBeInTheDocument();
    expect(screen.getByText('30 - 40')).toBeInTheDocument();
  });

  it('shows an explicit empty state when there is no evidence', () => {
    renderDetail(aliasCandidate);

    expect(screen.getByText('details.no_evidence_title')).toBeInTheDocument();
    expect(
      screen.getByText('details.no_evidence_description'),
    ).toBeInTheDocument();
  });

  it('collapses long text and lets the reviewer expand and collapse it', () => {
    const longQuote = 'A'.repeat(220);
    renderDetail({
      ...entityCandidate,
      evidence: [evidence({ quote: longQuote })],
    });

    const paragraph = screen.getByText(longQuote);
    expect(paragraph).toHaveClass('line-clamp-3');

    fireEvent.click(screen.getByRole('button', { name: 'details.expand' }));
    expect(screen.getByText(longQuote)).not.toHaveClass('line-clamp-3');

    fireEvent.click(screen.getByRole('button', { name: 'details.collapse' }));
    expect(screen.getByText(longQuote)).toHaveClass('line-clamp-3');
  });

  it('offers the review actions for CANDIDATE rows', () => {
    const { onReview } = renderDetail(entityCandidate);

    fireEvent.click(
      screen.getByRole('button', { name: 'details.actions.confirm' }),
    );
    expect(onReview).toHaveBeenCalledWith('confirm');

    fireEvent.click(
      screen.getByRole('button', { name: 'details.actions.edit_confirm' }),
    );
    expect(onReview).toHaveBeenCalledWith('edit');

    fireEvent.click(
      screen.getByRole('button', { name: 'details.actions.reject' }),
    );
    expect(onReview).toHaveBeenCalledWith('reject');
  });

  it('hides review actions for non-CANDIDATE rows', () => {
    renderDetail({ ...entityCandidate, review_status: 'CONFIRMED' });

    expect(
      screen.queryByRole('button', { name: 'details.actions.confirm' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'details.actions.edit_confirm' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'details.actions.reject' }),
    ).not.toBeInTheDocument();
  });

  it('disables review actions while the list is refreshing', () => {
    renderDetail(entityCandidate, true);

    expect(
      screen.getByRole('button', { name: 'details.actions.confirm' }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'details.actions.edit_confirm' }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'details.actions.reject' }),
    ).toBeDisabled();
  });

  it('closes the dialog from the footer', () => {
    const { onOpenChange } = renderDetail(entityCandidate);

    fireEvent.click(screen.getByRole('button', { name: 'details.close' }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});
