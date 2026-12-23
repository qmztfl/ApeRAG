import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
const patch = vi.hoisted(() => vi.fn());
const del = vi.hoisted(() => vi.fn());

vi.mock('axios', () => ({ default: { get, post, patch, delete: del } }));

import {
  createNovelChapter,
  createNovelProject,
  deleteNovelProject,
  getNovelChapter,
  getNovelChapterContent,
  getNovelChapterRevisionContent,
  getNovelChapterRevisionDiff,
  getNovelProject,
  listNovelChapterRevisions,
  listNovelChapters,
  listNovelProjects,
  NOVEL_CHAPTERS_PAGE_SIZE,
  NOVEL_PROJECTS_PAGE_SIZE,
  novelChapterPath,
  novelChaptersPath,
  novelProjectPath,
  novelProjectsPath,
  restoreNovelChapterRevision,
  saveNovelChapterContent,
  updateNovelProject,
} from '../novel-projects';

describe('novel project paths', () => {
  it('uses the backend collection path', () => {
    expect(novelProjectsPath()).toBe('/novel/projects');
    expect(novelProjectPath('np-1')).toBe('/novel/projects/np-1');
  });

  it('encodes the project id so it cannot escape the route segment', () => {
    expect(novelProjectPath('a/b')).toBe('/novel/projects/a%2Fb');
  });

  it('nests the chapter collection under the project', () => {
    expect(novelChaptersPath('np-1')).toBe('/novel/projects/np-1/chapters');
    expect(novelChaptersPath('a/b')).toBe('/novel/projects/a%2Fb/chapters');
  });

  it('nests a single chapter under its project', () => {
    expect(novelChapterPath('np-1', 'nc-1')).toBe(
      '/novel/projects/np-1/chapters/nc-1',
    );
    expect(novelChapterPath('np-1', 'a/b')).toBe(
      '/novel/projects/np-1/chapters/a%2Fb',
    );
  });
});

describe('listNovelProjects', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests the backend pagination contract', async () => {
    const signal = new AbortController().signal;
    get.mockResolvedValue({
      data: {
        items: [],
        total: 0,
        page: 1,
        page_size: NOVEL_PROJECTS_PAGE_SIZE,
        total_pages: 1,
        has_next: false,
        has_prev: false,
      },
    });

    const result = await listNovelProjects(
      { page: 2, page_size: 10, status: 'ACTIVE' },
      signal,
    );

    expect(get).toHaveBeenCalledWith('/api/v1/novel/projects', {
      params: { page: 2, page_size: 10, status: 'ACTIVE' },
      timeout: 15000,
      signal,
    });
    expect(result.total_pages).toBe(1);
  });

  it('omits the status filter when it is not set', async () => {
    get.mockResolvedValue({ data: { items: [] } });

    await listNovelProjects();

    expect(get).toHaveBeenCalledWith('/api/v1/novel/projects', {
      params: {},
      timeout: 15000,
      signal: undefined,
    });
  });
});

describe('getNovelProject', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests a single project by id', async () => {
    get.mockResolvedValue({
      data: {
        id: 'np-1',
        title: 'Alpha',
        settings: {},
      },
    });

    const result = await getNovelProject('np-1');

    expect(get).toHaveBeenCalledWith('/api/v1/novel/projects/np-1', {
      timeout: 15000,
      signal: undefined,
    });
    expect(result.id).toBe('np-1');
  });
});

describe('createNovelProject', () => {
  beforeEach(() => {
    post.mockReset();
  });

  it('posts the payload to the project collection endpoint', async () => {
    const payload = {
      title: 'Alpha',
      description: 'A story',
      genre: 'fantasy',
      settings: { tone: 'dark' },
    };
    post.mockResolvedValue({ data: { id: 'np-1', ...payload } });

    const result = await createNovelProject(payload);

    expect(post).toHaveBeenCalledWith('/api/v1/novel/projects', payload, {
      timeout: 15000,
    });
    expect(result.id).toBe('np-1');
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    post.mockRejectedValue(error);

    await expect(createNovelProject({ title: 'Alpha' })).rejects.toBe(error);
  });
});

