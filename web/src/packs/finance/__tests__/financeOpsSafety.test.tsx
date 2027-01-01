import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import chatStream from '../slots/chatStream';
import { AutopilotApprovalCard } from '../components/ops/AutopilotApprovalCard';
import AutopilotPage from '../pages/AutopilotPage';
import RulesPage from '../pages/RulesPage';
import type { ActionRequest, OrderProposal } from '@/types/sse';
import type { ToolApprovalState } from '@/types/chat';

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));
vi.mock('@/api/client', () => ({ api: { defaults: { baseURL: '' }, get: getMock, post: postMock, getUri: ({ url }: { url: string }) => url } }));
vi.mock('@/hooks/useMcpServers', () => ({ useBrokerages: () => ({ data: [] }) }));

const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {} });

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

function renderApp(ui: React.ReactNode) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('real-money isolation on the autopilot panel', () => {
  it('offers approve only for awaiting_approval SIMULATE orders, never for REAL or proposed ones', async () => {
    const simAwaiting = order({ id: 'ord-sim', symbol: 'US.SIM' });
    const simProposed = order({ id: 'ord-prop', symbol: 'US.PROP', state: 'proposed' });
    const realAwaiting = order({ id: 'ord-real', symbol: 'US.REAL', trd_env: 'REAL', account_id: '****9999' });
    const realSubmitted = order({ id: 'ord-real-sub', symbol: 'US.REALSUB', trd_env: 'REAL', state: 'submitted', action: 'exit' });
    getMock.mockImplementation(async (url: string, config?: { params?: { state?: string } }) => {
      if (url === '/api/v1/autopilot/config') {
        return ok({ enabled: true, trd_env: 'SIMULATE', account_id: '****0001', symbols: ['US.CFG'], total_capital: 100000, lot_size: { US: 1 }, order_type: 'NORMAL', days: 90, holdings: {} });
      }
      if (url === '/api/v1/autopilot/orders') {
        return ok(config?.params?.state === 'awaiting_approval'
          ? { orders: [simAwaiting, simProposed, realAwaiting] }
          : { orders: [realSubmitted] });
      }
      if (url === '/api/v1/autopilot/runs') return ok({ runs: [] });
      throw new Error(`unexpected GET ${url}`);
    });
    postMock.mockResolvedValue(ok({ ...simAwaiting, state: 'submitted' }));
    renderApp(<AutopilotPage />);

    expect(await screen.findByText('US.SIM')).toBeInTheDocument();

    const simItem = screen.getByText('US.SIM').closest('.ops-item') as HTMLElement;
    expect(within(simItem).getByRole('button', { name: 'Approve' })).toBeInTheDocument();
    expect(within(simItem).getByRole('button', { name: 'Reject' })).toBeInTheDocument();

    // `proposed` is not an approvable state in autopilot.py.
    const proposedItem = screen.getByText('US.PROP').closest('.ops-item') as HTMLElement;
    expect(within(proposedItem).queryByRole('button')).toBeNull();
    expect(within(proposedItem).queryByText('Approve')).toBeNull();
    expect(within(proposedItem).queryByText('Reject')).toBeNull();

    // REAL awaiting order: no write buttons at all.
    const realItem = screen.getByText('US.REAL').closest('.ops-item') as HTMLElement;
    expect(within(realItem).queryByRole('button')).toBeNull();
    expect(within(realItem).getByText('Live · read-only')).toBeInTheDocument();

    // REAL broker-state order: no reconcile button.
    const realSubItem = screen.getByText('US.REALSUB').closest('.ops-item') as HTMLElement;
    expect(within(realSubItem).queryByText('Reconcile')).toBeNull();
    expect(within(realSubItem).queryByRole('button')).toBeNull();

    fireEvent.click(within(simItem).getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith('/api/v1/autopilot/orders/ord-sim/approve'));
    expect(postMock).toHaveBeenCalledTimes(1);
  });

  it('shows Paper · schedulable next to an enabled simulation config and translates NORMAL', async () => {
    getMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/autopilot/config') {
        return ok({ enabled: true, trd_env: 'SIMULATE', account_id: '****0127', symbols: ['US.AAPL'], total_capital: 777000, lot_size: { HK: 100, US: 1 }, order_type: 'NORMAL', days: 90, holdings: {} });
      }
      if (url === '/api/v1/autopilot/orders' || url === '/api/v1/autopilot/runs') return ok({ orders: [], runs: [] });
      throw new Error(`unexpected GET ${url}`);
    });
    renderApp(<AutopilotPage />);
    expect(await screen.findByText('Paper · schedulable')).toBeInTheDocument();
    expect(screen.getByText('Normal')).toBeInTheDocument();
    expect(screen.queryByText('NORMAL')).toBeNull();
  });

  it('renders a REAL config read-only with no enabled claim and no order controls', async () => {
    const real = order({ id: 'ord-real', symbol: 'US.REAL', trd_env: 'REAL', state: 'awaiting_approval' });
    getMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/autopilot/config') {
        return ok({ enabled: true, trd_env: 'REAL', account_id: '****9999', symbols: ['US.CFG'], total_capital: 100000, lot_size: { US: 1 }, order_type: 'NORMAL', days: 90, holdings: {} });
      }
      if (url === '/api/v1/autopilot/orders') return ok({ orders: [real] });
      if (url === '/api/v1/autopilot/runs') return ok({ runs: [] });
      throw new Error(`unexpected GET ${url}`);
    });
    renderApp(<AutopilotPage />);
    expect((await screen.findAllByText('Live · read-only')).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText('Enabled')).toBeNull();
    expect(screen.queryByText('Paper · schedulable')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reconcile' })).toBeNull();
    expect(postMock).not.toHaveBeenCalled();
  });
});

