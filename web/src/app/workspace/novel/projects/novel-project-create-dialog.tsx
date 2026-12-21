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
import type { NovelProjectDetail } from '@/lib/api/novel-projects';
import { createNovelProject } from '@/lib/api/novel-projects';
import { zodResolver } from '@hookform/resolvers/zod';
import { CircleAlert, LoaderCircle } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { useEffect, useMemo, useState } from 'react';
import { useForm } from 'react-hook-form';
import { toast } from 'sonner';
import * as z from 'zod';

type CreateFormValues = {
  title: string;
  description: string;
  genre: string;
};

const EMPTY_VALUES: CreateFormValues = {
  title: '',
  description: '',
  genre: '',
};

const TITLE_MAX_LENGTH = 256;
const GENRE_MAX_LENGTH = 64;

export function NovelProjectCreateDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (project: NovelProjectDetail) => void;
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
          .min(1, t('create.validation.title_required'))
          .max(TITLE_MAX_LENGTH, t('create.validation.title_too_long')),
        description: z.string(),
        genre: z
          .string()
          .trim()
          .max(GENRE_MAX_LENGTH, t('create.validation.genre_too_long')),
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
      const project = await createNovelProject({
        title: values.title,
        description: values.description.trim() || undefined,
        genre: values.genre || undefined,
      });
      toast.success(t('create.success'));
      onCreated(project);
      onOpenChange(false);
    } catch (err) {
      setError(getNovelApiErrorInfo(err, t('create.error.description')));
    } finally {
      setPending(false);
    }
  });

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t('create.title')}</DialogTitle>
          <DialogDescription className="break-words">
            {t('create.description')}
          </DialogDescription>
        </DialogHeader>

        <Form {...form}>
          <form onSubmit={submit} className="flex flex-col gap-4">
            {error ? (
              <Alert variant="destructive">
                <CircleAlert />
                <AlertTitle>{t('create.error.title')}</AlertTitle>
                <AlertDescription className="gap-2">
                  <p className="break-words">
                    {error.status === 401
                      ? t('create.error.unauthorized')
                      : error.message || t('create.error.description')}
                  </p>
                </AlertDescription>
              </Alert>
            ) : null}

            <FormField
              control={form.control}
              name="title"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>{t('create.fields.title')}</FormLabel>
                  <FormControl>
                    <Input {...field} disabled={pending} autoFocus />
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
                  <FormLabel>{t('create.fields.description')}</FormLabel>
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
                  <FormLabel>{t('create.fields.genre')}</FormLabel>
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
                {t('create.cancel')}
              </Button>
              <Button type="submit" disabled={pending}>
                {pending ? <LoaderCircle className="animate-spin" /> : null}
                {pending ? t('create.submitting') : t('create.submit')}
              </Button>
            </DialogFooter>
          </form>
        </Form>
      </DialogContent>
    </Dialog>
  );
}
