import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import chatStream from '../slots/chatStream';
import { AutopilotApprovalCard } from '../components/ops/AutopilotApprovalCard';
import AutopilotPage from '../pages/AutopilotPage';
import type { AutopilotApprovalProposal } from '../hooks/financeOpsApi';
import type { ActionRequest, OrderProposal } from '@/types/sse';
import type { ToolApprovalState } from '@/types/chat';

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));
vi.mock('@/api/client', () => ({ api: { defaults: { baseURL: '' }, get: getMock, post: postMock, getUri: ({ url }: { url: string }) => url } }));
vi.mock('@/hooks/useMcpServers', () => ({ useBrokerages: () => ({ data: [] }) }));

const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {} });
const refuse = (status: number, detail: unknown) => ({
  error: { status, response: { status, data: { detail }, statusText: '', headers: {} } },
});

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
});
afterEach(cleanup);

const OBSERVED = '2027-01-01T08:00:00Z';

function order(overrides: Record<string, unknown>) {
  return {
    id: 'ord-sim', run_id: 'run-1', symbol: 'US.AAPL', market: 'US', side: 'BUY', qty: 10, dealt_qty: 0, price: 200,
    order_type: 'NORMAL', trd_env: 'SIMULATE', account_id: '****0001', action: 'enter', state: 'awaiting_approval',
    policy_verdict: { verdict: 'require_approval', reasons: [] }, idempotency_key: 'ord-sim',
    created_at: OBSERVED, updated_at: OBSERVED, ...overrides,
  };
}

describe('real-money isolation on the autopilot panel', () => {
  it('offers no approve, reject or reconcile buttons for REAL orders and never posts for them', async () => {
    const simOrder = order({});
    const realAwaiting = order({ id: 'ord-real', symbol: 'US.REAL', trd_env: 'REAL', account_id: '****9999' });
    const realSubmitted = order({ id: 'ord-real-sub', symbol: 'US.REALSUB', trd_env: 'REAL', state: 'submitted', action: 'exit' });
    getMock.mockImplementation(async (url: string, config?: { params?: { state?: string } }) => {
      if (url === '/api/v1/autopilot/config') {
        return ok({ enabled: true, trd_env: 'REAL', account_id: '****9999', symbols: ['US.AAPL'], total_capital: 100000, lot_size: { US: 1 }, order_type: 'NORMAL', days: 90, holdings: {} });
      }
      if (url === '/api/v1/autopilot/orders') {
        return ok(config?.params?.state === 'awaiting_approval' ? { orders: [simOrder, realAwaiting] } : { orders: [realSubmitted] });
      }
      if (url === '/api/v1/autopilot/runs') return ok({ runs: [] });
      throw new Error(`unexpected GET ${url}`);
    });
    postMock.mockResolvedValue(ok({ ...simOrder, state: 'submitted' }));

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AutopilotPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText('Live · read-only', { selector: '.ops-badge' })).toBeInTheDocument();
    expect(await screen.findByText('US.REAL')).toBeInTheDocument();

    const realAwaitingItem = screen.getByText('US.REAL').closest('.ops-item') as HTMLElement;
    expect(within(realAwaitingItem).queryByRole('button')).toBeNull();
    expect(within(realAwaitingItem).queryByText('Approve')).toBeNull();
    expect(within(realAwaitingItem).queryByText('Reject')).toBeNull();

    const realSubmittedItem = screen.getByText('US.REALSUB').closest('.ops-item') as HTMLElement;
    expect(within(realSubmittedItem).queryByText('Reconcile')).toBeNull();
    expect(within(realSubmittedItem).queryByRole('button')).toBeNull();

    // The simulated order still offers its decision actions.
    const simItem = screen.getAllByText('US.AAPL').map((el) => el.closest('.ops-item')).find(Boolean) as HTMLElement;
    fireEvent.click(within(simItem).getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith('/api/v1/autopilot/orders/ord-sim/approve'));
    expect(postMock.mock.calls.some(([url]) => String(url).includes('ord-real'))).toBe(false);
  });

  it('shows Paper · schedulable next to an enabled simulation config and translates NORMAL', async () => {
    getMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/autopilot/config') {
        return ok({ enabled: true, trd_env: 'SIMULATE', account_id: '****0127', symbols: ['US.AAPL'], total_capital: 777000, lot_size: { HK: 100, US: 1 }, order_type: 'NORMAL', days: 90, holdings: {} });
      }
      if (url === '/api/v1/autopilot/orders' || url === '/api/v1/autopilot/runs') return ok({ orders: [], runs: [] });
      throw new Error(`unexpected GET ${url}`);
    });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AutopilotPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText('Paper · schedulable')).toBeInTheDocument();
    expect(screen.getByText('Normal')).toBeInTheDocument();
    expect(screen.queryByText('NORMAL')).toBeNull();
  });
});

