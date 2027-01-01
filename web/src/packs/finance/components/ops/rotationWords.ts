/** Plain-language rotation action reasons, keeping the raw server sentence as fallback. */
import type { TFunction } from 'i18next';

export function describeRotationReason(reason: string | null | undefined, t: TFunction): string {
  const raw = (reason ?? '').trim();
  if (!raw) return '—';
  let m: RegExpExecArray | null;
  if ((m = /^held; rank (\d+) <= exit_rank (\d+)$/.exec(raw))) {
    return t('financeOps:rotationReason.heldWithinExit', { rank: m[1], exit: m[2] });
  }
  if ((m = /^held; rank (\d+) > exit_rank (\d+)$/.exec(raw))) {
    return t('financeOps:rotationReason.heldPastExit', { rank: m[1], exit: m[2] });
  }
  if ((m = /^held; rank (\d+) beyond max_positions (\d+)$/.exec(raw))) {
    return t('financeOps:rotationReason.heldBeyondMax', { rank: m[1], max: m[2] });
  }
  if ((m = /^rank (\d+) <= enter_rank (\d+) and score ([\d.]+) >= min_score ([\d.]+)$/.exec(raw))) {
    return t('financeOps:rotationReason.enter', { rank: m[1], enter: m[2], score: m[3], min: m[4] });
  }
  if ((m = /^not held; rank (\d+) > enter_rank (\d+)$/.exec(raw))) {
    return t('financeOps:rotationReason.watchRank', { rank: m[1], enter: m[2] });
  }
  if ((m = /^not held; score ([\d.]+) < min_score ([\d.]+)$/.exec(raw))) {
    return t('financeOps:rotationReason.watchScore', { score: m[1], min: m[2] });
  }
  if ((m = /^not held; no free slot \(max_positions (\d+)\)$/.exec(raw))) {
    return t('financeOps:rotationReason.watchSlots', { max: m[1] });
  }
  if ((m = /^held; data gap: (.+)$/.exec(raw))) {
    return t('financeOps:rotationReason.heldGap', { detail: m[1] });
  }
  if ((m = /^held; dropped out of ranking: (.+)$/.exec(raw))) {
    return t('financeOps:rotationReason.heldDropped', { detail: m[1] });
  }
  if ((m = /^skip: (.+)$/.exec(raw))) {
    return t('financeOps:rotationReason.skipped', { detail: m[1] });
  }
  return raw;
}
