/**
 * 30-trade paper trial ledger: progress bar (closed_count / 30), expectancy,
 * fees with their provenance, positions, closed trades, and the open/close,
 * state and create actions backed by `/api/v1/paper-trials/*`.
 */
import { useState } from 'react';
import type { TFunction } from 'i18next';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  PAPER_TRIAL_TARGET,
  closePaperPosition,
  createPaperTrial,
  errorMessage,
  openPaperPosition,
  paperFeeSummary,
  setPaperTrialState,
  type PaperPosition,
  type PaperTrade,
  type PaperTrial,
  type PaperTrialDetail,
} from '../../hooks/financeOpsApi';
import { opsKeys, usePaperTrial, usePaperTrials } from '../../hooks/useFinanceOps';
import { FEE_SOURCE_KEYS, PAPER_STATE_KEYS, POSITION_STATUS_KEYS, SIDE_KEYS, TRIAL_TEMPLATE_KEYS, labelOf } from './labels';
import {
  OpsBadge,
  OpsButton,
  OpsCallout,
  OpsCard,
  OpsEmpty,
  OpsError,
  OpsField,
  OpsInput,
  OpsLoading,
  OpsMetric,
  OpsSelect,
  OpsTextarea,
  useOpsFormatters,
  type BadgeTone,
} from './OpsParts';

function stateTone(state: string): BadgeTone {
  if (state === 'running') return 'success';
  if (state === 'completed') return 'info';
  if (state === 'stopped') return 'warn';
  return 'neutral';
}

/** Internal template/name codes (trend, breakout, autopilot) read as business names. */
function paperTrialTitle(name: string, template: string, t: TFunction): string {
  const code = name.trim().toLowerCase();
  if (code === template.trim().toLowerCase() && TRIAL_TEMPLATE_KEYS[code]) return t(TRIAL_TEMPLATE_KEYS[code]);
  if (TRIAL_TEMPLATE_KEYS[code]) return t(TRIAL_TEMPLATE_KEYS[code]);
  return name;
}

function splitList(value: string): string[] {
  return value.split(/[\s,，]+/).map((s) => s.trim()).filter(Boolean);
}

function optNumber(raw: string): number | undefined {
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : NaN;
}

