'use client';

import {
  PageHeader,
  type AppTopbarBreadcrumbItem,
} from '@/components/page-container';
import { useNovelProject } from '@/components/providers/novel-project-provider';
import { useTranslations } from 'next-intl';
import { usePathname } from 'next/navigation';
import { useMemo } from 'react';

/**
 * Breadcrumbs for the whole novel workspace, rendered once by the project
 * layout so every project page shares the same trail.
 *
 * The project title only exists after the provider resolves; while loading, or
 * on 404 / error, the static label keeps the header (and navigation) usable.
 */
export function NovelProjectPageHeader() {
  const { projectId, project } = useNovelProject();
  const pathname = usePathname();
  const t = useTranslations('page_novel_projects');
  const tKnowledge = useTranslations('page_novel_knowledge');

  const breadcrumbs = useMemo<AppTopbarBreadcrumbItem[]>(() => {
    const base = `/workspace/novel/projects/${projectId}`;
    const projectLabel = project?.title ?? t('detail.title');
    const crumbs: AppTopbarBreadcrumbItem[] = [
      { title: t('metadata.title'), href: '/workspace/novel/projects' },
    ];

    if (pathname.startsWith(`${base}/chapters/`)) {
      crumbs.push({ title: projectLabel, href: base });
      crumbs.push({ title: t('chapter_detail.title') });
      return crumbs;
    }

    if (pathname.startsWith(`${base}/knowledge-candidates`)) {
      crumbs.push({ title: projectLabel, href: base });
      crumbs.push({ title: tKnowledge('metadata.title') });
      return crumbs;
    }

    crumbs.push({ title: projectLabel });
    return crumbs;
  }, [pathname, project?.title, projectId, t, tKnowledge]);

  return <PageHeader breadcrumbs={breadcrumbs} />;
}
