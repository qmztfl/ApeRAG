import type {
  NovelAliasCandidate,
  NovelEntityCandidate,
  NovelKnowledgeReviewStatus,
  NovelRelationshipCandidate,
} from '@/lib/api/novel-knowledge';

export type NovelCandidate =
  | NovelEntityCandidate
  | NovelAliasCandidate
  | NovelRelationshipCandidate;

export function candidateDisplayName(candidate: NovelCandidate): string {
  if (candidate.candidate_type === 'entity') return candidate.name;
  if (candidate.candidate_type === 'alias') return candidate.alias_text;
  return `${candidate.source_entity_name ?? candidate.source_entity_id} → ${
    candidate.target_entity_name ?? candidate.target_entity_id
  }`;
}

export function reviewStatusVariant(
  status: NovelKnowledgeReviewStatus,
): 'default' | 'destructive' | 'secondary' | 'outline' {
  switch (status) {
    case 'CONFIRMED':
      return 'default';
    case 'REJECTED':
      return 'destructive';
    case 'MERGED':
      return 'secondary';
    default:
      return 'outline';
  }
}
