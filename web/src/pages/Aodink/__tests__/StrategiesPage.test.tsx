import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import i18n from '@/i18n';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/utils';
import StrategiesPage from '../StrategiesPage';

const api = vi.hoisted(() => ({
  listTrials: vi.fn(),
  getTrial: vi.fn(),
  createTrial: vi.fn(),
  runTrial: vi.fn(),
}));
vi.mock('@/api/aodink', () => api);

const trial = {
  id: 't1',
  name: '茅台趋势',
  template: 'trend',
  params: { ma_window: 20 },
  symbols: ['600519.SH'],
  start_date: '2025-01-01',
  end_date: '2025-06-30',
  initial_capital: 100000,
  fee_config: {},
  slippage_bps: 0,
  impact_bps: 0,
  state: 'validated',
  family_id: 'f1',
  created_at: '2025-07-01T00:00:00Z',
  updated_at: '2025-07-01T00:00:00Z',
};

const layers = {
  L0: { passed: true, status: 'pass', reasons: ['L0 ok'] },
  L1: { passed: false, status: 'fail', reasons: ['L1: mean 95% CI lower <= 0'] },
  L2: { passed: false, status: 'insufficient', reasons: ['L2: trials family missing'] },
  L3: { passed: true, status: 'pass', reasons: [] },
  L4: { passed: true, status: 'pass', reasons: [] },
  passed: false,
  insufficient_layers: ['L2'],
};

const detail = {
  ...trial,
  runs: [
    {
      id: 'r1',
      trial_id: 't1',
      run_no: 1,
      status: 'completed',
      metrics: { n_trades: 12, total_return: 0.12, max_drawdown: 0.05, win_rate: 0.5 },
      layers,
      verdict: { overall: 'fail', passed: false, reasons: ['L1: mean 95% CI lower <= 0'], insufficient_layers: ['L2'] },
      error: null,
      created_at: '2025-07-02T00:00:00Z',
      finished_at: '2025-07-02T00:01:00Z',
    },
  ],
};

beforeEach(async () => {
  await act(() => i18n.changeLanguage('zh-CN'));
  for (const fn of Object.values(api)) fn.mockReset();
  api.listTrials.mockResolvedValue([trial]);
  api.getTrial.mockResolvedValue(detail);
  api.createTrial.mockResolvedValue({ ...trial, id: 't2', name: '新试炼', runs: [] });
  api.runTrial.mockResolvedValue(detail.runs[0]);
});

describe('StrategiesPage', () => {
  it('shows the trial list and five-layer verdict detail', async () => {
    renderWithProviders(<StrategiesPage />, { route: '/aodink/strategies' });

    expect(await screen.findByText('茅台趋势')).toBeInTheDocument();
    expect(await screen.findByText('五层验证未通过')).toBeInTheDocument();
    expect(screen.getByText('L1 统计显著')).toBeInTheDocument();
    expect(screen.getByText('L2 过拟合检验')).toBeInTheDocument();
    expect(screen.getByText('数据不足')).toBeInTheDocument();
    expect(screen.getByText('未通过')).toBeInTheDocument();
    expect(screen.getByText('12.00%')).toBeInTheDocument();
  });

  it('shows an empty state and an error state', async () => {
    api.listTrials.mockResolvedValueOnce([]);
    const { unmount } = renderWithProviders(<StrategiesPage />, { route: '/aodink/strategies' });
    expect(await screen.findByText('还没有策略试炼')).toBeInTheDocument();
    unmount();

    api.listTrials.mockRejectedValueOnce(new Error('服务不可用'));
    renderWithProviders(<StrategiesPage />, { route: '/aodink/strategies' });
    expect(await screen.findByText(/试炼列表加载失败：服务不可用/)).toBeInTheDocument();
  });

  it('creates a trial from the form and runs it', async () => {
    const user = userEvent.setup();
    renderWithProviders(<StrategiesPage />, { route: '/aodink/strategies' });
    await screen.findByText('茅台趋势');

    await user.click(screen.getByRole('button', { name: /新建试炼/ }));
    await user.type(screen.getByLabelText('试炼名称'), '新试炼');
    await user.type(screen.getByLabelText(/标的代码/), 'AAPL.US, 700.HK');
    await user.type(screen.getByLabelText('开始日期'), '2025-01-01');
    await user.type(screen.getByLabelText('结束日期'), '2025-06-30');
    fireEvent.change(screen.getByLabelText(/策略参数/), { target: { value: '{"ma_window": 10}' } });
    await user.click(screen.getByRole('button', { name: '创建试炼' }));

    await waitFor(() => expect(api.createTrial).toHaveBeenCalled());
    expect(api.createTrial.mock.calls[0][0]).toEqual({
      name: '新试炼',
      template: 'trend',
      params: { ma_window: 10 },
      symbols: ['AAPL.US', '700.HK'],
      start_date: '2025-01-01',
      end_date: '2025-06-30',
      initial_capital: 100000,
    });

    await user.click(await screen.findByRole('button', { name: /运行/ }));
    expect(api.runTrial.mock.calls[0][0]).toBe('t2');
  });

  it('validates the form before submitting', async () => {
    const user = userEvent.setup();
    renderWithProviders(<StrategiesPage />, { route: '/aodink/strategies' });
    await screen.findByText('茅台趋势');
    await user.click(screen.getByRole('button', { name: /新建试炼/ }));
    await user.click(screen.getByRole('button', { name: '创建试炼' }));
    expect(await screen.findByText('请填写试炼名称。')).toBeInTheDocument();
    expect(api.createTrial).not.toHaveBeenCalled();
  });
});
