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
};

export const ACTION_KEYS: Record<string, string> = {
  enter: 'financeOps:labels.action.enter',
  hold: 'financeOps:labels.action.hold',
  exit: 'financeOps:labels.action.exit',
  skip: 'financeOps:labels.action.skip',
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
};

export function labelOf(table: Record<string, string>, value: string | null | undefined, t: TFunction): string {
  if (!value) return '—';
  const key = table[value];
  return key ? t(key) : value;
}
