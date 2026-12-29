import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import i18n from '@/i18n';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/utils';
import LibraryPage from '../LibraryPage';

const api = vi.hoisted(() => ({
  listPrivateAssets: vi.fn(),
  searchPrivateAssets: vi.fn(),
  getPrivateAsset: vi.fn(),
  listPrivateAssetVersions: vi.fn(),
  approvePrivateAsset: vi.fn(),
  rejectPrivateAsset: vi.fn(),
}));
vi.mock('@/api/aodink', () => api);

const version = {
  asset_id: 'a1',
  version_no: 2,
  title: '止损原则',
  body: '单笔亏损不超过总资金的 2%',
  structured: { max_loss_pct: 0.02 },
  content_hash: 'h2',
  parent_version_no: 1,
  change_reason: '复盘后更新',
  evidence: [],
  status: 'candidate',
  changed_by: 'agent',
  approved_by: null,
  approved_at: null,
  effective_from: null,
  effective_to: null,
  created_at: '2025-01-03T00:00:00Z',
};

const asset = {
  asset_id: 'a1',
  owner_id: 'u1',
  kind: 'principle',
  title: '止损原则',
  status: 'active',
  current_version_no: 1,
  created_by: 'owner',
  effective_from: '2025-01-01T00:00:00Z',
  effective_to: null,
  scope: {},
  created_at: '2025-01-01T00:00:00Z',
  updated_at: '2025-01-03T00:00:00Z',
  version: { ...version, version_no: 1, status: 'active' },
};

beforeEach(async () => {
  await act(() => i18n.changeLanguage('zh-CN'));
  for (const fn of Object.values(api)) fn.mockReset();
  api.listPrivateAssets.mockResolvedValue([asset]);
  api.searchPrivateAssets.mockResolvedValue([]);
  api.getPrivateAsset.mockResolvedValue(asset);
  api.listPrivateAssetVersions.mockResolvedValue([{ ...version, version_no: 1, status: 'active' }, version]);
  api.approvePrivateAsset.mockResolvedValue({ ...asset, status: 'active' });
  api.rejectPrivateAsset.mockResolvedValue({ ...asset, status: 'active' });
});

describe('LibraryPage', () => {
  it('lists assets and shows detail, versions and status labels', async () => {
    renderWithProviders(<LibraryPage />, { route: '/aodink/library' });

    expect(await screen.findAllByText('止损原则')).not.toHaveLength(0);
    expect(screen.getByText('原则')).toBeInTheDocument();
    expect(await screen.findByText('生效')).toBeInTheDocument();
    expect(await screen.findByText('候选')).toBeInTheDocument();
    expect(screen.getAllByText('单笔亏损不超过总资金的 2%').length).toBeGreaterThan(0);
    expect(screen.getByText(/"max_loss_pct": 0.02/)).toBeInTheDocument();
  });

  it('approves and rejects a candidate version', async () => {
    const user = userEvent.setup();
    renderWithProviders(<LibraryPage />, { route: '/aodink/library' });

    await user.click(await screen.findByRole('button', { name: /通过/ }));
    await waitFor(() => expect(api.approvePrivateAsset).toHaveBeenCalledWith('a1', 2));
    expect(await screen.findByText(/已通过候选版本 v2/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /驳回/ }));
    await waitFor(() => expect(api.rejectPrivateAsset).toHaveBeenCalledWith('a1', 2));
  });

  it('filters by kind and searches', async () => {
    const user = userEvent.setup();
    renderWithProviders(<LibraryPage />, { route: '/aodink/library' });
    await screen.findAllByText('止损原则');

    await user.click(screen.getByRole('button', { name: '约束' }));
    await waitFor(() => expect(api.listPrivateAssets).toHaveBeenLastCalledWith({ kind: 'constraint', status: 'all', limit: 100 }));

    await user.type(screen.getByLabelText('搜索私有资产'), '止损');
    await user.click(screen.getByRole('button', { name: '搜索' }));
    await waitFor(() => expect(api.searchPrivateAssets).toHaveBeenCalledWith('止损', { kind: 'constraint', status: 'all', limit: 100 }));
  });

  it('lists candidate proposals by status and approves them', async () => {
    const candidate = {
      ...asset,
      asset_id: 'c2',
      title: '新候选提案',
      status: 'candidate',
      current_version_no: 1,
      version: { ...version, version_no: 1, status: 'candidate' },
    };
    api.listPrivateAssets.mockResolvedValue([candidate]);
    api.getPrivateAsset.mockResolvedValue(candidate);
    api.listPrivateAssetVersions.mockResolvedValue([{ ...version, version_no: 1, status: 'candidate' }]);
    const user = userEvent.setup();
    renderWithProviders(<LibraryPage />, { route: '/aodink/library' });

    await user.click(screen.getByRole('button', { name: '待审批候选' }));
    await waitFor(() =>
      expect(api.listPrivateAssets).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'candidate', limit: 100 })),
    );
    expect((await screen.findAllByText('新候选提案')).length).toBeGreaterThan(0);
    expect((await screen.findAllByText('候选')).length).toBeGreaterThan(0);

    await user.click(await screen.findByRole('button', { name: /通过/ }));
    await waitFor(() => expect(api.approvePrivateAsset).toHaveBeenCalledWith('c2', 1));
    expect(await screen.findByText(/已通过候选版本 v1/)).toBeInTheDocument();
  });

  it('shows empty and error states', async () => {
    api.listPrivateAssets.mockResolvedValueOnce([]);
    const { unmount } = renderWithProviders(<LibraryPage />, { route: '/aodink/library' });
    expect(await screen.findByText('暂无私有资产')).toBeInTheDocument();
    unmount();

    api.listPrivateAssets.mockRejectedValueOnce(new Error('资产库不可用'));
    renderWithProviders(<LibraryPage />, { route: '/aodink/library' });
    expect(await screen.findByText(/资产加载失败：资产库不可用/)).toBeInTheDocument();
  });
});
