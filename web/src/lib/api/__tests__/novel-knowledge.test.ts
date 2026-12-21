import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());

vi.mock('axios', () => ({ default: { get, post } }));

import type {
  NovelCandidateQueryResult,
  NovelCandidateReviewResponse,
  NovelEntityCandidate,
} from '../novel-knowledge';
import {
  getNovelApiErrorInfo,
  getNovelApiErrorMessage,
  listNovelKnowledgeCandidates,
  novelKnowledgeCandidatePath,
  novelKnowledgeCandidateQuery,
  novelKnowledgeReviewPath,
  reviewNovelKnowledgeCandidate,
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

describe('novelKnowledgeReviewPath', () => {
  it('appends the review action to the typed candidate endpoint', () => {
    expect(novelKnowledgeReviewPath('proj-1', 'entity', 'candidate-1')).toBe(
      '/novel/projects/proj-1/knowledge/entities/candidate-1/review',
    );
    expect(novelKnowledgeReviewPath('proj-1', 'alias', 'candidate-1')).toBe(
      '/novel/projects/proj-1/knowledge/aliases/candidate-1/review',
    );
    expect(
      novelKnowledgeReviewPath('proj-1', 'relationship', 'candidate-1'),
    ).toBe('/novel/projects/proj-1/knowledge/relationships/candidate-1/review');
  });

  it('encodes the project and candidate ids', () => {
    expect(novelKnowledgeReviewPath('a/b', 'entity', 'c/d')).toBe(
      '/novel/projects/a%2Fb/knowledge/entities/c%2Fd/review',
    );
  });
});

describe('reviewNovelKnowledgeCandidate', () => {
  beforeEach(() => {
    post.mockReset();
  });

  it('posts the exact entity payload to the review endpoint', async () => {
    const response: NovelCandidateReviewResponse = {
      candidate_type: 'entity',
      id: 'candidate-1',
      project_id: 'proj-1',
      review_status: 'CONFIRMED',
      row_version: 5,
      decision: 'CONFIRM',
    };
    post.mockResolvedValueOnce({ data: response });

    const result = await reviewNovelKnowledgeCandidate(
      'proj-1',
      'entity',
      'candidate-1',
      {
        decision: 'CONFIRM',
        expected_row_version: 4,
        review_note: 'looks right',
        changes: { name: 'Alpha', confidence: 0.9 },
      },
    );

    expect(post).toHaveBeenCalledTimes(1);
    const [url, payload, config] = post.mock.calls[0];
    expect(url).toContain(
      '/api/v1/novel/projects/proj-1/knowledge/entities/candidate-1/review',
    );
    expect(payload).toEqual({
      decision: 'CONFIRM',
      expected_row_version: 4,
      review_note: 'looks right',
      changes: { name: 'Alpha', confidence: 0.9 },
    });
    expect(config).toEqual({ timeout: 15000 });
    expect(result).toBe(response);
  });

  it('never sends a reviewer identity', async () => {
    post.mockResolvedValueOnce({ data: {} });

    await reviewNovelKnowledgeCandidate(
      'proj-1',
      'relationship',
      'candidate-1',
      {
        decision: 'REJECT',
        expected_row_version: 1,
      },
    );

    const [, payload] = post.mock.calls[0];
    expect(payload).toEqual({
      decision: 'REJECT',
      expected_row_version: 1,
    });
    expect(payload).not.toHaveProperty('reviewed_by');
    expect(payload).not.toHaveProperty('user_id');
  });
});

describe('getNovelApiErrorInfo', () => {
  it('preserves the HTTP status and business error code', () => {
    const info = getNovelApiErrorInfo(
      {
        response: {
          status: 409,
          data: {
            success: false,
            error_code: 'NOVEL_REVIEW_CONFLICT',
            code: 2221,
            message: 'concurrent review detected',
            details: { reason: 'row_version_mismatch' },
          },
        },
      },
      'x',
    );

    expect(info).toEqual({
      status: 409,
      errorCode: 'NOVEL_REVIEW_CONFLICT',
      message: 'concurrent review detected',
      details: { reason: 'row_version_mismatch' },
    });
  });

  it('joins FastAPI validation detail messages', () => {
    expect(
      getNovelApiErrorMessage(
        {
          response: {
            status: 422,
            data: {
              detail: [{ msg: 'field required' }, { msg: 'invalid value' }],
            },
          },
        },
        'x',
      ),
    ).toBe('field required; invalid value');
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
