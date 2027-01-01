/**
 * Readable asset titles and labels for the rules library. Long machine-written
 * hypothesis titles collapse to "symbol · core conclusion" in lists while the
 * full text stays one fold away.
 */
const SYMBOL = /\b((?:HK|US|SH|SZ|SG|JP)\.[A-Z0-9]{1,10})\b/;

export interface AssetSummary {
  /** Short business title, symbol + core conclusion when one can be read. */
  short: string;
  /** The stored title, unchanged. */
  full: string;
}

export function summarizeAssetTitle(title: string): AssetSummary {
  const full = (title ?? '').trim();
  if (!full) return { short: '', full: '' };
  const symbol = SYMBOL.exec(full)?.[1] ?? null;
  const move = /((?:单日)?[涨跌]幅[约\s]*[\d.]+%)/.exec(full)?.[1] ?? null;
  const trigger = /((?:触发|超过)\s*[\d.]+%\s*(?:异动)?阈值)/.exec(full)?.[1] ?? null;
  if (symbol && (move || trigger)) {
    const conclusion = [move, trigger].filter(Boolean).join('，');
    return { short: `${symbol} · ${conclusion}`, full };
  }
  // A readable first clause already does the job; a machine dump gets cut.
  if (full.length <= 34) return { short: full, full };
  const head = full.split(/[。；;]/)[0].trim();
  const clause = head.split(/[，,]/)[0].trim();
  const candidate = symbol ? `${symbol} · ${clause.replace(symbol, '').replace(/^[:\s：·]+/, '')}` : clause;
  const short = candidate.length > 40 ? `${candidate.slice(0, 38)}…` : candidate;
  return { short: short || `${full.slice(0, 34)}…`, full };
}

/** An autopilot config asset that points at a live account is read-only: it can
 * neither be proposed, approved nor enabled from the rules library. */
export function isReadOnlyAutopilotConfig(scope: unknown, structured: unknown): boolean {
  const sc = scope && typeof scope === 'object' ? (scope as Record<string, unknown>) : {};
  if (sc.autopilot !== 'config') return false;
  const st = structured && typeof structured === 'object' ? (structured as Record<string, unknown>) : {};
  return st.trd_env !== 'SIMULATE';
}
