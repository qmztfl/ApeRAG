import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

const navigation = vi.hoisted(() => ({
  pathname: '/workspace/collections',
}));

vi.mock('next/navigation', () => ({
  usePathname: () => navigation.pathname,
}));

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) => key,
}));

// The sidebar primitives require a SidebarProvider (and matchMedia) that are
// irrelevant here; render their children so the links stay assertable.
vi.mock('@/components/ui/sidebar', () => ({
  SidebarGroup: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
  SidebarGroupLabel: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
  SidebarMenu: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
  SidebarMenuAction: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
  SidebarMenuItem: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
  SidebarMenuButton: ({ children }: { children?: ReactNode }) => (
    <div>{children}</div>
  ),
}));

import { MenuMain } from '../menu-main';

describe('MenuMain', () => {
  it('links the novel module to the project list', () => {
    render(<MenuMain />);

    expect(screen.getByRole('link', { name: 'novel' })).toHaveAttribute(
      'href',
      '/workspace/novel/projects',
    );
    expect(screen.getByRole('link', { name: 'collections' })).toHaveAttribute(
      'href',
      '/workspace/collections',
    );
  });
});
