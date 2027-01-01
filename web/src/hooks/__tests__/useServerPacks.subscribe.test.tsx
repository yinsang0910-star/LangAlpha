/**
 * The pack list lives in the features query, read through a cache subscription.
 * A child mounting its own query observer emits an `observerAdded` cache event
 * while that child renders; waking the subscribed ancestor then is React's
 * "Cannot update a component while rendering a different component" warning.
 * Only events that can change the read answer may wake it.
 */
import { describe, expect, it } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { featuresQuery } from '@/hooks/useFeatures';
import { useServerPacks } from '@/hooks/useServerPacks';

let renders = 0;
function Probe() {
  renders += 1;
  const packs = useServerPacks();
  return <span data-testid="packs">{String(packs.has('finance'))}</span>;
}

describe('useServerPacks subscription', () => {
  it('ignores observer lifecycle events and wakes on data updates', () => {
    renders = 0;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(featuresQuery.queryKey, { features: [], packs: ['finance'] });
    const cache = client.getQueryCache();
    const query = cache.find({ queryKey: featuresQuery.queryKey })!;
    expect(query).toBeDefined();

    // Capture the listener our subscribe registers with the query cache.
    const original = cache.subscribe.bind(cache);
    let listener: ((event: { type: string; query: typeof query }) => void) | null = null;
    cache.subscribe = ((fn: typeof listener) => {
      listener = fn;
      return original(fn as never);
    }) as typeof cache.subscribe;

    render(
      <QueryClientProvider client={client}>
        <Probe />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId('packs').textContent).toBe('true');
    expect(listener).not.toBeNull();
    const baseline = renders;

    // The cache answer changed, but the event is only an observer lifecycle
    // event (what a child mounting useQuery emits mid-render): must not wake.
    act(() => {
      // Change the cache answer without emitting any cache event.
      query.state = { ...query.state, data: { features: [], packs: [] } } as never;
      listener!({ type: 'observerAdded', query });
    });
    expect(renders).toBe(baseline);

    // A real data update event does wake the reader.
    act(() => {
      listener!({ type: 'updated', query });
    });
    expect(renders).toBeGreaterThan(baseline);
    expect(screen.getByTestId('packs').textContent).toBe('false');
  });
});