describe('autopilot approval card state matrix', () => {
  const baseData: ToolApprovalState = {
    status: 'pending', toolName: 'place_order', server: 'futu', tool: 'place_order', args: {}, actionIndex: 0, actionCount: 1,
  };

  function renderCard(state: string | undefined, env = 'SIMULATE') {
    const proposal: AutopilotApprovalProposal = {
      id: 'ao-1', symbol: 'US.AAPL', side: 'BUY', qty: 5, price: 200, order_type: 'NORMAL', trd_env: env,
      account_id: '****0001', action: 'enter', reason: 'per-ticket confirm', ...(state ? { state } : {}),
    };
    const onApprove = vi.fn();
    const onReject = vi.fn();
    render(<AutopilotApprovalCard data={{ ...baseData, autopilotOrder: proposal }} onApprove={onApprove} onReject={onReject} />);
    return { onApprove, onReject };
  }

  it.each(['proposed', 'awaiting_approval', undefined])('offers only approve and reject in %s (no reconcile)', (state) => {
    renderCard(state);
    expect(screen.getByRole('button', { name: 'Approve' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reconcile' })).toBeNull();
  });

  it.each(['submitted', 'deduped', 'outcome_unknown', 'cancelling'])('offers only reconcile in broker in-transit state %s', (state) => {
    renderCard(state);
    expect(screen.getByRole('button', { name: 'Reconcile' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull();
  });

  it.each(['filled', 'cancelled', 'failed', 'rejected', 'denied', 'dry_run', 'approved'])('offers no actions in terminal state %s', (state) => {
    renderCard(state);
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reconcile' })).toBeNull();
  });

  it.each(['proposed', 'submitted'])('keeps REAL orders read-only in state %s and never posts', async (state) => {
    renderCard(state, 'REAL');
    expect(screen.getByText('Live · read-only')).toBeInTheDocument();
    expect(screen.getByText(/Live orders are shown read-only/)).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
    expect(postMock).not.toHaveBeenCalled();
  });

  it('reconciles a simulated broker-state order through the real route', async () => {
    postMock.mockResolvedValue(ok({ id: 'ao-1', state: 'filled' }));
    renderCard('outcome_unknown');
    fireEvent.click(screen.getByRole('button', { name: 'Reconcile' }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith('/api/v1/autopilot/orders/ao-1/reconcile'));
    expect(await screen.findByText('Done: Filled')).toBeInTheDocument();
  });
});

describe('chat approval card receives the backend contract', () => {
  const REAL_ORDER: OrderProposal = {
    action: 'place', mode: 'live', vendor: 'moomoo', account_ref: '12345678', asset_class: 'equity',
    instrument: { kind: 'equity', symbol: 'US.AAPL' }, side: 'buy', qty: '1', order_type: 'limit', limit_price: '100',
  };

  it('maps the real backend `order` field and the autopilot producer field', () => {
    const request = { name: 'mcp__moomoo__trading_order_place', order: REAL_ORDER } as ActionRequest;
    expect(chatStream.approvalFields?.(request)).toEqual({ order: REAL_ORDER, autopilotOrder: null });
    const proposal: AutopilotApprovalProposal = { id: 'ao-2', symbol: 'US.AAPL', side: 'BUY', qty: 1, trd_env: 'SIMULATE' };
    const withAutopilot = { name: 'place_order', autopilot_order: proposal } as unknown as ActionRequest;
    expect(chatStream.approvalFields?.(withAutopilot)).toEqual({ order: null, autopilotOrder: proposal });
  });

  it('renders the real order proposal through the finance receipt card', () => {
    const data: ToolApprovalState = {
      status: 'pending', toolName: 'mcp__moomoo__trading_order_place', server: 'moomoo', tool: 'trading_order_place',
      args: { code: 'US.AAPL' }, actionIndex: 0, actionCount: 1, attemptId: 'attempt-1', order: REAL_ORDER,
    };
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AutopilotApprovalCard data={data} onApprove={() => {}} onReject={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByTestId('order-approval-card')).toBeInTheDocument();
  });
});

describe('rotation panel avoids hardcoded defaults and raw codes', () => {
  const RUN_ID = 'a27d5dfb-30a4-4218-9a72-4a4bc0bc81d5';

  it('omits unset cash_start from the compare body, translates status/source and folds the UUID', async () => {
    getMock.mockImplementation(async (url: string, config?: { params?: URLSearchParams | { state?: string } }) => {
      if (url === '/api/v1/rotation/runs') {
        return ok({ runs: [{ id: RUN_ID, trigger: 'autopilot', universe_count: 5, ranked_count: 4, status: 'done', created_at: OBSERVED }] });
      }
      if (url === `/api/v1/rotation/runs/${RUN_ID}`) {
        return ok({
          id: RUN_ID, trigger: 'autopilot', universe_count: 5, ranked_count: 4, status: 'done', created_at: OBSERVED,
          items: [{ code: 'US.AAPL', rank: 1, score: 0.8123, action: 'enter', reason: 'top rank', factors: {} }],
        });
      }
      if (url === '/api/v1/allocation/config') throw refuse(422, { message: 'missing', type: 'config_missing' }).error;
      throw new Error(`unexpected GET ${url} ${JSON.stringify(config ?? {})}`);
    });
    postMock.mockImplementation(async (url: string, body: unknown) => {
      if (url === '/api/v1/rotation/compare') {
        return ok({ return_basis: 'gross', fee_source: 'unavailable', diff: 12.5, gross_diff: 12.5, net_diff: null, trades: [], skipped: [] });
      }
      throw new Error(`unexpected POST ${url} ${JSON.stringify(body)}`);
    });

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AutopilotPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Rotation & allocation' }));
    expect(await screen.findByText('Completed')).toBeInTheDocument();
    expect(screen.getAllByText('Autopilot').length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText('done')).toBeNull();
    const listItem = screen.getByText('Completed').closest('.ops-item') as HTMLElement;
    expect(listItem.textContent).not.toContain(RUN_ID);

    fireEvent.change(screen.getByLabelText(/Starting holdings/), { target: { value: '{"US.AAPL": 10}' } });
    fireEvent.change(screen.getByLabelText(/Starting prices/), { target: { value: '{"US.AAPL": 100}' } });
    fireEvent.change(screen.getByLabelText(/Ending prices/), { target: { value: '{"US.AAPL": 105}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Compare' }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith('/api/v1/rotation/compare', expect.any(Object)));
    const body = postMock.mock.calls[0][1] as Record<string, unknown>;
    expect(body).not.toHaveProperty('cash_start');
    expect(body).toMatchObject({ initial_holdings: { 'US.AAPL': 10 }, prices_start: { 'US.AAPL': 100 }, prices_end: { 'US.AAPL': 105 } });
    expect(await screen.findByText(/Unavailable/)).toBeInTheDocument();
    expect(screen.queryByText('unavailable')).toBeNull();
  });
});
