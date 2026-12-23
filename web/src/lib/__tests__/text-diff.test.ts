import { describe, expect, it } from 'vitest';

import { buildDiffHunkRows, buildDiffRows, diffLines } from '../text-diff';

describe('diffLines', () => {
  it('returns only unchanged lines for identical text', () => {
    expect(diffLines('one\ntwo', 'one\ntwo')).toEqual([
      { type: 'same', text: 'one' },
      { type: 'same', text: 'two' },
    ]);
  });

  it('marks appended lines as added', () => {
    expect(diffLines('one', 'one\ntwo')).toEqual([
      { type: 'same', text: 'one' },
      { type: 'added', text: 'two' },
    ]);
  });

  it('marks removed lines as removed', () => {
    expect(diffLines('one\ntwo', 'one')).toEqual([
      { type: 'same', text: 'one' },
      { type: 'removed', text: 'two' },
    ]);
  });

  it('keeps surrounding unchanged lines around a replacement', () => {
    expect(diffLines('a\nold\nc', 'a\nnew\nc')).toEqual([
      { type: 'same', text: 'a' },
      { type: 'removed', text: 'old' },
      { type: 'added', text: 'new' },
      { type: 'same', text: 'c' },
    ]);
  });

  it('handles empty inputs', () => {
    expect(diffLines('', '')).toEqual([]);
    expect(diffLines('', 'new')).toEqual([{ type: 'added', text: 'new' }]);
    expect(diffLines('old', '')).toEqual([{ type: 'removed', text: 'old' }]);
  });

  it('normalises CRLF line endings', () => {
    expect(diffLines('one\r\ntwo', 'one\ntwo')).toEqual([
      { type: 'same', text: 'one' },
      { type: 'same', text: 'two' },
    ]);
  });
});

describe('buildDiffRows', () => {
  it('pairs removed and added lines into changed rows', () => {
    expect(buildDiffRows('a\nold\nc', 'a\nnew\nc')).toEqual([
      { left: 'a', right: 'a', type: 'same' },
      { left: 'old', right: 'new', type: 'changed' },
      { left: 'c', right: 'c', type: 'same' },
    ]);
  });

  it('separates pure additions and removals', () => {
    expect(buildDiffRows('one', 'one\ntwo')).toEqual([
      { left: 'one', right: 'one', type: 'same' },
      { left: null, right: 'two', type: 'added' },
    ]);
    expect(buildDiffRows('one\ntwo', 'one')).toEqual([
      { left: 'one', right: 'one', type: 'same' },
      { left: 'two', right: null, type: 'removed' },
    ]);
  });

  it('returns an empty list for two empty bodies', () => {
    expect(buildDiffRows('', '')).toEqual([]);
  });
});

describe('buildDiffHunkRows', () => {
  it('keeps the backend header and groups its lines into rows', () => {
    expect(
      buildDiffHunkRows([
        {
          header: '@@ -1,2 +1,2 @@',
          lines: [' same', '-old line', '+new line'],
        },
      ]),
    ).toEqual([
      {
        header: '@@ -1,2 +1,2 @@',
        rows: [
          { left: 'same', right: 'same', type: 'same' },
          { left: 'old line', right: 'new line', type: 'changed' },
        ],
      },
    ]);
  });

  it('separates pure additions and removals inside a hunk', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1 +1,2 @@', lines: [' keep', '+added', '-gone'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: 'keep', right: 'keep', type: 'same' },
      { left: null, right: 'added', type: 'added' },
      { left: 'gone', right: null, type: 'removed' },
    ]);
  });

  it('returns one group per hunk and tolerates empty hunks', () => {
    expect(buildDiffHunkRows([])).toEqual([]);
    expect(
      buildDiffHunkRows([
        { header: '@@ -1 +1 @@', lines: ['-a', '+b'] },
        { header: '@@ -9 +9 @@', lines: [] },
      ]),
    ).toEqual([
      {
        header: '@@ -1 +1 @@',
        rows: [{ left: 'a', right: 'b', type: 'changed' }],
      },
      { header: '@@ -9 +9 @@', rows: [] },
    ]);
  });

  it('ignores unified diff marker lines that carry no content', () => {
    const [hunk] = buildDiffHunkRows([
      {
        header: '@@ -1 +1 @@',
        lines: ['-a', '+b', '\\ No newline at end of file'],
      },
    ]);

    expect(hunk.rows).toEqual([{ left: 'a', right: 'b', type: 'changed' }]);
  });
});