describe('updateNovelProject', () => {
  beforeEach(() => {
    patch.mockReset();
  });

  it('patches the project with the supplied fields', async () => {
    const payload = {
      title: 'Beta',
      description: null,
      genre: 'mystery',
    };
    patch.mockResolvedValue({ data: { id: 'np-1', ...payload } });

    const result = await updateNovelProject('np-1', payload);

    expect(patch).toHaveBeenCalledWith('/api/v1/novel/projects/np-1', payload, {
      timeout: 15000,
    });
    expect(result.title).toBe('Beta');
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    patch.mockRejectedValue(error);

    await expect(updateNovelProject('np-1', { title: 'Beta' })).rejects.toBe(
      error,
    );
  });
});

describe('deleteNovelProject', () => {
  beforeEach(() => {
    del.mockReset();
  });

  it('deletes the project without parsing a response body', async () => {
    del.mockResolvedValue({ status: 204, data: '' });

    await expect(deleteNovelProject('np-1')).resolves.toBeUndefined();

    expect(del).toHaveBeenCalledWith('/api/v1/novel/projects/np-1', {
      timeout: 15000,
    });
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    del.mockRejectedValue(error);

    await expect(deleteNovelProject('np-1')).rejects.toBe(error);
  });
});

describe('listNovelChapters', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests the chapter collection of a project', async () => {
    const signal = new AbortController().signal;
    get.mockResolvedValue({
      data: {
        items: [],
        total: 0,
        page: 1,
        page_size: NOVEL_CHAPTERS_PAGE_SIZE,
        total_pages: 1,
        has_next: false,
        has_prev: false,
      },
    });

    const result = await listNovelChapters(
      'np-1',
      { page: 2, status: 'ACTIVE' },
      signal,
    );

    expect(get).toHaveBeenCalledWith('/api/v1/novel/projects/np-1/chapters', {
      params: { page: 2, status: 'ACTIVE' },
      timeout: 15000,
      signal,
    });
    expect(result.total_pages).toBe(1);
  });

  it('omits optional filters when they are not set', async () => {
    get.mockResolvedValue({ data: { items: [] } });

    await listNovelChapters('np-1');

    expect(get).toHaveBeenCalledWith('/api/v1/novel/projects/np-1/chapters', {
      params: {},
      timeout: 15000,
      signal: undefined,
    });
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    get.mockRejectedValue(error);

    await expect(listNovelChapters('np-1')).rejects.toBe(error);
  });
});

describe('createNovelChapter', () => {
  beforeEach(() => {
    post.mockReset();
  });

  it('posts the payload to the project chapter collection', async () => {
    const payload = {
      title: 'Opening',
      chapter_number: 3,
      summary: 'It begins.',
      sort_order: 0,
    };
    post.mockResolvedValue({
      data: { id: 'nc-1', project_id: 'np-1', ...payload },
    });

    const result = await createNovelChapter('np-1', payload);

    expect(post).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters',
      payload,
      { timeout: 15000 },
    );
    expect(result.id).toBe('nc-1');
    expect(result.chapter_number).toBe(3);
  });

  it('omits optional fields the caller does not send', async () => {
    post.mockResolvedValue({ data: { id: 'nc-1' } });

    await createNovelChapter('np-1', { title: 'Opening' });

    expect(post).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters',
      { title: 'Opening' },
      { timeout: 15000 },
    );
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    post.mockRejectedValue(error);

    await expect(createNovelChapter('np-1', { title: 'Opening' })).rejects.toBe(
      error,
    );
  });
});

describe('getNovelChapter', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests a single chapter of a project', async () => {
    const signal = new AbortController().signal;
    get.mockResolvedValue({ data: { id: 'nc-1', project_id: 'np-1' } });

    const result = await getNovelChapter('np-1', 'nc-1', signal);

    expect(get).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1',
      { timeout: 15000, signal },
    );
    expect(result.id).toBe('nc-1');
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    get.mockRejectedValue(error);

    await expect(getNovelChapter('np-1', 'nc-1')).rejects.toBe(error);
  });
});

