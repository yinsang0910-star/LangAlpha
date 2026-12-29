import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen } from '@testing-library/react';
import i18n from '@/i18n';
import { renderWithProviders } from '@/test/utils';
import TodayPage from '../TodayPage';

const api = vi.hoisted(() => ({
  listLedgerAccounts: vi.fn(),
  getLedgerSnapshot: vi.fn(),
  listLedgerFindings: vi.fn(),
  listPrivateAssets: vi.fn(),
  listTrials: vi.fn(),
}));
vi.mock('@/api/aodink', () => api);

const account = {
  acc_id: 1,
  trd_env: 'REAL',
  acc_type: 'STOCK',
  markets: ['US'],
  sim_acc_type: null,
  raw: {},
  first_seen: '2025-01-01T00:00:00Z',
  last_seen: '2025-01-02T00:00:00Z',
};

beforeEach(async () => {
  await act(() => i18n.changeLanguage('zh-CN'));
  for (const fn of Object.values(api)) fn.mockReset();
  api.listLedgerAccounts.mockResolvedValue([]);
  api.getLedgerSnapshot.mockResolvedValue({
    snapshot_id: 1,
    run_id: 1,
    acc_id: 1,
    trd_env: 'REAL',
    observed_at: '2025-01-02T00:00:00Z',
    cash: 1000,
    total_assets: 5000,
    market_val: 4000,
    currency: 'USD',
    raw: {},
  });
  api.listLedgerFindings.mockResolvedValue([]);
  api.listPrivateAssets.mockResolvedValue([]);
  api.listTrials.mockResolvedValue([]);
});

describe('TodayPage', () => {
  it('shows totals, account status and todo counts from live data', async () => {
    api.listLedgerAccounts.mockResolvedValue([account]);
    api.listLedgerFindings.mockResolvedValue([{ finding_id: 1 }, { finding_id: 2 }]);
    api.listPrivateAssets.mockResolvedValue([{ asset_id: 'a1', status: 'candidate', version: { status: 'candidate' } }]);
    api.listTrials.mockResolvedValue([{ id: 't1', state: 'validated' }, { id: 't2', state: 'backtesting' }]);

    renderWithProviders(<TodayPage />, { route: '/aodink/today' });

    expect(await screen.findByText('USD 5,000.00')).toBeInTheDocument();
    expect(screen.getAllByText('USD 1,000.00').length).toBeGreaterThan(0);
    expect(screen.getAllByText('USD 4,000.00').length).toBeGreaterThan(0);
    expect(await screen.findByText('待处理对账发现')).toBeInTheDocument();
    expect(await screen.findByText('待审批私有资产')).toBeInTheDocument();
    expect(await screen.findByText(/已验证 1/)).toBeInTheDocument();
    expect(screen.getByText('实盘')).toBeInTheDocument();
    expect(api.listPrivateAssets).toHaveBeenCalledWith({ status: 'candidate', limit: 200 });
  });

  it('shows an empty state when there are no accounts', async () => {
    renderWithProviders(<TodayPage />, { route: '/aodink/today' });
    expect(await screen.findByText('暂无账户')).toBeInTheDocument();
    expect(await screen.findByText(/还没有试炼记录/)).toBeInTheDocument();
  });

  it('shows an error state when accounts fail to load', async () => {
    api.listLedgerAccounts.mockRejectedValue(new Error('网络异常'));
    renderWithProviders(<TodayPage />, { route: '/aodink/today' });
    expect((await screen.findAllByText(/账户数据加载失败：网络异常/)).length).toBeGreaterThan(0);
  });
});
