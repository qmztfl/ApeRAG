import { describe, expect, it } from 'vitest';

import enBundle from '../en-US.json';
import en from '../en-US/page_novel_knowledge.json';
import zhBundle from '../zh-CN.json';
import zh from '../zh-CN/page_novel_knowledge.json';

function collectKeys(value: unknown, prefix = ''): string[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return [prefix];
  }

  return Object.entries(value as Record<string, unknown>)
    .flatMap(([key, child]) =>
      collectKeys(child, prefix ? `${prefix}.${key}` : key),
    )
    .sort();
}

function collectPlaceholders(
  value: unknown,
  prefix = '',
  result: Record<string, string[]> = {},
): Record<string, string[]> {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    for (const [key, child] of Object.entries(
      value as Record<string, unknown>,
    )) {
      collectPlaceholders(child, prefix ? `${prefix}.${key}` : key, result);
    }
  } else if (typeof value === 'string' && prefix) {
    result[prefix] = [...value.matchAll(/\{(\w+)\}/g)]
      .map((match) => match[1])
      .sort();
  }

  return result;
}

describe('page_novel_knowledge translations', () => {
  it('has the same keys in English and Chinese', () => {
    expect(collectKeys(zh)).toEqual(collectKeys(en));
  });

  it('uses the same message placeholders in English and Chinese', () => {
    expect(collectPlaceholders(zh)).toEqual(collectPlaceholders(en));
  });

  it('is merged into both locale bundles', () => {
    expect(enBundle.page_novel_knowledge).toEqual(en);
    expect(zhBundle.page_novel_knowledge).toEqual(zh);
  });
});
