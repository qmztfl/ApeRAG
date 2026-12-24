'use client';

import { PageTitle } from '@/components/page-container';
import { useNovelProject } from '@/components/providers/novel-project-provider';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import type { NovelProjectDetail as NovelProjectDetailData } from '@/lib/api/novel-projects';
import {
  ArrowLeft,
  CircleAlert,
  ListChecks,
  LoaderCircle,
  Pencil,
  RotateCw,
  Trash2,
} from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import { NovelProjectDeleteDialog } from '../novel-project-delete-dialog';
import { NovelChapterCreateDialog } from './novel-chapter-create-dialog';
import { NovelChapterList } from './novel-chapter-list';
import { NovelProjectEditDialog } from './novel-project-edit-dialog';
import { CHAPTERS_SECTION_ID } from './novel-project-nav';

function statusVariant(
  status: NovelProjectDetailData['status'],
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

export function NovelProjectDetail() {
  const t = useTranslations('page_novel_projects');
  const format = useFormatter();
  const router = useRouter();
  // The project is loaded once by the project layout; this page never re-fetches
  // it, so the workspace header and the page always show the same data.
  const { projectId, project, status, errorMessage, refresh, applyProject } =
    useNovelProject();

  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [chapterCreateOpen, setChapterCreateOpen] = useState(false);
  const [chapterRefreshToken, setChapterRefreshToken] = useState(0);

  // Never carry a pending chapter creation over to another project.
  useEffect(() => {
    setChapterCreateOpen(false);
  }, [projectId]);

  // Deep link support: ".../projects/{id}#novel-chapters" can be resolved before
  // the project (and therefore the chapter section) has been rendered.
  useEffect(() => {
    if (status !== 'success') return;
    if (window.location.hash !== `#${CHAPTERS_SECTION_ID}`) return;
    document
      .getElementById(CHAPTERS_SECTION_ID)
      ?.scrollIntoView({ block: 'start' });
  }, [status]);

  const backLink = (
    <Button asChild variant="ghost" size="sm" className="w-fit">
      <Link href="/workspace/novel/projects">
        <ArrowLeft />
        {t('detail.back')}
      </Link>
    </Button>
  );

  if (status === 'loading') {
    return (
      <div className="flex flex-col gap-4">
        {backLink}
        <div
          role="status"
          className="text-muted-foreground flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed py-24"
        >
          <LoaderCircle className="size-6 animate-spin" />
          <span>{t('detail.loading')}</span>
        </div>
      </div>
    );
  }

  if (status === 'not_found') {
    return (
      <div className="flex flex-col gap-4">
        {backLink}
        <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed py-24 text-center">
          <div className="text-sm font-medium">
            {t('detail.not_found.title')}
          </div>
          <div className="text-muted-foreground text-sm">
            {t('detail.not_found.description')}
          </div>
        </div>
      </div>
    );
  }

  if (status === 'error') {
    return (
      <div className="flex flex-col gap-4">
        {backLink}
        <Alert variant="destructive">
          <CircleAlert />
          <AlertTitle>{t('detail.error.title')}</AlertTitle>
          <AlertDescription className="gap-2">
            <p className="break-words">
              {errorMessage || t('detail.error.description')}
            </p>
            <Button type="button" variant="outline" size="sm" onClick={refresh}>
              <RotateCw />
              {t('detail.error.retry')}
            </Button>
          </AlertDescription>
        </Alert>
      </div>
    );
  }

  // The provider already scopes the project to the route project id; this check
  // keeps the page safe if the context is ever reused with another id.
  const activeProject = project && project.id === projectId ? project : null;

  if (!activeProject) {
    return (
      <div className="flex flex-col gap-4">
        {backLink}
        <div
          role="status"
          className="text-muted-foreground flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed py-24"
        >
          <LoaderCircle className="size-6 animate-spin" />
          <span>{t('detail.loading')}</span>
        </div>
      </div>
    );
  }

  const settingsEntries =
    activeProject.settings && Object.keys(activeProject.settings).length > 0
      ? JSON.stringify(activeProject.settings, null, 2)
      : null;

  return (
    <div className="flex flex-col gap-4">
      {backLink}

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <PageTitle className="mb-1 break-words">
            {activeProject.title}
          </PageTitle>
          <p className="text-muted-foreground text-sm break-words">
            {activeProject.description || t('detail.no_description')}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={statusVariant(activeProject.status)}>
            {t(`status.${activeProject.status}`)}
          </Badge>
          <Button variant="outline" size="sm" asChild>
            <Link
              href={`/workspace/novel/projects/${projectId}/knowledge-candidates`}
            >
              <ListChecks />
              {t('detail.knowledge_candidates')}
            </Link>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setEditOpen(true)}
          >
            <Pencil />
            {t('edit.button')}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => setDeleteOpen(true)}
          >
            <Trash2 />
            {t('delete.button')}
          </Button>
        </div>
      </div>

      <Card className="gap-3 rounded-md">
        <CardHeader className="px-4">
          <CardTitle className="text-sm">{t('detail.fields.title')}</CardTitle>
        </CardHeader>
        <CardContent className="px-4">
          <dl className="grid gap-3 text-sm sm:grid-cols-2">
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">{t('fields.genre')}</dt>
              <dd className="break-words">
                {activeProject.genre || t('genre_empty')}
              </dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">{t('fields.status')}</dt>
              <dd>{t(`status.${activeProject.status}`)}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('fields.collection_id')}
              </dt>
              <dd className="break-all">
                {activeProject.collection_id || t('detail.collection_none')}
              </dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('fields.created_at')}
              </dt>
              <dd>
                {format.dateTime(new Date(activeProject.gmt_created), 'medium')}
              </dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('fields.updated_at')}
              </dt>
              <dd>
                {format.dateTime(new Date(activeProject.gmt_updated), 'medium')}
              </dd>
            </div>
          </dl>
        </CardContent>
      </Card>

      <div id={CHAPTERS_SECTION_ID}>
        <NovelChapterList
          key={projectId}
          projectId={projectId}
          refreshToken={chapterRefreshToken}
          onCreate={() => setChapterCreateOpen(true)}
        />
      </div>

      <Card className="gap-3 rounded-md">
        <CardHeader className="px-4">
          <CardTitle className="text-sm">{t('fields.settings')}</CardTitle>
        </CardHeader>
        <CardContent className="px-4">
          {settingsEntries ? (
            <pre className="bg-muted max-h-96 overflow-auto rounded-md p-3 text-xs break-all whitespace-pre-wrap">
              {settingsEntries}
            </pre>
          ) : (
            <p className="text-muted-foreground text-sm">
              {t('detail.settings_empty')}
            </p>
          )}
        </CardContent>
      </Card>

      <NovelChapterCreateDialog
        open={chapterCreateOpen}
        onOpenChange={setChapterCreateOpen}
        projectId={projectId}
        onCreated={() => setChapterRefreshToken((token) => token + 1)}
      />

      <NovelProjectEditDialog
        open={editOpen}
        onOpenChange={setEditOpen}
        project={activeProject}
        onUpdated={(updated) => applyProject(updated)}
      />

      <NovelProjectDeleteDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        project={activeProject}
        onDeleted={() => router.push('/workspace/novel/projects')}
      />
    </div>
  );
}
