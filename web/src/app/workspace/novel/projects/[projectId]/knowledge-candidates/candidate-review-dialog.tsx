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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import type {
  NovelAliasCandidate,
  NovelAliasReviewChanges,
  NovelApiErrorInfo,
  NovelCandidateReviewResponse,
  NovelEntityCandidate,
  NovelEntityReviewChanges,
  NovelRelationshipCandidate,
  NovelRelationshipReviewChanges,
  NovelReviewDecision,
} from '@/lib/api/novel-knowledge';
import {
  getNovelApiErrorInfo,
  reviewNovelKnowledgeCandidate,
} from '@/lib/api/novel-knowledge';
import { zodResolver } from '@hookform/resolvers/zod';
import { CircleAlert, LoaderCircle } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { useMemo, useState } from 'react';
import { useForm } from 'react-hook-form';
import { toast } from 'sonner';
import * as z from 'zod';

export type CandidateReviewMode = 'confirm' | 'reject' | 'edit';

type NovelCandidate =
  | NovelEntityCandidate
  | NovelAliasCandidate
  | NovelRelationshipCandidate;

type EditFormValues = {
  name: string;
  entity_type: string;
  description: string;
  attributes: string;
  confidence: string;
  alias_text: string;
  alias_type: string;
  context_hint: string;
  properties: string;
  story_time_end: string;
  story_time_note: string;
};

const ENTITY_TYPES = [
  'CHARACTER',
  'ORGANIZATION',
  'LOCATION',
  'ITEM',
  'CREATURE',
  'CONCEPT',
];

const ALIAS_TYPES = [
  'ALIAS',
  'TITLE',
  'NICKNAME',
  'PSEUDONYM',
  'FORMER_NAME',
  'MISNOMER',
];

function candidateDisplayName(candidate: NovelCandidate): string {
  if (candidate.candidate_type === 'entity') return candidate.name;
  if (candidate.candidate_type === 'alias') return candidate.alias_text;
  return `${candidate.source_entity_name ?? candidate.source_entity_id} → ${
    candidate.target_entity_name ?? candidate.target_entity_id
  }`;
}

function parseJsonObject(value: string): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(value);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch {
    return null;
  }
  return null;
}

function isJsonObject(value: string): boolean {
  return value.trim() === '' || parseJsonObject(value) !== null;
}

function isConfidence(value: string): boolean {
  if (!value.trim()) return true;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 && parsed <= 1;
}

function buildDefaultValues(candidate: NovelCandidate): EditFormValues {
  const isEntity = candidate.candidate_type === 'entity';
  const isAlias = candidate.candidate_type === 'alias';
  const confidence =
    candidate.candidate_type === 'alias' ? null : candidate.confidence;
  const contextHint =
    candidate.candidate_type === 'alias' ? candidate.context_hint : null;

  return {
    name: isEntity ? candidate.name : '',
    entity_type: isEntity ? candidate.entity_type : '',
    description: candidate.description ?? '',
    attributes: '',
    confidence:
      confidence === null || confidence === undefined ? '' : String(confidence),
    alias_text: isAlias ? candidate.alias_text : '',
    alias_type: isAlias ? candidate.alias_type : '',
    context_hint: contextHint ?? '',
    properties: '',
    story_time_end: '',
    story_time_note: '',
  };
}

function buildEntityChanges(
  candidate: NovelEntityCandidate,
  values: EditFormValues,
): NovelEntityReviewChanges {
  const changes: NovelEntityReviewChanges = {};
  const description = candidate.description ?? '';
  const confidence =
    candidate.confidence === null || candidate.confidence === undefined
      ? ''
      : String(candidate.confidence);

  if (values.name.trim() !== candidate.name) {
    changes.name = values.name.trim();
  }
  if (values.entity_type !== candidate.entity_type) {
    changes.entity_type = values.entity_type;
  }
  if (values.description !== description) {
    changes.description = values.description.trim() || null;
  }
  if (values.attributes.trim() !== '') {
    changes.attributes = parseJsonObject(values.attributes) ?? {};
  }
  if (values.confidence.trim() !== confidence) {
    changes.confidence = values.confidence.trim()
      ? Number(values.confidence)
      : null;
  }

  return changes;
}

function buildAliasChanges(
  candidate: NovelAliasCandidate,
  values: EditFormValues,
): NovelAliasReviewChanges {
  const changes: NovelAliasReviewChanges = {};

  if (values.alias_text.trim() !== candidate.alias_text) {
    changes.alias_text = values.alias_text.trim();
  }
  if (values.alias_type !== candidate.alias_type) {
    changes.alias_type = values.alias_type;
  }
  if (values.description !== (candidate.description ?? '')) {
    changes.description = values.description.trim() || null;
  }
  if (values.context_hint !== (candidate.context_hint ?? '')) {
    changes.context_hint = values.context_hint.trim() || null;
  }

  return changes;
}

