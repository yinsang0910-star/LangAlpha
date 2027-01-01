/**
 * Typed client for Aodink's seven finance-ops APIs (ledger, autopilot,
 * rotation/allocation, five-layer validation, paper trials, private assets).
 *
 * Every call goes straight to the real `/api/v1/*` routes; nothing here
 * invents defaults or fallback data. Account ids stay strings end to end:
 * the server serializes `acc_id` as a string because broker ids can exceed
 * JS's safe integer range.
 */
import { api } from '@/api/client';

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

export interface ApiDetail {
  message?: string;
  type?: string;
  [key: string]: unknown;
}

export function errorStatus(err: unknown): number | undefined {
  const e = err as { status?: number; response?: { status?: number } } | null | undefined;
  return e?.response?.status ?? e?.status;
}

export function errorDetail(err: unknown): ApiDetail | null {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | null | undefined)?.response?.data?.detail;
  return detail && typeof detail === 'object' && !Array.isArray(detail) ? (detail as ApiDetail) : null;
}

export function errorMessage(err: unknown): string {
  const detail = errorDetail(err);
  if (typeof detail?.message === 'string' && detail.message) return detail.message;
  if (err instanceof Error && err.message) return err.message;
  return '';
}

/** 422 with `detail.type === 'config_missing'`: the owner has no active config asset yet. */
export function isConfigMissing(err: unknown): boolean {
  return errorStatus(err) === 422 && errorDetail(err)?.type === 'config_missing';
}

/** 409 `sync_in_progress` from POST /ledger/sync. */
export function isSyncInProgress(err: unknown): boolean {
  return errorStatus(err) === 409 && errorDetail(err)?.type === 'sync_in_progress';
}

/** 422 `data_required` from POST /rotation/run. */
export function isDataRequired(err: unknown): boolean {
  return errorStatus(err) === 422 && errorDetail(err)?.type === 'data_required';
}

// ---------------------------------------------------------------------------
// Ledger
// ---------------------------------------------------------------------------

export interface LedgerAccount {
  acc_id: string;
  trd_env: string;
  acc_type?: string | null;
  markets?: string[];
  sim_acc_type?: string | null;
  raw?: Record<string, unknown>;
  first_seen?: string;
  last_seen?: string;
}

export interface LedgerSnapshot {
  acc_id: string;
  snapshot_id: number;
  run_id?: number | null;
  trd_env: string;
  observed_at: string;
  cash?: number | null;
  total_assets?: number | null;
  market_val?: number | null;
  currency?: string | null;
  raw?: Record<string, unknown>;
}

export interface LedgerPosition {
  acc_id: string;
  position_id: number;
  snapshot_id: number;
  trd_env: string;
  code: string;
  qty: number;
  can_sell_qty?: number | null;
  cost_price?: number | null;
  market_val?: number | null;
  nominal_price?: number | null;
  currency?: string | null;
  as_of: string;
  raw?: Record<string, unknown>;
}

export interface LedgerOrder {
  acc_id: string;
  trd_env: string;
  order_id: string;
  code?: string | null;
  side?: string | null;
  order_type?: string | null;
  qty?: number | null;
  price?: number | null;
  status?: string | null;
  filled_qty?: number | null;
  avg_price?: number | null;
  created_at?: string | null;
  updated_at?: string | null;
  remark?: string | null;
  last_seen_at?: string | null;
}

export interface SyncRun {
  run_id: number;
  started_at: string;
  finished_at?: string | null;
  status: string;
  counts?: Record<string, unknown>;
  accounts?: unknown[];
  errors?: unknown[];
}

export interface LedgerFinding {
  acc_id: string;
  finding_id: number;
  run_id: number;
  trd_env: string;
  kind: string;
  severity: string;
  detail?: Record<string, unknown>;
  created_at: string;
}

export interface SyncResult {
  run_id: number;
  status: string;
  counts?: Record<string, unknown>;
  accounts?: unknown[];
  errors?: unknown[];
}

