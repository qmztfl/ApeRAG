import { describe, expect, it } from 'vitest';

import type { DiffRow } from '../text-diff';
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
  it('returns no groups for an empty hunk list', () => {
    expect(buildDiffHunkRows([])).toEqual([]);
  });

  it('keeps an empty hunk with its header and no rows', () => {
    expect(
      buildDiffHunkRows([{ header: '@@ -1,0 +1,0 @@', lines: [] }]),
    ).toEqual([{ header: '@@ -1,0 +1,0 @@', rows: [] }]);
  });

  it('maps context-only hunks to same rows', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1,3 +1,3 @@', lines: [' one', ' two', ' three'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: 'one', right: 'one', type: 'same' },
      { left: 'two', right: 'two', type: 'same' },
      { left: 'three', right: 'three', type: 'same' },
    ]);
  });

  it('maps an additions-only hunk to added rows', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1,0 +1,2 @@', lines: ['+first', '+second'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: null, right: 'first', type: 'added' },
      { left: null, right: 'second', type: 'added' },
    ]);
  });

  it('maps a removals-only hunk to removed rows', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1,2 +1,0 @@', lines: ['-first', '-second'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: 'first', right: null, type: 'removed' },
      { left: 'second', right: null, type: 'removed' },
    ]);
  });

  it('pairs a single removed line with a single added line as changed', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1 +1 @@', lines: ['-old line', '+new line'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: 'old line', right: 'new line', type: 'changed' },
    ]);
  });

  it('pairs multi-line replacements in order and keeps the leftover removals', () => {
    const [hunk] = buildDiffHunkRows([
      {
        header: '@@ -1,3 +1,2 @@',
        lines: ['-a', '-b', '-c', '+x', '+y'],
      },
    ]);

    expect(hunk.rows).toEqual([
      { left: 'a', right: 'x', type: 'changed' },
      { left: 'b', right: 'y', type: 'changed' },
      { left: 'c', right: null, type: 'removed' },
    ]);
  });

  it('keeps leftover additions as added rows when removals run out', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1 +1,3 @@', lines: ['-a', '+x', '+y', '+z'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: 'a', right: 'x', type: 'changed' },
      { left: null, right: 'y', type: 'added' },
      { left: null, right: 'z', type: 'added' },
    ]);
  });

  it('handles additions and removals interleaved inside a hunk', () => {
    const [hunk] = buildDiffHunkRows([
      {
        header: '@@ -1 +1,2 @@',
        lines: ['+early', '-gone', '+late', ' keep'],
      },
    ]);

    expect(hunk.rows).toEqual([
      { left: null, right: 'early', type: 'added' },
      { left: 'gone', right: 'late', type: 'changed' },
      { left: 'keep', right: 'keep', type: 'same' },
    ]);
  });

  it('keeps consecutive context lines in order', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1,4 +1,4 @@', lines: [' a', ' b', ' c', ' d'] },
    ]);

    expect(hunk.rows.map((row) => row.type)).toEqual([
      'same',
      'same',
      'same',
      'same',
    ]);
    expect(hunk.rows.map((row) => row.left)).toEqual(['a', 'b', 'c', 'd']);
  });

  it('maps each independent hunk separately and preserves every header', () => {
    expect(
      buildDiffHunkRows([
        { header: '@@ -1,2 +1,2 @@', lines: [' same', '-old', '+new'] },
        { header: '@@ -9,1 +9,2 @@', lines: [' tail', '+extra'] },
      ]),
    ).toEqual([
      {
        header: '@@ -1,2 +1,2 @@',
        rows: [
          { left: 'same', right: 'same', type: 'same' },
          { left: 'old', right: 'new', type: 'changed' },
        ],
      },
      {
        header: '@@ -9,1 +9,2 @@',
        rows: [
          { left: 'tail', right: 'tail', type: 'same' },
          { left: null, right: 'extra', type: 'added' },
        ],
      },
    ]);
  });

  it('ignores "\\ No newline at end of file" marker lines', () => {
    const [hunk] = buildDiffHunkRows([
      {
        header: '@@ -1 +1 @@',
        lines: ['-a', '+b', '\\ No newline at end of file'],
      },
    ]);

    expect(hunk.rows).toEqual([{ left: 'a', right: 'b', type: 'changed' }]);
  });

  it('never pairs a removal with an addition from another hunk', () => {
    expect(
      buildDiffHunkRows([
        { header: '@@ -1 +1 @@', lines: ['-only removed'] },
        { header: '@@ -9 +9 @@', lines: ['+only added'] },
      ]),
    ).toEqual([
      {
        header: '@@ -1 +1 @@',
        rows: [{ left: 'only removed', right: null, type: 'removed' }],
      },
      {
        header: '@@ -9 +9 @@',
        rows: [{ left: null, right: 'only added', type: 'added' }],
      },
    ]);
  });

  it('keeps the hunk header verbatim, including its function context', () => {
    const header = '@@ -12,7 +12,8 @@ function main() {';

    expect(
      buildDiffHunkRows([{ header, lines: [' kept', '+added'] }])[0].header,
    ).toBe(header);
  });

  it('handles empty line content for context, removed and added lines', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1,2 +1,2 @@', lines: [' ', '-', '+'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: '', right: '', type: 'same' },
      { left: '', right: '', type: 'changed' },
    ]);
  });

  it('keeps exactly one empty side for pure empty additions and removals', () => {
    const [hunk] = buildDiffHunkRows([
      { header: '@@ -1 +1 @@', lines: ['-removed text', '+'] },
    ]);

    expect(hunk.rows).toEqual([
      { left: 'removed text', right: '', type: 'changed' },
    ]);
  });

  it('preserves Chinese, emoji and punctuation content', () => {
    const [hunk] = buildDiffHunkRows([
      {
        header: '@@ -1,1 +1,2 @@',
        lines: [
          ' 第一章 开端',
          '-他说：“旧台词。”',
          '+他说：“新台词！”🚀',
          ' 特殊符号 <tag> & "quotes" \\ end',
        ],
      },
    ]);

    expect(hunk.rows).toEqual([
      { left: '第一章 开端', right: '第一章 开端', type: 'same' },
      {
        left: '他说：“旧台词。”',
        right: '他说：“新台词！”🚀',
        type: 'changed',
      },
      {
        left: '特殊符号 <tag> & "quotes" \\ end',
        right: '特殊符号 <tag> & "quotes" \\ end',
        type: 'same',
      },
    ]);
  });

  it('returns rows that satisfy the DiffRow contract', () => {
    const rows: DiffRow[] = buildDiffHunkRows([
      {
        header: '@@ -1,3 +1,3 @@',
        lines: [' same', '-old', '+new', '+extra', '-gone'],
      },
    ]).flatMap((hunk) => hunk.rows);

    expect(rows).toHaveLength(4);
    for (const row of rows) {
      expect(['same', 'changed', 'added', 'removed']).toContain(row.type);
      expect(row.left === null || typeof row.left === 'string').toBe(true);
      expect(row.right === null || typeof row.right === 'string').toBe(true);
      if (row.type === 'same') {
        expect(row.left).toBe(row.right);
      }
      if (row.type === 'added') {
        expect(row.left).toBeNull();
      }
      if (row.type === 'removed') {
        expect(row.right).toBeNull();
      }
      if (row.type === 'changed') {
        expect(row.left).not.toBeNull();
        expect(row.right).not.toBeNull();
      }
    }
  });

  it('does not mutate the input hunks or their lines', () => {
    const hunks = [
      {
        header: '@@ -1,2 +1,2 @@',
        lines: [' keep', '-old', '+new', '\\ No newline at end of file'],
      },
      { header: '@@ -9 +9 @@', lines: ['-only removed'] },
    ];
    const snapshot = JSON.parse(JSON.stringify(hunks));

    buildDiffHunkRows(hunks);

    expect(hunks).toEqual(snapshot);
  });
});
