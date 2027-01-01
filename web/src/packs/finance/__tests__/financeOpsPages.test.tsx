import { beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));
vi.mock('@/api/client', () => ({ api: { defaults: { baseURL: '' }, get: getMock, post: postMock } }));

const chartAddSeries = vi.hoisted(() => vi.fn(() => ({ setData: vi.fn() })));
const createChartMock = vi.hoisted(() =>
  vi.fn(() => ({
    addSeries: chartAddSeries,
    timeScale: vi.fn(() => ({ fitContent: vi.fn() })),
    remove: vi.fn(),
  })),
);
vi.mock('lightweight-charts', () => ({
  ColorType: { Solid: 'solid' },
  CrosshairMode: { Magnet: 0 },
  LineSeries: function LineSeries() {},
  createChart: createChartMock,
}));

import { EquityCurve } from '../components/ops/EquityCurve';
import PortfolioPage from '../pages/PortfolioPage';
import AutopilotPage from '../pages/AutopilotPage';
import StrategiesPage from '../pages/StrategiesPage';
import RulesPage from '../pages/RulesPage';

const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {} });
interface Refusal {
  __refusal: true;
  error: unknown;
}
const refuse = (status: number, detail: unknown): Refusal => ({
  __refusal: true,
  error: { status, response: { status, data: { detail }, statusText: '', headers: {} } },
});
type Answer = Refusal | Record<string, unknown> | unknown[] | string | number | boolean | null;
type Handler = (url: string, config?: { params?: unknown }) => Answer;
type Routes = Record<string, Answer | Handler>;

function mockGet(routes: Routes) {
  getMock.mockImplementation(async (url: string, config?: { params?: unknown }) => {
    const handler = routes[url];
    if (handler === undefined) throw new Error(`unexpected GET ${url}`);
    const answer = typeof handler === 'function' ? handler(url, config) : handler;
    if (answer && typeof answer === 'object' && '__refusal' in answer) throw (answer as Refusal).error;
    return ok(answer);
  });
}

function wrap(ui: ReactNode, initialEntry = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  cleanup();
  getMock.mockReset();
  postMock.mockReset();
  chartAddSeries.mockClear();
  createChartMock.mockClear();
});

