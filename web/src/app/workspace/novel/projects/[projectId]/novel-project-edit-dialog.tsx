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
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import type { NovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import { getNovelApiErrorInfo } from '@/lib/api/novel-knowledge';
import type {
  NovelProjectDetail,
  NovelProjectUpdatePayload,
} from '@/lib/api/novel-projects';
import { updateNovelProject } from '@/lib/api/novel-projects';
import { zodResolver } from '@hookform/resolvers/zod';
import { CircleAlert, LoaderCircle } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { useEffect, useMemo, useState } from 'react';
import { useForm } from 'react-hook-form';
import { toast } from 'sonner';
import * as z from 'zod';

type EditFormValues = {
  title: string;
  description: string;
  genre: string;
};

const TITLE_MAX_LENGTH = 256;
const GENRE_MAX_LENGTH = 64;

export function NovelProjectEditDialog({
  open,
  onOpenChange,
  project,
  onUpdated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  project: NovelProjectDetail;
  onUpdated: (project: NovelProjectDetail) => void;
}) {
  const t = useTranslations('page_novel_projects');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<NovelApiErrorInfo | null>(null);

  const formSchema = useMemo(
    () =>
      z.object({
        title: z
          .string()
          .trim()
          .min(1, t('edit.validation.title_required'))
          .max(TITLE_MAX_LENGTH, t('edit.validation.title_too_long')),
        description: z.string(),
        genre: z
          .string()
          .trim()
          .max(GENRE_MAX_LENGTH, t('edit.validation.genre_too_long')),
      }),
    [t],
  );

  const form = useForm<EditFormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      title: project.title,
      description: project.description ?? '',
      genre: project.genre ?? '',
    },
  });

  useEffect(() => {
    if (open) {
      form.reset({
        title: project.title,
        description: project.description ?? '',
        genre: project.genre ?? '',
      });
      setError(null);
    }
  }, [open, project, form]);

  const handleOpenChange = (next: boolean) => {
    if (pending) return;
    onOpenChange(next);
  };

  const submit = form.handleSubmit(async (values) => {
    if (pending) return;

    setPending(true);
    setError(null);
    try {
      const payload: NovelProjectUpdatePayload = {
        title: values.title,
        description: values.description.trim() || null,
        genre: values.genre || null,
      };
      const updated = await updateNovelProject(project.id, payload);
      toast.success(t('edit.success'));
      onUpdated(updated);
      onOpenChange(false);
    } catch (err) {
      setError(getNovelApiErrorInfo(err, t('edit.error.description')));
    } finally {
      setPending(false);
    }
  });

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t('edit.title')}</DialogTitle>
          <DialogDescription className="break-words">
            {t('edit.description')}
          </DialogDescription>
        </DialogHeader>

        <Form {...form}>
          <form onSubmit={submit} className="flex flex-col gap-4">
            {error ? (
              <Alert variant="destructive">
                <CircleAlert />
                <AlertTitle>{t('edit.error.title')}</AlertTitle>
                <AlertDescription className="gap-2">
                  <p className="break-words">
                    {error.status === 401
                      ? t('edit.error.unauthorized')
                      : error.message || t('edit.error.description')}
                  </p>
                </AlertDescription>
              </Alert>
            ) : null}

            <FormField
              control={form.control}
              name="title"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>{t('edit.fields.title')}</FormLabel>
                  <FormControl>
                    <Input {...field} disabled={pending} />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            <FormField
              control={form.control}
              name="description"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>{t('edit.fields.description')}</FormLabel>
                  <FormControl>
                    <Textarea
                      {...field}
                      className="min-h-20"
                      disabled={pending}
                    />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            <FormField
              control={form.control}
              name="genre"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>{t('edit.fields.genre')}</FormLabel>
                  <FormControl>
                    <Input {...field} disabled={pending} />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={pending}
                onClick={() => handleOpenChange(false)}
              >
                {t('edit.cancel')}
              </Button>
              <Button type="submit" disabled={pending}>
                {pending ? <LoaderCircle className="animate-spin" /> : null}
                {pending ? t('edit.saving') : t('edit.save')}
              </Button>
            </DialogFooter>
          </form>
        </Form>
      </DialogContent>
    </Dialog>
  );
}