/** The account id exactly as the server sent it; never coerced to a number. */
export function accountIdOf(account: { acc_id: unknown }): string {
  return typeof account.acc_id === 'string' ? account.acc_id : String(account.acc_id);
}

function accountPath(accId: string, leaf: 'snapshot' | 'positions' | 'orders'): string {
  return `/api/v1/ledger/accounts/${encodeURIComponent(String(accId))}/${leaf}`;
}

export async function listLedgerAccounts(): Promise<LedgerAccount[]> {
  const { data } = await api.get<{ accounts: LedgerAccount[] }>('/api/v1/ledger/accounts');
  return (data.accounts ?? []).map((a) => ({ ...a, acc_id: accountIdOf(a) }));
}

export async function getLedgerSnapshot(accId: string, trdEnv?: string): Promise<LedgerSnapshot | null> {
  try {
    const { data } = await api.get<LedgerSnapshot>(accountPath(accId, 'snapshot'), { params: trdEnv ? { trd_env: trdEnv } : undefined });
    return { ...data, acc_id: accountIdOf(data as unknown as { acc_id: unknown }) };
  } catch (err) {
    // A synced account may not have a snapshot yet; the page says so rather than failing.
    if (errorStatus(err) === 404) return null;
    throw err;
  }
}

export async function getLedgerPositions(accId: string, trdEnv?: string): Promise<LedgerPosition[]> {
  const { data } = await api.get<{ snapshot_id: number; positions: LedgerPosition[] }>(accountPath(accId, 'positions'), {
    params: trdEnv ? { trd_env: trdEnv } : undefined,
  });
  return data.positions ?? [];
}

export async function getLedgerOrders(accId: string, trdEnv?: string, limit = 200): Promise<LedgerOrder[]> {
  const { data } = await api.get<{ orders: LedgerOrder[] }>(accountPath(accId, 'orders'), {
    params: { limit, ...(trdEnv ? { trd_env: trdEnv } : {}) },
  });
  return data.orders ?? [];
}

export async function listSyncRuns(limit = 20): Promise<SyncRun[]> {
  const { data } = await api.get<{ runs: SyncRun[] }>('/api/v1/ledger/sync-runs', { params: { limit } });
  return data.runs ?? [];
}

export async function listLedgerFindings(limit = 100): Promise<LedgerFinding[]> {
  const { data } = await api.get<{ findings: LedgerFinding[] }>('/api/v1/ledger/findings', { params: { limit } });
  return data.findings ?? [];
}

export async function syncLedger(): Promise<SyncResult> {
  const { data } = await api.post<SyncResult>('/api/v1/ledger/sync');
  return data;
}

/** Cash frozen at the broker, when the raw funds row the sync stored carries it. */
export function frozenCashOf(snapshot: LedgerSnapshot | null | undefined): number | null {
  const raw = snapshot?.raw;
  if (!raw) return null;
  for (const key of ['frozen_cash', 'frozen_cash_value', 'frozen']) {
    const value = raw[key];
    if (typeof value === 'number' && Number.isFinite(value)) return value;
  }
  return null;
}

// ---------------------------------------------------------------------------
// Autopilot
// ---------------------------------------------------------------------------

export interface AutopilotConfig {
  enabled: boolean;
  trd_env: string;
  account_id: string;
  symbols: string[];
  total_capital: number;
  lot_size: Record<string, number>;
  order_type: string;
  days: number;
  risk?: Record<string, number> | null;
  rotation_config?: Record<string, unknown> | null;
  allocation_config?: Record<string, unknown> | null;
  holdings?: Record<string, number>;
  paper_trial_id?: string | null;
}

export interface AutopilotRun {
  id: string;
  trigger: string;
  started_at: string;
  finished_at?: string | null;
  status: string;
  summary?: Record<string, unknown>;
  error?: string | null;
}

