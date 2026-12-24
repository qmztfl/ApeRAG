'use client';

import { PageContent } from '@/components/page-container';
import { Button } from '@/components/ui/button';
import { useTranslations } from 'next-intl';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useMemo } from 'react';

/** Anchor of the chapter section inside the project overview page. */
export const CHAPTERS_SECTION_ID = 'novel-chapters';

/**
 * Project-level navigation. Every entry points at a page that already exists:
 * overview and the chapter section are both served by the project detail page,
 * and no volume page is offered while volumes are not implemented yet.
 */
export function NovelProjectNav({ projectId }: { projectId: string }) {
  const t = useTranslations('page_novel_projects');
  const pathname = usePathname();

  const items = useMemo(() => {
    const base = `/workspace/novel/projects/${projectId}`;
    const chaptersPath = `${base}/chapters`;
    const knowledgePath = `${base}/knowledge-candidates`;

    return [
      {
        key: 'overview',
        href: base,
        label: t('workspace_nav.overview'),
        active: pathname === base,
      },
      {
        key: 'chapters',
        href: `${base}#${CHAPTERS_SECTION_ID}`,
        label: t('workspace_nav.chapters'),
        active: pathname.startsWith(chaptersPath),
      },
      {
        key: 'knowledge',
        href: knowledgePath,
        label: t('workspace_nav.knowledge'),
        active: pathname.startsWith(knowledgePath),
      },
    ];
  }, [pathname, projectId, t]);

  return (
    <PageContent className="pb-0">
      <nav
        aria-label={t('workspace_nav.aria_label')}
        className="bg-accent/50 flex flex-row gap-1 overflow-x-auto rounded-md border px-2"
      >
        {items.map((item) => (
          <Button
            key={item.key}
            asChild
            variant="ghost"
            data-active={item.active}
            aria-current={item.active ? 'page' : undefined}
            className="hover:border-b-primary data-[active=true]:border-b-primary h-10 shrink-0 rounded-none border-y-2 border-y-transparent px-2"
          >
            <Link href={item.href}>{item.label}</Link>
          </Button>
        ))}
      </nav>
    </PageContent>
  );
}
