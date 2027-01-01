/**
 * Switching accounts in place must never expose or save the previous
 * account's strip: during the loading render frame the old state is still in
 * React's state, so every read and save is gated on `loadedFor === user`.
 */
import { useLayoutEffect } from 'react';
import { act, render } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setStorageUser } from '@/lib/userStorage';
import { PageTabsProvider } from '../PageTabsProvider';
import { usePageTabs, type PageTabsState } from '../pageTabsContext';

vi.mock('@/hooks/useFeatures', () => ({ useFeatureEnabled: () => true }));
vi.mock('@/hooks/useIsMobile', () => ({ useIsMobile: () => false }));
vi.mock('@/config/hostMode', async (original) => ({ ...(await original<object>()), isPlatformMode: true }));
vi.mock('@/config/localUser', async (original) => ({ ...(await original<object>()), hasAuthEnv: true }));
vi.mock('@/components/ui/use-toast', () => ({ toast: vi.fn() }));

const seen = { path: '', tabs: null as PageTabsState | null, renders: [] as { path: string; tabs: PageTabsState | null }[] };

function Probe() {
  const path = useLocation().pathname;
  const tabs = usePageTabs();
  useLayoutEffect(() => {
    seen.path = path;
    seen.tabs = tabs;
    seen.renders.push({ path, tabs });
  });
  return null;
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  seen.renders = [];
  setStorageUser('u1');
});
afterEach(() => setStorageUser(null));

describe('PageTabsProvider when another account signs in in place', () => {
  it('never exposes or persists the previous account strip while the new one loads', () => {
    localStorage.setItem('user:u1:app-page-tabs', JSON.stringify({
      tabs: [{ id: 'a1', path: '/dashboard' }, { id: 'a2', path: '/orders' }],
      activeId: 'a2',
    }));
    localStorage.setItem('user:u2:app-page-tabs', JSON.stringify({
      tabs: [{ id: 'b1', path: '/market' }],
      activeId: 'b1',
    }));
    sessionStorage.setItem('user:u1:app-page-tab-history', JSON.stringify({
      owners: { default: 'a2' },
      closed: [{ tab: { id: 'old', path: '/orders' }, index: 0 }],
    }));

    render(
      <MemoryRouter initialEntries={['/orders']}>
        <PageTabsProvider>
          <Probe />
        </PageTabsProvider>
      </MemoryRouter>,
    );
    expect(seen.tabs?.tabs.map((t) => t.path)).toEqual(['/dashboard', '/orders']);

    const writes: [string, string][] = [];
    const original = Storage.prototype.setItem;
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      writes.push([key, value]);
      return original.call(this, key, value);
    });
    seen.renders = [];
    try {
      act(() => setStorageUser('u2'));
    } finally {
      spy.mockRestore();
    }

    // No render after the switch shows the previous account's tabs.
    expect(seen.renders.length).toBeGreaterThan(0);
    expect(seen.renders.some((r) => r.tabs?.tabs.some((tab) => tab.path === '/orders' || tab.path === '/dashboard'))).toBe(false);
    // Nothing written under the new account names or carries the old strips.
    const leaked = writes.filter(([key, value]) =>
      key.startsWith('user:u2:') && (value.includes('/orders') || value.includes('/dashboard')),
    );
    expect(leaked).toEqual([]);
    // The incoming account's own strip is what survives.
    expect(seen.tabs?.tabs.map((t) => t.path)).toEqual(['/market']);
    expect(seen.path).toBe('/market');
    expect(JSON.parse(localStorage.getItem('user:u2:app-page-tabs') ?? '{}').tabs.map((t: { path: string }) => t.path)).toEqual(['/market']);
  });
});