export interface AutopilotOrder {
  id: string;
  run_id?: string | null;
  symbol: string;
  market: string;
  side: string;
  qty: number;
  dealt_qty: number;
  price?: number | null;
  order_type: string;
  trd_env: string;
  account_id: string;
  action: string;
  state: string;
  policy_verdict?: Record<string, unknown>;
  futu_order_id?: string | null;
  error?: string | null;
  idempotency_key: string;
  filled_at?: string | null;
  reconciled_at?: string | null;
  created_at: string;
  updated_at: string;
  decided_at?: string | null;
  submitted_at?: string | null;
}

export interface AutopilotApprovalProposal {
  id: string;
  symbol: string;
  market?: string;
  side: string;
  qty: number;
  price?: number | null;
  order_type?: string;
  trd_env?: string;
  account_id?: string;
  action?: string;
  reason?: string;
  /** Current autopilot order state; drives which actions the card offers. */
  state?: string;
}

export const AUTOPILOT_ORDER_STATES = [
  'awaiting_approval', 'outcome_unknown', 'proposed', 'approved', 'submitted', 'deduped',
  'cancelling', 'failed', 'rejected', 'denied', 'filled', 'cancelled', 'dry_run',
] as const;

export async function getAutopilotConfig(): Promise<AutopilotConfig> {
  const { data } = await api.get<AutopilotConfig>('/api/v1/autopilot/config');
  return data;
}

export async function listAutopilotRuns(limit = 100): Promise<AutopilotRun[]> {
  const { data } = await api.get<{ runs: AutopilotRun[] }>('/api/v1/autopilot/runs', { params: { limit } });
  return data.runs ?? [];
}

export async function listAutopilotOrders(state?: string, limit = 100): Promise<AutopilotOrder[]> {
  const { data } = await api.get<{ orders: AutopilotOrder[] }>('/api/v1/autopilot/orders', {
    params: { limit, ...(state ? { state } : {}) },
  });
  return data.orders ?? [];
}

export async function approveAutopilotOrder(orderId: string): Promise<AutopilotOrder> {
  const { data } = await api.post<AutopilotOrder>(`/api/v1/autopilot/orders/${encodeURIComponent(orderId)}/approve`);
  return data;
}

export async function rejectAutopilotOrder(orderId: string): Promise<AutopilotOrder> {
  const { data } = await api.post<AutopilotOrder>(`/api/v1/autopilot/orders/${encodeURIComponent(orderId)}/reject`);
  return data;
}

export async function reconcileAutopilotOrder(orderId: string): Promise<AutopilotOrder> {
  const { data } = await api.post<AutopilotOrder>(`/api/v1/autopilot/orders/${encodeURIComponent(orderId)}/reconcile`);
  return data;
}

// ---------------------------------------------------------------------------
// Rotation & allocation
// ---------------------------------------------------------------------------

export interface RotationRun {
  id: string;
  trigger: string;
  config?: Record<string, unknown>;
  universe_count: number;
  ranked_count: number;
  status: string;
  error?: string | null;
  created_at: string;
}

export interface RotationItem {
  id?: string | null;
  code: string;
  rank?: number | null;
  score?: number | null;
  factors?: Record<string, unknown>;
  action: string;
  reason?: string;
}

export interface RotationRunDetail extends RotationRun {
  items: RotationItem[];
}

export interface RotationRunInput {
  current_symbols: string[];
  as_of: string;
  snapshots: Array<Record<string, unknown>>;
  bars_by_code: Record<string, Array<Record<string, unknown>>>;
  symbols?: string[];
  closed_bars_only?: boolean;
}

export interface RotationCompareInput {
  initial_holdings: Record<string, number>;
  actions: Array<Record<string, unknown>>;
  prices_start: Record<string, number>;
  prices_end: Record<string, number>;
  /** Omitted leaves it to the backend's own contract (0 by default). */
  cash_start?: number;
  budget?: number | Record<string, number> | null;
  cost_bps?: number | null;
  lot_sizes?: Record<string, number> | null;
  multipliers?: Record<string, number> | null;
}

