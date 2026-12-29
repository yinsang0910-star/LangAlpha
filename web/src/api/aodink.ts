/**
 * Aodink workbench API client: broker ledger, strategy-trial validation and
 * private assets. Thin wrappers over `api` so pages stay declarative and tests
 * can call the functions directly. / Aodink 工作台数据接口封装。
 */
import { api, type QueryParams } from '@/api/client';

export const LEDGER_BASE = '/api/v1/ledger';
export const VALIDATION_BASE = '/api/v1/validation';
export const ASSETS_BASE = '/api/v1/private-assets';

/* ---------- Ledger ---------- */

export interface LedgerAccount {
  acc_id: number;
  trd_env: string;
  acc_type: string | null;
  markets: string[];
  sim_acc_type: string | null;
  raw: Record<string, unknown>;
  first_seen: string;
  last_seen: string;
}

export interface LedgerSnapshot {
  snapshot_id: number;
  run_id: number | null;
  acc_id: number;
  trd_env: string;
  observed_at: string;
  cash: number | null;
  total_assets: number | null;
  market_val: number | null;
  currency: string | null;
  raw: Record<string, unknown>;
}

export interface LedgerPosition {
  position_id: number;
  snapshot_id: number;
  acc_id: number;
  trd_env: string;
  code: string;
  qty: number;
  can_sell_qty: number | null;
  cost_price: number | null;
  market_val: number | null;
  nominal_price: number | null;
  currency: string | null;
  as_of: string;
  raw: Record<string, unknown>;
}

export interface LedgerOrder {
  acc_id: number;
  trd_env: string;
  order_id: string;
  code: string | null;
  side: string | null;
  order_type: string | null;
  qty: number | null;
  price: number | null;
  status: string | null;
  filled_qty: number | null;
  avg_price: number | null;
  created_at: string | null;
  updated_at: string | null;
  remark: string | null;
  raw: Record<string, unknown>;
}

export interface LedgerSyncRun {
  run_id: number;
  started_at: string;
  finished_at: string | null;
  status: string;
  accounts: unknown[];
  counts: Record<string, unknown>;
  errors: unknown[];
}

export interface LedgerFinding {
  finding_id: number;
  run_id: number;
  acc_id: number;
  trd_env: string;
  kind: string;
  severity: string;
  detail: Record<string, unknown>;
  created_at: string;
}

export interface LedgerSyncResult {
  run_id: number;
  status: string;
  counts: Record<string, unknown>;
  errors: unknown[];
  accounts: unknown[];
}

export async function listLedgerAccounts(): Promise<LedgerAccount[]> {
  const { data } = await api.get<{ accounts: LedgerAccount[] }>(`${LEDGER_BASE}/accounts`);
  return data.accounts;
}

export async function getLedgerSnapshot(accId: number, trdEnv?: string): Promise<LedgerSnapshot> {
  const params: QueryParams | undefined = trdEnv ? { trd_env: trdEnv } : undefined;
  const { data } = await api.get<LedgerSnapshot>(`${LEDGER_BASE}/accounts/${accId}/snapshot`, { params });
  return data;
}

export async function getLedgerPositions(accId: number, trdEnv?: string): Promise<{ snapshot_id: number; positions: LedgerPosition[] }> {
  const params: QueryParams | undefined = trdEnv ? { trd_env: trdEnv } : undefined;
  const { data } = await api.get<{ snapshot_id: number; positions: LedgerPosition[] }>(
    `${LEDGER_BASE}/accounts/${accId}/positions`,
    { params },
  );
  return data;
}

export async function listLedgerOrders(accId: number, trdEnv?: string, limit?: number): Promise<LedgerOrder[]> {
  const params: QueryParams = {};
  if (trdEnv) params.trd_env = trdEnv;
  if (limit !== undefined) params.limit = limit;
  const { data } = await api.get<{ orders: LedgerOrder[] }>(`${LEDGER_BASE}/accounts/${accId}/orders`, { params });
  return data.orders;
}

export async function listLedgerSyncRuns(limit?: number): Promise<LedgerSyncRun[]> {
  const params: QueryParams | undefined = limit !== undefined ? { limit } : undefined;
  const { data } = await api.get<{ runs: LedgerSyncRun[] }>(`${LEDGER_BASE}/sync-runs`, { params });
  return data.runs;
}

export interface LedgerFindingFilters {
  acc_id?: number;
  trd_env?: string;
  run_id?: number;
  kind?: string;
  severity?: string;
  limit?: number;
}

export async function listLedgerFindings(filters: LedgerFindingFilters = {}): Promise<LedgerFinding[]> {
  const params: QueryParams = {};
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined) params[key] = value;
  }
  const { data } = await api.get<{ findings: LedgerFinding[] }>(`${LEDGER_BASE}/findings`, { params });
  return data.findings;
}

export async function syncLedger(): Promise<LedgerSyncResult> {
  const { data } = await api.post<LedgerSyncResult>(`${LEDGER_BASE}/sync`);
  return data;
}

/* ---------- Strategy trial validation ---------- */

