// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  approvePrivateAsset,
  createTrial,
  getLedgerSnapshot,
  getLedgerPositions,
  getPrivateAsset,
  getTrial,
  listLedgerAccounts,
  listLedgerFindings,
  listLedgerOrders,
  listLedgerSyncRuns,
  listPrivateAssets,
  listPrivateAssetVersions,
  listTrials,
  rejectPrivateAsset,
  runTrial,
  searchPrivateAssets,
  syncLedger,
} from '../aodink';

const client = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('@/api/client', () => ({ api: client }));

beforeEach(() => {
  client.get.mockReset().mockResolvedValue({ data: {} });
  client.post.mockReset().mockResolvedValue({ data: {} });
});

describe('ledger API client', () => {
  it('lists accounts and unwraps the accounts array', async () => {
    client.get.mockResolvedValue({ data: { accounts: [{ acc_id: 1 }] } });
    await expect(listLedgerAccounts()).resolves.toEqual([{ acc_id: 1 }]);
    expect(client.get).toHaveBeenCalledWith('/api/v1/ledger/accounts');
  });

  it('reads an account snapshot with trd_env only when given', async () => {
    client.get.mockResolvedValue({ data: { snapshot_id: 9 } });
    await expect(getLedgerSnapshot(7, 'REAL')).resolves.toEqual({ snapshot_id: 9 });
    expect(client.get).toHaveBeenCalledWith('/api/v1/ledger/accounts/7/snapshot', { params: { trd_env: 'REAL' } });
    await getLedgerSnapshot(7);
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/ledger/accounts/7/snapshot', { params: undefined });
  });

  it('reads positions and orders for an account', async () => {
    client.get.mockResolvedValueOnce({ data: { snapshot_id: 3, positions: [] } });
    await expect(getLedgerPositions(1, 'SIMULATE')).resolves.toEqual({ snapshot_id: 3, positions: [] });
    expect(client.get).toHaveBeenCalledWith('/api/v1/ledger/accounts/1/positions', { params: { trd_env: 'SIMULATE' } });

    client.get.mockResolvedValueOnce({ data: { orders: [{ order_id: 'o1' }] } });
    await expect(listLedgerOrders(1, 'REAL', 50)).resolves.toEqual([{ order_id: 'o1' }]);
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/ledger/accounts/1/orders', {
      params: { trd_env: 'REAL', limit: 50 },
    });
  });

  it('lists sync runs and findings with filters', async () => {
    client.get.mockResolvedValueOnce({ data: { runs: [{ run_id: 1 }] } });
    await expect(listLedgerSyncRuns(10)).resolves.toEqual([{ run_id: 1 }]);
    expect(client.get).toHaveBeenCalledWith('/api/v1/ledger/sync-runs', { params: { limit: 10 } });

    client.get.mockResolvedValueOnce({ data: { findings: [{ finding_id: 2 }] } });
    await expect(listLedgerFindings({ acc_id: 5, trd_env: 'REAL', limit: 100 })).resolves.toEqual([{ finding_id: 2 }]);
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/ledger/findings', {
      params: { acc_id: 5, trd_env: 'REAL', limit: 100 },
    });
  });

  it('posts a manual sync', async () => {
    client.post.mockResolvedValue({ data: { run_id: 4, status: 'completed', counts: {}, errors: [], accounts: [] } });
    await expect(syncLedger()).resolves.toMatchObject({ run_id: 4, status: 'completed' });
    expect(client.post).toHaveBeenCalledWith('/api/v1/ledger/sync');
  });
});

