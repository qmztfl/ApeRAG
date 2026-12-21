import {
  PageContainer,
  PageContent,
  PageDescription,
  PageHeader,
  PageTitle,
} from '@/components/page-container';
import { getTranslations } from 'next-intl/server';
import { NovelProjectList } from './novel-project-list';

export const dynamic = 'force-dynamic';

export async function generateMetadata() {
  const t = await getTranslations('page_novel_projects');
  return {
    title: t('metadata.title'),
    description: t('metadata.description'),
  };
}

export default async function NovelProjectsPage() {
  const t = await getTranslations('page_novel_projects');

  return (
    <PageContainer>
      <PageHeader breadcrumbs={[{ title: t('metadata.title') }]} />
      <PageContent>
        <PageTitle>{t('metadata.title')}</PageTitle>
        <PageDescription>{t('metadata.description')}</PageDescription>
        <NovelProjectList />
      </PageContent>
    </PageContainer>
  );
}
