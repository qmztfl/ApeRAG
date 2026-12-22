'use client';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type {
  NovelChapterListResult,
  NovelChapterStatus,
} from '@/lib/api/novel-projects';
import {
  NOVEL_CHAPTERS_PAGE_SIZE,
  listNovelChapters,
} from '@/lib/api/novel-projects';
import { CircleAlert, Inbox, LoaderCircle, Plus, RotateCw } from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import Link from 'next/link';
import { useEffect, useState } from 'react';

type LoadStatus = 'loading' | 'success' | 'error';

const CHAPTER_STATUSES: NovelChapterStatus[] = ['DRAFT', 'ACTIVE', 'ARCHIVED'];

function statusVariant(
  status: NovelChapterStatus,
): 'default' | 'secondary' | 'outline' {
  switch (status) {
    case 'ACTIVE':
      return 'default';
    case 'ARCHIVED':
      return 'secondary';
    default:
      return 'outline';
  }
}

export function NovelChapterList({
  projectId,
  refreshToken = 0,
  onCreate,
}: {
  projectId: string;
  refreshToken?: number;
  onCreate?: () => void;
}) {
  const t = useTranslations('page_novel_projects');
  const format = useFormatter();

  const [status, setStatus] = useState<NovelChapterStatus | undefined>();
  const [page, setPage] = useState(1);
  const [loadStatus, setLoadStatus] = useState<LoadStatus>('loading');
  const [result, setResult] = useState<NovelChapterListResult | null>(null);
  const [errorMessage, setErrorMessage] = useState('');
  const [reloadKey, setReloadKey] = useState(0);
  const [appliedRefreshToken, setAppliedRefreshToken] = useState(refreshToken);

  // A newly created chapter may be hidden by the active filter, so clear the
  // filter and return to the first page when the parent reports a creation.
  if (appliedRefreshToken !== refreshToken) {
    setAppliedRefreshToken(refreshToken);
    setStatus(undefined);
    setPage(1);
  }

  const errorFallback = t('chapters.error.description');

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    setLoadStatus('loading');
    listNovelChapters(
      projectId,
      {
        page,
        page_size: NOVEL_CHAPTERS_PAGE_SIZE,
        ...(status ? { status } : {}),
      },
      controller.signal,
    )
      .then((data) => {
        if (!active) return;
        // A page can become empty after chapters change elsewhere.
        if (data.items.length === 0 && data.page > 1) {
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
          info.status === 401 ? t('chapters.error.unauthorized') : info.message,
        );
        setLoadStatus('error');
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [projectId, page, status, reloadKey, refreshToken, errorFallback, t]);

  const handleStatusChange = (next: NovelChapterStatus | undefined) => {
    setStatus(next);
    setPage(1);
  };

  const handleRetry = () => {
    setReloadKey((key) => key + 1);
  };

  const errorAlert = (
    <Alert variant="destructive">
      <CircleAlert />
      <AlertTitle>{t('chapters.error.title')}</AlertTitle>
      <AlertDescription className="gap-2">
        <p className="break-words">{errorMessage || errorFallback}</p>
        <Button type="button" variant="outline" size="sm" onClick={handleRetry}>
          <RotateCw />
          {t('chapters.error.retry')}
        </Button>
      </AlertDescription>
    </Alert>
  );

  const renderContent = () => {
    if (!result) {
      if (loadStatus === 'error') return errorAlert;

      return (
        <div
          role="status"
          className="text-muted-foreground flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed py-12"
        >
          <LoaderCircle className="size-5 animate-spin" />
          <span>{t('chapters.loading')}</span>
        </div>
      );
    }

    // Keep the last successful page visible while a newer request runs or
    // fails, so a transient error never wipes out valid chapter data.
    const isFetching = loadStatus === 'loading';

    return (
      <div className="flex flex-col gap-3">
        {loadStatus === 'error' ? errorAlert : null}

        {result.items.length === 0 ? (
          <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed py-12 text-center">
            <Inbox className="text-muted-foreground size-6" />
            <div className="text-sm font-medium">
              {t('chapters.empty.title')}
            </div>
            <div className="text-muted-foreground text-sm">
              {t('chapters.empty.description')}
            </div>
          </div>
        ) : (
          <>
            <div className="text-muted-foreground text-sm">
              {t('chapters.total', { total: String(result.total) })}
            </div>
            <ul
              aria-busy={isFetching}
              className={`flex flex-col divide-y rounded-md border ${
                isFetching ? 'opacity-60' : ''
              }`}
            >
              {result.items.map((chapter) => (
                <li key={chapter.id} className="flex flex-col gap-2 p-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant="outline">
                          {t('chapters.fields.chapter_number')}{' '}
                          {chapter.chapter_number}
                        </Badge>
                        <Link
                          href={`/workspace/novel/projects/${projectId}/chapters/${chapter.id}`}
                          className="text-sm font-medium break-words hover:underline"
                        >
                          {chapter.title}
                        </Link>
                      </div>
                      <p className="text-muted-foreground mt-1 line-clamp-2 text-sm break-words">
                        {chapter.summary || t('chapters.no_summary')}
                      </p>
                    </div>
                    <Badge variant={statusVariant(chapter.status)}>
                      {t(`status.${chapter.status}`)}
                    </Badge>
                  </div>
                  <div className="text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
                    <span>
                      {t('chapters.fields.word_count')}: {chapter.word_count}
                    </span>
                    <span>
                      {t('chapters.fields.volume')}:{' '}
                      {chapter.volume_id || t('chapters.volume_none')}
                    </span>
                    <span>
                      {t('chapters.fields.updated_at')}:{' '}
                      {format.dateTime(new Date(chapter.gmt_updated), 'medium')}
                    </span>
                  </div>
                </li>
              ))}
            </ul>

            <div className="flex flex-col items-center justify-between gap-2 sm:flex-row">
              <div className="text-muted-foreground text-sm">
                {t('chapters.pagination.summary', {
                  page: String(result.page),
                  total_pages: String(result.total_pages),
                  total: String(result.total),
                })}
              </div>
              <div className="flex items-center gap-2">
                {isFetching ? (
                  <span
                    role="status"
                    className="text-muted-foreground flex items-center gap-1 text-xs"
                  >
                    <LoaderCircle className="size-3 animate-spin" />
                    {t('chapters.loading')}
                  </span>
                ) : null}
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={!result.has_prev || isFetching}
                  onClick={() => setPage((current) => Math.max(1, current - 1))}
                >
                  {t('chapters.pagination.previous')}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={!result.has_next || isFetching}
                  onClick={() => setPage((current) => current + 1)}
                >
                  {t('chapters.pagination.next')}
                </Button>
              </div>
            </div>
          </>
        )}
      </div>
    );
  };

  return (
    <Card className="gap-3 rounded-md">
      <CardHeader className="flex flex-row items-center justify-between gap-2 px-4">
        <CardTitle className="text-sm">{t('chapters.title')}</CardTitle>
        {onCreate ? (
          <Button type="button" size="sm" onClick={onCreate}>
            <Plus />
            {t('chapters.create.button')}
          </Button>
        ) : null}
      </CardHeader>
      <CardContent className="flex flex-col gap-3 px-4">
        <div
          role="group"
          aria-label={t('chapters.filters.status')}
          className="flex flex-wrap items-center gap-2"
        >
          <Button
            type="button"
            size="sm"
            variant={status === undefined ? 'default' : 'outline'}
            aria-pressed={status === undefined}
            onClick={() => handleStatusChange(undefined)}
          >
            {t('status.all')}
          </Button>
          {CHAPTER_STATUSES.map((value) => (
            <Button
              key={value}
              type="button"
              size="sm"
              variant={status === value ? 'default' : 'outline'}
              aria-pressed={status === value}
              onClick={() => handleStatusChange(value)}
            >
              {t(`status.${value}`)}
            </Button>
          ))}
        </div>

        {renderContent()}
      </CardContent>
    </Card>
  );
}
