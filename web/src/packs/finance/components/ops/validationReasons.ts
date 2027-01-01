/**
 * Failure reasons for the five-layer validation, in plain business Chinese,
 * with measured value vs threshold drawn from the layer's structured `gaps`.
 * The server's English formula stays available in a folded detail.
 */
import type { TFunction } from 'i18next';
import type { ValidationLayer } from '../../hooks/financeOpsApi';

type Gap = { actual?: unknown; threshold?: unknown };

const THRESHOLD_KEYS: Record<string, string> = {
  'paper record': 'paperRecord',
  'list of trial return series': 'trialSeries',
  'equal lengths': 'equalLengths',
  'valid strategy series': 'validStrategySeries',
  'unique symbols': 'uniqueSymbols',
  'source_time<=decision_time': 'sourceBeforeDecision',
  'ISO8601/date': 'isoDate',
};

function fmtThreshold(value: unknown, t: TFunction): string {
  if (typeof value === 'boolean') return value ? t('financeOps:gaps.threshold.true') : t('financeOps:gaps.threshold.false');
  if (typeof value === 'string' && THRESHOLD_KEYS[value]) return t(`financeOps:gaps.threshold.${THRESHOLD_KEYS[value]}`);
  return fmt(value);
}

function fmt(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(6)));
  if (typeof value === 'string' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

const KIND_KEYS: Record<string, string> = {
  timestamps_missing: 'timestampsMissing',
  timestamp_unparseable: 'timestampUnparseable',
  look_ahead_time: 'lookAhead',
  adjusted_prices: 'adjustedPrices',
  calendar_consistent: 'calendarConsistent',
  future_fields: 'futureFields',
  trades_missing: 'tradesMissing',
  missing_fees: 'missingFees',
  invalid_capital: 'invalidCapital',
  min_risk_groups: 'minRiskGroups',
  daily_insufficient: 'dailyInsufficient',
  bootstrap_ci_lower: 'bootstrapCiLower',
  max_drawdown: 'maxDrawdown',
  benchmark_missing: 'benchmarkMissing',
  worst_tail_mean: 'worstTailMean',
  trials_missing: 'trialsMissing',
  trials_count: 'trialsCount',
  trials_length_mismatch: 'trialsLengthMismatch',
  min_periods: 'minPeriods',
  pbo: 'pbo',
  dsr_invalid: 'dsrInvalid',
  dsr: 'dsr',
  missing_depth: 'missingDepth',
  fx_missing: 'fxMissing',
  after_cost_not_positive: 'afterCostNotPositive',
  after_cost_return_not_positive: 'afterCostReturnNotPositive',
  paper_missing: 'paperMissing',
  max_parallel_positions: 'maxParallelPositions',
  total_new_risk: 'totalNewRisk',
  one_per_symbol: 'onePerSymbol',
  min_closed_trades: 'minClosedTrades',
  rolling_oos_length: 'rollingOosLength',
  rolling_oos_not_positive: 'rollingOosNotPositive',
};

const PREFIX_KEYS: Record<string, string> = {
  new_risk_missing: 'newRiskMissing',
  market_positions: 'marketPositions',
  new_risk_per_position: 'newRiskPerPosition',
  participation: 'participation',
  fill_tiers: 'fillTiers',
};

function gapLabel(_layer: string, key: string, t: TFunction): string {
  const cut = key.indexOf(':');
  const kind = cut >= 0 ? key.slice(0, cut) : key;
  const param = cut >= 0 ? key.slice(cut + 1) : '';
  if (KIND_KEYS[kind]) {
    return t(`financeOps:gaps.${KIND_KEYS[kind]}`);
  }
  if (PREFIX_KEYS[kind]) {
    return t(`financeOps:gaps.${PREFIX_KEYS[kind]}`, { value: param });
  }
  return t('financeOps:gaps.unknown', { key });
}

/** One Chinese gap line: plain cause + measured vs threshold. */
export function describeGap(layer: string, key: string, gap: Gap | undefined, t: TFunction): string {
  const label = gapLabel(layer, key, t);
  const hasMeasure = gap && (gap.actual !== undefined || gap.threshold !== undefined);
  if (!hasMeasure) return label;
  return t('financeOps:gaps.withMeasure', { label, actual: fmt(gap?.actual), threshold: fmtThreshold(gap?.threshold, t) });
}

export function describeLayerGaps(layer: string, value: ValidationLayer | undefined, t: TFunction): string[] {
  const gaps = value?.gaps ?? {};
  const entries = Object.entries(gaps);
  if (entries.length) return entries.map(([key, gap]) => describeGap(layer, key, gap as Gap, t));
  const reasons = value?.reasons ?? [];
  return reasons.length ? [t('financeOps:gaps.seeRaw')] : [];
}

/** Chinese reason lines for every layer, prefixed with the layer's short name. */
export function describeRunGaps(
  layers: Record<string, ValidationLayer | undefined>,
  order: readonly string[],
  t: TFunction,
): string[] {
  return order.flatMap((name) => describeLayerGaps(name, layers[name], t).map((line) => `${name}：${line}`));
}
