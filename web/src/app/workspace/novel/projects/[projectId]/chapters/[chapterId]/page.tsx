import { PageContent } from '@/components/page-container';
import { getTranslations } from 'next-intl/server';
import { NovelChapterDetail } from './novel-chapter-detail';

export const dynamic = 'force-dynamic';

export async function generateMetadata() {
  const t = await getTranslations('page_novel_projects');
  return {
    title: t('chapter_detail.metadata.title'),
    description: t('chapter_detail.metadata.description'),
  };
}

/**
 * The project header and project navigation come from the project layout, so
 * the chapter editor keeps the workspace chrome (and the way back to the
 * project) without rendering it again.
 */
export default async function NovelChapterDetailPage({
  params,
}: {
  params: Promise<{ projectId: string; chapterId: string }>;
}) {
  const { projectId, chapterId } = await params;

  return (
    <PageContent>
      <NovelChapterDetail projectId={projectId} chapterId={chapterId} />
    </PageContent>
  );
}