describe('getNovelChapterContent', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests the content endpoint of a chapter', async () => {
    const signal = new AbortController().signal;
    get.mockResolvedValue({
      data: {
        chapter_id: 'nc-1',
        current_revision_id: 'cr-1',
        content: 'Hello',
      },
    });

    const result = await getNovelChapterContent('np-1', 'nc-1', signal);

    expect(get).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/content',
      { timeout: 15000, signal },
    );
    expect(result.content).toBe('Hello');
  });

  it('returns a null body when the chapter has no revision', async () => {
    get.mockResolvedValue({
      data: {
        chapter_id: 'nc-1',
        current_revision_id: null,
        content: null,
      },
    });

    const result = await getNovelChapterContent('np-1', 'nc-1');

    expect(result.content).toBeNull();
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    get.mockRejectedValue(error);

    await expect(getNovelChapterContent('np-1', 'nc-1')).rejects.toBe(error);
  });
});

describe('saveNovelChapterContent', () => {
  beforeEach(() => {
    post.mockReset();
  });

  it('posts the draft with its baseline revision', async () => {
    post.mockResolvedValue({
      data: {
        chapter_id: 'nc-1',
        revision_id: 'cr-2',
        revision_number: 2,
        current_revision_id: 'cr-2',
        word_count: 2,
        content_hash: 'hash',
        created_by: 'user-1',
        gmt_created: '2026-12-22T10:00:00Z',
        document_sync_status: 'SYNCED',
      },
    });

    const result = await saveNovelChapterContent('np-1', 'nc-1', {
      content: 'Edited',
      base_revision_id: 'cr-1',
    });

    expect(post).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/content',
      { content: 'Edited', base_revision_id: 'cr-1' },
      { timeout: 15000, signal: undefined },
    );
    expect(result.revision_number).toBe(2);
  });

  it('keeps an explicit null baseline', async () => {
    post.mockResolvedValue({ data: { revision_id: 'cr-1' } });

    await saveNovelChapterContent('np-1', 'nc-1', {
      content: 'First',
      base_revision_id: null,
    });

    expect(post).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/content',
      { content: 'First', base_revision_id: null },
      { timeout: 15000, signal: undefined },
    );
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    post.mockRejectedValue(error);

    await expect(
      saveNovelChapterContent('np-1', 'nc-1', {
        content: 'Edited',
        base_revision_id: null,
      }),
    ).rejects.toBe(error);
  });
});

describe('listNovelChapterRevisions', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests the revision history page of a chapter', async () => {
    const signal = new AbortController().signal;
    get.mockResolvedValue({
      data: {
        items: [
          {
            id: 'cr-2',
            chapter_id: 'nc-1',
            revision_number: 2,
            content_hash: 'hash',
            content_format: 'markdown',
            word_count: 10,
            change_summary: 'second',
            source_type: 'MANUAL',
            created_by: 'user-1',
            gmt_created: '2026-12-22T10:00:00Z',
          },
        ],
        total: 1,
        page: 2,
        page_size: 5,
        total_pages: 1,
        has_next: false,
        has_prev: true,
      },
    });

    const result = await listNovelChapterRevisions(
      'np-1',
      'nc-1',
      { page: 2, page_size: 5 },
      signal,
    );

    expect(get).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/revisions',
      { params: { page: 2, page_size: 5 }, timeout: 15000, signal },
    );
    expect(result.items[0].revision_number).toBe(2);
    expect(result.has_prev).toBe(true);
  });

  it('omits pagination params when they are not provided', async () => {
    get.mockResolvedValue({ data: { items: [] } });

    await listNovelChapterRevisions('np-1', 'nc-1');

    expect(get).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/revisions',
      { params: {}, timeout: 15000, signal: undefined },
    );
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    get.mockRejectedValue(error);

    await expect(listNovelChapterRevisions('np-1', 'nc-1')).rejects.toBe(error);
  });
});

describe('getNovelChapterRevisionContent', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests the content of one revision with encoded ids', async () => {
    const signal = new AbortController().signal;
    get.mockResolvedValue({
      data: {
        chapter_id: 'nc-1',
        revision_id: 'cr/1',
        revision_number: 1,
        content: 'Old body',
        content_format: 'markdown',
        word_count: 2,
        content_hash: 'hash',
        gmt_created: '2026-12-20T10:00:00Z',
      },
    });

    const result = await getNovelChapterRevisionContent(
      'np-1',
      'nc-1',
      'cr/1',
      signal,
    );

    expect(get).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/revisions/cr%2F1/content',
      { timeout: 15000, signal },
    );
    expect(result.content).toBe('Old body');
    expect(result.revision_number).toBe(1);
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    get.mockRejectedValue(error);

    await expect(
      getNovelChapterRevisionContent('np-1', 'nc-1', 'cr-1'),
    ).rejects.toBe(error);
  });
});

