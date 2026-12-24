import {
  PageContainer,
  PageContent,
  PageDescription,
  PageHeader,
  PageTitle,
} from '@/components/page-container';
import { Button } from '@/components/ui/button';
import { ArrowLeft } from 'lucide-react';
import { Metadata } from 'next';
import { getTranslations } from 'next-intl/server';
import Link from 'next/link';
import { KnowledgeCandidateReview } from './knowledge-candidate-review';

export const dynamic = 'force-dynamic';

export async function generateMetadata(): Promise<Metadata> {
  const page_novel_knowledge = await getTranslations('page_novel_knowledge');
  return {
    title: page_novel_knowledge('metadata.title'),
    description: page_novel_knowledge('metadata.description'),
  };
}

export default async function Page({
  params,
}: {
  params: Promise<{ projectId: string }>;
}) {
  // The project id always comes from the current NovelProject route, never
  // from a hard-coded value or a client-side override.
  const { projectId } = await params;
  const page_novel_knowledge = await getTranslations('page_novel_knowledge');

  return (
    <PageContainer>
      <PageHeader
        breadcrumbs={[{ title: page_novel_knowledge('metadata.title') }]}
      />
      <PageContent>
        <Button asChild variant="ghost" size="sm" className="w-fit">
          <Link href={`/workspace/novel/projects/${projectId}`}>
            <ArrowLeft />
            {page_novel_knowledge('back')}
          </Link>
        </Button>
        <PageTitle>{page_novel_knowledge('metadata.title')}</PageTitle>
        <PageDescription>
          {page_novel_knowledge('metadata.description')}
        </PageDescription>
        <KnowledgeCandidateReview projectId={projectId} />
      </PageContent>
    </PageContainer>
  );
}
