import { beforeEach, describe, expect, it, vi } from 'vitest';

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));
vi.mock('@/api/client', () => ({ api: { get: getMock, post: postMock } }));

import {
  approveAsset,
  equityCurvePoints,
  errorDetail,
  errorMessage,
  frozenCashOf,
  getLedgerSnapshot,
  isConfigMissing,
  isSyncInProgress,
  layerStatus,
  listLedgerAccounts,
  listPrivateAssets,
  paperFeeSummary,
  rollbackAsset,
  syncLedger,
} from '../hooks/financeOpsApi';

const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {} });
const refusal = (status: number, detail: unknown) => ({
  status,
  response: { status, data: { detail }, statusText: '', headers: {} },
});

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
});

describe('account ids stay strings end to end', () => {
  it('keeps a long acc_id exact through list and snapshot URLs', async () => {
    const id = '900719925474099312345';
    getMock.mockResolvedValueOnce(ok({ accounts: [{ acc_id: id, trd_env: 'SIMULATE' }] }));
    const accounts = await listLedgerAccounts();
    expect(accounts[0].acc_id).toBe(id);
    expect(typeof accounts[0].acc_id).toBe('string');

    getMock.mockResolvedValueOnce(ok({ acc_id: id, snapshot_id: 1, trd_env: 'SIMULATE', observed_at: '2027-01-01T00:00:00Z' }));
    const snapshot = await getLedgerSnapshot(id, 'SIMULATE');
    expect(getMock.mock.calls[1][0]).toBe(`/api/v1/ledger/accounts/${id}/snapshot`);
    expect(getMock.mock.calls[1][1]).toEqual({ params: { trd_env: 'SIMULATE' } });
    expect(snapshot?.acc_id).toBe(id);
  });

  it('returns null for a missing snapshot (404) and rethrows other errors', async () => {
    getMock.mockRejectedValueOnce(refusal(404, 'No snapshot for account'));
    await expect(getLedgerSnapshot('123')).resolves.toBeNull();
    getMock.mockRejectedValueOnce(refusal(500, { message: 'boom' }));
    await expect(getLedgerSnapshot('123')).rejects.toBeDefined();
  });
});

describe('structured refusals', () => {
  it('recognises config_missing and sync_in_progress', () => {
    const missing = refusal(422, { message: 'missing', type: 'config_missing' });
    expect(isConfigMissing(missing)).toBe(true);
    expect(errorMessage(missing)).toBe('missing');
    expect(errorDetail(missing)?.type).toBe('config_missing');
    expect(isSyncInProgress(refusal(409, { message: 'busy', type: 'sync_in_progress' }))).toBe(true);
    expect(isConfigMissing(refusal(422, { type: 'invalid' }))).toBe(false);
  });

  it('posts a sync with no body and reads the result', async () => {
    postMock.mockResolvedValueOnce(ok({ run_id: 7, status: 'succeeded', counts: { accounts: 1 } }));
    const result = await syncLedger();
    expect(postMock).toHaveBeenCalledWith('/api/v1/ledger/sync');
    expect(result.run_id).toBe(7);
  });

  it('reads frozen cash from the raw funds row only when present', () => {
    expect(frozenCashOf({ acc_id: '1', snapshot_id: 1, trd_env: 'SIMULATE', observed_at: '', raw: { frozen_cash: 12.5 } })).toBe(12.5);
    expect(frozenCashOf({ acc_id: '1', snapshot_id: 1, trd_env: 'SIMULATE', observed_at: '', raw: {} })).toBeNull();
    expect(frozenCashOf(null)).toBeNull();
  });
});

describe('validation helpers', () => {
  it('maps layer statuses including measurement_only and a missing layer', () => {
    expect(layerStatus(undefined)).toBe('missing');
    expect(layerStatus({ passed: true, reasons: [] })).toBe('pass');
    expect(layerStatus({ passed: false, measurement_only: true, gaps: {} })).toBe('measurement_only');
    expect(layerStatus({ passed: false, gaps: { daily_insufficient: {} } })).toBe('fail');
    expect(layerStatus({ status: 'insufficient', passed: false })).toBe('insufficient');
  });

  it('compounds dated daily returns into a net equity curve', () => {
    const { points, dated } = equityCurvePoints({
      daily_returns: { '2027-01-03': 0.1, '2027-01-02': -0.5 },
    });
    const day = (d: string) => Date.parse(`${d}T00:00:00Z`) / 1000;
    expect(dated).toBe(true);
    expect(points).toEqual([
      { time: day('2027-01-02') - 86400, value: 1 },
      { time: day('2027-01-02'), value: 0.5 },
      { time: day('2027-01-03'), value: 0.55 },
    ]);
  });

  it('keeps an undated list in order and returns nothing for empty input', () => {
    expect(equityCurvePoints({ daily_returns: [0.1, 0.1] })).toEqual({
      dated: false,
      points: [
        { time: 0, value: 1 },
        { time: 1, value: 1.1 },
        { time: 2, value: 1.2100000000000002 },
      ],
    });
    expect(equityCurvePoints({})).toEqual({ points: [], dated: false });
  });

  it('falls back to the undated strategy_returns series for older runs', () => {
    const out = equityCurvePoints({ strategy_returns: [-0.016349] });
    expect(out.dated).toBe(false);
    expect(out.points).toEqual([
      { time: 0, value: 1 },
      { time: 1, value: 1 - 0.016349 },
    ]);
  });
});

describe('paper trial helpers', () => {
  it('totals closed-trade and open-position fees and lists fee sources', () => {
    const summary = paperFeeSummary({
      trades: [
        { fees: 1.5, fee_source: 'estimated' },
        { fees: 2, fee_source: 'actual' },
      ] as never,
      positions: [
        { fees: 0.5, fee_source: 'actual', status: 'open' },
        { fees: 9, fee_source: 'actual', status: 'closed' },
      ] as never,
    });
    expect(summary.tradeFees).toBe(3.5);
    expect(summary.positionFees).toBe(0.5);
    expect(summary.totalFees).toBe(4);
    expect(summary.sources).toEqual(['actual', 'estimated']);
  });
});

describe('private assets requests', () => {
  it('sends repeated kind filters and the scope JSON', async () => {
    getMock.mockResolvedValueOnce(ok({ assets: [] }));
    await listPrivateAssets({ status: 'candidate', kinds: ['policy', 'constraint'], scope: { risk: 'limits' }, limit: 20 });
    const [url, config] = getMock.mock.calls[0];
    expect(url).toBe('/api/v1/private-assets');
    const params = config.params as URLSearchParams;
    expect(params.get('status')).toBe('candidate');
    expect(params.get('kind')).toBe('policy');
    expect(params.getAll('kind')).toEqual(['policy', 'constraint']);
    expect(params.get('scope')).toBe('{"risk":"limits"}');
    expect(params.get('limit')).toBe('20');
  });

  it('approves and rolls back through the asset routes', async () => {
    postMock.mockResolvedValue(ok({ asset_id: 'a1', status: 'active', current_version_no: 2 }));
    await approveAsset('a1', { version_no: 2 });
    expect(postMock.mock.calls[0]).toEqual(['/api/v1/private-assets/a1/approve', { version_no: 2 }]);
    await rollbackAsset('a1', { to_version_no: 1, reason: 'bad' });
    expect(postMock.mock.calls[1]).toEqual(['/api/v1/private-assets/a1/rollback', { to_version_no: 1, reason: 'bad' }]);
  });
});
