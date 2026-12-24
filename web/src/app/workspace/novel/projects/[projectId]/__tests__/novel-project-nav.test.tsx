import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const navigation = vi.hoisted(() => ({
  pathname: '/workspace/novel/projects/p1',
}));

vi.mock('next/navigation', () => ({
  usePathname: () => navigation.pathname,
}));

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) => key,
}));

import { NovelProjectNav } from '../novel-project-nav';

const BASE = '/workspace/novel/projects/p1';

describe('NovelProjectNav', () => {
  it('links every entry to an existing workspace route', () => {
    navigation.pathname = BASE;

    render(<NovelProjectNav projectId="p1" />);

    const nav = screen.getByRole('navigation', {
      name: 'workspace_nav.aria_label',
    });
    expect(nav).toBeInTheDocument();

    expect(
      screen.getByRole('link', { name: 'workspace_nav.overview' }),
    ).toHaveAttribute('href', BASE);
    expect(
      screen.getByRole('link', { name: 'workspace_nav.chapters' }),
    ).toHaveAttribute('href', `${BASE}#novel-chapters`);
    expect(
      screen.getByRole('link', { name: 'workspace_nav.knowledge' }),
    ).toHaveAttribute('href', `${BASE}/knowledge-candidates`);
  });

  it('marks the overview entry as current on the project page', () => {
    navigation.pathname = BASE;

    render(<NovelProjectNav projectId="p1" />);

    expect(
      screen.getByRole('link', { name: 'workspace_nav.overview' }),
    ).toHaveAttribute('aria-current', 'page');
    expect(
      screen.getByRole('link', { name: 'workspace_nav.knowledge' }),
    ).not.toHaveAttribute('aria-current');
  });

  it('marks the chapters entry as current on the chapter editor route', () => {
    navigation.pathname = `${BASE}/chapters/c1`;

    render(<NovelProjectNav projectId="p1" />);

    expect(
      screen.getByRole('link', { name: 'workspace_nav.chapters' }),
    ).toHaveAttribute('aria-current', 'page');
    expect(
      screen.getByRole('link', { name: 'workspace_nav.overview' }),
    ).not.toHaveAttribute('aria-current');
  });

  it('marks the knowledge entry as current on the candidate review route', () => {
    navigation.pathname = `${BASE}/knowledge-candidates`;

    render(<NovelProjectNav projectId="p1" />);

    expect(
      screen.getByRole('link', { name: 'workspace_nav.knowledge' }),
    ).toHaveAttribute('aria-current', 'page');
    expect(
      screen.getByRole('link', { name: 'workspace_nav.chapters' }),
    ).not.toHaveAttribute('aria-current');
  });
});
