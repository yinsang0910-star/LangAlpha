/**
 * Native rotation & allocation panel: rotation runs with their ranked universe,
 * a form to run a rotation or compare rebalance vs hold, and allocation config
 * plus the per-strategy budget planner. All data comes from `/api/v1/rotation`
 * and `/api/v1/allocation`; forms send exactly what the owner enters.
 */
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  compareRotation,
  errorMessage,
  isConfigMissing,
  planAllocation,
  runRotation,
  type AllocationPlan,
  type RotationCompareResult,
  type RotationItem,
  type RotationRun,
} from '../../hooks/financeOpsApi';
import {
  opsKeys,
  useAllocationConfig,
  useRotationRun,
  useRotationRuns,
} from '../../hooks/useFinanceOps';
import { ACTION_KEYS, COMPARE_BASIS_KEYS, FACTOR_KEYS, FEE_SOURCE_KEYS, RUN_STATUS_KEYS, TRIGGER_KEYS, labelOf } from './labels';
import { describeRotationReason } from './rotationWords';
import {
  OpsBadge,
  OpsButton,
  OpsCallout,
  OpsCard,
  OpsDetails,
  OpsEmpty,
  OpsError,
  OpsField,
  OpsInput,
  OpsJson,
  OpsLoading,
  OpsMetric,
  OpsTextarea,
  useOpsFormatters,
  type BadgeTone,
} from './OpsParts';

const ALLOCATION_RULES_LINK = `/rules?scope=${encodeURIComponent(JSON.stringify({ allocation: 'config' }))}`;
const ROTATION_RULES_LINK = `/rules?scope=${encodeURIComponent(JSON.stringify({ rotation: 'config' }))}`;

function actionTone(action: string): BadgeTone {
  if (action === 'enter') return 'success';
  if (action === 'exit') return 'danger';
  if (action === 'hold') return 'info';
  return 'neutral';
}

function splitList(value: string): string[] {
  return value.split(/[\s,，]+/).map((s) => s.trim()).filter(Boolean);
}

function parseJsonObject(text: string, label: string, t: (key: string, opts?: Record<string, unknown>) => string): Record<string, unknown> {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(t('financeOps:common.invalidJson', { field: label }));
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(t('financeOps:common.expectObject', { field: label }));
  }
  return parsed as Record<string, unknown>;
}

function parseJsonArray(text: string, label: string, t: (key: string, opts?: Record<string, unknown>) => string): Array<Record<string, unknown>> {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(t('financeOps:common.invalidJson', { field: label }));
  }
  if (!Array.isArray(parsed)) throw new Error(t('financeOps:common.expectArray', { field: label }));
  return parsed as Array<Record<string, unknown>>;
}

function parseJsonObjectOfObjects(
  text: string,
  label: string,
  t: (key: string, opts?: Record<string, unknown>) => string,
): Record<string, Array<Record<string, unknown>>> {
  const obj = parseJsonObject(text, label, t);
  for (const [key, value] of Object.entries(obj)) {
    if (!Array.isArray(value)) throw new Error(t('financeOps:common.expectObject', { field: `${label}.${key}` }));
  }
  return obj as Record<string, Array<Record<string, unknown>>>;
}

function optionalNumber(raw: string): number | undefined {
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : NaN;
}

