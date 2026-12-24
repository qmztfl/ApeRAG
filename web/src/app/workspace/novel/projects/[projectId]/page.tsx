import { PageContent } from '@/components/page-container';
import { getTranslations } from 'next-intl/server';
import { NovelProjectDetail } from './novel-project-detail';

export const dynamic = 'force-dynamic';

export async function generateMetadata() {
  const t = await getTranslations('page_novel_projects');
  return {
    title: t('detail.metadata.title'),
    description: t('detail.metadata.description'),
  };
}

/**
 * The page header (breadcrumbs / project nav) is rendered by the project
 * layout, and the project id is read from the project context, so this page only
 * renders its own content.
 */
export default function NovelProjectDetailPage() {
  return (
    <PageContent>
      <NovelProjectDetail />
    </PageContent>
  );
}
