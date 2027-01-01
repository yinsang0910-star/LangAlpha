/** Plain-language versions of the risk overlay notes, raw note kept folded in details. */
import type { TFunction } from 'i18next';

export function describeRiskNote(note: string, t: TFunction): string {
  const raw = (note ?? '').trim();
  if (!raw) return '';
  if (raw === 'risk: unconfigured') return t('financeOps:autopilot.riskNote.unconfigured');
  let m: RegExpExecArray | null;
  if ((m = /^risk: (\S+): no snapshot last_price, stop_loss\/take_profit skipped$/.exec(raw))) {
    return t('financeOps:autopilot.riskNote.noSnapshotPrice', { symbol: m[1] });
  }
  if ((m = /^risk: (\S+): no cost_price, stop_loss\/take_profit skipped$/.exec(raw))) {
    return t('financeOps:autopilot.riskNote.noCostPrice', { symbol: m[1] });
  }
  if ((m = /^risk: (\S+): no opened_at, max_holding_days skipped$/.exec(raw))) {
    return t('financeOps:autopilot.riskNote.noOpenedAt', { symbol: m[1] });
  }
  if (raw === 'risk: no equity data, daily_drawdown/max_drawdown skipped') {
    return t('financeOps:autopilot.riskNote.noEquity');
  }
  if ((m = /^risk: no day-open equity for (.+), daily_drawdown skipped$/.exec(raw))) {
    return t('financeOps:autopilot.riskNote.noDayOpenEquity', { date: m[1] });
  }
  if (raw === 'risk: max_drawdown_halt_all has no threshold, set daily_drawdown_pct or max_drawdown_pct') {
    return t('financeOps:autopilot.riskNote.haltNoThreshold');
  }
  if (raw.startsWith('risk: invalid config skipped:')) {
    return t('financeOps:autopilot.riskNote.invalidConfig');
  }
  return t('financeOps:autopilot.riskNote.other');
}
