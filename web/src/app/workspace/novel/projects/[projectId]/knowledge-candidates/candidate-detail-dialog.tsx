'use client';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import type { NovelEvidenceSummary } from '@/lib/api/novel-knowledge';
import { cn } from '@/lib/utils';
import { Inbox } from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import { useState } from 'react';
import type { CandidateReviewMode } from './candidate-review-dialog';
import type { NovelCandidate } from './candidate-utils';
import { candidateDisplayName, reviewStatusVariant } from './candidate-utils';

function DetailField({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-muted-foreground text-xs">{label}</dt>
      <dd className="text-sm break-words">{children ?? '--'}</dd>
    </div>
  );
}

function CollapsibleText({ text }: { text: string }) {
  const t = useTranslations('page_novel_knowledge');
  const [expanded, setExpanded] = useState(false);
  const isLong = text.length > 180;

  return (
    <div className="space-y-1">
      <p
        className={cn(
          'text-sm break-words whitespace-pre-wrap',
          !expanded && isLong && 'line-clamp-3',
        )}
      >
        {text}
      </p>
      {isLong ? (
        <Button
          type="button"
          variant="link"
          size="sm"
          className="h-auto p-0"
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? t('details.collapse') : t('details.expand')}
        </Button>
      ) : null}
    </div>
  );
}

function EvidenceCard({ evidence }: { evidence: NovelEvidenceSummary }) {
  const t = useTranslations('page_novel_knowledge');

  const revision =
    evidence.revision_number !== null && evidence.revision_number !== undefined
      ? `#${evidence.revision_number}`
      : '--';
  const revisionWithId = evidence.revision_id
    ? `${revision} (${evidence.revision_id})`
    : revision;
  const chapter = evidence.chapter_title ?? '--';
  const chapterWithId = evidence.chapter_id
    ? `${chapter} (${evidence.chapter_id})`
    : chapter;
  const span =
    evidence.span_start !== null &&
    evidence.span_start !== undefined &&
    evidence.span_end !== null &&
    evidence.span_end !== undefined
      ? `${evidence.span_start} - ${evidence.span_end}`
      : '--';

  return (
    <div className="space-y-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">
          {t('details.evidence_excerpt')}
        </span>
        <Badge variant="outline">{evidence.evidence_type}</Badge>
      </div>

      {evidence.quote ? (
        <CollapsibleText text={evidence.quote} />
      ) : (
        <p className="text-muted-foreground text-sm">
          {t('details.evidence_no_excerpt')}
        </p>
      )}

      <dl className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <DetailField label={t('details.chapter')}>{chapterWithId}</DetailField>
        <DetailField label={t('details.revision')}>
          {revisionWithId}
        </DetailField>
        <DetailField label={t('details.analysis_source')}>
          {evidence.analysis_source}
        </DetailField>
        <DetailField label={t('details.link_type')}>
          {evidence.link_type}
        </DetailField>
        <DetailField label={t('details.validity_status')}>
          {evidence.validity_status}
        </DetailField>
        <DetailField label={t('details.span')}>{span}</DetailField>
      </dl>
    </div>
  );
}

