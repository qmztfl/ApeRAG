'use client';

import { Markdown } from '@/components/markdown';
import { PageTitle } from '@/components/page-container';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Textarea } from '@/components/ui/textarea';
import type { NovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type { NovelChapterItem } from '@/lib/api/novel-projects';
import {
  getNovelChapter,
  getNovelChapterContent,
  saveNovelChapterContent,
} from '@/lib/api/novel-projects';
import {
  ArrowLeft,
  CircleAlert,
  LoaderCircle,
  Pencil,
  RotateCw,
} from 'lucide-react';
import { useFormatter, useTranslations } from 'next-intl';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { NovelChapterRevisions } from './novel-chapter-revisions';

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
  const [contentStatus, setContentStatus] = useState<LoadStatus>('loading');
  const [content, setContent] = useState<string | null>(null);
  const [contentRevisionId, setContentRevisionId] = useState<string | null>(
    null,
  );
  const [contentError, setContentError] = useState('');
  const [contentReloadKey, setContentReloadKey] = useState(0);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<NovelApiErrorInfo | null>(null);
  const [historyRefreshKey, setHistoryRefreshKey] = useState(0);
  const [refreshError, setRefreshError] = useState('');
  const saveControllerRef = useRef<AbortController | null>(null);
  // Metadata of the chapter currently on screen; used to tell a first load from
  // a background refresh of the same route.
  const chapterRef = useRef<NovelChapterItem | null>(null);

  // A save that outlives the current route must never touch the next chapter.
  useEffect(() => {
    return () => {
      saveControllerRef.current?.abort();
    };
  }, []);

  const errorFallback = t('chapter_detail.error.description');
  const contentErrorFallback = t('chapter_detail.content.error.description');

  // A different chapter must never inherit the previous draft or body.
  useEffect(() => {
    saveControllerRef.current?.abort();
    setEditing(false);
    setDraft('');
    setSaving(false);
    setSaveError(null);
    setRefreshError('');
    setContent(null);
    setContentRevisionId(null);
  }, [projectId, chapterId]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    // Refreshing the chapter that is already on screen must not flip the whole
    // page back to its first-load skeleton.
    const isRefresh =
      chapterRef.current?.project_id === projectId &&
      chapterRef.current?.id === chapterId;

    if (!isRefresh) {
      setLoadStatus('loading');
    }
    setRefreshError('');

    getNovelChapter(projectId, chapterId, controller.signal)
      .then((data) => {
        if (!active) return;
        chapterRef.current = data;
        setChapter(data);
        setLoadStatus('success');
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        const info = getNovelApiErrorInfo(error, errorFallback);
        if (isRefresh) {
          // Keep the current chapter visible, but surface that the refresh
          // failed instead of pretending the data is up to date.
          setRefreshError(
            info.status === 401
              ? t('chapter_detail.error.unauthorized')
              : info.message,
          );
          return;
        }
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

  // The body is loaded independently so a content failure never hides the
  // metadata that already loaded successfully.
  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    setContentStatus('loading');
    getNovelChapterContent(projectId, chapterId, controller.signal)
      .then((data) => {
        if (!active || controller.signal.aborted) return;
        // A body that belongs to another chapter must never become the text on
        // screen or the optimistic concurrency baseline for this chapter.
        if (data.chapter_id !== chapterId) {
          setContent(null);
          setContentRevisionId(null);
          setContentError(contentErrorFallback);
          setContentStatus('error');
          return;
        }
        setContent(data.content);
        setContentRevisionId(data.current_revision_id);
        setContentStatus('success');
      })
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        const info = getNovelApiErrorInfo(error, contentErrorFallback);
        if (info.status === 404) {
          setContentStatus('not_found');
          return;
        }
        setContentError(
          info.status === 401
            ? t('chapter_detail.content.error.unauthorized')
            : info.message,
        );
        setContentStatus('error');
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [projectId, chapterId, contentReloadKey, contentErrorFallback, t]);

  const startEditing = () => {
    setDraft(content ?? '');
    setSaveError(null);
    setEditing(true);
  };

  const cancelEditing = () => {
    setEditing(false);
    setDraft('');
    setSaveError(null);
  };

  const reloadLatestContent = () => {
    setEditing(false);
    setDraft('');
    setSaveError(null);
    setContentReloadKey((key) => key + 1);
    setReloadKey((key) => key + 1);
  };

  // Single refresh entry shared by save and restore: leave the editor, then
  // refresh metadata (silently, current revision id), the body and page 1 of
  // the history (remounted through its key).
  const refreshAfterMutation = () => {
    setEditing(false);
    setDraft('');
    setSaveError(null);
    setReloadKey((key) => key + 1);
    setContentReloadKey((key) => key + 1);
    setHistoryRefreshKey((key) => key + 1);
  };

  const saveDraft = async () => {
    if (saving) return;
    const controller = new AbortController();
    saveControllerRef.current = controller;
    setSaving(true);
    setSaveError(null);
    try {
      await saveNovelChapterContent(
        projectId,
        chapterId,
        {
          content: draft,
          // Always send the baseline captured when this edit started. Re-reading
          // the latest revision here would defeat the optimistic concurrency
          // check and silently overwrite another writer's work.
          base_revision_id: contentRevisionId,
        },
        controller.signal,
      );
      // Ignore a save that finished after switching project/chapter or unmount.
      if (controller.signal.aborted) return;
      toast.success(t('chapter_detail.content.editor.saved'));
      refreshAfterMutation();
    } catch (error) {
      if (controller.signal.aborted) return;
      setSaveError(
        getNovelApiErrorInfo(
          error,
          t('chapter_detail.content.editor.error.description'),
        ),
      );
    } finally {
      if (saveControllerRef.current === controller) {
        saveControllerRef.current = null;
      }
      // An aborted save belongs to a previous route; never re-enable saving of
      // the chapter that replaced it.
      if (!controller.signal.aborted) {
        setSaving(false);
      }
    }
  };

  const handleRevisionRestored = () => {
    refreshAfterMutation();
  };

  const backLink = (
    <Button asChild variant="ghost" size="sm" className="w-fit">
      <Link href={`/workspace/novel/projects/${projectId}`}>
        <ArrowLeft />
        {t('chapter_detail.back')}
      </Link>
    </Button>
  );

  const loadingView = (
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

  if (loadStatus === 'loading') {
    return loadingView;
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

  // Render-time scope check: effects run after the first commit, so the stored
  // metadata may still belong to the previous project/chapter for one frame.
  const activeChapter =
    chapter && chapter.project_id === projectId && chapter.id === chapterId
      ? chapter
      : null;

  if (!activeChapter) {
    return loadingView;
  }

  return (
    <div className="flex flex-col gap-4">
      {backLink}

      {refreshError ? (
        <Alert variant="destructive">
          <CircleAlert />
          <AlertTitle>{t('chapter_detail.error.title')}</AlertTitle>
          <AlertDescription className="gap-2">
            <p className="break-words">{refreshError}</p>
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
      ) : null}

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <PageTitle className="mb-1 break-words">
            {activeChapter.title}
          </PageTitle>
          <p className="text-muted-foreground text-sm break-words">
            {activeChapter.summary || t('chapters.no_summary')}
          </p>
        </div>
        <Badge variant={statusVariant(activeChapter.status)}>
          {t(`status.${activeChapter.status}`)}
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
              <dd>{activeChapter.chapter_number}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">{t('fields.status')}</dt>
              <dd>{t(`status.${activeChapter.status}`)}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapter_detail.fields.project')}
              </dt>
              <dd className="break-all">{activeChapter.project_id}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapters.fields.volume')}
              </dt>
              <dd className="break-all">
                {activeChapter.volume_id || t('chapters.volume_none')}
              </dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapters.fields.word_count')}
              </dt>
              <dd>{activeChapter.word_count}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapter_detail.fields.sort_order')}
              </dt>
              <dd>{activeChapter.sort_order}</dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapter_detail.fields.current_revision_id')}
              </dt>
              <dd className="break-all">
                {activeChapter.current_revision_id ||
                  t('chapter_detail.revision_none')}
              </dd>
            </div>
            <div className="flex flex-col gap-1">
              <dt className="text-muted-foreground">
                {t('chapters.fields.updated_at')}
              </dt>
              <dd>
                {format.dateTime(new Date(activeChapter.gmt_updated), 'medium')}
              </dd>
            </div>
            <div className="flex flex-col gap-1 sm:col-span-2">
              <dt className="text-muted-foreground">
                {t('fields.created_at')}
              </dt>
              <dd>
                {format.dateTime(new Date(activeChapter.gmt_created), 'medium')}
              </dd>
            </div>
          </dl>
        </CardContent>
      </Card>

      <Card className="gap-3 rounded-md">
        <CardHeader className="flex flex-row items-center justify-between gap-2 px-4">
          <CardTitle className="text-sm">
            {t('chapter_detail.content.title')}
          </CardTitle>
          {contentStatus === 'success' && !editing ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={startEditing}
            >
              <Pencil />
              {t('chapter_detail.content.editor.edit')}
            </Button>
          ) : null}
        </CardHeader>
        <CardContent className="px-4">
          {editing ? (
            <div className="flex flex-col gap-3">
              {saveError?.status === 409 ? (
                <Alert variant="destructive">
                  <CircleAlert />
                  <AlertTitle>
                    {t('chapter_detail.content.editor.conflict.title')}
                  </AlertTitle>
                  <AlertDescription className="gap-2">
                    <p className="break-words">
                      {t('chapter_detail.content.editor.conflict.description')}
                    </p>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={saving}
                      onClick={reloadLatestContent}
                    >
                      <RotateCw />
                      {t('chapter_detail.content.editor.conflict.reload')}
                    </Button>
                  </AlertDescription>
                </Alert>
              ) : null}

              {saveError && saveError.status !== 409 ? (
                <Alert variant="destructive">
                  <CircleAlert />
                  <AlertTitle>
                    {t('chapter_detail.content.editor.error.title')}
                  </AlertTitle>
                  <AlertDescription className="gap-2">
                    <p className="break-words">
                      {saveError.status === 401
                        ? t('chapter_detail.content.editor.error.unauthorized')
                        : saveError.message ||
                          t('chapter_detail.content.editor.error.description')}
                    </p>
                  </AlertDescription>
                </Alert>
              ) : null}

              <Textarea
                aria-label={t('chapter_detail.content.editor.label')}
                value={draft}
                disabled={saving}
                onChange={(event) => setDraft(event.target.value)}
                className="min-h-64 font-mono text-sm"
              />

              <div className="flex flex-wrap items-center justify-end gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={saving}
                  onClick={cancelEditing}
                >
                  {t('chapter_detail.content.editor.cancel')}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  disabled={saving}
                  onClick={saveDraft}
                >
                  {saving ? <LoaderCircle className="animate-spin" /> : null}
                  {saving
                    ? t('chapter_detail.content.editor.saving')
                    : t('chapter_detail.content.editor.save')}
                </Button>
              </div>
            </div>
          ) : null}

          {!editing && contentStatus === 'loading' ? (
            <div
              role="status"
              className="text-muted-foreground flex items-center gap-2 py-6 text-sm"
            >
              <LoaderCircle className="size-4 animate-spin" />
              <span>{t('chapter_detail.content.loading')}</span>
            </div>
          ) : null}

          {contentStatus === 'not_found' ? (
            <p className="text-muted-foreground py-6 text-sm">
              {t('chapter_detail.content.error.not_found')}
            </p>
          ) : null}

          {contentStatus === 'error' ? (
            <Alert variant="destructive">
              <CircleAlert />
              <AlertTitle>{t('chapter_detail.content.error.title')}</AlertTitle>
              <AlertDescription className="gap-2">
                <p className="break-words">
                  {contentError || contentErrorFallback}
                </p>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setContentReloadKey((key) => key + 1)}
                >
                  <RotateCw />
                  {t('chapter_detail.content.error.retry')}
                </Button>
              </AlertDescription>
            </Alert>
          ) : null}

          {!editing && contentStatus === 'success' ? (
            content && content.trim() ? (
              <div className="text-sm">
                <Markdown>{content}</Markdown>
              </div>
            ) : (
              <p className="text-muted-foreground py-6 text-sm">
                {t('chapter_detail.content.empty')}
              </p>
            )
          ) : null}
        </CardContent>
      </Card>

      <NovelChapterRevisions
        // Remount on chapter switch (page 1) and after a save (fresh first page).
        key={`${projectId}:${chapterId}:${historyRefreshKey}`}
        projectId={projectId}
        chapterId={chapterId}
        currentRevisionId={activeChapter.current_revision_id}
        onRestored={handleRevisionRestored}
      />
    </div>
  );
}
