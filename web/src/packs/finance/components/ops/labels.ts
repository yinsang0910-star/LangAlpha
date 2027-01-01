/**
 * Static vocabulary tables for finance-ops statuses. Written out (not built
 * from the value) so the locale sweep sees every key and a new state is a
 * compile-time omission rather than a raw key on screen.
 */
import type { TFunction } from 'i18next';

export const AUTOPILOT_STATE_KEYS: Record<string, string> = {
  proposed: 'financeOps:labels.state.proposed',
  awaiting_approval: 'financeOps:labels.state.awaiting_approval',
  approved: 'financeOps:labels.state.approved',
  submitted: 'financeOps:labels.state.submitted',
  deduped: 'financeOps:labels.state.deduped',
  outcome_unknown: 'financeOps:labels.state.outcome_unknown',
  cancelling: 'financeOps:labels.state.cancelling',
  failed: 'financeOps:labels.state.failed',
  rejected: 'financeOps:labels.state.rejected',
  denied: 'financeOps:labels.state.denied',
  filled: 'financeOps:labels.state.filled',
  cancelled: 'financeOps:labels.state.cancelled',
  dry_run: 'financeOps:labels.state.dry_run',
};

export const TRIGGER_KEYS: Record<string, string> = {
  cli: 'financeOps:labels.trigger.cli',
  scheduled: 'financeOps:labels.trigger.scheduled',
  manual: 'financeOps:labels.trigger.manual',
  api: 'financeOps:labels.trigger.api',
  autopilot: 'financeOps:labels.trigger.autopilot',
};

export const ENV_KEYS: Record<string, string> = {
  SIMULATE: 'financeOps:labels.env.simulate',
  REAL: 'financeOps:labels.env.real',
};

export const ORDER_TYPE_KEYS: Record<string, string> = {
  NORMAL: 'financeOps:labels.orderType.normal',
  LIMIT: 'financeOps:labels.orderType.limit',
  MARKET: 'financeOps:labels.orderType.market',
  STOP: 'financeOps:labels.orderType.stop',
  STOP_LIMIT: 'financeOps:labels.orderType.stopLimit',
};

export const RUN_STATUS_KEYS: Record<string, string> = {
  done: 'financeOps:labels.runStatus.done',
  completed: 'financeOps:labels.runStatus.done',
  failed: 'financeOps:labels.runStatus.failed',
  running: 'financeOps:labels.runStatus.running',
  pending: 'financeOps:labels.runStatus.pending',
};

export const RISK_STATUS_KEYS: Record<string, string> = {
  active: 'financeOps:labels.riskStatus.active',
  unconfigured: 'financeOps:labels.riskStatus.unconfigured',
  invalid: 'financeOps:labels.riskStatus.invalid',
};

export const TRIAL_TEMPLATE_KEYS: Record<string, string> = {
  trend: 'financeOps:labels.template.trend',
  breakout: 'financeOps:labels.template.breakout',
  autopilot: 'financeOps:labels.template.autopilot',
};

export const TRIAL_STATE_KEYS: Record<string, string> = {
  draft: 'financeOps:labels.trialState.draft',
  backtesting: 'financeOps:labels.trialState.backtesting',
  completed: 'financeOps:labels.trialState.completed',
  failed: 'financeOps:labels.trialState.failed',
  running: 'financeOps:labels.trialState.running',
};

export const VERDICT_KEYS: Record<string, string> = {
  allow: 'financeOps:labels.verdict.allow',
  require_approval: 'financeOps:labels.verdict.requireApproval',
  deny: 'financeOps:labels.verdict.deny',
  notify: 'financeOps:labels.verdict.notify',
};

export const ASSET_KIND_KEYS: Record<string, string> = {
  policy: 'financeOps:labels.assetKind.policy',
  constraint: 'financeOps:labels.assetKind.constraint',
  parameter_threshold: 'financeOps:labels.assetKind.parameterThreshold',
  parameter: 'financeOps:labels.assetKind.parameter',
  framework_rule: 'financeOps:labels.assetKind.frameworkRule',
  framework: 'financeOps:labels.assetKind.framework',
  principle: 'financeOps:labels.assetKind.principle',
  strategy_version: 'financeOps:labels.assetKind.strategyVersion',
  hypothesis: 'financeOps:labels.assetKind.hypothesis',
  review: 'financeOps:labels.assetKind.review',
  review_case: 'financeOps:labels.assetKind.reviewCase',
  private_note: 'financeOps:labels.assetKind.privateNote',
  note: 'financeOps:labels.assetKind.note',
};

