/** Labels and formatting shared by the Aodink workbench pages; copy lives in the `aodink` catalog. */
import type { TFn } from '@/lib/elapsed';

export function errorText(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

export const ASSET_KINDS: readonly { value: string; labelKey: string }[] = [
  { value: 'principle', labelKey: 'aodink:assetKind.principle' },
  { value: 'framework_rule', labelKey: 'aodink:assetKind.framework_rule' },
  { value: 'framework', labelKey: 'aodink:assetKind.framework' },
  { value: 'parameter_threshold', labelKey: 'aodink:assetKind.parameter_threshold' },
  { value: 'parameter', labelKey: 'aodink:assetKind.parameter' },
  { value: 'strategy_version', labelKey: 'aodink:assetKind.strategy_version' },
  { value: 'hypothesis', labelKey: 'aodink:assetKind.hypothesis' },
  { value: 'review_case', labelKey: 'aodink:assetKind.review_case' },
  { value: 'review', labelKey: 'aodink:assetKind.review' },
  { value: 'private_note', labelKey: 'aodink:assetKind.private_note' },
  { value: 'note', labelKey: 'aodink:assetKind.note' },
  { value: 'constraint', labelKey: 'aodink:assetKind.constraint' },
  { value: 'policy', labelKey: 'aodink:assetKind.policy' },
];

const KIND_KEYS: Record<string, string> = Object.fromEntries(ASSET_KINDS.map((k) => [k.value, k.labelKey]));

export const kindLabel = (kind: string, t: TFn): string => {
  const key = KIND_KEYS[kind];
  return key ? t(key) : kind;
};

const TRD_ENV_KEYS: Record<string, string> = {
  REAL: 'aodink:trdEnv.REAL',
  SIMULATE: 'aodink:trdEnv.SIMULATE',
};

export const trdEnvLabel = (env: string | null | undefined, t: TFn): string => {
  if (!env) return t('aodink:common.unknown');
  const key = TRD_ENV_KEYS[env.toUpperCase()];
  return key ? t(key) : env;
};

export const trdEnvTone = (env: string | null | undefined): 'warn' | 'info' | 'neutral' => {
  const upper = (env ?? '').toUpperCase();
  if (upper === 'REAL') return 'warn';
  if (upper === 'SIMULATE') return 'info';
  return 'neutral';
};

const TRIAL_STATE_KEYS: Record<string, string> = {
  draft: 'aodink:trialState.draft',
  backtesting: 'aodink:trialState.backtesting',
  validated: 'aodink:trialState.validated',
  paper: 'aodink:trialState.paper',
  promoted: 'aodink:trialState.promoted',
  rejected: 'aodink:trialState.rejected',
  retired: 'aodink:trialState.retired',
};

export const trialStateLabel = (state: string, t: TFn): string => {
  const key = TRIAL_STATE_KEYS[state];
  return key ? t(key) : state;
};

const RUN_STATUS_KEYS: Record<string, string> = {
  completed: 'aodink:runStatus.completed',
  failed: 'aodink:runStatus.failed',
  running: 'aodink:runStatus.running',
  queued: 'aodink:runStatus.queued',
};

export const runStatusLabel = (status: string | null | undefined, t: TFn): string => {
  if (!status) return t('aodink:common.unknown');
  const key = RUN_STATUS_KEYS[status];
  return key ? t(key) : status;
};

const ASSET_STATUS_KEYS: Record<string, string> = {
  active: 'aodink:assetStatus.active',
  candidate: 'aodink:assetStatus.candidate',
  approved: 'aodink:assetStatus.approved',
  rejected: 'aodink:assetStatus.rejected',
  superseded: 'aodink:assetStatus.superseded',
  expired: 'aodink:assetStatus.expired',
};

export const assetStatusLabel = (status: string, t: TFn): string => {
  const key = ASSET_STATUS_KEYS[status];
  return key ? t(key) : status;
};

export const assetStatusTone = (status: string): 'good' | 'warn' | 'bad' | 'neutral' => {
  if (status === 'active') return 'good';
  if (status === 'candidate') return 'warn';
  if (status === 'rejected' || status === 'expired') return 'bad';
  return 'neutral';
};

export const LAYER_ORDER = ['L0', 'L1', 'L2', 'L3', 'L4'] as const;

const LAYER_KEYS: Record<string, string> = {
  L0: 'aodink:layer.L0',
  L1: 'aodink:layer.L1',
  L2: 'aodink:layer.L2',
  L3: 'aodink:layer.L3',
  L4: 'aodink:layer.L4',
};

export const layerLabel = (key: string, t: TFn): string => {
  const catalogKey = LAYER_KEYS[key];
  return catalogKey ? t(catalogKey) : key;
};

export const layerStatusLabel = (status: string | undefined, passed: boolean | undefined, t: TFn): string => {
  if (status === 'pass' || (status === undefined && passed)) return t('aodink:layerStatus.pass');
  if (status === 'insufficient') return t('aodink:layerStatus.insufficient');
  if (status === 'fail' || passed === false) return t('aodink:layerStatus.fail');
  return t('aodink:layerStatus.idle');
};

export const layerStatusTone = (status: string | undefined, passed?: boolean): 'good' | 'bad' | 'warn' | 'neutral' => {
  if (status === 'pass' || (status === undefined && passed)) return 'good';
  if (status === 'insufficient') return 'warn';
  if (status === 'fail' || passed === false) return 'bad';
  return 'neutral';
};

const SEVERITY_KEYS: Record<string, string> = {
  info: 'aodink:severity.info',
  low: 'aodink:severity.low',
  medium: 'aodink:severity.medium',
  high: 'aodink:severity.high',
  critical: 'aodink:severity.critical',
};

export const severityLabel = (severity: string, t: TFn): string => {
  const key = SEVERITY_KEYS[severity.toLowerCase()];
  return key ? t(key) : severity;
};

export const severityTone = (severity: string): 'good' | 'warn' | 'bad' | 'neutral' => {
  const s = severity.toLowerCase();
  if (s === 'critical' || s === 'high') return 'bad';
  if (s === 'medium') return 'warn';
  if (s === 'info' || s === 'low') return 'neutral';
  return 'neutral';
};

const FINDING_KIND_KEYS: Record<string, string> = {
  position_mismatch: 'aodink:findingKind.position_mismatch',
  cash_mismatch: 'aodink:findingKind.cash_mismatch',
  order_mismatch: 'aodink:findingKind.order_mismatch',
  missing_snapshot: 'aodink:findingKind.missing_snapshot',
  asset_mismatch: 'aodink:findingKind.asset_mismatch',
};

export const findingKindLabel = (kind: string, t: TFn): string => {
  const key = FINDING_KIND_KEYS[kind];
  return key ? t(key) : kind;
};

export const formatMoney = (value: number | null | undefined, currency?: string | null): string => {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const amount = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
  return currency ? `${currency} ${amount}` : amount;
};

export const formatNumber = (value: number | null | undefined, digits = 2): string => {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return new Intl.NumberFormat('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
};

export const formatPct = (value: number | null | undefined): string => {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return `${(value * 100).toFixed(2)}%`;
};

export const formatDateTime = (iso: string | null | undefined): string => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', { hour12: false });
};
