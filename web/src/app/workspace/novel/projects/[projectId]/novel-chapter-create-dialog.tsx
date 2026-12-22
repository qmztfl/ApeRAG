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
  FormDescription,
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
  NovelChapterCreatePayload,
  NovelChapterItem,
} from '@/lib/api/novel-projects';
import { createNovelChapter } from '@/lib/api/novel-projects';
import { zodResolver } from '@hookform/resolvers/zod';
import { CircleAlert, LoaderCircle } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { useEffect, useMemo, useState } from 'react';
import { useForm } from 'react-hook-form';
import { toast } from 'sonner';
import * as z from 'zod';

type CreateFormValues = {
  title: string;
  chapterNumber: string;
  summary: string;
  sortOrder: string;
};

const EMPTY_VALUES: CreateFormValues = {
  title: '',
  chapterNumber: '',
  summary: '',
  sortOrder: '',
};

const TITLE_MAX_LENGTH = 512;

function isOptionalInteger(value: string, minimum: number): boolean {
  const trimmed = value.trim();
  if (trimmed === '') return true;
  if (!/^\d+$/.test(trimmed)) return false;
  return Number(trimmed) >= minimum;
}

export function NovelChapterCreateDialog({
  open,
  onOpenChange,
  projectId,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  onCreated: (chapter: NovelChapterItem) => void;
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
          .min(1, t('chapters.create.validation.title_required'))
          .max(
            TITLE_MAX_LENGTH,
            t('chapters.create.validation.title_too_long'),
          ),
        chapterNumber: z
          .string()
          .refine(
            (value) => isOptionalInteger(value, 1),
            t('chapters.create.validation.chapter_number_invalid'),
          ),
        summary: z.string(),
        sortOrder: z
          .string()
          .refine(
            (value) => isOptionalInteger(value, 0),
            t('chapters.create.validation.sort_order_invalid'),
          ),
      }),
    [t],
  );

  const form = useForm<CreateFormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: EMPTY_VALUES,
  });

  useEffect(() => {
    if (!open) {
      form.reset(EMPTY_VALUES);
      setError(null);
    }
  }, [open, form]);

  const handleOpenChange = (next: boolean) => {
    if (pending) return;
    onOpenChange(next);
  };

  const submit = form.handleSubmit(async (values) => {
    if (pending) return;

    setPending(true);
    setError(null);
    try {
      const payload: NovelChapterCreatePayload = { title: values.title };
      const summary = values.summary.trim();
      if (summary) payload.summary = summary;
      const chapterNumber = values.chapterNumber.trim();
      if (chapterNumber) payload.chapter_number = Number(chapterNumber);
      const sortOrder = values.sortOrder.trim();
      if (sortOrder) payload.sort_order = Number(sortOrder);

      const chapter = await createNovelChapter(projectId, payload);
      toast.success(t('chapters.create.success'));
      onCreated(chapter);
      onOpenChange(false);
    } catch (err) {
      setError(
        getNovelApiErrorInfo(err, t('chapters.create.error.description')),
      );
    } finally {
      setPending(false);
    }
  });

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t('chapters.create.title')}</DialogTitle>
          <DialogDescription className="break-words">
            {t('chapters.create.description')}
          </DialogDescription>
        </DialogHeader>

        <Form {...form}>
          <form onSubmit={submit} className="flex flex-col gap-4">
            {error ? (
              <Alert variant="destructive">
                <CircleAlert />
                <AlertTitle>{t('chapters.create.error.title')}</AlertTitle>
                <AlertDescription className="gap-2">
                  <p className="break-words">
                    {error.status === 401
                      ? t('chapters.create.error.unauthorized')
                      : error.message || t('chapters.create.error.description')}
                  </p>
                </AlertDescription>
              </Alert>
            ) : null}

            <FormField
              control={form.control}
              name="title"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>{t('chapters.create.fields.title')}</FormLabel>
                  <FormControl>
                    <Input {...field} disabled={pending} autoFocus />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            <FormField
              control={form.control}
              name="chapterNumber"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>
                    {t('chapters.create.fields.chapter_number')}
                  </FormLabel>
                  <FormControl>
                    <Input {...field} inputMode="numeric" disabled={pending} />
                  </FormControl>
                  <FormDescription>
                    {t('chapters.create.hints.chapter_number')}
                  </FormDescription>
                  <FormMessage />
                </FormItem>
              )}
            />

            <FormField
              control={form.control}
              name="sortOrder"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>
                    {t('chapters.create.fields.sort_order')}
                  </FormLabel>
                  <FormControl>
                    <Input {...field} inputMode="numeric" disabled={pending} />
                  </FormControl>
                  <FormDescription>
                    {t('chapters.create.hints.sort_order')}
                  </FormDescription>
                  <FormMessage />
                </FormItem>
              )}
            />

            <FormField
              control={form.control}
              name="summary"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>{t('chapters.create.fields.summary')}</FormLabel>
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

            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={pending}
                onClick={() => handleOpenChange(false)}
              >
                {t('chapters.create.cancel')}
              </Button>
              <Button type="submit" disabled={pending}>
                {pending ? <LoaderCircle className="animate-spin" /> : null}
                {pending
                  ? t('chapters.create.submitting')
                  : t('chapters.create.submit')}
              </Button>
            </DialogFooter>
          </form>
        </Form>
      </DialogContent>
    </Dialog>
  );
}
