import { describe, expect, it } from 'vitest';

import { buildDiffRows, diffLines } from '../text-diff';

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
