/**
 * Small, dependency-free line diff used by the novel revision comparison UI.
 *
 * The implementation trims the common prefix / suffix and then runs a classic
 * LCS over the remaining lines. Very large inputs fall back to a simple
 * "everything removed, everything added" block, which keeps the UI responsive.
 */

export type DiffLineType = 'same' | 'added' | 'removed';

export interface DiffLine {
  type: DiffLineType;
  text: string;
}

export type DiffRowType = 'same' | 'changed' | 'added' | 'removed';

export interface DiffRow {
  /** Old-side line; `null` when this row only exists on the new side. */
  left: string | null;
  /** New-side line; `null` when this row only exists on the old side. */
  right: string | null;
  type: DiffRowType;
}

const MAX_DP_CELLS = 1_000_000;

function splitLines(text: string): string[] {
  if (text === '') {
    return [];
  }
  return text.split(/\r\n|\r|\n/);
}

function diffMiddle(a: string[], b: string[]): DiffLine[] {
  const n = a.length;
  const m = b.length;

  if (n === 0) {
    return b.map((text) => ({ type: 'added', text }));
  }
  if (m === 0) {
    return a.map((text) => ({ type: 'removed', text }));
  }
  if (n * m > MAX_DP_CELLS) {
    return [
      ...a.map((text): DiffLine => ({ type: 'removed', text })),
      ...b.map((text): DiffLine => ({ type: 'added', text })),
    ];
  }

  const table: Uint32Array[] = Array.from(
    { length: n + 1 },
    () => new Uint32Array(m + 1),
  );
  for (let i = 1; i <= n; i += 1) {
    for (let j = 1; j <= m; j += 1) {
      table[i][j] =
        a[i - 1] === b[j - 1]
          ? table[i - 1][j - 1] + 1
          : Math.max(table[i - 1][j], table[i][j - 1]);
    }
  }

  const reversed: DiffLine[] = [];
  let i = n;
  let j = m;
  while (i > 0 && j > 0) {
    if (a[i - 1] === b[j - 1]) {
      reversed.push({ type: 'same', text: a[i - 1] });
      i -= 1;
      j -= 1;
    } else if (table[i - 1][j] > table[i][j - 1]) {
      reversed.push({ type: 'removed', text: a[i - 1] });
      i -= 1;
    } else {
      reversed.push({ type: 'added', text: b[j - 1] });
      j -= 1;
    }
  }
  while (i > 0) {
    reversed.push({ type: 'removed', text: a[i - 1] });
    i -= 1;
  }
  while (j > 0) {
    reversed.push({ type: 'added', text: b[j - 1] });
    j -= 1;
  }
  return reversed.reverse();
}

export function diffLines(oldText: string, newText: string): DiffLine[] {
  const oldLines = splitLines(oldText);
  const newLines = splitLines(newText);

  let prefix = 0;
  while (
    prefix < oldLines.length &&
    prefix < newLines.length &&
    oldLines[prefix] === newLines[prefix]
  ) {
    prefix += 1;
  }

  let suffix = 0;
  while (
    suffix < oldLines.length - prefix &&
    suffix < newLines.length - prefix &&
    oldLines[oldLines.length - 1 - suffix] ===
      newLines[newLines.length - 1 - suffix]
  ) {
    suffix += 1;
  }

  const middle = diffMiddle(
    oldLines.slice(prefix, oldLines.length - suffix),
    newLines.slice(prefix, newLines.length - suffix),
  );

  return [
    ...oldLines
      .slice(0, prefix)
      .map((text): DiffLine => ({ type: 'same', text })),
    ...middle,
    ...oldLines
      .slice(oldLines.length - suffix)
      .map((text): DiffLine => ({ type: 'same', text })),
  ];
}

/**
 * Pair the line diff into rows that can be rendered side by side. A removed
 * line followed by an added line becomes a single "changed" row.
 */
export function buildDiffRows(oldText: string, newText: string): DiffRow[] {
  const rows: DiffRow[] = [];
  let pendingRemoved: string[] = [];

  const flushRemoved = () => {
    for (const text of pendingRemoved) {
      rows.push({ left: text, right: null, type: 'removed' });
    }
    pendingRemoved = [];
  };

  for (const line of diffLines(oldText, newText)) {
    if (line.type === 'removed') {
      pendingRemoved.push(line.text);
      continue;
    }
    if (line.type === 'added') {
      if (pendingRemoved.length > 0) {
        rows.push({
          left: pendingRemoved.shift() ?? null,
          right: line.text,
          type: 'changed',
        });
      } else {
        rows.push({ left: null, right: line.text, type: 'added' });
      }
      continue;
    }
    flushRemoved();
    rows.push({ left: line.text, right: line.text, type: 'same' });
  }
  flushRemoved();

  return rows;
}

/** One backend unified-diff hunk; `lines` keep their unified-diff prefixes. */
export interface DiffHunk {
  header: string;
  lines: string[];
}

export interface DiffHunkRows {
  header: string;
  rows: DiffRow[];
}

/**
 * Map the hunks returned by the backend revision diff API to side-by-side rows.
 *
 * This only re-groups lines the server already classified; the difference
 * itself is never recomputed in the browser.
 */
export function buildDiffHunkRows(hunks: DiffHunk[]): DiffHunkRows[] {
  return hunks.map((hunk) => {
    const rows: DiffRow[] = [];
    let pendingRemoved: string[] = [];

    const flushRemoved = () => {
      for (const text of pendingRemoved) {
        rows.push({ left: text, right: null, type: 'removed' });
      }
      pendingRemoved = [];
    };

    for (const line of hunk.lines) {
      const prefix = line.charAt(0);
      const text = line.slice(1);

      if (prefix === '-') {
        pendingRemoved.push(text);
        continue;
      }
      if (prefix === '+') {
        if (pendingRemoved.length > 0) {
          rows.push({
            left: pendingRemoved.shift() ?? null,
            right: text,
            type: 'changed',
          });
        } else {
          rows.push({ left: null, right: text, type: 'added' });
        }
        continue;
      }
      if (prefix !== ' ') {
        // "\\ No newline at end of file" and similar markers carry no content.
        continue;
      }
      flushRemoved();
      rows.push({ left: text, right: text, type: 'same' });
    }
    flushRemoved();

    return { header: hunk.header, rows };
  });
}