function RotationRunsCard({
  selectedId,
  onSelect,
}: {
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const runsQ = useRotationRuns();
  const runs = runsQ.data ?? [];
  const activeId = selectedId ?? runs[0]?.id ?? null;
  const detailQ = useRotationRun(activeId);
  const detail = detailQ.data;

  return (
    <OpsCard
      title={t('financeOps:rotation.runsTitle')}
      subtitle={t('financeOps:rotation.runsSub')}
      actions={<OpsBadge>{runs.length}</OpsBadge>}
    >
      {runsQ.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : runsQ.error ? (
        <OpsError message={errorMessage(runsQ.error)} onRetry={() => void runsQ.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !runs.length ? (
        <OpsEmpty>{t('financeOps:rotation.runsEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-stack">
          <div className="ops-list is-scroll" style={{ maxHeight: 240 }}>
            {runs.map((run: RotationRun) => (
              <button
                key={run.id}
                type="button"
                className={`ops-item is-clickable${run.id === activeId ? ' is-active' : ''}`}
                aria-current={run.id === activeId}
                onClick={() => onSelect(run.id)}
              >
                <div className="ops-row is-between">
                  <div className="ops-row">
                    <OpsBadge tone={run.status === 'completed' || run.status === 'done' ? 'success' : run.status === 'failed' ? 'danger' : 'neutral'}>
                      {labelOf(RUN_STATUS_KEYS, run.status, t)}
                    </OpsBadge>
                    <OpsBadge>{labelOf(TRIGGER_KEYS, run.trigger, t)}</OpsBadge>
                    <span className="ops-chip">{t('financeOps:rotation.universe')} {run.universe_count}</span>
                    <span className="ops-chip">{t('financeOps:rotation.ranked')} {run.ranked_count}</span>
                  </div>
                  <span className="ops-small ops-muted">{dt(run.created_at)}</span>
                </div>
              </button>
            ))}
          </div>
          {detailQ.isLoading ? (
            <OpsLoading label={t('financeOps:common.loading')} />
          ) : detailQ.error ? (
            <OpsError message={errorMessage(detailQ.error)} onRetry={() => void detailQ.refetch()} retryLabel={t('financeOps:common.retry')} />
          ) : detail ? (
            <div className="ops-stack">
              <hr className="ops-divider" />
              <div className="ops-row is-between">
                <div className="ops-row">
                  <span className="ops-card-title">{t('financeOps:rotation.detailTitle')}</span>
                </div>
                <div className="ops-row">
                  <OpsBadge>{labelOf(TRIGGER_KEYS, detail.trigger, t)}</OpsBadge>
                  <OpsBadge tone={detail.status === 'completed' || detail.status === 'done' ? 'success' : detail.status === 'failed' ? 'danger' : 'neutral'}>
                    {labelOf(RUN_STATUS_KEYS, detail.status, t)}
                  </OpsBadge>
                </div>
              </div>
              {detail.error ? <OpsCallout tone="danger">{detail.error}</OpsCallout> : null}
              {detail.items.length === 0 ? (
                <OpsEmpty>{t('financeOps:rotation.itemsEmpty')}</OpsEmpty>
              ) : (
                <div className="ops-table-wrap">
                  <table className="ops-table is-stack">
                    <thead>
                      <tr>
                        <th className="is-num">{t('financeOps:rotation.rank')}</th>
                        <th>{t('financeOps:rotation.code')}</th>
                        <th className="is-num">{t('financeOps:rotation.score')}</th>
                        <th>{t('financeOps:rotation.action')}</th>
                        <th>{t('financeOps:rotation.reasonTitle')}</th>
                        <th>{t('financeOps:rotation.factors')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.items.map((item: RotationItem, index) => (
                        <tr key={`${item.code}-${item.id ?? index}`}>
                          <td className="is-num" data-label={t('financeOps:rotation.rank')}>{item.rank ?? '—'}</td>
                          <td data-label={t('financeOps:rotation.code')}><span className="ops-mono">{item.code}</span></td>
                          <td className="is-num" data-label={t('financeOps:rotation.score')}>{item.score === null || item.score === undefined ? '—' : item.score.toFixed(4)}</td>
                          <td data-label={t('financeOps:rotation.action')}><OpsBadge tone={actionTone(item.action)}>{labelOf(ACTION_KEYS, item.action, t)}</OpsBadge></td>
                          <td className="ops-small" data-label={t('financeOps:rotation.reasonTitle')}>{describeRotationReason(item.reason, t)}</td>
                          <td data-label={t('financeOps:rotation.factors')}>
                            <div className="ops-chips">
                              {Object.entries(item.factors ?? {}).map(([k, v]) => {
                                const raw = typeof v === 'number' ? v : v && typeof v === 'object' ? (v as Record<string, unknown>).contribution ?? (v as Record<string, unknown>).percentile : v;
                                const shown = typeof raw === 'number' ? raw.toFixed(4) : typeof raw === 'undefined' || raw === null ? '—' : String(raw);
                                return (
                                  <span key={k} className="ops-chip">
                                    {labelOf(FACTOR_KEYS, k, t)}: {shown}
                                  </span>
                                );
                              })}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              <OpsDetails summary={t('financeOps:common.rawConfig')}>
                <OpsJson value={{ id: detail.id, config: detail.config ?? {} }} maxHeight={220} />
              </OpsDetails>
            </div>
          ) : null}
        </div>
      )}
    </OpsCard>
  );
}

function RunRotationForm({ onRan }: { onRan: (id: string) => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [asOf, setAsOf] = useState('');
  const [currentSymbols, setCurrentSymbols] = useState('');
  const [snapshotsText, setSnapshotsText] = useState('');
  const [barsText, setBarsText] = useState('');
  const [symbolsText, setSymbolsText] = useState('');
  const [closedOnly, setClosedOnly] = useState(true);
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: runRotation,
    onSuccess: (detail) => {
      void qc.invalidateQueries({ queryKey: opsKeys.rotation() });
      onRan(detail.id);
      setOpen(false);
    },
  });

  const submit = () => {
    setFormError(null);
    try {
      const snapshots = parseJsonArray(snapshotsText, t('financeOps:rotation.snapshots'), t);
      const bars = parseJsonObjectOfObjects(barsText, t('financeOps:rotation.bars'), t);
      const current = splitList(currentSymbols);
      const symbols = splitList(symbolsText);
      const iso = asOf ? new Date(asOf).toISOString() : new Date().toISOString();
      if (Number.isNaN(new Date(iso).getTime())) throw new Error(t('financeOps:common.invalidDate'));
      mutation.mutate({
        current_symbols: current,
        as_of: iso,
        snapshots,
        bars_by_code: bars,
        ...(symbols.length ? { symbols } : {}),
        closed_bars_only: closedOnly,
      });
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  return (
    <OpsCard
      title={t('financeOps:rotation.runTitle')}
      subtitle={t('financeOps:rotation.runSub')}
      actions={
        <OpsButton size="sm" variant="secondary" onClick={() => setOpen((v) => !v)}>
          {open ? t('financeOps:common.collapse') : t('financeOps:rotation.runOpen')}
        </OpsButton>
      }
    >
      {!open ? (
        <p className="ops-small ops-muted" style={{ margin: 0 }}>{t('financeOps:rotation.runHint')}</p>
      ) : (
        <div className="ops-stack">
          <div className="ops-form-grid">
            <OpsField label={t('financeOps:rotation.asOf')} hint={t('financeOps:rotation.asOfHint')}>
              <OpsInput type="datetime-local" value={asOf} onChange={(e) => setAsOf(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:rotation.currentSymbols')} hint={t('financeOps:common.commaHint')}>
              <OpsInput value={currentSymbols} onChange={(e) => setCurrentSymbols(e.target.value)} placeholder="HK.00700, US.AAPL" />
            </OpsField>
            <OpsField label={t('financeOps:rotation.symbols')} hint={t('financeOps:rotation.symbolsHint')}>
              <OpsInput value={symbolsText} onChange={(e) => setSymbolsText(e.target.value)} placeholder="HK.00700, US.AAPL" />
            </OpsField>
            <OpsField label={t('financeOps:rotation.snapshots')} wide hint={t('financeOps:rotation.snapshotsHint')}>
              <OpsTextarea
                value={snapshotsText}
                onChange={(e) => setSnapshotsText(e.target.value)}
                placeholder='[{"code":"US.AAPL","last_price":200,"turnover":1000000}]'
              />
            </OpsField>
            <OpsField label={t('financeOps:rotation.bars')} wide hint={t('financeOps:rotation.barsHint')}>
              <OpsTextarea
                value={barsText}
                onChange={(e) => setBarsText(e.target.value)}
                placeholder='{"US.AAPL":[{"time_key":"2027-01-02","close":200,"volume":1000}]}'
              />
            </OpsField>
            <label className="ops-check">
              <input type="checkbox" checked={closedOnly} onChange={(e) => setClosedOnly(e.target.checked)} />
              {t('financeOps:rotation.closedOnly')}
            </label>
          </div>
          {(formError || mutation.error) && (
            <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>
          )}
          <div className="ops-actions">
            <OpsButton variant="primary" busy={mutation.isPending} onClick={submit}>
              {mutation.isPending ? t('financeOps:rotation.running') : t('financeOps:rotation.runSubmit')}
            </OpsButton>
            <Link to={ROTATION_RULES_LINK} className="ops-btn is-ghost">{t('financeOps:rotation.openConfig')}</Link>
          </div>
        </div>
      )}
    </OpsCard>
  );
}

function CompareResultView({ result }: { result: RotationCompareResult }) {
  const { t } = useTranslation();
  const { num, signed } = useOpsFormatters();
  const positions = result.positions_a_end ?? {};
  return (
    <div className="ops-stack">
      <div className="ops-row">
        <OpsBadge tone={result.return_basis === 'net' ? 'info' : 'neutral'}>
          {t('financeOps:compare.basis')}：{labelOf(COMPARE_BASIS_KEYS, result.return_basis, t)}
        </OpsBadge>
        <OpsBadge>{t('financeOps:compare.feeSource')}：{labelOf(FEE_SOURCE_KEYS, result.fee_source, t)}</OpsBadge>
      </div>
      {result.negative_contribution ? (
        <OpsCallout tone="danger">
          <strong>{t('financeOps:compare.negative')}</strong>
          {result.negative_contribution_reason ? ` ${result.negative_contribution_reason}` : ''}
        </OpsCallout>
      ) : null}
      <div className="ops-grid">
        <OpsMetric label={t('financeOps:compare.initialEquity')} value={num(result.initial_equity, 2)} />
        <OpsMetric label={t('financeOps:compare.endA')} value={num(result.end_value_a, 2)} sub={t('financeOps:compare.pnlA')} />
        <OpsMetric label={t('financeOps:compare.endB')} value={num(result.end_value_b, 2)} sub={t('financeOps:compare.pnlB')} />
        <OpsMetric
          label={t('financeOps:compare.diff')}
          value={signed(result.diff, 2)}
          tone={(result.diff ?? 0) > 0 ? 'profit' : (result.diff ?? 0) < 0 ? 'loss' : undefined}
        />
        <OpsMetric label={t('financeOps:compare.grossDiff')} value={signed(result.gross_diff, 2)} />
        <OpsMetric label={t('financeOps:compare.netDiff')} value={result.net_diff === null || result.net_diff === undefined ? '—' : signed(result.net_diff, 2)} />
        <OpsMetric label={t('financeOps:compare.costsA')} value={num(result.costs_a, 2)} />
        <OpsMetric label={t('financeOps:compare.cashAEnd')} value={num(result.cash_a_end, 2)} />
        <OpsMetric label={t('financeOps:compare.cashBEnd')} value={num(result.cash_b_end, 2)} />
      </div>
      {Object.keys(positions).length > 0 && (
        <div className="ops-row">
          <span className="ops-small ops-muted">{t('financeOps:compare.positionsAEnd')}</span>
          <div className="ops-chips">
            {Object.entries(positions).map(([code, qty]) => (
              <span key={code} className="ops-chip ops-mono">{code} × {qty}</span>
            ))}
          </div>
        </div>
      )}
      {result.trades && result.trades.length > 0 && (
        <div className="ops-table-wrap">
          <table className="ops-table is-stack">
            <thead>
              <tr>
                <th>{t('financeOps:compare.code')}</th>
                <th>{t('financeOps:compare.side')}</th>
                <th className="is-num">{t('financeOps:compare.qty')}</th>
                <th className="is-num">{t('financeOps:compare.price')}</th>
                <th className="is-num">{t('financeOps:compare.gross')}</th>
                <th className="is-num">{t('financeOps:compare.fee')}</th>
              </tr>
            </thead>
            <tbody>
              {result.trades.map((trade, i) => (
                <tr key={`${String(trade.code)}-${i}`}>
                  <td data-label={t('financeOps:compare.code')}><span className="ops-mono">{String(trade.code ?? '—')}</span></td>
                  <td data-label={t('financeOps:compare.side')}>{labelOf({ BUY: 'financeOps:labels.side.buy', SELL: 'financeOps:labels.side.sell' }, String(trade.side ?? ''), t)}</td>
                  <td className="is-num" data-label={t('financeOps:compare.qty')}>{num(Number(trade.qty), 2)}</td>
                  <td className="is-num" data-label={t('financeOps:compare.price')}>{num(Number(trade.price), 4)}</td>
                  <td className="is-num" data-label={t('financeOps:compare.gross')}>{num(Number(trade.gross), 2)}</td>
                  <td className="is-num" data-label={t('financeOps:compare.fee')}>{num(Number(trade.fee), 2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {result.skipped && result.skipped.length > 0 && (
        <div className="ops-callout is-warn">
          <strong>{t('financeOps:compare.skipped')}</strong>
          <ul className="ops-reasons">
            {result.skipped.map((item, i) => (
              <li key={i}>{String(item.code ?? '')} · {String(item.action ?? '')} · {String(item.reason ?? '')}</li>
            ))}
          </ul>
        </div>
      )}
      <OpsDetails summary={t('financeOps:common.rawResult')}>
        <OpsJson value={result} maxHeight={240} />
      </OpsDetails>
    </div>
  );
}

function CompareRotationCard() {
  const { t } = useTranslation();
  const [initialHoldings, setInitialHoldings] = useState('');
  const [actionsText, setActionsText] = useState('');
  const [pricesStart, setPricesStart] = useState('');
  const [pricesEnd, setPricesEnd] = useState('');
  const [cashStart, setCashStart] = useState('');
  const [budget, setBudget] = useState('');
  const [costBps, setCostBps] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({ mutationFn: compareRotation });

  const submit = () => {
    setFormError(null);
    try {
      const holdings = parseJsonObject(initialHoldings, t('financeOps:compare.initialHoldings'), t);
      const start = parseJsonObject(pricesStart, t('financeOps:compare.pricesStart'), t);
      const end = parseJsonObject(pricesEnd, t('financeOps:compare.pricesEnd'), t);
      const actions = actionsText.trim() ? parseJsonArray(actionsText, t('financeOps:compare.actions'), t) : [];
      const cash = optionalNumber(cashStart);
      if (cash !== undefined && Number.isNaN(cash)) throw new Error(t('financeOps:common.invalidNumber', { field: t('financeOps:compare.cashStart') }));
      const budgetNum = optionalNumber(budget);
      if (budgetNum !== undefined && Number.isNaN(budgetNum)) throw new Error(t('financeOps:common.invalidNumber', { field: t('financeOps:compare.budget') }));
      const bps = optionalNumber(costBps);
      if (bps !== undefined && Number.isNaN(bps)) throw new Error(t('financeOps:common.invalidNumber', { field: t('financeOps:compare.costBps') }));
      mutation.mutate({
        initial_holdings: holdings as Record<string, number>,
        actions,
        prices_start: start as Record<string, number>,
        prices_end: end as Record<string, number>,
        ...(cash !== undefined ? { cash_start: cash } : {}),
        ...(budgetNum !== undefined ? { budget: budgetNum } : {}),
        ...(bps !== undefined ? { cost_bps: bps } : {}),
      });
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  return (
    <OpsCard title={t('financeOps:compare.title')} subtitle={t('financeOps:compare.sub')}>
      <div className="ops-stack">
        <div className="ops-form-grid">
          <OpsField label={t('financeOps:compare.initialHoldings')} hint={t('financeOps:compare.initialHoldingsHint')}>
            <OpsTextarea value={initialHoldings} onChange={(e) => setInitialHoldings(e.target.value)} placeholder='{"US.AAPL": 10}' />
          </OpsField>
          <OpsField label={t('financeOps:compare.pricesStart')} hint={t('financeOps:compare.pricesHint')}>
            <OpsTextarea value={pricesStart} onChange={(e) => setPricesStart(e.target.value)} placeholder='{"US.AAPL": 100}' />
          </OpsField>
          <OpsField label={t('financeOps:compare.pricesEnd')} hint={t('financeOps:compare.pricesHint')}>
            <OpsTextarea value={pricesEnd} onChange={(e) => setPricesEnd(e.target.value)} placeholder='{"US.AAPL": 105}' />
          </OpsField>
          <OpsField label={t('financeOps:compare.actions')} hint={t('financeOps:compare.actionsHint')}>
            <OpsTextarea value={actionsText} onChange={(e) => setActionsText(e.target.value)} placeholder='[{"code":"US.AAPL","action":"hold"}]' />
          </OpsField>
          <OpsField label={t('financeOps:compare.cashStart')} hint={t('financeOps:compare.cashStartHint')}>
            <OpsInput type="number" inputMode="decimal" value={cashStart} onChange={(e) => setCashStart(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:compare.budget')} hint={t('financeOps:compare.optional')}>
            <OpsInput type="number" inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:compare.costBps')} hint={t('financeOps:compare.optional')}>
            <OpsInput type="number" inputMode="decimal" value={costBps} onChange={(e) => setCostBps(e.target.value)} />
          </OpsField>
        </div>
        {(formError || mutation.error) && <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>}
        <div className="ops-actions">
          <OpsButton variant="primary" busy={mutation.isPending} onClick={submit}>
            {mutation.isPending ? t('financeOps:compare.running') : t('financeOps:compare.submit')}
          </OpsButton>
        </div>
        {mutation.data && <CompareResultView result={mutation.data} />}
      </div>
    </OpsCard>
  );
}

function AllocationSection() {
  const { t } = useTranslation();
  const { num } = useOpsFormatters();
  const configQ = useAllocationConfig();
  const [totalCapital, setTotalCapital] = useState('');
  const [cash, setCash] = useState('');
  const [frozen, setFrozen] = useState('');
  const [currency, setCurrency] = useState('');
  const [accountId, setAccountId] = useState('');
  const [investedText, setInvestedText] = useState('');
  const [pendingText, setPendingText] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({ mutationFn: planAllocation });

  const submit = () => {
    setFormError(null);
    try {
      const capital = optionalNumber(totalCapital);
      if (capital === undefined || Number.isNaN(capital) || capital <= 0) {
        throw new Error(t('financeOps:allocation.capitalRequired'));
      }
      const cashNum = optionalNumber(cash);
      if (cashNum !== undefined && Number.isNaN(cashNum)) throw new Error(t('financeOps:common.invalidNumber', { field: t('financeOps:allocation.cash') }));
      const frozenNum = optionalNumber(frozen);
      if (frozenNum !== undefined && Number.isNaN(frozenNum)) throw new Error(t('financeOps:common.invalidNumber', { field: t('financeOps:allocation.frozen') }));
      const invested = investedText.trim() ? parseJsonObject(investedText, t('financeOps:allocation.invested'), t) : undefined;
      const pending = pendingText.trim() ? parseJsonObject(pendingText, t('financeOps:allocation.pending'), t) : undefined;
      mutation.mutate({
        total_capital: capital,
        ...(cashNum !== undefined ? { cash: cashNum } : {}),
        ...(frozenNum !== undefined ? { frozen: frozenNum } : {}),
        ...(currency.trim() ? { currency: currency.trim() } : {}),
        ...(accountId.trim() ? { account_id: accountId.trim() } : {}),
        ...(invested ? { invested: invested as Record<string, number> } : {}),
        ...(pending ? { pending: pending as Record<string, number> } : {}),
      });
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  const plan: AllocationPlan | undefined = mutation.data;
  return (
    <OpsCard
      title={t('financeOps:allocation.configTitle')}
      subtitle={t('financeOps:allocation.configSub')}
      actions={
        configQ.data ? (
          <OpsBadge tone="success">{t('financeOps:allocation.activeConfig')}</OpsBadge>
        ) : null
      }
    >
      <div className="ops-stack">
        {configQ.isLoading ? (
          <OpsLoading label={t('financeOps:common.loading')} />
        ) : configQ.error ? (
          isConfigMissing(configQ.error) ? (
            <OpsEmpty
              action={
                <Link to={ALLOCATION_RULES_LINK} className="ops-btn is-primary">
                  {t('financeOps:common.openRules')}
                </Link>
              }
            >
              {t('financeOps:allocation.configMissing')}
            </OpsEmpty>
          ) : (
            <OpsError message={errorMessage(configQ.error)} onRetry={() => void configQ.refetch()} retryLabel={t('financeOps:common.retry')} />
          )
        ) : configQ.data ? (
          <div className="ops-stack">
            <div className="ops-row">
              {typeof configQ.data.config.reserve_pct === 'number' && (
                <OpsBadge>{t('financeOps:allocation.reservePct')} {configQ.data.config.reserve_pct}</OpsBadge>
              )}
              {typeof configQ.data.config.per_position_max_pct === 'number' && (
                <OpsBadge>{t('financeOps:allocation.perPositionMaxPct')} {configQ.data.config.per_position_max_pct}</OpsBadge>
              )}
            </div>
            {Array.isArray(configQ.data.config.strategies) && (
              <div className="ops-chips">
                {(configQ.data.config.strategies as Array<Record<string, unknown>>).map((strategy, i) => (
                  <span key={i} className="ops-chip">
                    {String(strategy.name ?? '—')} · {strategy.enabled === false ? t('financeOps:allocation.disabled') : `${String(strategy.weight ?? '')}`}
                  </span>
                ))}
              </div>
            )}
            <OpsDetails summary={t('financeOps:common.rawConfig')}>
              <OpsJson value={configQ.data.config} maxHeight={220} />
            </OpsDetails>
          </div>
        ) : null}

        <hr className="ops-divider" />
        <div className="ops-form-grid">
          <OpsField label={t('financeOps:allocation.totalCapital')} hint={t('financeOps:allocation.required')}>
            <OpsInput type="number" inputMode="decimal" value={totalCapital} onChange={(e) => setTotalCapital(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:allocation.cash')} hint={t('financeOps:compare.optional')}>
            <OpsInput type="number" inputMode="decimal" value={cash} onChange={(e) => setCash(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:allocation.frozen')} hint={t('financeOps:compare.optional')}>
            <OpsInput type="number" inputMode="decimal" value={frozen} onChange={(e) => setFrozen(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:allocation.currency')} hint={t('financeOps:compare.optional')}>
            <OpsInput value={currency} onChange={(e) => setCurrency(e.target.value)} placeholder="USD" />
          </OpsField>
          <OpsField label={t('financeOps:allocation.account')} hint={t('financeOps:compare.optional')}>
            <OpsInput value={accountId} onChange={(e) => setAccountId(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:allocation.invested')} hint={t('financeOps:allocation.investedHint')}>
            <OpsTextarea value={investedText} onChange={(e) => setInvestedText(e.target.value)} placeholder='{"trend": 0}' />
          </OpsField>
          <OpsField label={t('financeOps:allocation.pending')} hint={t('financeOps:allocation.pendingHint')}>
            <OpsTextarea value={pendingText} onChange={(e) => setPendingText(e.target.value)} placeholder='{"trend": 0}' />
          </OpsField>
        </div>
        {(formError || mutation.error) && <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>}
        <div className="ops-actions">
          <OpsButton variant="primary" busy={mutation.isPending} onClick={submit}>
            {mutation.isPending ? t('financeOps:allocation.planning') : t('financeOps:allocation.planSubmit')}
          </OpsButton>
        </div>

        {plan && (
          <div className="ops-stack">
            <div className="ops-grid">
              <OpsMetric label={t('financeOps:allocation.totalCapital')} value={num(plan.total_capital, 2)} />
              <OpsMetric label={t('financeOps:allocation.reserve')} value={num(plan.reserve_amount, 2)} sub={`${plan.reserve_pct}`} />
              <OpsMetric label={t('financeOps:allocation.deployable')} value={num(plan.deployable_amount, 2)} />
              <OpsMetric label={t('financeOps:allocation.perPositionMax')} value={num(plan.per_position_max_amount, 2)} sub={`${plan.per_position_max_pct}`} />
              <OpsMetric label={t('financeOps:allocation.allocatedTotal')} value={num(plan.allocated_total, 2)} />
              <OpsMetric label={t('financeOps:allocation.totalWithReserve')} value={num(plan.total_with_reserve, 2)} />
              {typeof plan.available_cash === 'number' && (
                <OpsMetric label={t('financeOps:allocation.availableCash')} value={num(plan.available_cash, 2)} sub={plan.currency ?? undefined} />
              )}
            </div>
            <div className="ops-row">
              <OpsBadge tone={plan.within_total_capital ? 'success' : 'danger'}>
                {plan.within_total_capital ? t('financeOps:allocation.withinCapital') : t('financeOps:allocation.overCapital')}
              </OpsBadge>
            </div>
            <div className="ops-table-wrap">
              <table className="ops-table is-stack">
                <thead>
                  <tr>
                    <th>{t('financeOps:allocation.strategy')}</th>
                    <th>{t('financeOps:allocation.enabled')}</th>
                    <th className="is-num">{t('financeOps:allocation.weight')}</th>
                    <th className="is-num">{t('financeOps:allocation.maxWeight')}</th>
                    <th className="is-num">{t('financeOps:allocation.normalized')}</th>
                    <th className="is-num">{t('financeOps:allocation.allocated')}</th>
                    <th className="is-num">{t('financeOps:allocation.perPositionCap')}</th>
                    <th className="is-num">{t('financeOps:allocation.available')}</th>
                  </tr>
                </thead>
                <tbody>
                  {plan.strategies.map((s) => (
                    <tr key={s.name}>
                      <td data-label={t('financeOps:allocation.strategy')}><span className="ops-mono">{s.name}</span></td>
                      <td data-label={t('financeOps:allocation.enabled')}>{s.enabled ? t('financeOps:allocation.yes') : t('financeOps:allocation.no')}</td>
                      <td className="is-num" data-label={t('financeOps:allocation.weight')}>{s.weight}</td>
                      <td className="is-num" data-label={t('financeOps:allocation.maxWeight')}>{s.max_weight}</td>
                      <td className="is-num" data-label={t('financeOps:allocation.normalized')}>{s.normalized_weight.toFixed(4)}</td>
                      <td className="is-num" data-label={t('financeOps:allocation.allocated')}>{num(s.allocated_amount, 2)}</td>
                      <td className="is-num" data-label={t('financeOps:allocation.perPositionCap')}>{num(s.per_position_cap, 2)}</td>
                      <td className="is-num" data-label={t('financeOps:allocation.available')}>{s.available_amount === undefined || s.available_amount === null ? '—' : num(s.available_amount, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </OpsCard>
  );
}

export function RotationView() {
  const { t } = useTranslation();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  // Keep the chosen id stable while its run list refreshes; default to newest.
  const runsQ = useRotationRuns();
  const first = useMemo(() => runsQ.data?.[0]?.id ?? null, [runsQ.data]);
  return (
    <div className="ops-stack">
      <RotationRunsCard selectedId={selectedId ?? first} onSelect={setSelectedId} />
      <RunRotationForm onRan={setSelectedId} />
      <CompareRotationCard />
      <AllocationSection />
    </div>
  );
}
