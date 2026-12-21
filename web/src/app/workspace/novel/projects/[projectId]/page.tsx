import {
  PageContainer,
  PageContent,
  PageHeader,
} from '@/components/page-container';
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

export default async function NovelProjectDetailPage({
  params,
}: {
  params: Promise<{ projectId: string }>;
}) {
  const { projectId } = await params;
  const t = await getTranslations('page_novel_projects');

  return (
    <PageContainer>
      <PageHeader
        breadcrumbs={[
          { title: t('metadata.title'), href: '/workspace/novel/projects' },
          { title: t('detail.title') },
        ]}
      />
      <PageContent>
        <NovelProjectDetail projectId={projectId} />
      </PageContent>
    </PageContainer>
  );
}