describe('Portfolio page (ledger)', () => {
  const LONG_ID = '900719925474099312345';
  const observed = '2027-01-01T08:00:00Z';

  function ledgerRoutes(overrides: Record<string, Answer | Handler> = {}) {
    return {
      '/api/v1/ledger/accounts': {
        accounts: [
          { acc_id: LONG_ID, trd_env: 'SIMULATE', markets: ['HK', 'HKFUND'], sim_acc_type: 'STOCK_AND_OPTION', last_seen: observed },
          { acc_id: '88888888', trd_env: 'REAL', markets: ['US'], last_seen: observed },
        ],
      },
      [`/api/v1/ledger/accounts/${LONG_ID}/snapshot`]: {
        acc_id: LONG_ID, snapshot_id: 1, trd_env: 'SIMULATE', observed_at: observed,
        total_assets: 100000, cash: 50000, market_val: 50000, currency: 'HKD', raw: { frozen_cash: 123.45 },
      },
      [`/api/v1/ledger/accounts/${LONG_ID}/positions`]: {
        snapshot_id: 1,
        positions: [
          { acc_id: LONG_ID, position_id: 1, snapshot_id: 1, trd_env: 'SIMULATE', code: 'HK.00700', qty: 100, can_sell_qty: 0, cost_price: 300, market_val: 30000, currency: 'HKD', as_of: observed },
        ],
      },
      [`/api/v1/ledger/accounts/${LONG_ID}/orders`]: {
        orders: [
          { acc_id: LONG_ID, trd_env: 'SIMULATE', order_id: 'ord-1', code: 'HK.00700', side: 'BUY', order_type: 'NORMAL', qty: 100, price: 300, status: 'FILLED', filled_qty: 100, avg_price: 300, created_at: observed, updated_at: observed },
        ],
      },
      '/api/v1/ledger/sync-runs': {
        runs: [{ run_id: 3, started_at: observed, finished_at: observed, status: 'succeeded', counts: { accounts: 2, snapshots: 2, positions: 1, orders: 1, findings: 1 }, errors: [] }],
      },
      '/api/v1/ledger/findings': {
        findings: [{ acc_id: LONG_ID, finding_id: 1, run_id: 3, trd_env: 'SIMULATE', kind: 'snapshot_total_assets_mismatch', severity: 'warn', detail: { diff: 1 }, created_at: observed }],
      },
      ...overrides,
    };
  }

  it('shows accounts with exact string ids, snapshot, frozen cash, frozen shares and findings', async () => {
    mockGet(ledgerRoutes());
    wrap(<PortfolioPage />);

    expect(await screen.findByText(LONG_ID)).toBeInTheDocument();
    expect(screen.getAllByText('Paper · schedulable').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Live · read-only')).toBeInTheDocument();
    expect(screen.getAllByText(/••2345 · Paper · schedulable/).length).toBeGreaterThanOrEqual(1);
    await waitFor(() => expect(Array.from(document.querySelectorAll('.ops-money')).some((el) => el.textContent?.includes('100,000.00 HKD'))).toBe(true));
    expect(screen.getByText('Cash').parentElement?.textContent).toContain('50,000.00 HKD');
    expect(screen.getByText('Frozen').parentElement?.textContent).toContain('123.45 HKD');
    expect(await screen.findByText('Frozen 100')).toBeInTheDocument();
    expect(screen.getByText('Total assets differ from cash plus market value')).toBeInTheDocument();
    expect(screen.getAllByText('HK.00700').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('HK funds')).toBeInTheDocument();
    expect(screen.getByText('Stocks & options')).toBeInTheDocument();
    expect(screen.queryByText('HKFUND')).toBeNull();
    expect(screen.queryByText('STOCK_AND_OPTION')).toBeNull();
  });

  it('labels a null snapshot currency explicitly instead of showing a lone dash', async () => {
    mockGet(ledgerRoutes({
      [`/api/v1/ledger/accounts/${LONG_ID}/snapshot`]: {
        acc_id: LONG_ID, snapshot_id: 1, trd_env: 'SIMULATE', observed_at: observed,
        total_assets: 100000, cash: 50000, market_val: 50000, currency: null, raw: {},
      },
    }));
    wrap(<PortfolioPage />);
    await screen.findByText(LONG_ID);
    expect((await screen.findAllByText('Currency not provided')).length).toBeGreaterThanOrEqual(2);
  });

  it('triggers a sync and reports a 409 sync_in_progress without crashing', async () => {
    mockGet(ledgerRoutes());
    postMock.mockResolvedValueOnce(ok({ run_id: 9, status: 'succeeded', counts: { accounts: 2, snapshots: 2 } }));
    wrap(<PortfolioPage />);
    await screen.findByText(LONG_ID);
    fireEvent.click(screen.getByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText(/Sync finished: run 9/)).toBeInTheDocument();
    expect(postMock).toHaveBeenCalledWith('/api/v1/ledger/sync');

    postMock.mockRejectedValueOnce(refuse(409, { message: 'A ledger sync is already running', type: 'sync_in_progress' }).error);
    fireEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText(/already running/)).toBeInTheDocument();
  });
});

