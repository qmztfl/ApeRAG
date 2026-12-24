import { PageContainer } from '@/components/page-container';
import { NovelProjectProvider } from '@/components/providers/novel-project-provider';
import { NovelProjectNav } from './novel-project-nav';
import { NovelProjectPageHeader } from './novel-project-page-header';

/**
 * Novel project workspace layout.
 *
 * The layout owns the project context, the shared breadcrumb header and the
 * project navigation, so the overview, chapter and knowledge pages all share
 * one project scope. The project itself is loaded on the client through the
 * existing cookie-authenticated novel API client (the novel endpoints are not
 * part of the generated server SDK), and a failed load never blocks rendering:
 * the header falls back to a static label and the navigation stays usable.
 */
export default async function NovelProjectLayout({
  params,
  children,
}: Readonly<{
  params: Promise<{ projectId: string }>;
  children: React.ReactNode;
}>) {
  const { projectId } = await params;

  return (
    <NovelProjectProvider projectId={projectId}>
      <PageContainer>
        <NovelProjectPageHeader />
        <NovelProjectNav projectId={projectId} />
        {children}
      </PageContainer>
    </NovelProjectProvider>
  );
}