describe('validation API client', () => {
  it('lists, reads, creates and runs trials', async () => {
    client.get.mockResolvedValueOnce({ data: { trials: [{ id: 't1' }] } });
    await expect(listTrials('validated')).resolves.toEqual([{ id: 't1' }]);
    expect(client.get).toHaveBeenCalledWith('/api/v1/validation/trials', { params: { state: 'validated' } });

    client.get.mockResolvedValueOnce({ data: { id: 't 1', runs: [] } });
    await expect(getTrial('t 1')).resolves.toEqual({ id: 't 1', runs: [] });
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/validation/trials/t%201');

    const input = {
      name: '趋势一',
      template: 'trend',
      params: { ma_window: 20 },
      symbols: ['AAPL.US'],
      start_date: '2025-01-01',
      end_date: '2025-06-30',
      initial_capital: 100000,
    };
    client.post.mockResolvedValueOnce({ data: { id: 't2', runs: [] } });
    await expect(createTrial(input)).resolves.toEqual({ id: 't2', runs: [] });
    expect(client.post).toHaveBeenCalledWith('/api/v1/validation/trials', input);

    client.post.mockResolvedValueOnce({ data: { id: 'r1', trial_id: 't2', status: 'completed' } });
    await expect(runTrial('t2')).resolves.toMatchObject({ id: 'r1' });
    expect(client.post).toHaveBeenLastCalledWith('/api/v1/validation/trials/t2/run');
  });
});

describe('private assets API client', () => {
  it('lists and searches assets with kind filters', async () => {
    client.get.mockResolvedValueOnce({ data: { assets: [{ asset_id: 'a1' }] } });
    await expect(listPrivateAssets({ kind: 'principle', limit: 100 })).resolves.toEqual([{ asset_id: 'a1' }]);
    expect(client.get).toHaveBeenCalledWith('/api/v1/private-assets', {
      params: { kind: 'principle', limit: 100 },
    });

    client.get.mockResolvedValueOnce({ data: { assets: [] } });
    await expect(searchPrivateAssets('止损', { kind: 'note' })).resolves.toEqual([]);
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/private-assets/search', {
      params: { q: '止损', kind: 'note' },
    });
  });

  it('passes the status filter to list and search', async () => {
    client.get.mockResolvedValueOnce({ data: { assets: [] } });
    await listPrivateAssets({ status: 'candidate', limit: 200 });
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/private-assets', {
      params: { status: 'candidate', limit: 200 },
    });

    client.get.mockResolvedValueOnce({ data: { assets: [] } });
    await searchPrivateAssets('止损', { status: 'all' });
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/private-assets/search', {
      params: { q: '止损', status: 'all' },
    });
  });

  it('reads one asset and its versions', async () => {
    client.get.mockResolvedValueOnce({ data: { asset_id: 'a1' } });
    await expect(getPrivateAsset('a 1')).resolves.toEqual({ asset_id: 'a1' });
    expect(client.get).toHaveBeenCalledWith('/api/v1/private-assets/a%201', {
      params: { include_inactive: true },
    });

    client.get.mockResolvedValueOnce({ data: { versions: [{ version_no: 1 }] } });
    await expect(listPrivateAssetVersions('a1')).resolves.toEqual([{ version_no: 1 }]);
    expect(client.get).toHaveBeenLastCalledWith('/api/v1/private-assets/a1/versions');
  });

  it('approves and rejects candidate versions', async () => {
    client.post.mockResolvedValueOnce({ data: { asset_id: 'a1', status: 'active' } });
    await expect(approvePrivateAsset('a1', 2)).resolves.toMatchObject({ status: 'active' });
    expect(client.post).toHaveBeenCalledWith('/api/v1/private-assets/a1/approve', { version_no: 2 });

    client.post.mockResolvedValueOnce({ data: { asset_id: 'a1', status: 'rejected' } });
    await expect(rejectPrivateAsset('a1', 3, '理由')).resolves.toMatchObject({ status: 'rejected' });
    expect(client.post).toHaveBeenLastCalledWith('/api/v1/private-assets/a1/reject', {
      version_no: 3,
      reason: '理由',
    });

    await approvePrivateAsset('a1');
    expect(client.post).toHaveBeenLastCalledWith('/api/v1/private-assets/a1/approve', {});
  });
});