describe('Autopilot page', () => {
  const observed = '2027-01-01T08:00:00Z';

  it('explains a 422 config_missing and links to the rules library', async () => {
    mockGet({
      '/api/v1/autopilot/config': refuse(422, { message: 'no config', type: 'config_missing' }),
      '/api/v1/autopilot/orders': { orders: [] },
      '/api/v1/autopilot/runs': { runs: [] },
    });
    wrap(<AutopilotPage />);
    expect(await screen.findByText(/Autopilot is not configured yet/)).toBeInTheDocument();
    const link = screen.getByRole('link', { name: 'Open rules library' });
    expect(link.getAttribute('href')).toBe(`/rules?scope=${encodeURIComponent(JSON.stringify({ autopilot: 'config' }))}`);
  });

  it('highlights awaiting orders and approves one through the real API route', async () => {
    const pendingOrder = {
      id: 'ord-1', symbol: 'US.AAPL', market: 'US', side: 'BUY', qty: 10, dealt_qty: 0, price: 200,
      order_type: 'NORMAL', trd_env: 'SIMULATE', account_id: '****0001', action: 'enter', state: 'awaiting_approval',
      policy_verdict: { verdict: 'require_approval', reasons: ['default confirm'] }, idempotency_key: 'ord-1',
      created_at: observed, updated_at: observed,
    };
    let approved = false;
    mockGet({
      '/api/v1/autopilot/config': {
        enabled: true, trd_env: 'SIMULATE', account_id: '****0001', symbols: ['US.AAPL'],
        total_capital: 100000, lot_size: { US: 1 }, order_type: 'NORMAL', days: 90, holdings: {},
      },
      '/api/v1/autopilot/orders': (_url: string, config?: { params?: unknown }) => {
        const state = (config?.params as { state?: string } | undefined)?.state;
        if (state === 'awaiting_approval') return { orders: approved ? [] : [pendingOrder] };
        return { orders: [] };
      },
      '/api/v1/autopilot/runs': { runs: [] },
    });
    postMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/autopilot/orders/ord-1/approve') {
        approved = true;
        return ok({ ...pendingOrder, state: 'submitted' });
      }
      throw new Error(`unexpected POST ${url}`);
    });
    wrap(<AutopilotPage />);
    expect(await screen.findByText('Awaiting approval · Authorization A')).toBeInTheDocument();
    expect(await screen.findByText('US.AAPL')).toBeInTheDocument();
    expect((await screen.findAllByText(/default confirm/)).length).toBeGreaterThanOrEqual(1);
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith('/api/v1/autopilot/orders/ord-1/approve'));
    expect(await screen.findByText(/Order ord-1 is now Submitted/)).toBeInTheDocument();
  });

  it('shows rotation run detail and allocation config-missing guidance', async () => {
    mockGet({
      '/api/v1/rotation/runs': {
        runs: [{ id: 'run-1', trigger: 'api', universe_count: 5, ranked_count: 4, status: 'completed', created_at: observed }],
      },
      '/api/v1/rotation/runs/run-1': {
        id: 'run-1', trigger: 'api', universe_count: 5, ranked_count: 4, status: 'completed', created_at: observed,
        items: [{ code: 'US.AAPL', rank: 1, score: 0.8123, action: 'enter', reason: 'top rank', factors: { momentum: 0.5 } }],
      },
      '/api/v1/allocation/config': refuse(422, { message: 'missing', type: 'config_missing' }),
    });
    wrap(<AutopilotPage />);
    fireEvent.click(screen.getByRole('tab', { name: 'Rotation & allocation' }));
    expect(await screen.findByText('US.AAPL')).toBeInTheDocument();
    expect(screen.getByText('0.8123')).toBeInTheDocument();
    expect(screen.getByText('Enter')).toBeInTheDocument();
    expect(await screen.findByText(/Allocation is not configured yet/)).toBeInTheDocument();
  });
});

