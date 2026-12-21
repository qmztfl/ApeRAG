import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());

vi.mock('axios', () => ({ default: { get } }));

import type {
  NovelCandidateQueryResult,
  NovelEntityCandidate,
} from '../novel-knowledge';
import {
  getNovelApiErrorMessage,
  listNovelKnowledgeCandidates,
  novelKnowledgeCandidatePath,
  novelKnowledgeCandidateQuery,
} from '../novel-knowledge';

describe('novelKnowledgeCandidatePath', () => {
  it('maps candidate types to the backend path segments', () => {
    expect(novelKnowledgeCandidatePath('proj-1', 'entity')).toBe(
      '/novel/projects/proj-1/knowledge/entities',
    );
    expect(novelKnowledgeCandidatePath('proj-1', 'alias')).toBe(
      '/novel/projects/proj-1/knowledge/aliases',
    );
    expect(novelKnowledgeCandidatePath('proj-1', 'relationship')).toBe(
      '/novel/projects/proj-1/knowledge/relationships',
    );
  });

  it('encodes the project id so it cannot escape the route segment', () => {
    expect(novelKnowledgeCandidatePath('a/b', 'entity')).toBe(
      '/novel/projects/a%2Fb/knowledge/entities',
    );
  });
});

describe('novelKnowledgeCandidateQuery', () => {
  it('always sends the backend pagination fields', () => {
    expect(novelKnowledgeCandidateQuery()).toEqual({
      page: 1,
      page_size: 20,
    });
  });

  it('keeps only the filters the backend accepts', () => {
    expect(
      novelKnowledgeCandidateQuery({
        review_status: 'CANDIDATE',
        chapter_id: 'chapter-1',
        revision_id: 'revision-1',
        evidence_id: 'evidence-1',
        page: 3,
        page_size: 50,
      }),
    ).toEqual({
      review_status: 'CANDIDATE',
      chapter_id: 'chapter-1',
      revision_id: 'revision-1',
      evidence_id: 'evidence-1',
      page: 3,
      page_size: 50,
    });
  });
});

describe('listNovelKnowledgeCandidates', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests the type endpoint with the contract query parameters', async () => {
    const envelope: NovelCandidateQueryResult<NovelEntityCandidate> = {
      candidate_type: 'entity',
      review_status: 'CANDIDATE',
      items: [],
      total: 0,
      page: 2,
      page_size: 10,
      total_pages: 1,
      has_next: false,
      has_prev: true,
    };
    get.mockResolvedValueOnce({ data: envelope });

    const result = await listNovelKnowledgeCandidates('proj-1', 'alias', {
      review_status: 'CONFIRMED',
      chapter_id: 'chapter-1',
      revision_id: 'revision-1',
      evidence_id: 'evidence-1',
      page: 2,
      page_size: 10,
    });

    expect(get).toHaveBeenCalledTimes(1);
    const [url, config] = get.mock.calls[0];
    expect(url).toContain('/api/v1/novel/projects/proj-1/knowledge/aliases');
    expect(config).toEqual({
      params: {
        review_status: 'CONFIRMED',
        chapter_id: 'chapter-1',
        revision_id: 'revision-1',
        evidence_id: 'evidence-1',
        page: 2,
        page_size: 10,
      },
      signal: undefined,
      timeout: 15000,
    });
    expect(result).toBe(envelope);
  });
});

describe('getNovelApiErrorMessage', () => {
  it('reads the backend string detail', () => {
    expect(
      getNovelApiErrorMessage({ response: { data: { detail: 'bad' } } }, 'x'),
    ).toBe('bad');
  });

  it('reads the backend nested detail message', () => {
    expect(
      getNovelApiErrorMessage(
        { response: { data: { detail: { message: 'nested' } } } },
        'x',
      ),
    ).toBe('nested');
  });

  it('falls back to the error message and then the fallback text', () => {
    expect(getNovelApiErrorMessage(new Error('boom'), 'x')).toBe('boom');
    expect(getNovelApiErrorMessage({}, 'x')).toBe('x');
  });
});