export function CandidateDetailDialog({
  candidate,
  actionsDisabled = false,
  onOpenChange,
  onReview,
}: {
  candidate: NovelCandidate;
  actionsDisabled?: boolean;
  onOpenChange: (open: boolean) => void;
  onReview: (mode: CandidateReviewMode) => void;
}) {
  const t = useTranslations('page_novel_knowledge');
  const format = useFormatter();

  const confidence =
    candidate.candidate_type === 'alias' ? null : candidate.confidence;
  const confidenceLabel =
    confidence === null || confidence === undefined
      ? '--'
      : `${Math.round(confidence * 100)}%`;

  const renderBasicFields = () => {
    if (candidate.candidate_type === 'entity') {
      return (
        <>
          <DetailField label={t('fields.name')}>{candidate.name}</DetailField>
          <DetailField label={t('fields.entity_type')}>
            {candidate.entity_type}
          </DetailField>
          <DetailField label={t('fields.description')}>
            {candidate.description ? (
              <CollapsibleText text={candidate.description} />
            ) : (
              '--'
            )}
          </DetailField>
          <DetailField label={t('fields.confidence')}>
            {confidenceLabel}
          </DetailField>
        </>
      );
    }

    if (candidate.candidate_type === 'alias') {
      return (
        <>
          <DetailField label={t('fields.alias_text')}>
            {candidate.alias_text}
          </DetailField>
          <DetailField label={t('fields.alias_type')}>
            {candidate.alias_type}
          </DetailField>
          <DetailField label={t('details.entity_name')}>
            {candidate.entity_name ?? '--'}
          </DetailField>
          <DetailField label={t('details.entity_id')}>
            {candidate.entity_id}
          </DetailField>
          <DetailField label={t('fields.description')}>
            {candidate.description ? (
              <CollapsibleText text={candidate.description} />
            ) : (
              '--'
            )}
          </DetailField>
          <DetailField label={t('fields.context_hint')}>
            {candidate.context_hint ?? '--'}
          </DetailField>
          <DetailField label={t('details.state')}>
            {candidate.state}
          </DetailField>
        </>
      );
    }

    return (
      <>
        <DetailField label={t('details.relationship_type')}>
          {candidate.relationship_type}
        </DetailField>
        <DetailField label={t('details.source_entity')}>
          {candidate.source_entity_name ?? '--'}
          {candidate.source_entity_id ? ` (${candidate.source_entity_id})` : ''}
        </DetailField>
        <DetailField label={t('details.target_entity')}>
          {candidate.target_entity_name ?? '--'}
          {candidate.target_entity_id ? ` (${candidate.target_entity_id})` : ''}
        </DetailField>
        <DetailField label={t('details.is_directed')}>
          {candidate.is_directed ? t('details.yes') : t('details.no')}
        </DetailField>
        <DetailField label={t('fields.description')}>
          {candidate.description ? (
            <CollapsibleText text={candidate.description} />
          ) : (
            '--'
          )}
        </DetailField>
        <DetailField label={t('fields.confidence')}>
          {confidenceLabel}
        </DetailField>
        <DetailField label={t('details.state')}>{candidate.state}</DetailField>
        <DetailField label={t('details.narrative_chapter')}>
          {candidate.narrative_from_chapter_id ?? '--'}
        </DetailField>
        <DetailField label={t('details.narrative_revision')}>
          {candidate.narrative_from_revision_id ?? '--'}
        </DetailField>
      </>
    );
  };

  return (
    <Dialog open onOpenChange={(open) => onOpenChange(open)}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{t('details.title')}</DialogTitle>
          <DialogDescription className="break-words">
            {t('details.description')}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-5">
          <section className="space-y-2">
            <h3 className="text-sm font-medium break-words">
              {candidateDisplayName(candidate)}
            </h3>
            <dl className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {renderBasicFields()}
              <DetailField label={t('columns.review_status')}>
                <Badge variant={reviewStatusVariant(candidate.review_status)}>
                  {t(`review_status.${candidate.review_status}`)}
                </Badge>
              </DetailField>
              <DetailField label={t('details.row_version')}>
                {candidate.row_version}
              </DetailField>
              <DetailField label={t('columns.created_at')}>
                {format.dateTime(new Date(candidate.gmt_created), 'medium')}
              </DetailField>
              {candidate.candidate_type === 'entity' &&
              candidate.reviewed_by ? (
                <DetailField label={t('details.reviewed_by')}>
                  {candidate.reviewed_by}
                </DetailField>
              ) : null}
              {candidate.candidate_type === 'entity' &&
              candidate.reviewed_at ? (
                <DetailField label={t('details.reviewed_at')}>
                  {format.dateTime(new Date(candidate.reviewed_at), 'medium')}
                </DetailField>
              ) : null}
              {candidate.candidate_type === 'entity' &&
              candidate.review_note ? (
                <DetailField label={t('details.review_note')}>
                  {candidate.review_note}
                </DetailField>
              ) : null}
            </dl>
          </section>

          <section className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-medium">{t('details.evidence')}</h3>
              <span className="text-muted-foreground text-xs">
                {t('details.evidence_count', {
                  count: String(candidate.evidence.length),
                })}
              </span>
            </div>
            <p className="text-muted-foreground text-xs">
              {t('details.evidence_hint')}
            </p>

            {candidate.evidence.length === 0 ? (
              <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed p-6 text-center">
                <Inbox className="text-muted-foreground size-6" />
                <div className="text-sm font-medium">
                  {t('details.no_evidence_title')}
                </div>
                <div className="text-muted-foreground text-sm">
                  {t('details.no_evidence_description')}
                </div>
              </div>
            ) : (
              <div className="space-y-2">
                {candidate.evidence.map((evidence) => (
                  <EvidenceCard
                    key={evidence.evidence_id}
                    evidence={evidence}
                  />
                ))}
              </div>
            )}
          </section>
        </div>

        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
          >
            {t('details.close')}
          </Button>
          {candidate.review_status === 'CANDIDATE' ? (
            <>
              <Button
                type="button"
                variant="destructive"
                disabled={actionsDisabled}
                onClick={() => onReview('reject')}
              >
                {t('details.actions.reject')}
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={actionsDisabled}
                onClick={() => onReview('edit')}
              >
                {t('details.actions.edit_confirm')}
              </Button>
              <Button
                type="button"
                disabled={actionsDisabled}
                onClick={() => onReview('confirm')}
              >
                {t('details.actions.confirm')}
              </Button>
            </>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