describe('Strategies page (five layers + paper trial)', () => {
  const run = {
    id: 'run-1', trial_id: 'trial-1', run_no: 1, status: 'completed', created_at: '2027-01-01T01:00:00Z', finished_at: '2027-01-01T01:01:00Z',
    metrics: {
      daily_returns: { '2027-01-02': 0.1, '2027-01-03': -0.05 },
      total_return: 0.12, max_drawdown: 0.05, total_net_pnl: 1200, n_trades: 4, win_rate: 0.5,
      total_fees: 3, total_slippage: 2, total_impact: 1,
    },
    layers: {
      L0: { status: 'pass', passed: true, reasons: [], gaps: {} },
      L1: { status: 'measurement_only', passed: false, measurement_only: true, reasons: [], gaps: {} },
      L2: { status: 'fail', passed: false, reasons: ['L2: pbo too high'], gaps: { pbo: { actual: 0.8, threshold: 0.5 } } },
      L3: { status: 'insufficient', passed: false, reasons: ['L3: missing fees'], gaps: { missing_fees: { actual: null, threshold: 'fee_source' } } },
      L4: { status: 'measurement_only', passed: false, measurement_only: true, reasons: [], gaps: {} },
      passed: false, insufficient_layers: ['L3'],
    },
    verdict: { overall: 'fail', passed: false, reasons: ['L2: pbo too high'], insufficient_layers: ['L3'] },
  };
  const trial = {
    id: 'trial-1', name: 'Trend A', template: 'trend', params: { ma_window: 20 }, symbols: ['US.AAPL'],
    start_date: '2026-01-01', end_date: '2026-12-31', initial_capital: 100000, fee_config: {}, slippage_bps: 5, impact_bps: 2,
    state: 'completed', created_at: '2027-01-01T00:00:00Z', updated_at: '2027-01-01T00:00:00Z',
  };
  const paperDetail = {
    id: 'paper-1', name: 'Paper A', template: 'trend', params: {}, symbols: ['US.AAPL'], state: 'running',
    started_at: '2027-01-01T00:00:00Z', created_at: '2027-01-01T00:00:00Z', updated_at: '2027-01-01T00:00:00Z',
    summary: { closed_count: 7, win_rate: 0.5714, mean_net_return: 0.012, total_return: 0.09, max_drawdown: 0.03, expectancy: 120, open_count: 1 },
    positions: [{
      id: 'pos-1', paper_trial_id: 'paper-1', symbol: 'US.MSFT', market: 'US', side: 'long', qty: 5, entry_price: 400,
      entry_time: '2027-01-01T00:00:00Z', status: 'open', fees: 1.75, fee_source: 'estimated', updated_at: '2027-01-01T00:00:00Z',
    }],
    trades: [{
      id: 'tr-1', paper_trial_id: 'paper-1', symbol: 'US.AAPL', market: 'US', side: 'long', qty: 10, entry_price: 100,
      exit_price: 110, entry_time: '2027-01-01T00:00:00Z', exit_time: '2027-01-02T00:00:00Z', fees: 2.25, fee_source: 'actual',
      net_return: 0.0975, holding_days: 1, note: '',
    }],
  };

  it('renders L0–L4 statuses including measurement_only and insufficient, with a chart', async () => {
    mockGet({
      '/api/v1/validation/trials': { trials: [trial] },
      '/api/v1/validation/trials/trial-1': { ...trial, runs: [run] },
      '/api/v1/paper-trials': { trials: [] },
    });
    wrap(<StrategiesPage />);
    expect(await screen.findByText('Trend A')).toBeInTheDocument();
    expect(await screen.findByText('L0 Provenance & adjusted prices')).toBeInTheDocument();
    expect(screen.getByText('L2 Family-wide PBO / DSR')).toBeInTheDocument();
    const layers = document.querySelectorAll('.ops-layer');
    expect(layers).toHaveLength(5);
    expect(layers[0].textContent).toContain('Pass');
    expect(layers[1].textContent).toContain('Measurement only');
    expect(layers[1].textContent).toContain('No business criterion is configured');
    expect(layers[2].textContent).toContain('Fail');
    expect(layers[2].textContent).toContain('Probability of backtest overfitting (PBO) is above the threshold');
    expect(layers[2].textContent).toContain('measured 0.8 vs threshold 0.5');
    expect(layers[2].querySelector('details.ops-details')).not.toHaveAttribute('open');
    expect(layers[3].textContent).toContain('Insufficient');
    expect(layers[3].textContent).toContain('Trade fees are missing, so net excess cannot be computed');
    expect(layers[4].textContent).toContain('Measurement only');
    expect(screen.getByRole('img', { name: 'Net equity curve' })).toBeInTheDocument();
    await waitFor(() => expect(createChartMock).toHaveBeenCalled());
    const setData = chartAddSeries.mock.results[0].value.setData as ReturnType<typeof vi.fn>;
    expect(setData.mock.calls[0][0]).toHaveLength(3);
    expect(screen.getByTestId('equity-range-start')).toHaveTextContent('2027-01-01');
    expect(screen.getByTestId('equity-range-end')).toHaveTextContent('2027-01-03');
    expect(screen.getByTestId('equity-last')).toHaveTextContent('Last 1.0450 · +4.50%');
  });

  it('renders the 30-trade progress bar, fee sources and paper tables', async () => {
    mockGet({
      '/api/v1/validation/trials': { trials: [] },
      '/api/v1/paper-trials': { trials: [{ ...paperDetail, positions: undefined, trades: undefined, summary: undefined }] },
      '/api/v1/paper-trials/paper-1': paperDetail,
    });
    wrap(<StrategiesPage />);
    fireEvent.click(screen.getByRole('tab', { name: '30-trade trial' }));
    expect(await screen.findByTestId('paper-progress-count')).toHaveTextContent('7 / 30');
    const bar = screen.getByRole('progressbar', { name: 'Closed trades' });
    expect(bar).toHaveAttribute('aria-valuenow', '7');
    expect(bar).toHaveAttribute('aria-valuemax', '30');
    expect(screen.getByText('Win rate').parentElement?.textContent).toContain('57.14%');
    expect(screen.getByText('Mean net return').parentElement?.textContent).toContain('1.20%');
    expect(screen.getByText('Total return').parentElement?.textContent).toContain('9.00%');
    expect(screen.queryByText('0.0120')).toBeNull();
    expect(screen.queryByText('-0.01')).toBeNull();
    expect(screen.getAllByText('Actual').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('Estimated').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('US.MSFT').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('US.AAPL').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Trades 2.25 · Open 1.75')).toBeInTheDocument();
  });
});

describe('EquityCurve tone and range', () => {
  it('draws a losing curve in the loss colour with matching last-value text and range ticks', () => {
    render(
      <EquityCurve
        points={[{ time: 0, value: 1 }, { time: 1, value: 0.98 }]}
        dated={false}
        rangeStart="2026-09-01"
        rangeEnd="2026-12-30"
      />,
    );
    expect(screen.getByTestId('equity-range-start')).toHaveTextContent('2026-09-01');
    expect(screen.getByTestId('equity-range-end')).toHaveTextContent('2026-12-30');
    const last = screen.getByTestId('equity-last');
    expect(last).toHaveTextContent('Last 0.9800 · -2.00%');
    expect(last).toHaveClass('is-loss');
    expect((chartAddSeries.mock.calls[0] as unknown as [unknown, { color?: string }])[1].color).toBe('#F85149');
  });
});

describe('Rules page (private assets)', () => {
  const observed = '2027-01-01T08:00:00Z';
  const candidate = {
    asset_id: 'asset-1', owner_id: 'me', kind: 'parameter_threshold', title: 'Risk limits', status: 'candidate',
    current_version_no: 2, created_by: 'owner', scope: { risk: 'limits' }, created_at: observed, updated_at: observed,
    version: {
      asset_id: 'asset-1', version_no: 2, title: 'Risk limits', body: 'Tighten stop', structured: { stop_loss_pct: 0.05 },
      content_hash: 'h2', status: 'candidate', changed_by: 'agent', created_at: observed, evidence: [],
    },
  };
  const versions = [
    { ...candidate.version },
    { ...candidate.version, version_no: 1, status: 'active', structured: { stop_loss_pct: 0.08 }, created_at: observed, approved_by: 'me', approved_at: observed },
  ];

  it('lists candidates and approves a candidate through the real API route', async () => {
    let approved = false;
    mockGet({
      '/api/v1/private-assets': (_url: string, config?: { params?: unknown }) => {
        const params = config?.params as URLSearchParams | undefined;
        if (params?.get('status') === 'candidate') return { assets: approved ? [] : [candidate] };
        return { assets: [] };
      },
      '/api/v1/private-assets/asset-1': { ...candidate, status: approved ? 'active' : 'candidate' },
      '/api/v1/private-assets/asset-1/versions': { versions },
      '/api/v1/private-assets/asset-1/events': { events: [{ event_id: 1, event: 'proposed', detail: {}, actor: 'agent', at: observed }] },
    });
    postMock.mockImplementation(async (url: string) => {
      if (url === '/api/v1/private-assets/asset-1/approve') {
        approved = true;
        return ok({ ...candidate, status: 'active' });
      }
      throw new Error(`unexpected POST ${url}`);
    });
    wrap(<RulesPage />);
    expect((await screen.findAllByText('Risk limits')).length).toBeGreaterThanOrEqual(1);
    expect(await screen.findByText('Pending approval')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Pending' })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getAllByText('Risk limits').at(-1)!);
    expect(await screen.findByText('Candidate version v2 is waiting for your approval.')).toBeInTheDocument();
    expect(screen.getByText('Audit events')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve & activate' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Approve & activate' }));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith('/api/v1/private-assets/asset-1/approve', { version_no: 2 }));
    expect(await screen.findByText(/Done; status active/)).toBeInTheDocument();
  });

  it('opens a quick card as a new proposal, tunes a field and submits the structured value', async () => {
    mockGet({
      '/api/v1/private-assets': { assets: [] },
    });
    postMock.mockResolvedValueOnce(ok({ ...candidate, asset_id: 'asset-2', status: 'candidate' }));
    wrap(<RulesPage />);
    const card = await screen.findByRole('button', { name: /Risk limits/ });
    fireEvent.click(card);
    expect(await screen.findByText('New proposal')).toBeInTheDocument();
    const areas = Array.from(document.querySelectorAll('textarea'));
    expect(areas.some((el) => el.value.includes('"risk": "limits"'))).toBe(true);
    fireEvent.change(screen.getByLabelText(/Title/), { target: { value: 'Stop loss rule' } });
    const stopInput = screen.getByLabelText(/Stop loss/);
    fireEvent.change(stopInput, { target: { value: '0.05' } });
    const structuredArea = Array.from(document.querySelectorAll('textarea')).find((el) => (el as HTMLTextAreaElement).value.includes('stop_loss_pct')) as HTMLTextAreaElement;
    expect(structuredArea.value).toContain('"stop_loss_pct": 0.05');
    fireEvent.click(screen.getByRole('button', { name: 'Submit for approval' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [url, body] = postMock.mock.calls[0];
    expect(url).toBe('/api/v1/private-assets');
    expect(body.title).toBe('Stop loss rule');
    expect(body.scope).toEqual({ risk: 'limits' });
    expect(body.structured).toEqual({ stop_loss_pct: 0.05 });
  });
});