function buildRelationshipChanges(
  candidate: NovelRelationshipCandidate,
  values: EditFormValues,
): NovelRelationshipReviewChanges {
  const changes: NovelRelationshipReviewChanges = {};
  const confidence =
    candidate.confidence === null || candidate.confidence === undefined
      ? ''
      : String(candidate.confidence);

  if (values.description !== (candidate.description ?? '')) {
    changes.description = values.description.trim() || null;
  }
  if (values.properties.trim() !== '') {
    changes.properties = parseJsonObject(values.properties) ?? {};
  }
  if (values.confidence.trim() !== confidence) {
    changes.confidence = values.confidence.trim()
      ? Number(values.confidence)
      : null;
  }
  if (values.story_time_end.trim() !== '') {
    changes.story_time_end = values.story_time_end.trim();
  }
  if (values.story_time_note.trim() !== '') {
    changes.story_time_note = values.story_time_note.trim();
  }

  return changes;
}

export function CandidateReviewDialog({
  projectId,
  candidate,
  mode,
  onOpenChange,
  onReviewed,
  onRefresh,
}: {
  projectId: string;
  candidate: NovelCandidate;
  mode: CandidateReviewMode;
  onOpenChange: (open: boolean) => void;
  onReviewed: () => void;
  onRefresh: () => void;
}) {
  const t = useTranslations('page_novel_knowledge');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<NovelApiErrorInfo | null>(null);
  const [reviewNote, setReviewNote] = useState('');

  const entityTypeOptions = useMemo(() => {
    const values = [...ENTITY_TYPES];
    if (
      candidate.candidate_type === 'entity' &&
      candidate.entity_type &&
      !values.includes(candidate.entity_type)
    ) {
      values.unshift(candidate.entity_type);
    }
    return values;
  }, [candidate]);

  const aliasTypeOptions = useMemo(() => {
    const values = [...ALIAS_TYPES];
    if (
      candidate.candidate_type === 'alias' &&
      candidate.alias_type &&
      !values.includes(candidate.alias_type)
    ) {
      values.unshift(candidate.alias_type);
    }
    return values;
  }, [candidate]);

  const formSchema = useMemo(
    () =>
      z
        .object({
          name: z.string().max(512, t('validation.max_length')),
          entity_type: z.string(),
          description: z.string(),
          attributes: z.string(),
          confidence: z.string(),
          alias_text: z.string().max(512, t('validation.max_length')),
          alias_type: z.string(),
          context_hint: z.string(),
          properties: z.string(),
          story_time_end: z.string(),
          story_time_note: z.string(),
        })
        .superRefine((values, ctx) => {
          if (candidate.candidate_type === 'entity') {
            if (!values.name.trim()) {
              ctx.addIssue({
                code: 'custom',
                path: ['name'],
                message: t('validation.required'),
              });
            }
            if (!values.entity_type.trim()) {
              ctx.addIssue({
                code: 'custom',
                path: ['entity_type'],
                message: t('validation.required'),
              });
            }
            if (!isJsonObject(values.attributes)) {
              ctx.addIssue({
                code: 'custom',
                path: ['attributes'],
                message: t('validation.json_object'),
              });
            }
            if (!isConfidence(values.confidence)) {
              ctx.addIssue({
                code: 'custom',
                path: ['confidence'],
                message: t('validation.confidence'),
              });
            }
          }

          if (candidate.candidate_type === 'alias') {
            if (!values.alias_text.trim()) {
              ctx.addIssue({
                code: 'custom',
                path: ['alias_text'],
                message: t('validation.required'),
              });
            }
            if (!values.alias_type.trim()) {
              ctx.addIssue({
                code: 'custom',
                path: ['alias_type'],
                message: t('validation.required'),
              });
            }
          }

          if (candidate.candidate_type === 'relationship') {
            if (!isJsonObject(values.properties)) {
              ctx.addIssue({
                code: 'custom',
                path: ['properties'],
                message: t('validation.json_object'),
              });
            }
            if (!isConfidence(values.confidence)) {
              ctx.addIssue({
                code: 'custom',
                path: ['confidence'],
                message: t('validation.confidence'),
              });
            }
          }
        }),
    [candidate.candidate_type, t],
  );

  const form = useForm<EditFormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: buildDefaultValues(candidate),
  });

  const submitReview = async (
    buildRequest: () => Promise<NovelCandidateReviewResponse>,
  ) => {
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      await buildRequest();
      toast.success(t('review.success'));
      onReviewed();
      onOpenChange(false);
    } catch (err) {
      setError(getNovelApiErrorInfo(err, t('review.error_description')));
    } finally {
      setPending(false);
    }
  };

  const handleDecision = (decision: NovelReviewDecision) => {
    const note = reviewNote.trim();
    return submitReview(() => {
      if (candidate.candidate_type === 'entity') {
        return reviewNovelKnowledgeCandidate(
          projectId,
          'entity',
          candidate.id,
          {
            decision,
            expected_row_version: candidate.row_version,
            ...(note ? { review_note: note } : {}),
          },
        );
      }
      if (candidate.candidate_type === 'alias') {
        return reviewNovelKnowledgeCandidate(projectId, 'alias', candidate.id, {
          decision,
          expected_row_version: candidate.row_version,
        });
      }
      return reviewNovelKnowledgeCandidate(
        projectId,
        'relationship',
        candidate.id,
        {
          decision,
          expected_row_version: candidate.row_version,
        },
      );
    });
  };

  const handleEditSubmit = form.handleSubmit((values) => {
    if (pending) return;

    const note = reviewNote.trim();

    if (candidate.candidate_type === 'entity') {
      const changes = buildEntityChanges(candidate, values);
      if (Object.keys(changes).length === 0) {
        setError({ message: t('review.no_changes') });
        return;
      }
      void submitReview(() =>
        reviewNovelKnowledgeCandidate(projectId, 'entity', candidate.id, {
          decision: 'CONFIRM',
          changes,
          expected_row_version: candidate.row_version,
          ...(note ? { review_note: note } : {}),
        }),
      );
      return;
    }

    if (candidate.candidate_type === 'alias') {
      const changes = buildAliasChanges(candidate, values);
      if (Object.keys(changes).length === 0) {
        setError({ message: t('review.no_changes') });
        return;
      }
      void submitReview(() =>
        reviewNovelKnowledgeCandidate(projectId, 'alias', candidate.id, {
          decision: 'CONFIRM',
          changes,
          expected_row_version: candidate.row_version,
        }),
      );
      return;
    }

    const changes = buildRelationshipChanges(candidate, values);
    if (Object.keys(changes).length === 0) {
      setError({ message: t('review.no_changes') });
      return;
    }
    void submitReview(() =>
      reviewNovelKnowledgeCandidate(projectId, 'relationship', candidate.id, {
        decision: 'CONFIRM',
        changes,
        expected_row_version: candidate.row_version,
      }),
    );
  });

  const title = {
    confirm: t('review.confirm_title'),
    reject: t('review.reject_title'),
    edit: t('review.edit_title'),
  }[mode];

  const description = {
    confirm: t('review.confirm_description', {
      name: candidateDisplayName(candidate),
    }),
    reject: t('review.reject_description', {
      name: candidateDisplayName(candidate),
    }),
    edit: t('review.edit_description', {
      name: candidateDisplayName(candidate),
    }),
  }[mode];

  const renderReviewNote = () =>
    candidate.candidate_type === 'entity' ? (
      <div className="grid gap-2">
        <label htmlFor="review-note" className="text-sm font-medium">
          {t('review.note_label')}
        </label>
        <Textarea
          id="review-note"
          value={reviewNote}
          maxLength={4000}
          placeholder={t('review.note_placeholder')}
          disabled={pending}
          onChange={(event) => setReviewNote(event.currentTarget.value)}
        />
      </div>
    ) : null;

  const renderError = () => {
    if (!error) return null;

    const status = error.status;
    let titleText = t('review.error_title');
    let descriptionText = error.message || t('review.error_description');

    if (status === 401) {
      titleText = t('review.unauthorized_title');
      descriptionText = t('review.unauthorized_description');
    } else if (status === 403) {
      titleText = t('review.forbidden_title');
      descriptionText = t('review.forbidden_description');
    } else if (status === 404) {
      titleText = t('review.not_found_title');
      descriptionText = t('review.not_found_description');
    } else if (status === 409) {
      titleText = t('review.conflict_title');
      descriptionText =
        error.errorCode === 'NOVEL_REVIEW_CONFLICT' || !error.message
          ? t('review.conflict_description')
          : error.message;
    }

    return (
      <Alert variant="destructive">
        <CircleAlert />
        <AlertTitle>{titleText}</AlertTitle>
        <AlertDescription className="gap-2">
          <p>{descriptionText}</p>
          {status === 409 ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                onOpenChange(false);
                onRefresh();
              }}
            >
              {t('review.conflict_refresh')}
            </Button>
          ) : null}
        </AlertDescription>
      </Alert>
    );
  };

  const renderEntityFields = () => (
    <>
      <FormField
        control={form.control}
        name="name"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.name')}</FormLabel>
            <FormControl>
              <Input {...field} disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="entity_type"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.entity_type')}</FormLabel>
            <Select
              value={field.value}
              onValueChange={field.onChange}
              disabled={pending}
            >
              <FormControl>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
              </FormControl>
              <SelectContent>
                {entityTypeOptions.map((value) => (
                  <SelectItem key={value} value={value}>
                    {value}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="description"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.description')}</FormLabel>
            <FormControl>
              <Textarea {...field} className="min-h-20" disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="attributes"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.attributes')}</FormLabel>
            <FormControl>
              <Textarea
                {...field}
                className="min-h-20 font-mono text-xs"
                placeholder="{}"
                disabled={pending}
              />
            </FormControl>
            <FormDescription>{t('fields.attributes_hint')}</FormDescription>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="confidence"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.confidence')}</FormLabel>
            <FormControl>
              <Input
                {...field}
                type="number"
                min={0}
                max={1}
                step={0.01}
                disabled={pending}
              />
            </FormControl>
            <FormDescription>{t('fields.confidence_hint')}</FormDescription>
            <FormMessage />
          </FormItem>
        )}
      />
    </>
  );

  const renderAliasFields = () => (
    <>
      <FormField
        control={form.control}
        name="alias_text"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.alias_text')}</FormLabel>
            <FormControl>
              <Input {...field} disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="alias_type"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.alias_type')}</FormLabel>
            <Select
              value={field.value}
              onValueChange={field.onChange}
              disabled={pending}
            >
              <FormControl>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
              </FormControl>
              <SelectContent>
                {aliasTypeOptions.map((value) => (
                  <SelectItem key={value} value={value}>
                    {value}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="description"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.description')}</FormLabel>
            <FormControl>
              <Textarea {...field} className="min-h-20" disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="context_hint"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.context_hint')}</FormLabel>
            <FormControl>
              <Textarea {...field} className="min-h-16" disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
    </>
  );

  const renderRelationshipFields = () => (
    <>
      <FormField
        control={form.control}
        name="description"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.description')}</FormLabel>
            <FormControl>
              <Textarea {...field} className="min-h-20" disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="properties"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.properties')}</FormLabel>
            <FormControl>
              <Textarea
                {...field}
                className="min-h-20 font-mono text-xs"
                placeholder="{}"
                disabled={pending}
              />
            </FormControl>
            <FormDescription>{t('fields.properties_hint')}</FormDescription>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="confidence"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.confidence')}</FormLabel>
            <FormControl>
              <Input
                {...field}
                type="number"
                min={0}
                max={1}
                step={0.01}
                disabled={pending}
              />
            </FormControl>
            <FormDescription>{t('fields.confidence_hint')}</FormDescription>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="story_time_end"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.story_time_end')}</FormLabel>
            <FormControl>
              <Input {...field} disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
      <FormField
        control={form.control}
        name="story_time_note"
        render={({ field }) => (
          <FormItem>
            <FormLabel>{t('fields.story_time_note')}</FormLabel>
            <FormControl>
              <Textarea {...field} className="min-h-16" disabled={pending} />
            </FormControl>
            <FormMessage />
          </FormItem>
        )}
      />
    </>
  );

  const submitLabel = {
    confirm: t('review.confirm_submit'),
    reject: t('review.reject_submit'),
    edit: t('review.edit_submit'),
  }[mode];

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (pending) return;
        onOpenChange(open);
      }}
    >
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>

        {mode === 'edit' ? (
          <Form {...form}>
            <form
              onSubmit={handleEditSubmit}
              className="flex flex-col gap-3"
              noValidate
            >
              {candidate.candidate_type === 'entity'
                ? renderEntityFields()
                : candidate.candidate_type === 'alias'
                  ? renderAliasFields()
                  : renderRelationshipFields()}
              {renderReviewNote()}
              {renderError()}
              <DialogFooter>
                <Button
                  type="button"
                  variant="outline"
                  disabled={pending}
                  onClick={() => onOpenChange(false)}
                >
                  {t('review.cancel')}
                </Button>
                <Button type="submit" disabled={pending}>
                  {pending ? <LoaderCircle className="animate-spin" /> : null}
                  {submitLabel}
                </Button>
              </DialogFooter>
            </form>
          </Form>
        ) : (
          <>
            {renderReviewNote()}
            {renderError()}
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={pending}
                onClick={() => onOpenChange(false)}
              >
                {t('review.cancel')}
              </Button>
              <Button
                type="button"
                variant={mode === 'reject' ? 'destructive' : 'default'}
                disabled={pending}
                onClick={() =>
                  handleDecision(mode === 'confirm' ? 'CONFIRM' : 'REJECT')
                }
              >
                {pending ? <LoaderCircle className="animate-spin" /> : null}
                {submitLabel}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
