'use client';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import type {
  NovelCandidateQueryResult,
  NovelKnowledgeCandidateType,
  NovelKnowledgeReviewStatus,
} from '@/lib/api/novel-knowledge';
import {
  getNovelApiErrorMessage,
  listNovelKnowledgeCandidates,
} from '@/lib/api/novel-knowledge';
import { CircleAlert, Inbox, LoaderCircle, RotateCw } from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import { useEffect, useState } from 'react';
import { CandidateDetailDialog } from './candidate-detail-dialog';
import type { CandidateReviewMode } from './candidate-review-dialog';
import { CandidateReviewDialog } from './candidate-review-dialog';
import type { NovelCandidate } from './candidate-utils';
import { reviewStatusVariant } from './candidate-utils';

const PAGE_SIZE = 20;

const CANDIDATE_TYPES: NovelKnowledgeCandidateType[] = [
  'entity',
  'alias',
  'relationship',
];

const REVIEW_STATUSES: NovelKnowledgeReviewStatus[] = [
  'CANDIDATE',
  'CONFIRMED',
  'REJECTED',
  'MERGED',
];

type CandidateResult = NovelCandidateQueryResult<NovelCandidate>;

type LoadStatus = 'loading' | 'success' | 'error';

const EMPTY_FILTERS = { chapter_id: '', revision_id: '', evidence_id: '' };