export interface Trial {
  id: string;
  name: string;
  template: string;
  params: Record<string, unknown>;
  symbols: string[];
  start_date: string;
  end_date: string;
  initial_capital: number;
  fee_config: Record<string, unknown>;
  slippage_bps: number;
  impact_bps: number;
  state: string;
  family_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface LayerResult {
  passed?: boolean;
  status?: 'pass' | 'fail' | 'insufficient' | string;
  reasons?: string[];
  gaps?: Record<string, unknown>;
  metrics?: Record<string, unknown>;
}

export interface TrialRun {
  id: string;
  trial_id: string;
  run_no: number;
  status: string;
  metrics: Record<string, unknown>;
  layers: Record<string, LayerResult | boolean | string[]>;
  verdict: {
    overall?: string;
    passed?: boolean;
    reasons?: string[];
    insufficient_layers?: string[];
  };
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface TrialDetail extends Trial {
  runs: TrialRun[];
}

export interface TrialCreateInput {
  name: string;
  template: string;
  params: Record<string, unknown>;
  symbols: string[];
  start_date: string;
  end_date: string;
  initial_capital: number;
  fee_config?: Record<string, unknown>;
  slippage_bps?: number;
  impact_bps?: number;
}

export async function listTrials(state?: string): Promise<Trial[]> {
  const params: QueryParams | undefined = state ? { state } : undefined;
  const { data } = await api.get<{ trials: Trial[] }>(`${VALIDATION_BASE}/trials`, { params });
  return data.trials;
}

export async function getTrial(trialId: string): Promise<TrialDetail> {
  const { data } = await api.get<TrialDetail>(`${VALIDATION_BASE}/trials/${encodeURIComponent(trialId)}`);
  return data;
}

export async function createTrial(input: TrialCreateInput): Promise<TrialDetail> {
  const { data } = await api.post<TrialDetail>(`${VALIDATION_BASE}/trials`, input);
  return data;
}

export async function runTrial(trialId: string): Promise<TrialRun> {
  const { data } = await api.post<TrialRun>(`${VALIDATION_BASE}/trials/${encodeURIComponent(trialId)}/run`);
  return data;
}

/* ---------- Private assets ---------- */

export type AssetStatus = 'candidate' | 'approved' | 'rejected' | 'active' | 'superseded' | 'expired' | string;

export interface PrivateAssetVersion {
  asset_id: string;
  version_no: number;
  title: string;
  body: string;
  structured: Record<string, unknown>;
  content_hash: string;
  parent_version_no: number | null;
  change_reason: string | null;
  evidence: unknown[];
  status: AssetStatus;
  changed_by: string;
  approved_by: string | null;
  approved_at: string | null;
  effective_from: string | null;
  effective_to: string | null;
  created_at: string;
}

export interface PrivateAsset {
  asset_id: string;
  owner_id: string;
  kind: string;
  title: string;
  status: AssetStatus;
  current_version_no: number;
  created_by: string;
  effective_from: string | null;
  effective_to: string | null;
  scope: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  version: PrivateAssetVersion;
}

/** Listing view: active only (default), pending candidates, or both. */
export type AssetStatusFilter = 'active' | 'candidate' | 'all';

export interface PrivateAssetSearch {
  kind?: string;
  status?: AssetStatusFilter;
  q?: string;
  limit?: number;
  offset?: number;
}

export async function listPrivateAssets(filter: Omit<PrivateAssetSearch, 'q'> = {}): Promise<PrivateAsset[]> {
  const params: QueryParams = {};
  if (filter.kind) params.kind = filter.kind;
  if (filter.status) params.status = filter.status;
  if (filter.limit !== undefined) params.limit = filter.limit;
  if (filter.offset !== undefined) params.offset = filter.offset;
  const { data } = await api.get<{ assets: PrivateAsset[] }>(ASSETS_BASE, { params });
  return data.assets;
}

export async function searchPrivateAssets(query: string, filter: Omit<PrivateAssetSearch, 'q'> = {}): Promise<PrivateAsset[]> {
  const params: QueryParams = { q: query };
  if (filter.kind) params.kind = filter.kind;
  if (filter.status) params.status = filter.status;
  if (filter.limit !== undefined) params.limit = filter.limit;
  const { data } = await api.get<{ assets: PrivateAsset[] }>(`${ASSETS_BASE}/search`, { params });
  return data.assets;
}

export async function getPrivateAsset(assetId: string): Promise<PrivateAsset> {
  const { data } = await api.get<PrivateAsset>(`${ASSETS_BASE}/${encodeURIComponent(assetId)}`, {
    params: { include_inactive: true },
  });
  return data;
}

export async function listPrivateAssetVersions(assetId: string): Promise<PrivateAssetVersion[]> {
  const { data } = await api.get<{ versions: PrivateAssetVersion[] }>(`${ASSETS_BASE}/${encodeURIComponent(assetId)}/versions`);
  return data.versions;
}

export async function approvePrivateAsset(assetId: string, versionNo?: number): Promise<PrivateAsset> {
  const body = versionNo !== undefined ? { version_no: versionNo } : {};
  const { data } = await api.post<PrivateAsset>(`${ASSETS_BASE}/${encodeURIComponent(assetId)}/approve`, body);
  return data;
}

export async function rejectPrivateAsset(assetId: string, versionNo?: number, reason?: string): Promise<PrivateAsset> {
  const body: Record<string, unknown> = {};
  if (versionNo !== undefined) body.version_no = versionNo;
  if (reason) body.reason = reason;
  const { data } = await api.post<PrivateAsset>(`${ASSETS_BASE}/${encodeURIComponent(assetId)}/reject`, body);
  return data;
}