describe('getNovelChapterRevisionDiff', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('requests the diff of both revisions with encoded chapter ids', async () => {
    const signal = new AbortController().signal;
    const payload = {
      old_label: 'revision:1',
      new_label: 'revision:2',
      unified_diff:
        '--- revision:1\n+++ revision:2\n@@ -1,2 +1,2 @@\n same\n-old line\n+new line\n@@ -9 +9 @@\n-old tail\n+new tail',
      added_lines: 2,
      removed_lines: 2,
      changed: true,
      hunks: [
        {
          header: '@@ -1,2 +1,2 @@',
          lines: [' same', '-old line', '+new line'],
        },
        {
          header: '@@ -9 +9 @@',
          lines: ['-old tail', '+new tail'],
        },
      ],
    };
    get.mockResolvedValue({ data: payload });

    const result = await getNovelChapterRevisionDiff(
      'np-1',
      'nc/1',
      'cr-1',
      'cr-2',
      signal,
    );

    expect(get).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc%2F1/revisions/diff',
      {
        params: { from_revision_id: 'cr-1', to_revision_id: 'cr-2' },
        timeout: 15000,
        signal,
      },
    );
    // The client must pass through every backend field unchanged.
    expect(result).toEqual(payload);
    expect(result.hunks.map((hunk) => hunk.header)).toEqual([
      '@@ -1,2 +1,2 @@',
      '@@ -9 +9 @@',
    ]);
    expect(result.hunks[0].lines).toEqual([' same', '-old line', '+new line']);
    expect(result.old_label).toBe('revision:1');
    expect(result.new_label).toBe('revision:2');
  });

  it('supports requests without an abort signal', async () => {
    get.mockResolvedValue({
      data: {
        old_label: 'revision:1',
        new_label: 'revision:2',
        unified_diff: '',
        added_lines: 0,
        removed_lines: 0,
        changed: false,
        hunks: [],
      },
    });

    const result = await getNovelChapterRevisionDiff(
      'np-1',
      'nc-1',
      'cr-1',
      'cr-2',
    );

    expect(get).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/revisions/diff',
      {
        params: { from_revision_id: 'cr-1', to_revision_id: 'cr-2' },
        timeout: 15000,
        signal: undefined,
      },
    );
    expect(result.changed).toBe(false);
    expect(result.hunks).toEqual([]);
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    get.mockRejectedValue(error);

    await expect(
      getNovelChapterRevisionDiff('np-1', 'nc-1', 'cr-1', 'cr-2'),
    ).rejects.toBe(error);
  });
});

describe('restoreNovelChapterRevision', () => {
  beforeEach(() => {
    post.mockReset();
  });

  it('posts the restore request with encoded ids', async () => {
    const signal = new AbortController().signal;
    post.mockResolvedValue({
      data: {
        chapter_id: 'nc-1',
        revision_id: 'cr-3',
        revision_number: 3,
        current_revision_id: 'cr-3',
        word_count: 2,
        content_hash: 'hash',
        created_by: 'user-1',
        gmt_created: '2026-12-23T10:00:00Z',
        document_sync_status: null,
      },
    });

    const result = await restoreNovelChapterRevision(
      'np-1',
      'nc-1',
      'cr/1',
      { change_summary: 'Restored opening' },
      signal,
    );

    expect(post).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/revisions/cr%2F1/restore',
      { change_summary: 'Restored opening' },
      { timeout: 15000, signal },
    );
    expect(result.revision_id).toBe('cr-3');
    expect(result.current_revision_id).toBe('cr-3');
  });

  it('sends an empty body when no payload is given', async () => {
    post.mockResolvedValue({ data: { revision_id: 'cr-3' } });

    await restoreNovelChapterRevision('np-1', 'nc-1', 'cr-1');

    expect(post).toHaveBeenCalledWith(
      '/api/v1/novel/projects/np-1/chapters/nc-1/revisions/cr-1/restore',
      {},
      { timeout: 15000, signal: undefined },
    );
  });

  it('propagates request errors to the caller', async () => {
    const error = new Error('boom');
    post.mockRejectedValue(error);

    await expect(
      restoreNovelChapterRevision('np-1', 'nc-1', 'cr-1'),
    ).rejects.toBe(error);
  });
});
