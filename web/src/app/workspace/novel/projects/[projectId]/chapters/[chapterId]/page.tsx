import {
  PageContainer,
  PageContent,
  PageHeader,
} from '@/components/page-container';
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

export default async function NovelChapterDetailPage({
  params,
}: {
  params: Promise<{ projectId: string; chapterId: string }>;
}) {
  const { projectId, chapterId } = await params;
  const t = await getTranslations('page_novel_projects');

  return (
    <PageContainer>
      <PageHeader
        breadcrumbs={[
          { title: t('metadata.title'), href: '/workspace/novel/projects' },
          {
            title: t('detail.title'),
            href: `/workspace/novel/projects/${projectId}`,
          },
          { title: t('chapter_detail.title') },
        ]}
      />
      <PageContent>
        <NovelChapterDetail projectId={projectId} chapterId={chapterId} />
      </PageContent>
    </PageContainer>
  );
}