export function KnowledgeCandidateReview({ projectId }: { projectId: string }) {
  const t = useTranslations('page_novel_knowledge');
  const format = useFormatter();

  const [type, setType] = useState<NovelKnowledgeCandidateType>('entity');
  const [reviewStatus, setReviewStatus] = useState<
    NovelKnowledgeReviewStatus | undefined
  >('CANDIDATE');
  const [chapterId, setChapterId] = useState('');
  const [revisionId, setRevisionId] = useState('');
  const [evidenceId, setEvidenceId] = useState('');
  const [appliedFilters, setAppliedFilters] = useState(EMPTY_FILTERS);
  const [page, setPage] = useState(1);
  const [reloadKey, setReloadKey] = useState(0);

  const [status, setStatus] = useState<LoadStatus>('loading');
  const [errorMessage, setErrorMessage] = useState('');
  const [result, setResult] = useState<CandidateResult | null>(null);
  const [reviewTarget, setReviewTarget] = useState<{
    candidate: NovelCandidate;
    mode: CandidateReviewMode;
  } | null>(null);
  const [detailTarget, setDetailTarget] = useState<NovelCandidate | null>(null);

  const errorFallback = t('error.description');

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    setStatus('loading');
    setErrorMessage('');

    listNovelKnowledgeCandidates(
      projectId,
      type,
      {
        review_status: reviewStatus,
        chapter_id: appliedFilters.chapter_id || undefined,
        revision_id: appliedFilters.revision_id || undefined,
        evidence_id: appliedFilters.evidence_id || undefined,
        page,
        page_size: PAGE_SIZE,
      },
      controller.signal,
    )
      .then((data) => {
        if (!active) return;
        // A review can remove the last item of a page (the default filter is
        // CANDIDATE); fall back one page instead of showing an empty page.
        if (data.items.length === 0 && data.page > 1) {
          setPage(data.page - 1);
          return;
        }
        setResult(data);
        setStatus('success');
        // Keep an open detail dialog in sync with the refreshed row. If the
        // candidate no longer matches the current filter, close the detail.
        setDetailTarget((current) => {
          if (!current) return current;
          return data.items.find((item) => item.id === current.id) ?? null;
        });
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        setErrorMessage(getNovelApiErrorMessage(error, errorFallback));
        setStatus('error');
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [
    projectId,
    type,
    reviewStatus,
    appliedFilters.chapter_id,
    appliedFilters.revision_id,
    appliedFilters.evidence_id,
    page,
    reloadKey,
    errorFallback,
  ]);

  const handleTypeChange = (value: string) => {
    setType(value as NovelKnowledgeCandidateType);
    setPage(1);
  };

  const handleReviewStatusChange = (
    value: NovelKnowledgeReviewStatus | undefined,
  ) => {
    setReviewStatus(value);
    setPage(1);
  };

  const handleApplyFilters = () => {
    setAppliedFilters({
      chapter_id: chapterId.trim(),
      revision_id: revisionId.trim(),
      evidence_id: evidenceId.trim(),
    });
    setPage(1);
  };

  const handleResetFilters = () => {
    setChapterId('');
    setRevisionId('');
    setEvidenceId('');
    setAppliedFilters(EMPTY_FILTERS);
    setReviewStatus(undefined);
    setPage(1);
  };

  const handleRetry = () => {
    setReloadKey((key) => key + 1);
  };

  const handleReviewed = () => {
    setReloadKey((key) => key + 1);
  };

  const renderCandidateName = (item: NovelCandidate) => {
    if (item.candidate_type === 'entity') {
      return <span className="font-medium">{item.name}</span>;
    }

    if (item.candidate_type === 'alias') {
      return (
        <div className="flex flex-col">
          <span className="font-medium">{item.alias_text}</span>
          {item.entity_name ? (
            <span className="text-muted-foreground text-xs">
              {item.entity_name}
            </span>
          ) : null}
        </div>
      );
    }

    return (
      <span className="font-medium">
        {item.source_entity_name ?? item.source_entity_id}
        <span className="text-muted-foreground mx-1">→</span>
        {item.target_entity_name ?? item.target_entity_id}
      </span>
    );
  };

  const renderCandidateType = (item: NovelCandidate) => {
    switch (item.candidate_type) {
      case 'entity':
        return item.entity_type;
      case 'alias':
        return item.alias_type;
      default:
        return item.relationship_type;
    }
  };

  const renderConfidence = (item: NovelCandidate) => {
    if (item.candidate_type === 'alias') return '--';
    if (item.confidence === null || item.confidence === undefined) return '--';
    return `${Math.round(item.confidence * 100)}%`;
  };

  const renderEvidence = (item: NovelCandidate) => {
    const evidence = item.evidence[0];
    if (!evidence) {
      return <span className="text-muted-foreground">--</span>;
    }

    return (
      <div className="max-w-md space-y-0.5">
        <div className="line-clamp-2">{evidence.quote ?? '--'}</div>
        <div className="text-muted-foreground text-xs">
          {evidence.chapter_title ?? evidence.chapter_id ?? '--'}
          {item.evidence_count > 1
            ? ` · ${t('evidence.more', { count: String(item.evidence_count - 1) })}`
            : null}
        </div>
      </div>
    );
  };

  const renderLoadStatus = () => {
    if (status === 'loading') {
      return (
        <div
          role="status"
          aria-busy="true"
          className="text-muted-foreground flex items-center gap-2 p-6"
        >
          <LoaderCircle className="size-5 animate-spin opacity-50" />
          <span>{t('loading')}</span>
        </div>
      );
    }

    if (status === 'error') {
      return (
        <Alert variant="destructive">
          <CircleAlert />
          <AlertTitle>{t('error.title')}</AlertTitle>
          <AlertDescription className="gap-2">
            <p className="break-words">{errorMessage || errorFallback}</p>
            <Button variant="outline" size="sm" onClick={handleRetry}>
              <RotateCw />
              {t('error.retry')}
            </Button>
          </AlertDescription>
        </Alert>
      );
    }

    if (!result) return null;

    if (result.items.length === 0) {
      return (
        <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed p-10 text-center">
          <Inbox className="text-muted-foreground size-8" />
          <div className="font-medium">{t('empty.title')}</div>
          <div className="text-muted-foreground text-sm">
            {t('empty.description')}
          </div>
        </div>
      );
    }

    return (
      <div className="space-y-3">
        <div className="text-muted-foreground text-sm">
          {t('total', { total: String(result.total) })}
        </div>
        <div className="w-full overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader className="bg-muted sticky top-0 z-10">
              <TableRow>
                <TableHead>{t('columns.name')}</TableHead>
                <TableHead>{t('columns.type')}</TableHead>
                <TableHead>{t('columns.review_status')}</TableHead>
                <TableHead>{t('columns.confidence')}</TableHead>
                <TableHead>{t('columns.evidence')}</TableHead>
                <TableHead>{t('columns.created_at')}</TableHead>
                <TableHead>{t('columns.actions')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {result.items.map((item) => (
                <TableRow key={item.id}>
                  <TableCell>{renderCandidateName(item)}</TableCell>
                  <TableCell>{renderCandidateType(item)}</TableCell>
                  <TableCell>
                    <Badge variant={reviewStatusVariant(item.review_status)}>
                      {t(`review_status.${item.review_status}`)}
                    </Badge>
                  </TableCell>
                  <TableCell>{renderConfidence(item)}</TableCell>
                  <TableCell>{renderEvidence(item)}</TableCell>
                  <TableCell className="text-muted-foreground text-sm whitespace-nowrap">
                    {format.dateTime(new Date(item.gmt_created), 'medium')}
                  </TableCell>
                  <TableCell>
                    <div className="flex flex-wrap items-center gap-1">
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => setDetailTarget(item)}
                      >
                        {t('actions.details')}
                      </Button>
                      {item.review_status === 'CANDIDATE' ? (
                        <>
                          <Button
                            size="sm"
                            onClick={() =>
                              setReviewTarget({
                                candidate: item,
                                mode: 'confirm',
                              })
                            }
                          >
                            {t('actions.confirm')}
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              setReviewTarget({ candidate: item, mode: 'edit' })
                            }
                          >
                            {t('actions.edit_confirm')}
                          </Button>
                          <Button
                            size="sm"
                            variant="destructive"
                            onClick={() =>
                              setReviewTarget({
                                candidate: item,
                                mode: 'reject',
                              })
                            }
                          >
                            {t('actions.reject')}
                          </Button>
                        </>
                      ) : null}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-muted-foreground text-sm">
            {t('pagination.summary', {
              page: String(result.page),
              total_pages: String(result.total_pages),
              total: String(result.total),
            })}
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={!result.has_prev}
              onClick={() => setPage((current) => Math.max(1, current - 1))}
            >
              {t('pagination.previous')}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={!result.has_next}
              onClick={() => setPage((current) => current + 1)}
            >
              {t('pagination.next')}
            </Button>
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="flex flex-col gap-4">
      <Tabs value={type} onValueChange={handleTypeChange}>
        <TabsList>
          {CANDIDATE_TYPES.map((candidateType) => (
            <TabsTrigger key={candidateType} value={candidateType}>
              {t(`tabs.${candidateType}`)}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      <div className="flex flex-col gap-3 rounded-lg border p-3">
        <div
          role="group"
          aria-label={t('filters.review_status')}
          className="flex flex-wrap items-center gap-2"
        >
          <Button
            type="button"
            size="sm"
            variant={reviewStatus === undefined ? 'default' : 'outline'}
            aria-pressed={reviewStatus === undefined}
            onClick={() => handleReviewStatusChange(undefined)}
          >
            {t('review_status.all')}
          </Button>
          {REVIEW_STATUSES.map((statusValue) => (
            <Button
              key={statusValue}
              type="button"
              size="sm"
              variant={reviewStatus === statusValue ? 'default' : 'outline'}
              aria-pressed={reviewStatus === statusValue}
              onClick={() => handleReviewStatusChange(statusValue)}
            >
              {t(`review_status.${statusValue}`)}
            </Button>
          ))}
        </div>
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            handleApplyFilters();
          }}
        >
          <Input
            aria-label={t('filters.chapter_id')}
            placeholder={t('filters.chapter_id')}
            className="w-44"
            value={chapterId}
            onChange={(event) => setChapterId(event.currentTarget.value)}
          />
          <Input
            aria-label={t('filters.revision_id')}
            placeholder={t('filters.revision_id')}
            className="w-44"
            value={revisionId}
            onChange={(event) => setRevisionId(event.currentTarget.value)}
          />
          <Input
            aria-label={t('filters.evidence_id')}
            placeholder={t('filters.evidence_id')}
            className="w-44"
            value={evidenceId}
            onChange={(event) => setEvidenceId(event.currentTarget.value)}
          />
          <Button type="submit" size="sm">
            {t('filters.apply')}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={handleResetFilters}
          >
            {t('filters.reset')}
          </Button>
        </form>
      </div>

      {renderLoadStatus()}

      {detailTarget && !reviewTarget ? (
        <CandidateDetailDialog
          key={`detail-${detailTarget.id}`}
          candidate={detailTarget}
          actionsDisabled={status !== 'success'}
          onOpenChange={(open) => {
            if (!open) setDetailTarget(null);
          }}
          onReview={(mode) =>
            setReviewTarget({ candidate: detailTarget, mode })
          }
        />
      ) : null}

      {reviewTarget ? (
        <CandidateReviewDialog
          key={`${reviewTarget.mode}-${reviewTarget.candidate.id}`}
          projectId={projectId}
          candidate={reviewTarget.candidate}
          mode={reviewTarget.mode}
          onOpenChange={(open) => {
            if (!open) setReviewTarget(null);
          }}
          onReviewed={handleReviewed}
          onRefresh={handleRetry}
        />
      ) : null}
    </div>
  );
}
