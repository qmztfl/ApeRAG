'use client';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardAction,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type {
  NovelProjectItem,
  NovelProjectListResult,
  NovelProjectStatus,
} from '@/lib/api/novel-projects';
import {
  NOVEL_PROJECTS_PAGE_SIZE,
  listNovelProjects,
} from '@/lib/api/novel-projects';
import {
  Calendar,
  CircleAlert,
  Inbox,
  LoaderCircle,
  Plus,
  RotateCw,
  Trash2,
} from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { NovelProjectCreateDialog } from './novel-project-create-dialog';
import { NovelProjectDeleteDialog } from './novel-project-delete-dialog';

type LoadStatus = 'loading' | 'success' | 'error';

const PROJECT_STATUSES: NovelProjectStatus[] = ['DRAFT', 'ACTIVE', 'ARCHIVED'];

function statusVariant(
  status: NovelProjectStatus,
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

export function NovelProjectList() {
  const t = useTranslations('page_novel_projects');
  const format = useFormatter();

  const [status, setStatus] = useState<NovelProjectStatus | undefined>();
  const [page, setPage] = useState(1);
  const [loadStatus, setLoadStatus] = useState<LoadStatus>('loading');
  const [result, setResult] = useState<NovelProjectListResult | null>(null);
  const [errorMessage, setErrorMessage] = useState('');
  const [reloadKey, setReloadKey] = useState(0);
  const [createOpen, setCreateOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<NovelProjectItem | null>(
    null,
  );

  const errorFallback = t('error.description');

  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    setLoadStatus('loading');
    listNovelProjects(
      {
        page,
        page_size: NOVEL_PROJECTS_PAGE_SIZE,
        ...(status ? { status } : {}),
      },
      controller.signal,
    )
      .then((data) => {
        if (!active) return;
        // A filter or a page can become empty after data changes elsewhere.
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
          info.status === 401 ? t('error.unauthorized') : info.message,
        );
        setLoadStatus('error');
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [page, status, reloadKey, errorFallback, t]);

  const handleStatusChange = (next: NovelProjectStatus | undefined) => {
    setStatus(next);
    setPage(1);
  };

  const handleRetry = () => {
    setReloadKey((key) => key + 1);
  };

  const handleCreated = () => {
    // New projects are DRAFT, so clear any filter and return to the first page
    // to make sure the created project is visible in the refreshed list.
    setCreateOpen(false);
    setStatus(undefined);
    setPage(1);
    setReloadKey((key) => key + 1);
  };

  const handleDeleted = () => {
    setDeleteTarget(null);
    setReloadKey((key) => key + 1);
  };

  const renderContent = () => {
    if (loadStatus === 'loading') {
      return (
        <div
          role="status"
          className="text-muted-foreground flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed py-24"
        >
          <LoaderCircle className="size-6 animate-spin" />
          <span>{t('loading')}</span>
        </div>
      );
    }

    if (loadStatus === 'error') {
      return (
        <Alert variant="destructive">
          <CircleAlert />
          <AlertTitle>{t('error.title')}</AlertTitle>
          <AlertDescription className="gap-2">
            <p className="break-words">{errorMessage || errorFallback}</p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleRetry}
            >
              <RotateCw />
              {t('error.retry')}
            </Button>
          </AlertDescription>
        </Alert>
      );
    }

    if (!result || result.items.length === 0) {
      return (
        <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed py-24 text-center">
          <Inbox className="text-muted-foreground size-8" />
          <div className="text-sm font-medium">{t('empty.title')}</div>
          <div className="text-muted-foreground text-sm">
            {t('empty.description')}
          </div>
        </div>
      );
    }

    return (
      <>
        <div className="text-muted-foreground mb-3 text-sm">
          {t('total', { total: String(result.total) })}
        </div>
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {result.items.map((project) => (
            <Card
              key={project.id}
              className="hover:bg-accent/30 h-full gap-3 rounded-md"
            >
              <Link
                href={`/workspace/novel/projects/${project.id}`}
                className="flex flex-1 flex-col gap-3"
              >
                <CardHeader className="px-4">
                  <CardTitle className="break-words">{project.title}</CardTitle>
                  <CardAction>
                    <Badge variant={statusVariant(project.status)}>
                      {t(`status.${project.status}`)}
                    </Badge>
                  </CardAction>
                </CardHeader>
                <CardDescription className="line-clamp-2 px-4">
                  {project.description || t('no_description')}
                </CardDescription>
              </Link>
              <CardFooter className="mt-auto flex items-end justify-between gap-2 px-4 text-xs">
                <div className="flex flex-col gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    {project.genre ? (
                      <Badge variant="outline">{project.genre}</Badge>
                    ) : (
                      <span className="text-muted-foreground">
                        {t('genre_empty')}
                      </span>
                    )}
                  </div>
                  <div className="text-muted-foreground flex flex-col gap-1">
                    <span className="flex items-center gap-1">
                      <Calendar className="size-3" />
                      {t('fields.created_at')}:{' '}
                      {format.dateTime(new Date(project.gmt_created), 'medium')}
                    </span>
                    <span>
                      {t('fields.updated_at')}:{' '}
                      {format.dateTime(new Date(project.gmt_updated), 'medium')}
                    </span>
                  </div>
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`${t('delete.button')}: ${project.title}`}
                  onClick={() => setDeleteTarget(project)}
                >
                  <Trash2 />
                </Button>
              </CardFooter>
            </Card>
          ))}
        </div>

        <div className="mt-4 flex flex-col items-center justify-between gap-2 sm:flex-row">
          <div className="text-muted-foreground text-sm">
            {t('pagination.summary', {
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
              {t('pagination.previous')}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!result.has_next}
              onClick={() => setPage((current) => current + 1)}
            >
              {t('pagination.next')}
            </Button>
          </div>
        </div>
      </>
    );
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div
          role="group"
          aria-label={t('filters.status')}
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
          {PROJECT_STATUSES.map((value) => (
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
        <Button type="button" size="sm" onClick={() => setCreateOpen(true)}>
          <Plus />
          {t('create.button')}
        </Button>
      </div>

      {renderContent()}

      <NovelProjectCreateDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreated={handleCreated}
      />

      {deleteTarget ? (
        <NovelProjectDeleteDialog
          key={deleteTarget.id}
          open
          onOpenChange={(next) => {
            if (!next) setDeleteTarget(null);
          }}
          project={deleteTarget}
          onDeleted={handleDeleted}
        />
      ) : null}
    </div>
  );
}