export const VERSION_STATUS_KEYS: Record<string, string> = {
  candidate: 'financeOps:labels.versionStatus.candidate',
  active: 'financeOps:labels.versionStatus.active',
  approved: 'financeOps:labels.versionStatus.approved',
  superseded: 'financeOps:labels.versionStatus.superseded',
  rejected: 'financeOps:labels.versionStatus.rejected',
  expired: 'financeOps:labels.versionStatus.expired',
};

export const ASSET_EVENT_KEYS: Record<string, string> = {
  proposed: 'financeOps:labels.assetEvent.proposed',
  approved: 'financeOps:labels.assetEvent.approved',
  rejected: 'financeOps:labels.assetEvent.rejected',
  rolled_back: 'financeOps:labels.assetEvent.rolledBack',
};

export const ACTOR_KEYS: Record<string, string> = {
  owner: 'financeOps:labels.actor.owner',
  agent: 'financeOps:labels.actor.agent',
  system: 'financeOps:labels.actor.system',
};

export const SCOPE_KEYS: Record<string, string> = {
  'risk:limits': 'financeOps:labels.scope.risk',
  'ledger:recon': 'financeOps:labels.scope.ledger',
  'rotation:config': 'financeOps:labels.scope.rotation',
  'allocation:config': 'financeOps:labels.scope.allocation',
  'validation:gates': 'financeOps:labels.scope.validation',
  'autopilot:config': 'financeOps:labels.scope.autopilot',
};

export const SCOPE_VALUE_LABELS: Record<string, Record<string, string>> = {
  action: { 'order.place': 'place', 'order.cancel': 'cancel', 'order.replace': 'replace' },
  tool: { place_order: 'place' },
  subject: { owner: 'owner' },
  trd_env: { SIMULATE: 'simulate', REAL: 'real' },
  source: { aodink: 'aodink' },
  source_table: {
    living_seeds: 'livingSeeds',
    active_seeds: 'activeSeeds',
    review_judgment_learning: 'reviewJudgmentLearning',
    research_judgments: 'researchJudgments',
  },
};

const SCOPE_FIELD_KEYS: Record<string, string> = {
  source: 'financeOps:labels.scopeField.source',
  source_table: 'financeOps:labels.scopeField.sourceTable',
  action: 'financeOps:labels.scopeField.action',
  tool: 'financeOps:labels.scopeField.tool',
  subject: 'financeOps:labels.scopeField.subject',
  trd_env: 'financeOps:labels.scopeField.trdEnv',
  market: 'financeOps:labels.scopeField.marketTitle',
  account: 'financeOps:labels.scopeField.accountTitle',
  symbol: 'financeOps:labels.scopeField.symbolTitle',
};

export const ACTION_KEYS: Record<string, string> = {
  enter: 'financeOps:labels.action.enter',
  hold: 'financeOps:labels.action.hold',
  exit: 'financeOps:labels.action.exit',
  skip: 'financeOps:labels.action.skip',
  watch: 'financeOps:labels.action.watch',
};

export const POSITION_STATUS_KEYS: Record<string, string> = {
  open: 'financeOps:labels.positionStatus.open',
  closed: 'financeOps:labels.positionStatus.closed',
};

export const SYNC_STATUS_KEYS: Record<string, string> = {
  succeeded: 'financeOps:labels.syncStatus.succeeded',
  partial: 'financeOps:labels.syncStatus.partial',
  failed: 'financeOps:labels.syncStatus.failed',
  running: 'financeOps:labels.syncStatus.running',
};

export const FACTOR_KEYS: Record<string, string> = {
  momentum: 'financeOps:labels.factor.momentum',
  trend: 'financeOps:labels.factor.trend',
  volatility: 'financeOps:labels.factor.volatility',
  volume_ratio: 'financeOps:labels.factor.volumeRatio',
};

export const SIDE_KEYS: Record<string, string> = {
  BUY: 'financeOps:labels.side.buy',
  SELL: 'financeOps:labels.side.sell',
  LONG: 'financeOps:labels.side.long',
  SHORT: 'financeOps:labels.side.short',
};

export const LAYER_STATUS_KEYS: Record<string, string> = {
  pass: 'financeOps:labels.layer.pass',
  fail: 'financeOps:labels.layer.fail',
  insufficient: 'financeOps:labels.layer.insufficient',
  measurement_only: 'financeOps:labels.layer.measurement_only',
  missing: 'financeOps:labels.layer.missing',
};

export const PAPER_STATE_KEYS: Record<string, string> = {
  running: 'financeOps:labels.paperState.running',
  stopped: 'financeOps:labels.paperState.stopped',
  completed: 'financeOps:labels.paperState.completed',
};