describe('chat approval card receives the backend contract only', () => {
  const REAL_ORDER: OrderProposal = {
    action: 'place', mode: 'live', vendor: 'moomoo', account_ref: '12345678', asset_class: 'equity',
    instrument: { kind: 'equity', symbol: 'US.AAPL' }, side: 'buy', qty: '1', order_type: 'limit', limit_price: '100',
  };
  const pendingState = (orderValue: OrderProposal, withHandlers = true): ToolApprovalState => ({
    status: 'pending', toolName: 'mcp__moomoo__trading_order_place', server: 'moomoo', tool: 'trading_order_place',
    args: { code: 'US.AAPL' }, actionIndex: 0, actionCount: 1, attemptId: 'attempt-1', order: orderValue,
  });

  it('maps only the real backend `order` field and ignores guessed autopilot fields', () => {
    const request = { name: 'mcp__moomoo__trading_order_place', order: REAL_ORDER } as ActionRequest;
    expect(chatStream.approvalFields?.(request)).toEqual({ order: REAL_ORDER });
    const guessed = { name: 'place_order', autopilot_order: { id: 'ao', symbol: 'US.AAPL', trd_env: 'SIMULATE' } } as unknown as ActionRequest;
    expect(chatStream.approvalFields?.(guessed)).toEqual({ order: null });
  });

  it('blocks live orders in chat: callout shown, handlers stripped, no approve/reject buttons', () => {
    const onApprove = vi.fn();
    const onReject = vi.fn();
    renderApp(<AutopilotApprovalCard data={pendingState(REAL_ORDER)} onApprove={onApprove} onReject={onReject} />);
    expect(screen.getByText('Live · read-only, ordering disabled')).toBeInTheDocument();
    expect(screen.getByTestId('order-approval-card')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Approve/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /Reject/i })).toBeNull();
    expect(onApprove).not.toHaveBeenCalled();
    expect(onReject).not.toHaveBeenCalled();
  });

  it('keeps paper order approvals working through the same card', () => {
    const onApprove = vi.fn();
    renderApp(<AutopilotApprovalCard data={pendingState({ ...REAL_ORDER, mode: 'paper' })} onApprove={onApprove} onReject={() => {}} />);
    expect(screen.queryByText('Live · read-only, ordering disabled')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Approve/i }));
    expect(onApprove).toHaveBeenCalledTimes(1);
  });
});

