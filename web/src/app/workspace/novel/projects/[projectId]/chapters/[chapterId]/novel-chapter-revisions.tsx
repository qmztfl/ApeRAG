'use client';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type { NovelRevisionListResult } from '@/lib/api/novel-projects';
import {
  NOVEL_REVISIONS_PAGE_SIZE,
  listNovelChapterRevisions,
} from '@/lib/api/novel-projects';
import { CircleAlert, History, LoaderCircle, RotateCw } from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import { useEffect, useState } from 'react';

type LoadStatus = 'loading' | 'success' | 'error';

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
}

export function NovelChapterRevisions({
  projectId,
  chapterId,
  currentRevisionId,
}: NovelChapterRevisionsProps) {
  const t = useTranslations('page_novel_projects');
  const format = useFormatter();

  const [page, setPage] = useState(1);
  const [loadStatus, setLoadStatus] = useState<LoadStatus>('loading');
  const [result, setResult] = useState<NovelRevisionListResult | null>(null);
  const [errorMessage, setErrorMessage] = useState('');
  const [reloadKey, setReloadKey] = useState(0);

  const errorFallback = t('chapter_revisions.error.description');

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
              onClick={() => setPage((current) => Math.max(1, current - 1))}
            >
              {t('chapter_revisions.pagination.previous')}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!result.has_next}
              onClick={() => setPage((current) => current + 1)}
            >
              {t('chapter_revisions.pagination.next')}
            </Button>
          </div>
        </div>
      </div>
    );
  };

  return (
    <Card className="gap-3 rounded-md">
      <CardHeader className="px-4">
        <CardTitle className="text-sm">
          {t('chapter_revisions.title')}
        </CardTitle>
      </CardHeader>
      <CardContent className="px-4">{renderContent()}</CardContent>
    </Card>
  );
}