export interface RotationCompareResult {
  return_basis?: string;
  fee_source?: string;
  gross_diff?: number | null;
  net_diff?: number | null;
  initial_equity?: number;
  cash_start?: number;
  end_value_a?: number;
  end_value_b?: number;
  pnl_a?: number;
  pnl_b?: number;
  diff?: number;
  negative_contribution?: boolean;
  negative_contribution_reason?: string;
  costs_a?: number;
  cash_a_end?: number;
  cash_b_end?: number;
  positions_a_end?: Record<string, number>;
  positions_b_end?: Record<string, number>;
  trades?: Array<Record<string, unknown>>;
  skipped?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export interface AllocationConfig {
  config: Record<string, unknown>;
}

export interface AllocationStrategyBudget {
  name: string;
  enabled: boolean;
  weight: number;
  max_weight: number;
  normalized_weight: number;
  max_positions?: number | null;
  allocated_amount: number;
  per_position_cap: number;
  invested?: number;
  pending?: number;
  available_amount?: number | null;
}

export interface AllocationPlan {
  owner_id?: string;
  total_capital: number;
  reserve_pct: number;
  reserve_amount: number;
  deployable_amount: number;
  per_position_max_pct: number;
  per_position_max_amount: number;
  strategies: AllocationStrategyBudget[];
  allocated_total: number;
  total_with_reserve: number;
  within_total_capital: boolean;
  account_id?: string | null;
  currency?: string | null;
  cash?: number | null;
  frozen?: number;
  available_cash?: number | null;
  [key: string]: unknown;
}

export interface AllocationPlanInput {
  total_capital: number;
  config?: Record<string, unknown>;
  as_of?: string;
  account_id?: string;
  currency?: string;
  cash?: number;
  frozen?: number;
  invested?: Record<string, number>;
  pending?: Record<string, number>;
}

export async function listRotationRuns(limit = 100): Promise<RotationRun[]> {
  const { data } = await api.get<{ runs: RotationRun[] }>('/api/v1/rotation/runs', { params: { limit } });
  return data.runs ?? [];
}

export async function getRotationRun(runId: string): Promise<RotationRunDetail> {
  const { data } = await api.get<RotationRunDetail>(`/api/v1/rotation/runs/${encodeURIComponent(runId)}`);
  return { ...data, items: data.items ?? [] };
}

export async function runRotation(body: RotationRunInput): Promise<RotationRunDetail> {
  const { data } = await api.post<RotationRunDetail>('/api/v1/rotation/run', body);
  return { ...data, items: data.items ?? [] };
}

export async function compareRotation(body: RotationCompareInput): Promise<RotationCompareResult> {
  const { data } = await api.post<RotationCompareResult>('/api/v1/rotation/compare', body);
  return data;
}

export async function getAllocationConfig(): Promise<AllocationConfig> {
  const { data } = await api.get<AllocationConfig>('/api/v1/allocation/config');
  return data;
}

export async function planAllocation(body: AllocationPlanInput): Promise<AllocationPlan> {
  const { data } = await api.post<AllocationPlan>('/api/v1/allocation/plan', body);
  return { ...data, strategies: data.strategies ?? [] };
}

// ---------------------------------------------------------------------------
// Five-layer validation trials
// ---------------------------------------------------------------------------

export const TRIAL_TEMPLATES = ['trend', 'breakout'] as const;
export type TrialTemplate = (typeof TRIAL_TEMPLATES)[number];

/** Template parameter names the server's backtest requires (docs for the form's hint). */
export const TRIAL_TEMPLATE_PARAMS: Record<TrialTemplate, readonly string[]> = {
  trend: [
    'ma_window', 'lookback', 'min_return', 'band', 'arm_gain', 'give_back',
    'stale_days', 'stale_max_return', 'target_weight', 'lot_size', 'min_holding_bars',
  ],
  breakout: [
    'breakout_window', 'volume_window', 'volume_ratio', 'stop_loss', 'take_profit',
    'max_holding_days', 'target_weight', 'lot_size', 'min_holding_bars',
  ],
};

export interface TrialRun {
  id: string;
  trial_id: string;
  run_no: number;
  status: string;
  metrics?: Record<string, unknown>;
  layers?: Record<string, unknown>;
  verdict?: Record<string, unknown>;
  error?: string | null;
  created_at: string;
  finished_at?: string | null;
}

export interface ValidationTrial {
  id: string;
  name: string;
  template: string;
  params: Record<string, unknown>;
  symbols: string[];
  start_date: string;
  end_date: string;
  initial_capital: number;
  fee_config?: Record<string, unknown>;
  slippage_bps: number;
  impact_bps: number;
  benchmark?: string | null;
  state: string;
  family_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ValidationTrialDetail extends ValidationTrial {
  runs: TrialRun[];
}

export interface ValidationTrialCreate {
  name: string;
  template: string;
  params: Record<string, unknown>;
  symbols: string[];
  start_date: string;
  end_date: string;
  initial_capital: number;
  fee_config?: Record<string, unknown>;
  slippage_bps: number;
  impact_bps: number;
  benchmark?: string | null;
}

export const VALIDATION_LAYERS = ['L0', 'L1', 'L2', 'L3', 'L4'] as const;
export type LayerStatus = 'pass' | 'fail' | 'insufficient' | 'measurement_only';

export interface ValidationLayer {
  status?: LayerStatus | string;
  passed?: boolean;
  measurement_only?: boolean;
  reasons?: string[];
  metrics?: Record<string, unknown>;
  gaps?: Record<string, { actual?: unknown; threshold?: unknown }>;
}

export async function listValidationTrials(limit = 100): Promise<ValidationTrial[]> {
  const { data } = await api.get<{ trials: ValidationTrial[] }>('/api/v1/validation/trials', { params: { limit } });
  return data.trials ?? [];
}

export async function createValidationTrial(body: ValidationTrialCreate): Promise<ValidationTrialDetail> {
  const { data } = await api.post<ValidationTrialDetail>('/api/v1/validation/trials', body);
  return { ...data, runs: data.runs ?? [] };
}

export async function getValidationTrial(trialId: string): Promise<ValidationTrialDetail> {
  const { data } = await api.get<ValidationTrialDetail>(`/api/v1/validation/trials/${encodeURIComponent(trialId)}`);
  return { ...data, runs: data.runs ?? [] };
}

export async function runValidationTrial(trialId: string, asOf?: string): Promise<TrialRun> {
  const { data } = await api.post<TrialRun>(`/api/v1/validation/trials/${encodeURIComponent(trialId)}/run`, undefined, {
    params: asOf ? { as_of: asOf } : undefined,
  });
  return data;
}

/** The status label for a layer, deriving it when a run predates the server's own `status`. */
export function layerStatus(layer: ValidationLayer | undefined): LayerStatus | 'missing' {
  if (!layer) return 'missing';
  if (layer.status === 'pass' || layer.status === 'fail' || layer.status === 'insufficient' || layer.status === 'measurement_only') {
    return layer.status;
  }
  if (layer.passed) return 'pass';
  if (layer.measurement_only && !Object.keys(layer.gaps ?? {}).length) return 'measurement_only';
  return 'fail';
}

export interface EquityPoint {
  /** UTC timestamp in seconds (what lightweight-charts takes as Time). */
  time: number;
  value: number;
}

const DAY_SECONDS = 86_400;

function epochOf(date: string): number | null {
  const ms = Date.parse(`${date.slice(0, 10)}T00:00:00Z`);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

/**
 * Cumulative net equity (start 1.0) from a run's `daily_returns`, which the
 * server stores as a date → return record (or, for older runs, a list).
 * Dated records are anchored one day before the first session so every point
 * has a strictly increasing time (lightweight-charts rejects duplicates);
 * an undated list keeps its order one second apart with `dated: false`.
 */
export function equityCurvePoints(metrics: Record<string, unknown> | undefined): { points: EquityPoint[]; dated: boolean } {
  // Older runs stored the same daily series as a plain list under
  // `strategy_returns`; use it when the dated record is absent.
  const raw = metrics?.daily_returns ?? metrics?.strategy_returns;
  let series: Array<[string | null, number]> = [];
  if (Array.isArray(raw)) {
    series = raw.filter((v): v is number => typeof v === 'number' && Number.isFinite(v)).map((v) => [null, v]);
  } else if (raw && typeof raw === 'object') {
    series = Object.entries(raw as Record<string, unknown>)
      .map(([d, v]) => [d, typeof v === 'number' ? v : Number(v)] as [string, number])
      .filter(([d, v]) => /^\d{4}-\d{2}-\d{2}/.test(d) && Number.isFinite(v))
      .sort(([a], [b]) => a.localeCompare(b));
  }
  if (!series.length) return { points: [], dated: series.some(([d]) => d !== null) };
  let equity = 1;
  const firstEpoch = series[0][0] !== null ? epochOf(series[0][0]!) : null;
  const dated = firstEpoch !== null;
  const points: EquityPoint[] = [];
  points.push(dated ? { time: firstEpoch - DAY_SECONDS, value: 1 } : { time: 0, value: 1 });
  series.forEach(([date, ret], i) => {
    equity *= Math.max(0, 1 + ret);
    const time = dated ? epochOf(date!) : i + 1;
    if (time !== null) points.push({ time, value: equity });
  });
  return { points, dated };
}

// ---------------------------------------------------------------------------
// Paper trials
// ---------------------------------------------------------------------------

/** The 30-trade paper trial target the owner's workflow asks the bar to show. */
export const PAPER_TRIAL_TARGET = 30;

export interface PaperSummary {
  closed_count: number;
  win_rate: number;
  mean_net_return: number;
  total_return: number;
  max_drawdown: number;
  expectancy: number;
  open_count: number;
}

export interface PaperPosition {
  id: string;
  paper_trial_id: string;
  symbol: string;
  market: string;
  side: string;
  qty: number;
  entry_price: number;
  entry_time: string;
  stop_price?: number | null;
  new_risk?: number | null;
  status: string;
  exit_price?: number | null;
  exit_time?: string | null;
  fees?: number;
  fee_source?: string | null;
  net_return?: number | null;
  updated_at: string;
}

export interface PaperTrade {
  id: string;
  paper_trial_id: string;
  symbol: string;
  market: string;
  side: string;
  qty: number;
  entry_price: number;
  exit_price: number;
  entry_time: string;
  exit_time: string;
  fees: number;
  fee_source?: string | null;
  net_return: number;
  holding_days: number;
  note?: string;
}

export interface PaperTrial {
  id: string;
  name: string;
  template: string;
  params?: Record<string, unknown>;
  symbols: string[];
  account_id?: string | null;
  strategy_trial_id?: string | null;
  state: string;
  started_at: string;
  ended_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PaperTrialDetail extends PaperTrial {
  positions: PaperPosition[];
  trades: PaperTrade[];
  summary: PaperSummary;
}

export interface PaperTrialCreate {
  name: string;
  template: string;
  params?: Record<string, unknown>;
  symbols: string[];
  account_id?: string | null;
  strategy_trial_id?: string | null;
}

export interface PaperPositionOpen {
  symbol: string;
  market: string;
  side?: string;
  qty: number;
  entry_price: number;
  entry_time?: string | null;
  stop_price?: number | null;
  new_risk?: number | null;
  fees: number;
  fee_source: string;
  multiplier?: number | null;
}

export interface PaperPositionClose {
  position_id: string;
  qty?: number | null;
  exit_price: number;
  exit_time?: string | null;
  fees?: number;
  fee_source?: string | null;
  note?: string;
}

export async function listPaperTrials(limit = 100): Promise<PaperTrial[]> {
  const { data } = await api.get<{ trials: PaperTrial[] }>('/api/v1/paper-trials', { params: { limit } });
  return data.trials ?? [];
}

export async function createPaperTrial(body: PaperTrialCreate): Promise<PaperTrialDetail> {
  const { data } = await api.post<PaperTrialDetail>('/api/v1/paper-trials', body);
  return { ...data, positions: data.positions ?? [], trades: data.trades ?? [] };
}

export async function getPaperTrial(trialId: string): Promise<PaperTrialDetail> {
  const { data } = await api.get<PaperTrialDetail>(`/api/v1/paper-trials/${encodeURIComponent(trialId)}`);
  return { ...data, positions: data.positions ?? [], trades: data.trades ?? [] };
}

export async function openPaperPosition(trialId: string, body: PaperPositionOpen): Promise<PaperPosition> {
  const { data } = await api.post<PaperPosition>(`/api/v1/paper-trials/${encodeURIComponent(trialId)}/open`, body);
  return data;
}

export async function closePaperPosition(trialId: string, body: PaperPositionClose): Promise<PaperTrade> {
  const { data } = await api.post<PaperTrade>(`/api/v1/paper-trials/${encodeURIComponent(trialId)}/close`, body);
  return data;
}

export async function setPaperTrialState(trialId: string, state: string): Promise<PaperTrial> {
  const { data } = await api.post<PaperTrial>(`/api/v1/paper-trials/${encodeURIComponent(trialId)}/state`, { state });
  return data;
}

/** Cost totals and fee provenance across a paper trial's closed trades and open positions. */
export function paperFeeSummary(detail: Pick<PaperTrialDetail, 'trades' | 'positions'>): {
  tradeFees: number;
  positionFees: number;
  totalFees: number;
  sources: string[];
} {
  const tradeFees = detail.trades.reduce((sum, t) => sum + (Number.isFinite(t.fees) ? t.fees : 0), 0);
  const open = detail.positions.filter((p) => p.status !== 'closed');
  const positionFees = open.reduce((sum, p) => sum + (Number.isFinite(p.fees) ? Number(p.fees) : 0), 0);
  const sources = Array.from(
    new Set(
      [...detail.trades, ...detail.positions]
        .map((x) => x.fee_source)
        .filter((s): s is string => typeof s === 'string' && s.length > 0),
    ),
  ).sort();
  return { tradeFees, positionFees, totalFees: tradeFees + positionFees, sources };
}

// ---------------------------------------------------------------------------
// Private assets
// ---------------------------------------------------------------------------

export const ASSET_KINDS = [
  'policy', 'constraint', 'parameter_threshold', 'parameter', 'framework_rule', 'framework',
  'principle', 'strategy_version', 'hypothesis', 'review', 'review_case', 'private_note', 'note',
] as const;

export interface AssetVersion {
  asset_id: string;
  version_no: number;
  title: string;
  body: string;
  structured: Record<string, unknown>;
  content_hash: string;
  parent_version_no?: number | null;
  change_reason?: string | null;
  evidence?: unknown[];
  status: string;
  changed_by: string;
  approved_by?: string | null;
  approved_at?: string | null;
  effective_from?: string | null;
  effective_to?: string | null;
  created_at: string;
}

export interface PrivateAsset {
  asset_id: string;
  owner_id: string;
  kind: string;
  title: string;
  status: string;
  current_version_no: number;
  created_by: string;
  effective_from?: string | null;
  effective_to?: string | null;
  scope: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  version: AssetVersion;
}

export interface AssetEvent {
  event_id: number;
  event: string;
  detail: Record<string, unknown>;
  actor: string;
  at: string;
}

export interface AssetProposalInput {
  kind?: string;
  title: string;
  body?: string;
  structured?: Record<string, unknown>;
  evidence?: Array<Record<string, unknown>>;
  scope?: Record<string, unknown>;
  change_reason?: string | null;
  effective_from?: string | null;
  effective_to?: string | null;
}

export type AssetStatusFilter = 'active' | 'candidate' | 'all';

export interface AssetListParams {
  status: AssetStatusFilter;
  kinds?: readonly string[];
  scope?: Record<string, unknown>;
  limit?: number;
  offset?: number;
}

function assetParams(params: AssetListParams & { q?: string }): URLSearchParams {
  const query = new URLSearchParams();
  query.set('status', params.status);
  for (const kind of params.kinds ?? []) query.append('kind', kind);
  if (params.scope && Object.keys(params.scope).length) query.set('scope', JSON.stringify(params.scope));
  if (params.limit !== undefined) query.set('limit', String(params.limit));
  if (params.offset !== undefined) query.set('offset', String(params.offset));
  if (params.q) query.set('q', params.q);
  return query;
}

export async function listPrivateAssets(params: AssetListParams): Promise<PrivateAsset[]> {
  const { data } = await api.get<{ assets: PrivateAsset[] }>('/api/v1/private-assets', { params: assetParams(params) });
  return data.assets ?? [];
}

export async function searchPrivateAssets(params: AssetListParams & { q: string }): Promise<PrivateAsset[]> {
  const { data } = await api.get<{ assets: PrivateAsset[] }>('/api/v1/private-assets/search', { params: assetParams(params) });
  return data.assets ?? [];
}

export async function createPrivateAsset(body: AssetProposalInput): Promise<PrivateAsset> {
  const { data } = await api.post<PrivateAsset>('/api/v1/private-assets', body);
  return data;
}

export async function getPrivateAsset(assetId: string, includeInactive = true): Promise<PrivateAsset> {
  const { data } = await api.get<PrivateAsset>(`/api/v1/private-assets/${encodeURIComponent(assetId)}`, {
    params: includeInactive ? { include_inactive: true } : undefined,
  });
  return data;
}

export async function listAssetVersions(assetId: string): Promise<AssetVersion[]> {
  const { data } = await api.get<{ versions: AssetVersion[] }>(`/api/v1/private-assets/${encodeURIComponent(assetId)}/versions`);
  return data.versions ?? [];
}

export async function listAssetEvents(assetId: string): Promise<AssetEvent[]> {
  const { data } = await api.get<{ events: AssetEvent[] }>(`/api/v1/private-assets/${encodeURIComponent(assetId)}/events`);
  return data.events ?? [];
}

export async function proposeAssetRevision(assetId: string, body: AssetProposalInput): Promise<PrivateAsset> {
  const { data } = await api.post<PrivateAsset>(`/api/v1/private-assets/${encodeURIComponent(assetId)}/proposals`, body);
  return data;
}

export async function approveAsset(
  assetId: string,
  body: { version_no?: number; effective_from?: string | null; effective_to?: string | null } = {},
): Promise<PrivateAsset> {
  const { data } = await api.post<PrivateAsset>(`/api/v1/private-assets/${encodeURIComponent(assetId)}/approve`, body);
  return data;
}

export async function rejectAsset(assetId: string, body: { version_no?: number; reason?: string | null } = {}): Promise<PrivateAsset> {
  const { data } = await api.post<PrivateAsset>(`/api/v1/private-assets/${encodeURIComponent(assetId)}/reject`, body);
  return data;
}

export async function rollbackAsset(
  assetId: string,
  body: { to_version_no: number; reason?: string | null; effective_from?: string | null; effective_to?: string | null },
): Promise<PrivateAsset> {
  const { data } = await api.post<PrivateAsset>(`/api/v1/private-assets/${encodeURIComponent(assetId)}/rollback`, body);
  return data;
}

/** JSON text → parsed value, throwing a readable message the form shows. */
export function parseJsonField(text: string, fallback: unknown): unknown {
  const trimmed = text.trim();
  if (!trimmed) return fallback;
  return JSON.parse(trimmed);
}
