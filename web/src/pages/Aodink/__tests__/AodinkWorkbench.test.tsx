import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen } from '@testing-library/react';
import i18n from '@/i18n';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/utils';
import AodinkWorkbench from '../AodinkWorkbench';

const api = vi.hoisted(() => ({
  listLedgerAccounts: vi.fn(),
  getLedgerSnapshot: vi.fn(),
  listLedgerFindings: vi.fn(),
  listPrivateAssets: vi.fn(),
  searchPrivateAssets: vi.fn(),
  listTrials: vi.fn(),
}));
vi.mock('@/api/aodink', () => api);

beforeEach(async () => {
  await act(() => i18n.changeLanguage('zh-CN'));
  for (const fn of Object.values(api)) fn.mockReset();
  api.listLedgerAccounts.mockResolvedValue([]);
  api.getLedgerSnapshot.mockResolvedValue(null);
  api.listLedgerFindings.mockResolvedValue([]);
  api.listPrivateAssets.mockResolvedValue([]);
  api.listTrials.mockResolvedValue([]);
});

describe('AodinkWorkbench', () => {
  it('renders the four Chinese nav items and the Aodink brand', async () => {
    renderWithProviders(<AodinkWorkbench />, { route: '/aodink/today' });
    expect(screen.getByText('Aodink')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /今日战报/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /策略与复盘/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /账户与标的/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /种子与资料/ })).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: '今日战报' })).toBeInTheDocument();
  });

  it('opens the Aodink assistant panel with the greeting', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AodinkWorkbench />, { route: '/aodink/today' });
    const triggers = screen.getAllByRole('button', { name: 'Aodink 助手' });
    await user.click(triggers[0]);
    expect(screen.getByRole('dialog', { name: 'Aodink 助手' })).toBeInTheDocument();
    expect(screen.getByText('我是 Aodink 助手')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /打开对话页/ })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '关闭助手面板' }));
    expect(screen.queryByRole('dialog', { name: 'Aodink 助手' })).not.toBeInTheDocument();
  });
});
