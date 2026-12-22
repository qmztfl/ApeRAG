'use client';

import { PageTitle } from '@/components/page-container';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type { NovelChapterItem } from '@/lib/api/novel-projects';
import { getNovelChapter } from '@/lib/api/novel-projects';
import { ArrowLeft, CircleAlert, LoaderCircle, RotateCw } from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import Link from 'next/link';
import { useEffect, useState } from 'react';

type LoadStatus = 'loading' | 'success' | 'error' | 'not_found';

function statusVariant(
  status: NovelChapterItem['status'],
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

export function NovelChapterDetail({
  projectId,
  chapterId,
}: {
  projectId: string;
  chapterId: string;
}) {
  const t = useTranslations('page_novel_projects');
  const format = useFormatter();

  const [loadStatus, setLoadStatus] = useState<LoadStatus>('loading');
  const [chapter, setChapter] = useState<NovelChapterItem | null>(null);
  const [errorMessage, setErrorMessage] = useState('');
  const [reloadKey, setReloadKey] = useState(0);

  const errorFallback = t('chapter_detail.error.description');

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    setLoadStatus('loading');
    getNovelChapter(projectId, chapterId, controller.signal)
      .then((data) => {
        if (!active) return;
        setChapter(data);
        setLoadStatus('success');
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        const info = getNovelApiErrorInfo(error, errorFallback);
        if (info.status === 404) {
          setLoadStatus('not_found');
          return;
        }
        setErrorMessage(
          info.status === 401
            ? t('chapter_detail.error.unauthorized')
            : info.message,
        );
        setLoadStatus('error');
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [projectId, chapterId, reloadKey, errorFallback, t]);

  const backLink = (
    <Button asChild variant="ghost" size="sm" className="w-fit">
      <Link href={`/workspace/novel/projects/${projectId}`}>
        <ArrowLeft />
        {t('chapter_detail.back')}
      </Link>
    </Button>
  );

  if (loadStatus === 'loading') {
    return (
      <div className="flex flex-col gap-4">
        {backLink}
        <div
          role="status"
          className="text-muted-foreground flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed py-24"
        >
          <LoaderCircle className="size-6 animate-spin" />
          <span>{t('chapter_detail.loading')}</span>
        </div>
      </div>
    );
  }

  if (loadStatus === 'not_found') {
    return (
      <div className="flex flex-col gap-4">
        {backLink}
        <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed py-24 text-center">
          <div className="text-sm font-medium">
            {t('chapter_detail.not_found.title')}
          </div>
          <div className="text-muted-foreground text-sm">
            {t('chapter_detail.not_found.description')}
          </div>
        </div>
      </div>
    );
  }

  if (loadStatus === 'error') {
    return (
      <div className="flex flex-col gap-4">
        {backLink}
        <Alert variant="destructive">
          <CircleAlert />
          <AlertTitle>{t('chapter_detail.error.title')}</AlertTitle>
          <AlertDescription className="gap-2">
            <p className="break-words">{errorMessage || errorFallback}</p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setReloadKey((key) => key + 1)}
            >
              <RotateCw />
              {t('chapter_detail.error.retry')}
            </Button>
          </AlertDescription>
        </Alert>
      </div>
    );
  }

  if (!chapter) return null;

  return (
    <div className="flex flex-col gap-4">
      {backLink}

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <PageTitle className="mb-1 break-words">{chapter.title}</PageTitle>
          <p className="text-muted-foreground text-sm break-words">
            {chapter.summary || t('chapters.no_summary')}
          </p>
        </div>
        <Badge variant={statusVariant(chapter.status)}>
          {t(`status.${chapter.status}`)}
        </Badge>
      </div>

      <Card className="gap-3 rounded-md">
        <CardHeader className="px-4">
          <CardTitle className="text-sm">
            {t('chapter_detail.info_title')}
          </CardTitle>
        </CardHeader>
        <CardContent className="px-4">
          <dl className="grid gap-3 text-sm sm:grid-cols-2">
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapters.fields.chapter_number')}
              </dt>
              <dd>{chapter.chapter_number}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">{t('fields.status')}</dt>
              <dd>{t(`status.${chapter.status}`)}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapter_detail.fields.project')}
              </dt>
              <dd className="break-all">{chapter.project_id}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapters.fields.volume')}
              </dt>
              <dd className="break-all">
                {chapter.volume_id || t('chapters.volume_none')}
              </dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapters.fields.word_count')}
              </dt>
              <dd>{chapter.word_count}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapter_detail.fields.sort_order')}
              </dt>
              <dd>{chapter.sort_order}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapter_detail.fields.current_revision_id')}
              </dt>
              <dd className="break-all">
                {chapter.current_revision_id ||
                  t('chapter_detail.revision_none')}
              </dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapters.fields.updated_at')}
              </dt>
              <dd>
                {format.dateTime(new Date(chapter.gmt_updated), 'medium')}
              </dd>
            </div>
            <div className="flex flex-col gap-1 sm:col-span-2">
              <dt className="text-muted-foreground">
                {t('fields.created_at')}
              </dt>
              <dd>
                {format.dateTime(new Date(chapter.gmt_created), 'medium')}
              </dd>
            </div>
          </dl>
        </CardContent>
      </Card>
    </div>
  );
}