function PaperCreateForm({ onCreated }: { onCreated: (trial: PaperTrial) => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [template, setTemplate] = useState('');
  const [symbols, setSymbols] = useState('');
  const [paramsText, setParamsText] = useState('');
  const [accountId, setAccountId] = useState('');
  const [strategyTrialId, setStrategyTrialId] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: createPaperTrial,
    onSuccess: (trial) => {
      void qc.invalidateQueries({ queryKey: opsKeys.paper() });
      onCreated(trial);
      setOpen(false);
    },
  });

  const submit = () => {
    setFormError(null);
    try {
      if (!name.trim()) throw new Error(t('financeOps:paper.nameRequired'));
      if (!template.trim()) throw new Error(t('financeOps:paper.templateRequired'));
      const list = splitList(symbols);
      if (!list.length) throw new Error(t('financeOps:validation.symbolsRequired'));
      let params: unknown = {};
      try {
        params = paramsText.trim() ? JSON.parse(paramsText) : {};
      } catch {
        throw new Error(t('financeOps:common.invalidJson', { field: t('financeOps:paper.params') }));
      }
      if (!params || typeof params !== 'object' || Array.isArray(params)) {
        throw new Error(t('financeOps:common.expectObject', { field: t('financeOps:paper.params') }));
      }
      mutation.mutate({
        name: name.trim(),
        template: template.trim(),
        params: params as Record<string, unknown>,
        symbols: list,
        ...(accountId.trim() ? { account_id: accountId.trim() } : {}),
        ...(strategyTrialId.trim() ? { strategy_trial_id: strategyTrialId.trim() } : {}),
      });
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  return (
    <OpsCard
      title={t('financeOps:paper.createTitle')}
      subtitle={t('financeOps:paper.createSub')}
      actions={
        <OpsButton size="sm" variant="secondary" onClick={() => setOpen((v) => !v)}>
          {open ? t('financeOps:common.collapse') : t('financeOps:paper.createOpen')}
        </OpsButton>
      }
    >
      {!open ? (
        <p className="ops-small ops-muted" style={{ margin: 0 }}>{t('financeOps:paper.createHint')}</p>
      ) : (
        <div className="ops-stack">
          <div className="ops-form-grid">
            <OpsField label={t('financeOps:paper.name')}>
              <OpsInput value={name} onChange={(e) => setName(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.template')}>
              <OpsInput value={template} onChange={(e) => setTemplate(e.target.value)} placeholder="trend" />
            </OpsField>
            <OpsField label={t('financeOps:validation.symbols')} hint={t('financeOps:common.commaHint')}>
              <OpsInput value={symbols} onChange={(e) => setSymbols(e.target.value)} placeholder="HK.00700, US.AAPL" />
            </OpsField>
            <OpsField label={t('financeOps:paper.accountId')} hint={t('financeOps:compare.optional')}>
              <OpsInput value={accountId} onChange={(e) => setAccountId(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.strategyTrial')} hint={t('financeOps:compare.optional')}>
              <OpsInput value={strategyTrialId} onChange={(e) => setStrategyTrialId(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.params')} wide>
              <OpsTextarea value={paramsText} onChange={(e) => setParamsText(e.target.value)} placeholder="{}" />
            </OpsField>
          </div>
          {(formError || mutation.error) && <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>}
          <div className="ops-actions">
            <OpsButton variant="primary" busy={mutation.isPending} onClick={submit}>
              {mutation.isPending ? t('financeOps:paper.creating') : t('financeOps:paper.createSubmit')}
            </OpsButton>
          </div>
        </div>
      )}
    </OpsCard>
  );
}

function StateActions({ detail }: { detail: PaperTrialDetail }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const mutation = useMutation({
    mutationFn: (state: string) => setPaperTrialState(detail.id, state),
    onSuccess: () => void qc.invalidateQueries({ queryKey: opsKeys.paper() }),
  });
  const terminal = detail.state === 'completed';
  return (
    <div className="ops-stack">
      <div className="ops-actions">
        {detail.state !== 'running' && !terminal && (
          <OpsButton variant="primary" busy={mutation.isPending} onClick={() => mutation.mutate('running')}>
            {t('financeOps:paper.resume')}
          </OpsButton>
        )}
        {detail.state === 'running' && (
          <OpsButton variant="secondary" busy={mutation.isPending} onClick={() => mutation.mutate('stopped')}>
            {t('financeOps:paper.stop')}
          </OpsButton>
        )}
        {!terminal && (
          <OpsButton variant="secondary" busy={mutation.isPending} onClick={() => mutation.mutate('completed')}>
            {t('financeOps:paper.complete')}
          </OpsButton>
        )}
      </div>
      {mutation.error ? <OpsCallout tone="danger">{errorMessage(mutation.error)}</OpsCallout> : null}
      {terminal ? <p className="ops-small ops-muted" style={{ margin: 0 }}>{t('financeOps:paper.terminalHint')}</p> : null}
    </div>
  );
}

function ProgressCard({ detail }: { detail: PaperTrialDetail }) {
  const { t } = useTranslation();
  const { num, pct, signedPct, dt } = useOpsFormatters();
  const closed = detail.summary.closed_count;
  const ratio = Math.max(0, Math.min(1, closed / PAPER_TRIAL_TARGET));
  const fees = paperFeeSummary(detail);
  return (
    <OpsCard
      title={t('financeOps:paper.progressTitle')}
      subtitle={t('financeOps:paper.progressSub')}
      actions={<OpsBadge tone={stateTone(detail.state)}>{labelOf(PAPER_STATE_KEYS, detail.state, t)}</OpsBadge>}
    >
      <div className="ops-stack">
        <div>
          <div className="ops-row is-between" style={{ marginBottom: 6 }}>
            <span className="ops-small ops-muted">{t('financeOps:paper.progressLabel')}</span>
            <span className="ops-num" data-testid="paper-progress-count">{closed} / {PAPER_TRIAL_TARGET}</span>
          </div>
          <div
            className="ops-progress"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={PAPER_TRIAL_TARGET}
            aria-valuenow={closed}
            aria-label={t('financeOps:paper.progressLabel')}
          >
            <span style={{ width: `${ratio * 100}%` }} />
          </div>
        </div>
        <div className="ops-grid">
          <OpsMetric label={t('financeOps:paper.winRate')} value={pct(detail.summary.win_rate, 2)} />
          <OpsMetric label={t('financeOps:paper.expectancy')} value={num(detail.summary.expectancy, 2)} />
          <OpsMetric label={t('financeOps:paper.meanNet')} value={signedPct(detail.summary.mean_net_return, 2)} tone={detail.summary.mean_net_return > 0 ? 'profit' : detail.summary.mean_net_return < 0 ? 'loss' : undefined} />
          <OpsMetric label={t('financeOps:paper.totalReturn')} value={signedPct(detail.summary.total_return, 2)} />
          <OpsMetric label={t('financeOps:paper.maxDrawdown')} value={pct(detail.summary.max_drawdown, 2)} />
          <OpsMetric
            label={t('financeOps:paper.totalFees')}
            value={num(fees.totalFees, 2)}
            sub={t('financeOps:paper.feeSplit', { trades: num(fees.tradeFees, 2), open: num(fees.positionFees, 2) })}
          />
          <OpsMetric
            label={t('financeOps:paper.feeSource')}
            value={
              fees.sources.length ? (
                <span className="ops-row" style={{ gap: 4 }}>
                  {fees.sources.map((source) => (
                    <OpsBadge key={source} tone={source === 'actual' ? 'success' : source === 'estimated' ? 'warn' : 'neutral'}>
                      {labelOf(FEE_SOURCE_KEYS, source, t)}
                    </OpsBadge>
                  ))}
                </span>
              ) : (
                '—'
              )
            }
          />
          <OpsMetric label={t('financeOps:paper.openCount')} value={String(detail.summary.open_count)} />
        </div>
        <div className="ops-row">
          <span className="ops-chip">{t('financeOps:paper.template')} {labelOf(TRIAL_TEMPLATE_KEYS, detail.template, t)}</span>
          {detail.symbols.map((symbol) => (
            <span key={symbol} className="ops-chip ops-mono">{symbol}</span>
          ))}
          {detail.account_id ? <span className="ops-chip ops-mono">{t('financeOps:paper.accountId')} {detail.account_id}</span> : null}
          {detail.strategy_trial_id ? <span className="ops-chip ops-mono">{t('financeOps:paper.strategyTrial')} {detail.strategy_trial_id}</span> : null}
          <span className="ops-small ops-muted">{t('financeOps:paper.startedAt')} {dt(detail.started_at)}</span>
        </div>
        <StateActions detail={detail} />
      </div>
    </OpsCard>
  );
}

function CloseForm({
  trialId,
  position,
  onDone,
}: {
  trialId: string;
  position: PaperPosition;
  onDone: () => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [exitPrice, setExitPrice] = useState('');
  const [qty, setQty] = useState('');
  const [fees, setFees] = useState('');
  const [feeSource, setFeeSource] = useState('');
  const [exitTime, setExitTime] = useState('');
  const [note, setNote] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: () => {
      const price = optNumber(exitPrice);
      if (price === undefined || Number.isNaN(price) || price <= 0) throw new Error(t('financeOps:paper.exitPriceRequired'));
      const qtyNum = optNumber(qty);
      if (qty !== '' && qty !== undefined && (qtyNum === undefined || Number.isNaN(qtyNum!) || qtyNum! <= 0)) throw new Error(t('financeOps:paper.qtyInvalid'));
      const feeNum = optNumber(fees);
      if (feeNum !== undefined && (Number.isNaN(feeNum) || feeNum < 0)) throw new Error(t('financeOps:paper.feesInvalid'));
      let iso: string | null = null;
      if (exitTime) {
        const d = new Date(exitTime);
        if (Number.isNaN(d.getTime())) throw new Error(t('financeOps:common.invalidDate'));
        iso = d.toISOString();
      }
      return closePaperPosition(trialId, {
        position_id: position.id,
        exit_price: price,
        ...(qty.trim() ? { qty: Number(qty) } : {}),
        ...(exitTime ? { exit_time: iso } : {}),
        ...(feeNum !== undefined ? { fees: feeNum } : {}),
        ...(feeSource.trim() ? { fee_source: feeSource.trim() } : {}),
        note,
      });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: opsKeys.paper() });
      onDone();
    },
  });

  return (
    <div className="ops-stack" style={{ marginTop: 10 }}>
      <div className="ops-form-grid">
        <OpsField label={t('financeOps:paper.exitPrice')}>
          <OpsInput type="number" inputMode="decimal" value={exitPrice} onChange={(e) => setExitPrice(e.target.value)} />
        </OpsField>
        <OpsField label={t('financeOps:paper.closeQty')} hint={t('financeOps:paper.closeQtyHint')}>
          <OpsInput type="number" inputMode="decimal" value={qty} onChange={(e) => setQty(e.target.value)} placeholder={String(position.qty)} />
        </OpsField>
        <OpsField label={t('financeOps:paper.fees')}>
          <OpsInput type="number" inputMode="decimal" value={fees} onChange={(e) => setFees(e.target.value)} />
        </OpsField>
        <OpsField label={t('financeOps:paper.feeSource')} hint={t('financeOps:paper.feeSourceHint')}>
          <OpsInput value={feeSource} onChange={(e) => setFeeSource(e.target.value)} />
        </OpsField>
        <OpsField label={t('financeOps:paper.exitTime')}>
          <OpsInput type="datetime-local" value={exitTime} onChange={(e) => setExitTime(e.target.value)} />
        </OpsField>
        <OpsField label={t('financeOps:paper.note')}>
          <OpsInput value={note} onChange={(e) => setNote(e.target.value)} />
        </OpsField>
      </div>
      {(formError || mutation.error) && <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>}
      <div className="ops-actions">
        <OpsButton variant="primary" size="sm" busy={mutation.isPending} onClick={() => { setFormError(null); try { mutation.mutate(); } catch (err) { setFormError(errorMessage(err)); } }}>
          {t('financeOps:paper.closeSubmit')}
        </OpsButton>
        <OpsButton variant="ghost" size="sm" onClick={onDone}>{t('financeOps:common.cancel')}</OpsButton>
      </div>
    </div>
  );
}

function PositionsCard({ detail }: { detail: PaperTrialDetail }) {
  const { t } = useTranslation();
  const { num, dt } = useOpsFormatters();
  const [closingId, setClosingId] = useState<string | null>(null);
  const positions = detail.positions;
  return (
    <OpsCard
      title={t('financeOps:paper.positionsTitle')}
      subtitle={t('financeOps:paper.positionsSub')}
      actions={<OpsBadge>{positions.length}</OpsBadge>}
    >
      {positions.length === 0 ? (
        <OpsEmpty>{t('financeOps:paper.positionsEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-list">
          {positions.map((p) => (
            <div key={p.id} className="ops-item">
              <div className="ops-row is-between">
                <div className="ops-row">
                  <span className="ops-mono" style={{ fontWeight: 600 }}>{p.symbol}</span>
                  <OpsBadge>{p.market}</OpsBadge>
                  <OpsBadge tone={p.side === 'short' ? 'danger' : 'success'}>{labelOf(SIDE_KEYS, p.side.toUpperCase(), t)}</OpsBadge>
                  <OpsBadge>{labelOf(POSITION_STATUS_KEYS, p.status, t)}</OpsBadge>
                </div>
                {p.status !== 'closed' && detail.state === 'running' && closingId !== p.id && (
                  <OpsButton size="sm" variant="secondary" onClick={() => setClosingId(p.id)}>
                    {t('financeOps:paper.closePosition')}
                  </OpsButton>
                )}
              </div>
              <div className="ops-row" style={{ marginTop: 8 }}>
                <span className="ops-small ops-num">{t('financeOps:paper.qty')} {num(p.qty, 4)}</span>
                <span className="ops-small ops-num">{t('financeOps:paper.entryPrice')} {num(p.entry_price, 4)}</span>
                {p.stop_price !== null && p.stop_price !== undefined ? <span className="ops-small ops-num">{t('financeOps:paper.stopPrice')} {num(p.stop_price, 4)}</span> : null}
                {p.new_risk !== null && p.new_risk !== undefined ? <span className="ops-small ops-num">{t('financeOps:paper.newRisk')} {num(p.new_risk, 2)}</span> : null}
                <span className="ops-small ops-num">{t('financeOps:paper.fees')} {num(p.fees ?? 0, 2)}</span>
                {p.fee_source ? <OpsBadge tone={p.fee_source === 'actual' ? 'success' : 'warn'}>{labelOf(FEE_SOURCE_KEYS, p.fee_source, t)}</OpsBadge> : null}
                <span className="ops-small ops-muted">{dt(p.entry_time)}</span>
                {p.net_return !== null && p.net_return !== undefined ? (
                  <span className={`ops-small ops-num ${p.net_return > 0 ? 'ops-profit' : p.net_return < 0 ? 'ops-loss' : ''}`}>{t('financeOps:paper.netReturn')} {num(p.net_return * 100, 2)}%</span>
                ) : null}
              </div>
              {closingId === p.id && <CloseForm trialId={detail.id} position={p} onDone={() => setClosingId(null)} />}
            </div>
          ))}
        </div>
      )}
    </OpsCard>
  );
}

function OpenPositionForm({ trialId }: { trialId: string }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [symbol, setSymbol] = useState('');
  const [market, setMarket] = useState('');
  const [side, setSide] = useState('long');
  const [qty, setQty] = useState('');
  const [entryPrice, setEntryPrice] = useState('');
  const [fees, setFees] = useState('');
  const [feeSource, setFeeSource] = useState('');
  const [stopPrice, setStopPrice] = useState('');
  const [newRisk, setNewRisk] = useState('');
  const [entryTime, setEntryTime] = useState('');
  const [multiplier, setMultiplier] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: () => {
      if (!symbol.trim()) throw new Error(t('financeOps:paper.symbolRequired'));
      if (!market.trim()) throw new Error(t('financeOps:paper.marketRequired'));
      const qtyNum = optNumber(qty);
      if (qtyNum === undefined || Number.isNaN(qtyNum) || qtyNum <= 0) throw new Error(t('financeOps:paper.qtyRequired'));
      const priceNum = optNumber(entryPrice);
      if (priceNum === undefined || Number.isNaN(priceNum) || priceNum <= 0) throw new Error(t('financeOps:paper.entryPriceRequired'));
      const feesNum = optNumber(fees);
      if (feesNum === undefined || Number.isNaN(feesNum) || feesNum < 0) throw new Error(t('financeOps:paper.feesRequired'));
      if (!feeSource.trim()) throw new Error(t('financeOps:paper.feeSourceRequired'));
      const stopNum = optNumber(stopPrice);
      if (stopNum !== undefined && (Number.isNaN(stopNum) || stopNum <= 0)) throw new Error(t('financeOps:paper.stopPriceInvalid'));
      const riskNum = optNumber(newRisk);
      if (riskNum !== undefined && (Number.isNaN(riskNum) || riskNum < 0)) throw new Error(t('financeOps:paper.newRiskInvalid'));
      const multNum = optNumber(multiplier);
      if (multNum !== undefined && (Number.isNaN(multNum) || multNum <= 0)) throw new Error(t('financeOps:paper.multiplierInvalid'));
      let iso: string | null = null;
      if (entryTime) {
        const d = new Date(entryTime);
        if (Number.isNaN(d.getTime())) throw new Error(t('financeOps:common.invalidDate'));
        iso = d.toISOString();
      }
      return openPaperPosition(trialId, {
        symbol: symbol.trim(),
        market: market.trim(),
        side,
        qty: qtyNum,
        entry_price: priceNum,
        fees: feesNum,
        fee_source: feeSource.trim(),
        ...(stopNum !== undefined ? { stop_price: stopNum } : {}),
        ...(riskNum !== undefined ? { new_risk: riskNum } : {}),
        ...(multNum !== undefined ? { multiplier: multNum } : {}),
        ...(iso ? { entry_time: iso } : {}),
      });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: opsKeys.paper() });
      setOpen(false);
    },
  });

  return (
    <OpsCard
      title={t('financeOps:paper.openTitle')}
      subtitle={t('financeOps:paper.openSub')}
      actions={
        <OpsButton size="sm" variant="secondary" onClick={() => setOpen((v) => !v)}>
          {open ? t('financeOps:common.collapse') : t('financeOps:paper.openAction')}
        </OpsButton>
      }
    >
      {!open ? (
        <p className="ops-small ops-muted" style={{ margin: 0 }}>{t('financeOps:paper.openHint')}</p>
      ) : (
        <div className="ops-stack">
          <div className="ops-form-grid">
            <OpsField label={t('financeOps:paper.symbol')}>
              <OpsInput value={symbol} onChange={(e) => setSymbol(e.target.value)} placeholder="US.AAPL" />
            </OpsField>
            <OpsField label={t('financeOps:paper.market')}>
              <OpsInput value={market} onChange={(e) => setMarket(e.target.value)} placeholder="US" />
            </OpsField>
            <OpsField label={t('financeOps:paper.side')}>
              <OpsSelect value={side} onChange={(e) => setSide(e.target.value)}>
                <option value="long">{t('financeOps:labels.side.long')}</option>
                <option value="short">{t('financeOps:labels.side.short')}</option>
              </OpsSelect>
            </OpsField>
            <OpsField label={t('financeOps:paper.qty')}>
              <OpsInput type="number" inputMode="decimal" value={qty} onChange={(e) => setQty(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.entryPrice')}>
              <OpsInput type="number" inputMode="decimal" value={entryPrice} onChange={(e) => setEntryPrice(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.fees')}>
              <OpsInput type="number" inputMode="decimal" value={fees} onChange={(e) => setFees(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.feeSource')} hint={t('financeOps:paper.feeSourceHint')}>
              <OpsInput value={feeSource} onChange={(e) => setFeeSource(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.stopPrice')} hint={t('financeOps:compare.optional')}>
              <OpsInput type="number" inputMode="decimal" value={stopPrice} onChange={(e) => setStopPrice(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.newRisk')} hint={t('financeOps:compare.optional')}>
              <OpsInput type="number" inputMode="decimal" value={newRisk} onChange={(e) => setNewRisk(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.multiplier')} hint={t('financeOps:compare.optional')}>
              <OpsInput type="number" inputMode="decimal" value={multiplier} onChange={(e) => setMultiplier(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:paper.entryTime')} hint={t('financeOps:compare.optional')}>
              <OpsInput type="datetime-local" value={entryTime} onChange={(e) => setEntryTime(e.target.value)} />
            </OpsField>
          </div>
          {(formError || mutation.error) && <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>}
          <div className="ops-actions">
            <OpsButton variant="primary" busy={mutation.isPending} onClick={() => { setFormError(null); try { mutation.mutate(); } catch (err) { setFormError(errorMessage(err)); } }}>
              {mutation.isPending ? t('financeOps:paper.opening') : t('financeOps:paper.openSubmit')}
            </OpsButton>
          </div>
        </div>
      )}
    </OpsCard>
  );
}

function TradesCard({ trades }: { trades: PaperTrade[] }) {
  const { t } = useTranslation();
  const { num, signed, dt } = useOpsFormatters();
  return (
    <OpsCard title={t('financeOps:paper.tradesTitle')} subtitle={t('financeOps:paper.tradesSub')} actions={<OpsBadge>{trades.length}</OpsBadge>}>
      {trades.length === 0 ? (
        <OpsEmpty>{t('financeOps:paper.tradesEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-table-wrap">
          <table className="ops-table is-stack">
            <thead>
              <tr>
                <th>{t('financeOps:paper.symbol')}</th>
                <th>{t('financeOps:paper.side')}</th>
                <th className="is-num">{t('financeOps:paper.qty')}</th>
                <th className="is-num">{t('financeOps:paper.entryPrice')}</th>
                <th className="is-num">{t('financeOps:paper.exitPrice')}</th>
                <th className="is-num">{t('financeOps:paper.fees')}</th>
                <th>{t('financeOps:paper.feeSource')}</th>
                <th className="is-num">{t('financeOps:paper.netReturn')}</th>
                <th className="is-num">{t('financeOps:paper.holdingDays')}</th>
                <th>{t('financeOps:paper.exitTime')}</th>
              </tr>
            </thead>
            <tbody>
              {trades.map((trade) => (
                <tr key={trade.id}>
                  <td data-label={t('financeOps:paper.symbol')}><span className="ops-mono">{trade.symbol}</span></td>
                  <td data-label={t('financeOps:paper.side')}>{labelOf(SIDE_KEYS, trade.side.toUpperCase(), t)}</td>
                  <td className="is-num" data-label={t('financeOps:paper.qty')}>{num(trade.qty, 4)}</td>
                  <td className="is-num" data-label={t('financeOps:paper.entryPrice')}>{num(trade.entry_price, 4)}</td>
                  <td className="is-num" data-label={t('financeOps:paper.exitPrice')}>{num(trade.exit_price, 4)}</td>
                  <td className="is-num" data-label={t('financeOps:paper.fees')}>{num(trade.fees, 2)}</td>
                  <td data-label={t('financeOps:paper.feeSource')}>{trade.fee_source ? <OpsBadge tone={trade.fee_source === 'actual' ? 'success' : 'warn'}>{labelOf(FEE_SOURCE_KEYS, trade.fee_source, t)}</OpsBadge> : '—'}</td>
                  <td className={`is-num ${trade.net_return > 0 ? 'ops-profit' : trade.net_return < 0 ? 'ops-loss' : ''}`} data-label={t('financeOps:paper.netReturn')}>{signed(trade.net_return * 100, 2)}%</td>
                  <td className="is-num" data-label={t('financeOps:paper.holdingDays')}>{num(trade.holding_days, 2)}</td>
                  <td className="is-muted" data-label={t('financeOps:paper.exitTime')}>{dt(trade.exit_time)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </OpsCard>
  );
}

function PaperDetail({ trialId }: { trialId: string }) {
  const { t } = useTranslation();
  const query = usePaperTrial(trialId);
  if (query.isLoading) return <OpsLoading label={t('financeOps:common.loading')} />;
  if (query.error) return <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />;
  const detail = query.data;
  if (!detail) return null;
  return (
    <div className="ops-stack">
      <ProgressCard detail={detail} />
      {detail.state === 'running' ? <OpenPositionForm trialId={detail.id} /> : <OpsCallout>{t('financeOps:paper.notRunning')}</OpsCallout>}
      <PositionsCard detail={detail} />
      <TradesCard trades={detail.trades} />
    </div>
  );
}

export function PaperTrialView() {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const listQ = usePaperTrials();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const trials = listQ.data ?? [];
  const activeId = selectedId ?? trials[0]?.id ?? null;
  return (
    <div className="ops-stack">
      <OpsCard
        title={t('financeOps:paper.trialsTitle')}
        subtitle={t('financeOps:paper.trialsSub')}
        actions={<OpsBadge>{trials.length}</OpsBadge>}
      >
        {listQ.isLoading ? (
          <OpsLoading label={t('financeOps:common.loading')} />
        ) : listQ.error ? (
          <OpsError message={errorMessage(listQ.error)} onRetry={() => void listQ.refetch()} retryLabel={t('financeOps:common.retry')} />
        ) : !trials.length ? (
          <OpsEmpty>{t('financeOps:paper.trialsEmpty')}</OpsEmpty>
        ) : (
          <div className="ops-list">
            {trials.map((trial) => (
              <button
                key={trial.id}
                type="button"
                className={`ops-item is-clickable${trial.id === activeId ? ' is-active' : ''}`}
                aria-current={trial.id === activeId}
                onClick={() => setSelectedId(trial.id)}
              >
                <div className="ops-row is-between">
                  <div className="ops-row">
                    <span style={{ fontWeight: 600, fontSize: '0.85rem' }}>{paperTrialTitle(trial.name, trial.template, t)}</span>
                    {labelOf(TRIAL_TEMPLATE_KEYS, trial.template, t) !== paperTrialTitle(trial.name, trial.template, t) ? (
                      <OpsBadge>{labelOf(TRIAL_TEMPLATE_KEYS, trial.template, t)}</OpsBadge>
                    ) : null}
                    <OpsBadge tone={stateTone(trial.state)}>{labelOf(PAPER_STATE_KEYS, trial.state, t)}</OpsBadge>
                  </div>
                  <span className="ops-small ops-muted">{dt(trial.created_at)}</span>
                </div>
                <div className="ops-row" style={{ marginTop: 6 }}>
                  {trial.symbols.map((symbol) => (
                    <span key={symbol} className="ops-chip ops-mono">{symbol}</span>
                  ))}
                </div>
              </button>
            ))}
          </div>
        )}
      </OpsCard>
      <PaperCreateForm onCreated={(trial) => setSelectedId(trial.id)} />
      {activeId && <PaperDetail key={activeId} trialId={activeId} />}
    </div>
  );
}
