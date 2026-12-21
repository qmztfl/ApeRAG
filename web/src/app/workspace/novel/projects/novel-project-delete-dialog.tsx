'use client';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import type { NovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import { deleteNovelProject } from '@/lib/api/novel-projects';
import { CircleAlert, LoaderCircle, Trash2 } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { useState } from 'react';
import { toast } from 'sonner';

export function NovelProjectDeleteDialog({
  open,
  onOpenChange,
  project,
  onDeleted,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  project: { id: string; title: string };
  onDeleted: (projectId: string) => void;
}) {
  const t = useTranslations('page_novel_projects');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<NovelApiErrorInfo | null>(null);

  const handleOpenChange = (next: boolean) => {
    if (pending) return;
    if (!next) setError(null);
    onOpenChange(next);
  };

  const confirmDelete = async () => {
    if (pending) return;

    setPending(true);
    setError(null);
    try {
      await deleteNovelProject(project.id);
      toast.success(t('delete.success'));
      onDeleted(project.id);
      onOpenChange(false);
    } catch (err) {
      setError(getNovelApiErrorInfo(err, t('delete.error.description')));
    } finally {
      setPending(false);
    }
  };

  const errorMessage = (() => {
    if (!error) return '';
    if (error.status === 401) return t('delete.error.unauthorized');
    if (error.status === 404) return t('delete.error.not_found');
    return error.message || t('delete.error.description');
  })();

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t('delete.title')}</DialogTitle>
          <DialogDescription className="break-words">
            {t('delete.description', { title: project.title })}
          </DialogDescription>
        </DialogHeader>

        <p className="text-muted-foreground text-sm break-words">
          {t('delete.impact')}
        </p>

        {error ? (
          <Alert variant="destructive">
            <CircleAlert />
            <AlertTitle>{t('delete.error.title')}</AlertTitle>
            <AlertDescription className="gap-2">
              <p className="break-words">{errorMessage}</p>
            </AlertDescription>
          </Alert>
        ) : null}

        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            disabled={pending}
            onClick={() => handleOpenChange(false)}
          >
            {t('delete.cancel')}
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={pending}
            onClick={confirmDelete}
          >
            {pending ? <LoaderCircle className="animate-spin" /> : <Trash2 />}
            {pending ? t('delete.deleting') : t('delete.confirm')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