describe('REAL autopilot config is read-only in the rules library', () => {
  const realStructured = {
    enabled: true, trd_env: 'REAL', account_id: '12345678', symbols: ['US.AAPL'], total_capital: 100000,
    lot_size: { US: 1 }, order_type: 'NORMAL', days: 90,
  };
  const realAsset = {
    asset_id: 'asset-real', owner_id: 'me', kind: 'parameter', title: 'Autopilot config', status: 'candidate',
    current_version_no: 2, created_by: 'owner', scope: { autopilot: 'config' }, created_at: OBSERVED, updated_at: OBSERVED,
    version: {
      asset_id: 'asset-real', version_no: 2, title: 'Autopilot config', body: '', structured: realStructured,
      content_hash: 'h', status: 'candidate', changed_by: 'agent', created_at: OBSERVED, evidence: [],
    },
  };
  const versions = [
    realAsset.version,
    { ...realAsset.version, version_no: 1, status: 'active', structured: { ...realStructured, account_id: '11111111' } },
  ];

  function mockRules() {
    getMock.mockImplementation(async (url: string, config?: { params?: URLSearchParams }) => {
      if (url === '/api/v1/private-assets') {
        const scope = config?.params?.get('scope');
        if (scope && scope.includes('autopilot')) return ok({ assets: [realAsset] });
        if (config?.params?.get('status') === 'candidate') return ok({ assets: [realAsset] });
        return ok({ assets: [] });
      }
      if (url === '/api/v1/private-assets/asset-real') return ok(realAsset);
      if (url === '/api/v1/private-assets/asset-real/versions') return ok({ versions });
      if (url === '/api/v1/private-assets/asset-real/events') return ok({ events: [] });
      throw new Error(`unexpected GET ${url}`);
    });
  }

  it('shows the read-only badge and blocks approve/reject/revision/rollback without any write', async () => {
    mockRules();
    renderApp(<RulesPage />);
    expect(await screen.findByText('Live config · read-only')).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText('Autopilot config').length).toBeGreaterThanOrEqual(1));
    fireEvent.click(screen.getAllByText('Autopilot config').at(-1)!);
    expect((await screen.findAllByText('Live config · read-only')).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByRole('button', { name: 'Approve & activate' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Propose revision' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Roll back to this version' })).toBeNull();
    expect(postMock).not.toHaveBeenCalled();
  });

  it('quick card opens the REAL asset as a disabled read-only form and never posts', async () => {
    mockRules();
    renderApp(<RulesPage />);
    const card = await screen.findByRole('button', { name: /Autopilot config/ });
    fireEvent.click(card);
    expect((await screen.findAllByText('Live config · read-only')).length).toBeGreaterThanOrEqual(1);
    const submit = screen.getByRole('button', { name: 'Submit for approval' });
    expect(submit).toBeDisabled();
    fireEvent.click(submit);
    expect(postMock).not.toHaveBeenCalled();
  });

  it('hides rollback for a superseded REAL version when the current version is SIMULATE', async () => {
    const simVersion = {
      asset_id: 'asset-mixed', version_no: 2, title: 'Mixed autopilot config', body: '',
      structured: { ...realStructured, trd_env: 'SIMULATE', account_id: '22222222' },
      content_hash: 'h2', status: 'active', changed_by: 'agent', created_at: OBSERVED, evidence: [],
    };
    const mixedAsset = {
      asset_id: 'asset-mixed', owner_id: 'me', kind: 'parameter', title: 'Mixed autopilot config', status: 'active',
      current_version_no: 2, created_by: 'owner', scope: { autopilot: 'config' }, created_at: OBSERVED, updated_at: OBSERVED,
      version: simVersion,
    };
    const mixedVersions = [
      simVersion,
      { ...simVersion, version_no: 1, status: 'superseded', structured: { ...realStructured, account_id: '11111111' } },
    ];
    getMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/private-assets') return ok({ assets: [mixedAsset] });
      if (url === '/api/v1/private-assets/asset-mixed') return ok(mixedAsset);
      if (url === '/api/v1/private-assets/asset-mixed/versions') return ok({ versions: mixedVersions });
      if (url === '/api/v1/private-assets/asset-mixed/events') return ok({ events: [] });
      throw new Error(`unexpected GET ${url}`);
    });
    renderApp(<RulesPage />);
    fireEvent.click(await screen.findByText('Mixed autopilot config'));
    expect(await screen.findByText('Superseded')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Roll back to this version' })).toBeNull();
    expect(screen.queryByPlaceholderText('Rollback reason (optional)')).toBeNull();
    expect(postMock).not.toHaveBeenCalled();
  });
});

describe('rotation panel avoids hardcoded defaults and raw codes', () => {
  const RUN_ID = 'a27d5dfb-30a4-4218-9a72-4a4bc0bc81d5';

  it('omits unset cash_start from the compare body, translates status/source and folds the UUID', async () => {
    getMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/rotation/runs') {
        return ok({ runs: [{ id: RUN_ID, trigger: 'autopilot', universe_count: 5, ranked_count: 4, status: 'done', created_at: OBSERVED }] });
      }
      if (url === `/api/v1/rotation/runs/${RUN_ID}`) {
        return ok({
          id: RUN_ID, trigger: 'autopilot', universe_count: 5, ranked_count: 4, status: 'done', created_at: OBSERVED,
          items: [{ code: 'US.AAPL', rank: 1, score: 0.8123, action: 'enter', reason: 'top rank', factors: {} }],
        });
      }
      if (url === '/api/v1/allocation/config') {
        throw { status: 422, response: { status: 422, data: { detail: { message: 'missing', type: 'config_missing' } }, statusText: '', headers: {} } };
      }
      throw new Error(`unexpected GET ${url}`);
    });
    postMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/rotation/compare') {
        return ok({ return_basis: 'gross', fee_source: 'unavailable', diff: 12.5, gross_diff: 12.5, net_diff: null, trades: [], skipped: [] });
      }
      throw new Error(`unexpected POST ${url}`);
    });

    renderApp(<AutopilotPage />);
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