export const FEE_SOURCE_KEYS: Record<string, string> = {
  actual: 'financeOps:labels.feeSource.actual',
  estimated: 'financeOps:labels.feeSource.estimated',
  paper: 'financeOps:labels.feeSource.paper',
  unavailable: 'financeOps:labels.feeSource.unavailable',
};

export const ACCOUNT_TAG_KEYS: Record<string, string> = {
  STOCK_AND_OPTION: 'financeOps:labels.accountTag.stockAndOption',
  STOCK: 'financeOps:labels.accountTag.stock',
  OPTION: 'financeOps:labels.accountTag.option',
  HKFUND: 'financeOps:labels.accountTag.hkFund',
  USFUND: 'financeOps:labels.accountTag.usFund',
};

export const LEDGER_ORDER_STATUS_KEYS: Record<string, string> = {
  SUBMITTED: 'financeOps:labels.orderStatus.submitted',
  FILLED: 'financeOps:labels.orderStatus.filled',
  FILLED_PART: 'financeOps:labels.orderStatus.filledPart',
  CANCELLED_ALL: 'financeOps:labels.orderStatus.cancelledAll',
  CANCELLED_PART: 'financeOps:labels.orderStatus.cancelledPart',
  FAILED: 'financeOps:labels.orderStatus.failed',
  DELETED: 'financeOps:labels.orderStatus.deleted',
  DISABLED: 'financeOps:labels.orderStatus.disabled',
  SUBMITTING: 'financeOps:labels.orderStatus.submitting',
  WAITING_SUBMIT: 'financeOps:labels.orderStatus.waitingSubmit',
};

export const FINDING_KIND_KEYS: Record<string, string> = {
  cross_currency_positions: 'financeOps:labels.findingKind.crossCurrencyPositions',
  snapshot_market_val_mismatch: 'financeOps:labels.findingKind.snapshotMarketVal',
  snapshot_total_assets_mismatch: 'financeOps:labels.findingKind.snapshotTotalAssets',
  cash_swing: 'financeOps:labels.findingKind.cashSwing',
  order_qty_delta: 'financeOps:labels.findingKind.orderQtyDelta',
};

export const SEVERITY_KEYS: Record<string, string> = {
  info: 'financeOps:labels.severity.info',
  warn: 'financeOps:labels.severity.warn',
  warning: 'financeOps:labels.severity.warn',
  error: 'financeOps:labels.severity.error',
  critical: 'financeOps:labels.severity.critical',
  high: 'financeOps:labels.severity.critical',
  medium: 'financeOps:labels.severity.warn',
  low: 'financeOps:labels.severity.info',
};

export const COMPARE_BASIS_KEYS: Record<string, string> = {
  net: 'financeOps:labels.compareBasis.net',
  gross: 'financeOps:labels.compareBasis.gross',
};

export function labelOf(table: Record<string, string>, value: string | null | undefined, t: TFunction): string {
  if (!value) return '—';
  const key = table[value];
  return key ? t(key) : value;
}

/** SIMULATE is the only environment the ops panels may act on. */
export function isSimulate(env: string | null | undefined): boolean {
  return env === 'SIMULATE';
}

export function envModeLabel(env: string | null | undefined, t: TFunction): string {
  if (env === 'SIMULATE') return t('financeOps:labels.env.simulateSchedulable');
  if (env === 'REAL') return t('financeOps:labels.env.real');
  return env || '—';
}

export function isTechnicalScopeValue(value: unknown): boolean {
  if (typeof value !== 'string') return false;
  return /^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(value) || /^\d{8,}$/.test(value);
}

/** Human scope chips: known scopes get their Chinese business name; raw technical
 * ids stay in the folded JSON instead of the main row. */
export function scopeLabels(scope: Record<string, unknown> | null | undefined, t: TFunction): string[] {
  const entries = Object.entries(scope ?? {});
  if (!entries.length) return [];
  const out: string[] = [];
  for (const [key, value] of entries) {
    const text = typeof value === 'string' ? value : '';
    const compound = text ? `${key}:${text}` : key;
    const known = SCOPE_KEYS[compound];
    if (known) {
      out.push(t(known));
      continue;
    }
    if (isTechnicalScopeValue(value)) continue;
    const valueLabel = SCOPE_VALUE_LABELS[key]?.[text];
    if (valueLabel) {
      out.push(t(`financeOps:labels.scopeValue.${key}.${valueLabel}`));
      continue;
    }
    const field = SCOPE_FIELD_KEYS[key] ? t(SCOPE_FIELD_KEYS[key]) : key;
    out.push(t('financeOps:labels.scopeField.other', { field, value: text || '—' }));
  }
  return out;
}
