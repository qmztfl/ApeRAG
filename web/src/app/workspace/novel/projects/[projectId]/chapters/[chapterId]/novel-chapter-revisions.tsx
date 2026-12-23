'use client';

import { Markdown } from '@/components/markdown';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type {
  NovelRevisionDiff,
  NovelRevisionItem,
  NovelRevisionListResult,
} from '@/lib/api/novel-projects';
import {
  NOVEL_REVISIONS_PAGE_SIZE,
  getNovelChapterRevisionContent,
  getNovelChapterRevisionDiff,
  listNovelChapterRevisions,
  restoreNovelChapterRevision,
} from '@/lib/api/novel-projects';
import { buildDiffHunkRows } from '@/lib/text-diff';
import {
  ArrowLeftRight,
  CircleAlert,
  Eye,
  EyeOff,
  History,
  LoaderCircle,
  RotateCcw,
  RotateCw,
  X,
} from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import { Fragment, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

type LoadStatus = 'loading' | 'success' | 'error';

type ViewerStatus = LoadStatus | 'not_found';

const SOURCE_TYPES = ['MANUAL', 'IMPORT', 'AI_GENERATE', 'RESTORE'] as const;

type RevisionSourceType = (typeof SOURCE_TYPES)[number];

function isKnownSource(value: string | null): value is RevisionSourceType {
  return value !== null && (SOURCE_TYPES as readonly string[]).includes(value);
}

interface NovelChapterRevisionsProps {
  projectId: string;
  chapterId: string;
  /** Used to mark the revision the chapter currently points at. */
  currentRevisionId: string | null;
  /** Called after a successful restore so the chapter body can be reloaded. */
  onRestored?: () => void;
}

export function NovelChapterRevisions({
  projectId,
  chapterId,
  currentRevisionId,
  onRestored,
}: NovelChapterRevisionsProps) {
  const t = useTranslations('page_novel_projects');
  const format = useFormatter();

  const [page, setPage] = useState(1);
  const [loadStatus, setLoadStatus] = useState<LoadStatus>('loading');
  const [result, setResult] = useState<NovelRevisionListResult | null>(null);
  const [errorMessage, setErrorMessage] = useState('');
  const [reloadKey, setReloadKey] = useState(0);
  const [viewingRevisionId, setViewingRevisionId] = useState<string | null>(
    null,
  );
  const [viewContent, setViewContent] = useState<string | null>(null);
  const [viewStatus, setViewStatus] = useState<ViewerStatus>('loading');
  const [viewError, setViewError] = useState('');
  const [viewReloadKey, setViewReloadKey] = useState(0);
  const [compareOpen, setCompareOpen] = useState(false);
  const [leftId, setLeftId] = useState<string | null>(null);
  const [rightId, setRightId] = useState<string | null>(null);
  const [compareDiff, setCompareDiff] = useState<NovelRevisionDiff | null>(
    null,
  );
  const [compareStatus, setCompareStatus] = useState<ViewerStatus>('loading');
  const [compareError, setCompareError] = useState('');
  const [compareReloadKey, setCompareReloadKey] = useState(0);
  const [selectionNotice, setSelectionNotice] = useState(false);
  const [restoreTarget, setRestoreTarget] = useState<NovelRevisionItem | null>(
    null,
  );
  const [restoring, setRestoring] = useState(false);
  const [restoreError, setRestoreError] = useState('');
  const selectionRef = useRef<{ left: string | null; right: string | null }>({
    left: null,
    right: null,
  });
  // Chapter (and project) the current comparison selection belongs to, so a
  // chapter switch never triggers a diff request with stale revision ids.
  const selectionScopeRef = useRef<string | null>(null);
  // Current route scope and the in-flight restore request. A restore that
  // outlives the route must never toast, notify the parent or reset the state
  // of the chapter/project that replaced it.
  const routeScopeRef = useRef<string>(`${projectId}:${chapterId}`);
  const restoreControllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    routeScopeRef.current = `${projectId}:${chapterId}`;
  }, [projectId, chapterId]);

  useEffect(() => {
    return () => {
      restoreControllerRef.current?.abort();
    };
  }, []);

  const errorFallback = t('chapter_revisions.error.description');
  const viewErrorFallback = t('chapter_revisions.viewer.error.description');
  const compareErrorFallback = t('chapter_revisions.compare.error.description');

  useEffect(() => {
    selectionRef.current = { left: leftId, right: rightId };
  }, [leftId, rightId]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    setLoadStatus('loading');
    listNovelChapterRevisions(
      projectId,
      chapterId,
      { page, page_size: NOVEL_REVISIONS_PAGE_SIZE },
      controller.signal,
    )
      .then((data) => {
        if (!active) return;
        // Revisions can be added or removed elsewhere; fall back a page when
        // the requested page became empty.
        if (data.items.length === 0 && data.page > 1) {
          if (selectionRef.current.left || selectionRef.current.right) {
            setLeftId(null);
            setRightId(null);
            setSelectionNotice(true);
          }
          setPage(data.page - 1);
          return;
        }
        setResult(data);
        setLoadStatus('success');
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        const info = getNovelApiErrorInfo(error, errorFallback);
        setErrorMessage(
          info.status === 401
            ? t('chapter_revisions.error.unauthorized')
            : info.message,
        );
        setLoadStatus('error');
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [projectId, chapterId, page, reloadKey, errorFallback, t]);

  // A different chapter must not keep showing a body from the previous one.
  useEffect(() => {
    setViewingRevisionId(null);
    setViewContent(null);
    setViewError('');
  }, [projectId, chapterId]);

  useEffect(() => {
    if (!viewingRevisionId) {
      setViewContent(null);
      setViewError('');
      return;
    }

    const controller = new AbortController();
    let active = true;

    // Clear the previous body so switching revisions can never briefly show
    // the wrong version.
    setViewContent(null);
    setViewError('');
    setViewStatus('loading');
    getNovelChapterRevisionContent(
      projectId,
      chapterId,
      viewingRevisionId,
      controller.signal,
    )
      .then((data) => {
        if (!active) return;
        setViewContent(data.content);
        setViewStatus('success');
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        const info = getNovelApiErrorInfo(error, viewErrorFallback);
        if (info.status === 404) {
          setViewStatus('not_found');
          return;
        }
        setViewError(
          info.status === 401
            ? t('chapter_revisions.viewer.error.unauthorized')
            : info.message,
        );
        setViewStatus('error');
      });

    return () => {
      // Aborts the in-flight request and ignores a late response, so a stale
      // revision can never overwrite the latest selection.
      active = false;
      controller.abort();
    };
  }, [
    projectId,
    chapterId,
    viewingRevisionId,
    viewReloadKey,
    viewErrorFallback,
    t,
  ]);

  // Leave comparison mode (and drop any draft selection) when the chapter
  // changes; the body requests are aborted by their own effect cleanup.
  useEffect(() => {
    restoreControllerRef.current?.abort();
    setCompareOpen(false);
    setLeftId(null);
    setRightId(null);
    selectionScopeRef.current = null;
    setCompareDiff(null);
    setCompareError('');
    setSelectionNotice(false);
    setRestoreTarget(null);
    setRestoreError('');
    setRestoring(false);
  }, [projectId, chapterId]);

  useEffect(() => {
    if (
      !leftId ||
      !rightId ||
      selectionScopeRef.current !== `${projectId}:${chapterId}`
    ) {
      setCompareDiff(null);
      setCompareError('');
      return;
    }

    const controller = new AbortController();
    let active = true;

    // Drop the previous pair's diff so a replaced selection can never show a
    // stale result while the new request is in flight.
    setCompareDiff(null);
    setCompareError('');
    setCompareStatus('loading');
    getNovelChapterRevisionDiff(
      projectId,
      chapterId,
      leftId,
      rightId,
      controller.signal,
    )
      .then((data) => {
        if (!active) return;
        setCompareDiff(data);
        setCompareStatus('success');
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        const info = getNovelApiErrorInfo(error, compareErrorFallback);
        setCompareError(
          info.status === 404
            ? t('chapter_revisions.compare.error.not_found')
            : info.status === 401
              ? t('chapter_revisions.compare.error.unauthorized')
              : info.message,
        );
        setCompareStatus('error');
      });

    return () => {
      // Ignore late responses from a pair the user already replaced.
      active = false;
      controller.abort();
    };
  }, [
    projectId,
    chapterId,
    leftId,
    rightId,
    compareReloadKey,
    compareErrorFallback,
    t,
  ]);

  const clearSelection = () => {
    selectionScopeRef.current = null;
    setLeftId(null);
    setRightId(null);
  };

  const exitCompare = () => {
    setCompareOpen(false);
    clearSelection();
    setCompareDiff(null);
    setCompareError('');
    setSelectionNotice(false);
  };

  const selectForCompare = (revisionId: string) => {
    setSelectionNotice(false);
    selectionScopeRef.current = `${projectId}:${chapterId}`;
    if (leftId === revisionId) {
      setLeftId(null);
      return;
    }
    if (rightId === revisionId) {
      setRightId(null);
      return;
    }
    if (!leftId) {
      setLeftId(revisionId);
      return;
    }
    if (!rightId) {
      setRightId(revisionId);
      return;
    }
    // Both slots are taken: replace the right side with the new choice.
    setRightId(revisionId);
  };

  const goToPage = (next: number) => {
    if (leftId || rightId) {
      clearSelection();
      setSelectionNotice(true);
    }
    setPage(Math.max(1, next));
  };

  const closeRestoreDialog = () => {
    if (restoring) return;
    setRestoreTarget(null);
    setRestoreError('');
  };

  const handleRestore = async () => {
    if (!restoreTarget || restoring) return;
    const controller = new AbortController();
    restoreControllerRef.current = controller;
    const startedScope = `${projectId}:${chapterId}`;
    const target = restoreTarget;

    setRestoring(true);
    setRestoreError('');
    try {
      await restoreNovelChapterRevision(
        projectId,
        chapterId,
        target.id,
        {},
        controller.signal,
      );
      // Ignore a response that lands after the user switched route (project and
      // chapter both matter) or unmounted the component.
      if (controller.signal.aborted || routeScopeRef.current !== startedScope) {
        return;
      }
      toast.success(t('chapter_revisions.restore.success'));
      setRestoreTarget(null);
      onRestored?.();
    } catch (error) {
      if (controller.signal.aborted || routeScopeRef.current !== startedScope) {
        return;
      }
      const info = getNovelApiErrorInfo(
        error,
        t('chapter_revisions.restore.error.description'),
      );
      if (info.status === 409) {
        setRestoreError(t('chapter_revisions.restore.error.conflict'));
      } else if (info.status === 401) {
        setRestoreError(t('chapter_revisions.restore.error.unauthorized'));
      } else if (info.status === 404) {
        setRestoreError(t('chapter_revisions.restore.error.not_found'));
      } else {
        setRestoreError(
          info.message || t('chapter_revisions.restore.error.description'),
        );
      }
    } finally {
      if (restoreControllerRef.current === controller) {
        restoreControllerRef.current = null;
      }
      // A stale restore must not re-enable the restore action of the route that
      // replaced it.
      if (
        !controller.signal.aborted &&
        routeScopeRef.current === startedScope
      ) {
        setRestoring(false);
      }
    }
  };

  const renderContent = () => {
    if (loadStatus === 'loading') {
      return (
        <div
          role="status"
          className="text-muted-foreground flex items-center gap-2 py-6 text-sm"
        >
          <LoaderCircle className="size-4 animate-spin" />
          <span>{t('chapter_revisions.loading')}</span>
        </div>
      );
    }

    if (loadStatus === 'error') {
      return (
        <Alert variant="destructive">
          <CircleAlert />
          <AlertTitle>{t('chapter_revisions.error.title')}</AlertTitle>
          <AlertDescription className="gap-2">
            <p className="break-words">{errorMessage || errorFallback}</p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setReloadKey((key) => key + 1)}
            >
              <RotateCw />
              {t('chapter_revisions.error.retry')}
            </Button>
          </AlertDescription>
        </Alert>
      );
    }

    if (!result || result.items.length === 0) {
      return (
        <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed py-10 text-center">
          <History className="text-muted-foreground size-7" />
          <div className="text-muted-foreground text-sm">
            {t('chapter_revisions.empty')}
          </div>
        </div>
      );
    }

    return (
      <div className="flex flex-col gap-3">
        <ul className="divide-y rounded-md border">
          {result.items.map((revision) => {
            const isCurrent = revision.id === currentRevisionId;
            const sourceLabel = isKnownSource(revision.source_type)
              ? t(`chapter_revisions.source.${revision.source_type}`)
              : t('chapter_revisions.source.unknown');

            return (
              <li
                key={revision.id}
                className="flex flex-col gap-2 px-3 py-3 sm:flex-row sm:items-start sm:justify-between"
              >
                <div className="flex min-w-0 flex-col gap-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium">
                      {t('chapter_revisions.revision', {
                        number: String(revision.revision_number),
                      })}
                    </span>
                    {isCurrent ? (
                      <Badge variant="default">
                        {t('chapter_revisions.current')}
                      </Badge>
                    ) : null}
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-expanded={viewingRevisionId === revision.id}
                      onClick={() =>
                        setViewingRevisionId((current) =>
                          current === revision.id ? null : revision.id,
                        )
                      }
                    >
                      {viewingRevisionId === revision.id ? <EyeOff /> : <Eye />}
                      {viewingRevisionId === revision.id
                        ? t('chapter_revisions.hide')
                        : t('chapter_revisions.view')}
                    </Button>
                    {compareOpen ? (
                      <Button
                        type="button"
                        size="sm"
                        variant={
                          leftId === revision.id || rightId === revision.id
                            ? 'default'
                            : 'outline'
                        }
                        aria-pressed={
                          leftId === revision.id || rightId === revision.id
                        }
                        onClick={() => selectForCompare(revision.id)}
                      >
                        {leftId === revision.id
                          ? t('chapter_revisions.compare.left')
                          : rightId === revision.id
                            ? t('chapter_revisions.compare.right')
                            : t('chapter_revisions.compare.select')}
                      </Button>
                    ) : null}
                    {revision.id !== currentRevisionId ? (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setRestoreError('');
                          setRestoreTarget(revision);
                        }}
                      >
                        <RotateCcw />
                        {t('chapter_revisions.restore.button')}
                      </Button>
                    ) : null}
                  </div>
                  <p className="text-muted-foreground line-clamp-2 text-sm break-words">
                    {revision.change_summary ||
                      t('chapter_revisions.no_summary')}
                  </p>
                </div>
                <dl className="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                  <div className="flex items-center gap-1">
                    <dt>{t('chapter_revisions.fields.source')}:</dt>
                    <dd>{sourceLabel}</dd>
                  </div>
                  <div className="flex items-center gap-1">
                    <dt>{t('chapter_revisions.fields.word_count')}:</dt>
                    <dd>{revision.word_count}</dd>
                  </div>
                  {revision.created_by ? (
                    <div className="flex min-w-0 items-center gap-1">
                      <dt>{t('chapter_revisions.fields.created_by')}:</dt>
                      <dd className="max-w-[12rem] truncate">
                        {revision.created_by}
                      </dd>
                    </div>
                  ) : null}
                  <div className="flex items-center gap-1">
                    <dt>{t('chapter_revisions.fields.created_at')}:</dt>
                    <dd>
                      {format.dateTime(
                        new Date(revision.gmt_created),
                        'medium',
                      )}
                    </dd>
                  </div>
                </dl>

                {viewingRevisionId === revision.id ? (
                  <div className="flex flex-col gap-2 border-t pt-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-sm font-medium">
                        {t('chapter_revisions.viewer.title', {
                          number: String(revision.revision_number),
                        })}
                      </span>
                      <span className="text-muted-foreground text-xs">
                        {t('chapter_revisions.fields.created_at')}:{' '}
                        {format.dateTime(
                          new Date(revision.gmt_created),
                          'medium',
                        )}
                      </span>
                    </div>

                    {viewStatus === 'loading' ? (
                      <div
                        role="status"
                        className="text-muted-foreground flex items-center gap-2 py-4 text-sm"
                      >
                        <LoaderCircle className="size-4 animate-spin" />
                        <span>{t('chapter_revisions.viewer.loading')}</span>
                      </div>
                    ) : null}

                    {viewStatus === 'not_found' ? (
                      <p className="text-muted-foreground py-4 text-sm">
                        {t('chapter_revisions.viewer.error.not_found')}
                      </p>
                    ) : null}

                    {viewStatus === 'error' ? (
                      <Alert variant="destructive">
                        <CircleAlert />
                        <AlertTitle>
                          {t('chapter_revisions.viewer.error.title')}
                        </AlertTitle>
                        <AlertDescription className="gap-2">
                          <p className="break-words">
                            {viewError || viewErrorFallback}
                          </p>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setViewReloadKey((key) => key + 1)}
                          >
                            <RotateCw />
                            {t('chapter_revisions.viewer.error.retry')}
                          </Button>
                        </AlertDescription>
                      </Alert>
                    ) : null}

                    {viewStatus === 'success' ? (
                      viewContent && viewContent.trim() ? (
                        <div className="text-sm">
                          <Markdown>{viewContent}</Markdown>
                        </div>
                      ) : (
                        <p className="text-muted-foreground py-4 text-sm">
                          {t('chapter_revisions.viewer.empty')}
                        </p>
                      )
                    ) : null}
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>

        <div className="flex flex-col items-center justify-between gap-2 sm:flex-row">
          <div className="text-muted-foreground text-sm">
            {t('chapter_revisions.pagination.summary', {
              page: String(result.page),
              total_pages: String(result.total_pages),
              total: String(result.total),
            })}
          </div>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!result.has_prev}
              onClick={() => goToPage(page - 1)}
            >
              {t('chapter_revisions.pagination.previous')}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!result.has_next}
              onClick={() => goToPage(page + 1)}
            >
              {t('chapter_revisions.pagination.next')}
            </Button>
          </div>
        </div>
      </div>
    );
  };

  const renderCompareVersion = (
    label: string,
    revisionId: string | null,
    onClear: () => void,
  ) => {
    const revision =
      result?.items.find((item) => item.id === revisionId) ?? null;
    return (
      <div className="bg-muted/40 flex flex-col gap-1 rounded-md p-2">
        <span className="text-sm font-medium">{label}</span>
        {revision ? (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <span>
              {t('chapter_revisions.revision', {
                number: String(revision.revision_number),
              })}
            </span>
            <span className="text-muted-foreground">
              {format.dateTime(new Date(revision.gmt_created), 'medium')}
            </span>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-label={t('chapter_revisions.compare.clear')}
              onClick={onClear}
            >
              <X />
            </Button>
          </div>
        ) : (
          <span className="text-muted-foreground text-xs">
            {t('chapter_revisions.compare.select')}
          </span>
        )}
      </div>
    );
  };

  const renderCompare = () => {
    const hunks = compareDiff ? buildDiffHunkRows(compareDiff.hunks) : [];
    const identical = compareDiff !== null && !compareDiff.changed;
    const hasRows = hunks.some((hunk) => hunk.rows.length > 0);

    return (
      <div className="mb-4 flex flex-col gap-3 rounded-md border p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-col gap-1">
            <span className="text-sm font-medium">
              {t('chapter_revisions.compare.title')}
            </span>
            {selectionNotice ? (
              <span className="text-muted-foreground text-xs">
                {t('chapter_revisions.compare.reset')}
              </span>
            ) : null}
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={exitCompare}
          >
            <X />
            {t('chapter_revisions.compare.exit')}
          </Button>
        </div>

        <div className="grid gap-2 sm:grid-cols-2">
          {renderCompareVersion(
            t('chapter_revisions.compare.left'),
            leftId,
            () => setLeftId(null),
          )}
          {renderCompareVersion(
            t('chapter_revisions.compare.right'),
            rightId,
            () => setRightId(null),
          )}
        </div>

        {!leftId || !rightId ? (
          <p className="text-muted-foreground text-sm">
            {t('chapter_revisions.compare.hint')}
          </p>
        ) : compareStatus === 'loading' ? (
          <div
            role="status"
            className="text-muted-foreground flex items-center gap-2 py-4 text-sm"
          >
            <LoaderCircle className="size-4 animate-spin" />
            <span>{t('chapter_revisions.compare.loading')}</span>
          </div>
        ) : compareStatus === 'error' ? (
          <Alert variant="destructive">
            <CircleAlert />
            <AlertTitle>
              {t('chapter_revisions.compare.error.title')}
            </AlertTitle>
            <AlertDescription className="gap-2">
              <p className="break-words">
                {compareError || compareErrorFallback}
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setCompareReloadKey((key) => key + 1)}
              >
                <RotateCw />
                {t('chapter_revisions.compare.error.retry')}
              </Button>
            </AlertDescription>
          </Alert>
        ) : identical ? (
          <p className="text-muted-foreground text-sm">
            {t('chapter_revisions.compare.identical')}
          </p>
        ) : !hasRows ? (
          <p className="text-muted-foreground text-sm">
            {t('chapter_revisions.compare.empty')}
          </p>
        ) : (
          <>
            <div className="text-muted-foreground flex flex-wrap items-center gap-3 text-xs">
              <span className="flex items-center gap-1">
                <span
                  aria-hidden
                  className="inline-block size-2 rounded-full bg-red-500/70"
                />
                {t('chapter_revisions.compare.legend.removed')}
              </span>
              <span className="flex items-center gap-1">
                <span
                  aria-hidden
                  className="inline-block size-2 rounded-full bg-green-500/70"
                />
                {t('chapter_revisions.compare.legend.added')}
              </span>
              <span className="flex items-center gap-1">
                <span
                  aria-hidden
                  className="bg-muted-foreground/40 inline-block size-2 rounded-full"
                />
                {t('chapter_revisions.compare.legend.same')}
              </span>
              <span>
                {t('chapter_revisions.compare.stats', {
                  added: String(compareDiff?.added_lines ?? 0),
                  removed: String(compareDiff?.removed_lines ?? 0),
                })}
              </span>
            </div>

            <div className="max-h-[32rem] overflow-auto rounded-md border">
              {hunks.map((hunk, hunkIndex) =>
                hunk.rows.length === 0 ? null : (
                  <div
                    key={`${hunkIndex}-${hunk.header}`}
                    className="border-b last:border-b-0"
                  >
                    <div className="text-muted-foreground bg-muted/40 px-2 py-1 font-mono text-xs">
                      {hunk.header}
                    </div>
                    <div className="grid grid-cols-1 text-sm sm:grid-cols-2">
                      {hunk.rows.map((row, index) => (
                        <Fragment key={index}>
                          <div
                            className={`border-b px-2 py-1 break-words whitespace-pre-wrap ${
                              row.type === 'removed' || row.type === 'changed'
                                ? 'bg-red-500/10'
                                : ''
                            }`}
                          >
                            {row.left !== null ? (
                              <>
                                {row.type === 'same' ? null : (
                                  <span className="sr-only">
                                    {t(
                                      'chapter_revisions.compare.legend.removed',
                                    )}
                                    :{' '}
                                  </span>
                                )}
                                {row.left}
                              </>
                            ) : null}
                          </div>
                          <div
                            className={`border-b px-2 py-1 break-words whitespace-pre-wrap sm:border-l ${
                              row.type === 'added' || row.type === 'changed'
                                ? 'bg-green-500/10'
                                : ''
                            }`}
                          >
                            {row.right !== null ? (
                              <>
                                {row.type === 'added' ||
                                row.type === 'changed' ? (
                                  <span className="sr-only">
                                    {t(
                                      'chapter_revisions.compare.legend.added',
                                    )}
                                    :{' '}
                                  </span>
                                ) : null}
                                {row.right}
                              </>
                            ) : null}
                          </div>
                        </Fragment>
                      ))}
                    </div>
                  </div>
                ),
              )}
            </div>
          </>
        )}
      </div>
    );
  };

  return (
    <>
      <Card className="gap-3 rounded-md">
        <CardHeader className="flex flex-row items-center justify-between gap-2 px-4">
          <CardTitle className="text-sm">
            {t('chapter_revisions.title')}
          </CardTitle>
          {loadStatus === 'success' && result && result.items.length > 0 ? (
            <Button
              type="button"
              size="sm"
              variant={compareOpen ? 'default' : 'outline'}
              aria-pressed={compareOpen}
              onClick={() => {
                if (compareOpen) {
                  exitCompare();
                } else {
                  setSelectionNotice(false);
                  setCompareOpen(true);
                }
              }}
            >
              <ArrowLeftRight />
              {compareOpen
                ? t('chapter_revisions.compare.exit')
                : t('chapter_revisions.compare.button')}
            </Button>
          ) : null}
        </CardHeader>
        <CardContent className="px-4">
          {compareOpen ? renderCompare() : null}
          {renderContent()}
        </CardContent>
      </Card>

      <Dialog
        open={Boolean(restoreTarget)}
        onOpenChange={(open) => {
          if (!open) closeRestoreDialog();
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {restoreTarget
                ? t('chapter_revisions.restore.title', {
                    number: String(restoreTarget.revision_number),
                  })
                : null}
            </DialogTitle>
            <DialogDescription>
              {restoreTarget
                ? t('chapter_revisions.restore.description', {
                    number: String(restoreTarget.revision_number),
                  })
                : null}
            </DialogDescription>
          </DialogHeader>

          {restoreTarget ? (
            <dl className="text-muted-foreground flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
              <dt>{t('chapter_revisions.fields.created_at')}:</dt>
              <dd>
                {format.dateTime(new Date(restoreTarget.gmt_created), 'medium')}
              </dd>
            </dl>
          ) : null}

          {restoreError ? (
            <Alert variant="destructive">
              <CircleAlert />
              <AlertTitle>
                {t('chapter_revisions.restore.error.title')}
              </AlertTitle>
              <AlertDescription>
                <p className="break-words">{restoreError}</p>
              </AlertDescription>
            </Alert>
          ) : null}

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={restoring}
              onClick={closeRestoreDialog}
            >
              {t('chapter_revisions.restore.cancel')}
            </Button>
            <Button type="button" disabled={restoring} onClick={handleRestore}>
              {restoring ? (
                <LoaderCircle className="animate-spin" />
              ) : (
                <RotateCcw />
              )}
              {restoring
                ? t('chapter_revisions.restore.restoring')
                : t('chapter_revisions.restore.confirm')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
