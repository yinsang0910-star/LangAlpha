import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import i18n from '@/i18n';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/utils';
import AccountsPage from '../AccountsPage';

const api = vi.hoisted(() => ({
  listLedgerAccounts: vi.fn(),
  getLedgerSnapshot: vi.fn(),
  getLedgerPositions: vi.fn(),
  listLedgerOrders: vi.fn(),
  listLedgerFindings: vi.fn(),
  listLedgerSyncRuns: vi.fn(),
  syncLedger: vi.fn(),
}));
vi.mock('@/api/aodink', () => api);

const realAccount = {
  acc_id: 1,
  trd_env: 'REAL',
  acc_type: 'STOCK',
  markets: ['US'],
  sim_acc_type: null,
  raw: {},
  first_seen: '2025-01-01T00:00:00Z',
  last_seen: '2025-01-02T00:00:00Z',
};
const simAccount = { ...realAccount, acc_id: 2, trd_env: 'SIMULATE', acc_type: 'SIMULATE', sim_acc_type: 'STOCK' };

beforeEach(async () => {
  await act(() => i18n.changeLanguage('zh-CN'));
  for (const fn of Object.values(api)) fn.mockReset();
  api.listLedgerAccounts.mockResolvedValue([realAccount, simAccount]);
  api.getLedgerSnapshot.mockResolvedValue({
    snapshot_id: 9,
    run_id: 3,
    acc_id: 1,
    trd_env: 'REAL',
    observed_at: '2025-01-02T00:00:00Z',
    cash: 2500,
    total_assets: 10000,
    market_val: 7500,
    currency: 'USD',
    raw: {},
  });
  api.getLedgerPositions.mockResolvedValue({
    snapshot_id: 9,
    positions: [
      {
        position_id: 1,
        snapshot_id: 9,
        acc_id: 1,
        trd_env: 'REAL',
        code: 'AAPL.US',
        qty: 10,
        can_sell_qty: 10,
        cost_price: 150,
        market_val: 7500,
        nominal_price: 750,
        currency: 'USD',
        as_of: '2025-01-02T00:00:00Z',
        raw: {},
      },
    ],
  });
  api.listLedgerOrders.mockResolvedValue([
    {
      acc_id: 1,
      trd_env: 'REAL',
      order_id: 'ord-1',
      code: 'AAPL.US',
      side: 'BUY',
      order_type: 'NORMAL',
      qty: 10,
      price: 150,
      status: 'FILLED_ALL',
      filled_qty: 10,
      avg_price: 149.5,
      created_at: '2025-01-02T00:00:00Z',
      updated_at: '2025-01-02T01:00:00Z',
      remark: null,
      raw: {},
    },
  ]);
  api.listLedgerFindings.mockResolvedValue([
    {
      finding_id: 5,
      run_id: 3,
      acc_id: 1,
      trd_env: 'REAL',
      kind: 'position_mismatch',
      severity: 'high',
      detail: { code: 'AAPL.US' },
      created_at: '2025-01-02T02:00:00Z',
    },
  ]);
  api.listLedgerSyncRuns.mockResolvedValue([
    { run_id: 3, started_at: '2025-01-02T00:00:00Z', finished_at: '2025-01-02T00:01:00Z', status: 'completed', accounts: [], counts: {}, errors: [] },
  ]);
  api.syncLedger.mockResolvedValue({ run_id: 4, status: 'completed', counts: { accounts: 2 }, errors: [], accounts: [] });
});

describe('AccountsPage', () => {
  it('shows accounts, snapshot, positions, orders, findings and sync runs', async () => {
    renderWithProviders(<AccountsPage />, { route: '/aodink/accounts' });

    expect(await screen.findByText('账户 #1')).toBeInTheDocument();
    expect(screen.getByText('账户 #2')).toBeInTheDocument();
    expect(screen.getAllByText('实盘').length).toBeGreaterThan(0);
    expect(screen.getAllByText('模拟盘').length).toBeGreaterThan(0);
    expect(await screen.findByText('USD 10,000.00')).toBeInTheDocument();
    expect((await screen.findAllByText('AAPL.US')).length).toBeGreaterThan(0);
    expect(await screen.findByText('全部成交')).toBeInTheDocument();
    expect(await screen.findByText(/持仓不一致/)).toBeInTheDocument();
    expect(screen.queryByText('REAL')).not.toBeInTheDocument();
    expect((await screen.findAllByText('实盘')).length).toBeGreaterThan(1);
    expect(await screen.findByText('运行 #3')).toBeInTheDocument();
  });

  it('switches the selected account', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AccountsPage />, { route: '/aodink/accounts' });
    await screen.findByText('账户 #2');
    await user.click(screen.getByRole('button', { name: /账户 #2/ }));
    await waitFor(() => expect(api.getLedgerSnapshot).toHaveBeenCalledWith(2, 'SIMULATE'));
  });

  it('triggers a sync and shows the result', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AccountsPage />, { route: '/aodink/accounts' });
    await screen.findByText('账户 #1');
    await user.click(screen.getByRole('button', { name: /同步/ }));
    expect(api.syncLedger).toHaveBeenCalled();
    expect(await screen.findByText(/同步完成：已完成（运行 #4）/)).toBeInTheDocument();
  });

  it('shows empty and error states', async () => {
    api.listLedgerAccounts.mockResolvedValueOnce([]);
    const { unmount } = renderWithProviders(<AccountsPage />, { route: '/aodink/accounts' });
    expect(await screen.findByText('暂无账户')).toBeInTheDocument();
    unmount();

    api.listLedgerAccounts.mockRejectedValueOnce(new Error('数据库离线'));
    renderWithProviders(<AccountsPage />, { route: '/aodink/accounts' });
    expect(await screen.findByText(/账户列表加载失败：数据库离线/)).toBeInTheDocument();
  });
});
