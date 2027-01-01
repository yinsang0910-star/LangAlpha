/**
 * Five-layer strategy validation (L0–L4): create and run trials, read each
 * layer's status (pass / fail / insufficient / measurement_only) with its
 * reasons and gaps, and draw the net equity curve with lightweight-charts.
 */
import { useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  TRIAL_TEMPLATES,
  TRIAL_TEMPLATE_PARAMS,
  createValidationTrial,
  equityCurvePoints,
  errorMessage,
  layerStatus,
  runValidationTrial,
  type LayerStatus,
  type TrialRun,
  type ValidationLayer,
  type ValidationTrial,
} from '../../hooks/financeOpsApi';
import { opsKeys, useValidationTrial, useValidationTrials } from '../../hooks/useFinanceOps';
import { LAYER_STATUS_KEYS, TRIAL_STATE_KEYS, TRIAL_TEMPLATE_KEYS, labelOf } from './labels';
import { describeLayerGaps, describeRunGaps } from './validationReasons';
import { EquityCurve } from './EquityCurve';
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
  OpsSelect,
  OpsTextarea,
  useOpsFormatters,
  type BadgeTone,
} from './OpsParts';

const LAYERS = ['L0', 'L1', 'L2', 'L3', 'L4'] as const;
const LAYER_TITLE_KEYS: Record<(typeof LAYERS)[number], string> = {
  L0: 'financeOps:validation.layer.L0',
  L1: 'financeOps:validation.layer.L1',
  L2: 'financeOps:validation.layer.L2',
  L3: 'financeOps:validation.layer.L3',
  L4: 'financeOps:validation.layer.L4',
};

const OVERALL_KEYS: Record<string, string> = {
  pass: 'financeOps:labels.layer.pass',
  fail: 'financeOps:labels.layer.fail',
  insufficient: 'financeOps:labels.layer.insufficient',
  measurement_only: 'financeOps:labels.layer.measurement_only',
};

function statusTone(status: string): BadgeTone {
  if (status === 'pass') return 'success';
  if (status === 'fail') return 'danger';
  if (status === 'insufficient') return 'warn';
  if (status === 'measurement_only') return 'info';
  return 'neutral';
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

function TrialCreateForm({ onCreated }: { onCreated: (trial: ValidationTrial) => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [template, setTemplate] = useState<string>('trend');
  const [symbols, setSymbols] = useState('');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [initialCapital, setInitialCapital] = useState('');
  const [slippageBps, setSlippageBps] = useState('');
  const [impactBps, setImpactBps] = useState('');
  const [benchmark, setBenchmark] = useState('');
  const [paramsText, setParamsText] = useState('');
  const [feeConfigText, setFeeConfigText] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: createValidationTrial,
    onSuccess: (trial) => {
      void qc.invalidateQueries({ queryKey: opsKeys.validation() });
      onCreated(trial);
      setOpen(false);
    },
  });

  const submit = () => {
    setFormError(null);
    try {
      const trimmedName = name.trim();
      if (!trimmedName) throw new Error(t('financeOps:validation.nameRequired'));
      const list = splitList(symbols);
      if (!list.length) throw new Error(t('financeOps:validation.symbolsRequired'));
      if (!startDate || !endDate) throw new Error(t('financeOps:validation.datesRequired'));
      const capital = optNumber(initialCapital);
      if (capital === undefined || Number.isNaN(capital) || capital <= 0) throw new Error(t('financeOps:validation.capitalRequired'));
      const slip = optNumber(slippageBps);
      if (slip === undefined || Number.isNaN(slip) || slip < 0) throw new Error(t('financeOps:validation.costRequired'));
      const impact = optNumber(impactBps);
      if (impact === undefined || Number.isNaN(impact) || impact < 0) throw new Error(t('financeOps:validation.costRequired'));
      let params: unknown = {};
      try {
        params = paramsText.trim() ? JSON.parse(paramsText) : {};
      } catch {
        throw new Error(t('financeOps:common.invalidJson', { field: t('financeOps:validation.params') }));
      }
      if (!params || typeof params !== 'object' || Array.isArray(params)) {
        throw new Error(t('financeOps:common.expectObject', { field: t('financeOps:validation.params') }));
      }
      let feeConfig: unknown = {};
      try {
        feeConfig = feeConfigText.trim() ? JSON.parse(feeConfigText) : {};
      } catch {
        throw new Error(t('financeOps:common.invalidJson', { field: t('financeOps:validation.feeConfig') }));
      }
      if (!feeConfig || typeof feeConfig !== 'object' || Array.isArray(feeConfig)) {
        throw new Error(t('financeOps:common.expectObject', { field: t('financeOps:validation.feeConfig') }));
      }
      mutation.mutate({
        name: trimmedName,
        template,
        params: params as Record<string, unknown>,
        symbols: list,
        start_date: startDate,
        end_date: endDate,
        initial_capital: capital,
        fee_config: feeConfig as Record<string, unknown>,
        slippage_bps: slip,
        impact_bps: impact,
        ...(benchmark.trim() ? { benchmark: benchmark.trim() } : {}),
      });
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  const requiredParams = TRIAL_TEMPLATE_PARAMS[template as keyof typeof TRIAL_TEMPLATE_PARAMS] ?? [];
  return (
    <OpsCard
      title={t('financeOps:validation.createTitle')}
      subtitle={t('financeOps:validation.createSub')}
      actions={
        <OpsButton size="sm" variant="secondary" onClick={() => setOpen((v) => !v)}>
          {open ? t('financeOps:common.collapse') : t('financeOps:validation.createOpen')}
        </OpsButton>
      }
    >
      {!open ? (
        <p className="ops-small ops-muted" style={{ margin: 0 }}>{t('financeOps:validation.createHint')}</p>
      ) : (
        <div className="ops-stack">
          <div className="ops-form-grid">
            <OpsField label={t('financeOps:validation.name')}>
              <OpsInput value={name} onChange={(e) => setName(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:validation.template')}>
              <OpsSelect value={template} onChange={(e) => setTemplate(e.target.value)}>
                {TRIAL_TEMPLATES.map((item) => (
                  <option key={item} value={item}>{labelOf(TRIAL_TEMPLATE_KEYS, item, t)}</option>
                ))}
              </OpsSelect>
            </OpsField>
            <OpsField label={t('financeOps:validation.symbols')} hint={t('financeOps:common.commaHint')}>
              <OpsInput value={symbols} onChange={(e) => setSymbols(e.target.value)} placeholder="HK.00700, US.AAPL" />
            </OpsField>
            <OpsField label={t('financeOps:validation.startDate')}>
              <OpsInput type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:validation.endDate')}>
              <OpsInput type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:validation.initialCapital')}>
              <OpsInput type="number" inputMode="decimal" value={initialCapital} onChange={(e) => setInitialCapital(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:validation.slippageBps')}>
              <OpsInput type="number" inputMode="decimal" value={slippageBps} onChange={(e) => setSlippageBps(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:validation.impactBps')}>
              <OpsInput type="number" inputMode="decimal" value={impactBps} onChange={(e) => setImpactBps(e.target.value)} />
            </OpsField>
            <OpsField label={t('financeOps:validation.benchmark')} hint={t('financeOps:compare.optional')}>
              <OpsInput value={benchmark} onChange={(e) => setBenchmark(e.target.value)} placeholder="HK.02800" />
            </OpsField>
            <OpsField
              label={t('financeOps:validation.params')}
              wide
              hint={t('financeOps:validation.paramsHint', { keys: requiredParams.join(', ') })}
            >
              <OpsTextarea value={paramsText} onChange={(e) => setParamsText(e.target.value)} placeholder="{}" />
            </OpsField>
            <OpsField label={t('financeOps:validation.feeConfig')} wide hint={t('financeOps:validation.feeConfigHint')}>
              <OpsTextarea value={feeConfigText} onChange={(e) => setFeeConfigText(e.target.value)} placeholder="{}" />
            </OpsField>
          </div>
          {(formError || mutation.error) && <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>}
          <div className="ops-actions">
            <OpsButton variant="primary" busy={mutation.isPending} onClick={submit}>
              {mutation.isPending ? t('financeOps:validation.creating') : t('financeOps:validation.createSubmit')}
            </OpsButton>
          </div>
        </div>
      )}
    </OpsCard>
  );
}

function LayerRow({ name, layer }: { name: (typeof LAYERS)[number]; layer: ValidationLayer | undefined }) {
  const { t } = useTranslation();
  const status: LayerStatus | 'missing' = layerStatus(layer);
  const reasons = layer?.reasons ?? [];
  const gaps = layer?.gaps ?? {};
  const plain = describeLayerGaps(name, layer, t);
  return (
    <div className={`ops-layer is-${status}`}>
      <div className="ops-row is-between">
        <div className="ops-row">
          <span className="ops-mono" style={{ fontWeight: 600 }}>{name}</span>
          <span className="ops-card-title" style={{ fontSize: '0.85rem' }}>{t(LAYER_TITLE_KEYS[name])}</span>
        </div>
        <div className="ops-row">
          {status === 'measurement_only' && <OpsBadge tone="info">{t('financeOps:validation.measureOnlyBadge')}</OpsBadge>}
          <OpsBadge tone={statusTone(status)}>{t(LAYER_STATUS_KEYS[status])}</OpsBadge>
        </div>
      </div>
      {status === 'measurement_only' && (
        <div className="ops-small ops-muted" style={{ marginTop: 6 }}>{t('financeOps:validation.measureOnlyNote')}</div>
      )}
      {status === 'insufficient' && (
        <div className="ops-small ops-muted" style={{ marginTop: 6 }}>{t('financeOps:validation.insufficientNote')}</div>
      )}
      {plain.length > 0 && (
        <ul className="ops-reasons">
          {plain.map((line, i) => (
            <li key={i}>{line}</li>
          ))}
        </ul>
      )}
      {reasons.length > 0 && (
        <div style={{ marginTop: 8 }}>
          <OpsDetails summary={t('financeOps:validation.rawReasons')}>
            <OpsJson value={{ reasons, gaps }} maxHeight={180} />
          </OpsDetails>
        </div>
      )}
      {layer && layer.metrics && Object.keys(layer.metrics).length > 0 && (
        <details className="ops-details" style={{ marginTop: 8 }}>
          <summary>{t('financeOps:validation.layerMetrics')}</summary>
          <div style={{ marginTop: 8 }}>
            <OpsJson value={layer.metrics} maxHeight={160} />
          </div>
        </details>
      )}
    </div>
  );
}

function RunPanel({ run, rangeStart, rangeEnd }: { run: TrialRun; rangeStart?: string; rangeEnd?: string }) {
  const { t } = useTranslation();
  const { num, signedPct, dt } = useOpsFormatters();
  const metrics = run.metrics ?? {};
  const layers = (run.layers ?? {}) as Record<string, unknown>;
  const verdict = (run.verdict ?? {}) as Record<string, unknown>;
  const overall = typeof verdict.overall === 'string' ? verdict.overall : 'missing';
  const verdictReasons = Array.isArray(verdict.reasons) ? verdict.reasons.map(String) : [];
  const typedLayers = layers as Record<string, ValidationLayer | undefined>;
  const plainReasons = describeRunGaps(typedLayers, LAYERS, t);
  const curve = useMemo(() => equityCurvePoints(metrics), [metrics]);
  const numberOf = (key: string) => (typeof metrics[key] === 'number' ? (metrics[key] as number) : undefined);
  const pctOf = (key: string) => {
    const value = numberOf(key);
    return value === undefined ? '—' : signedPct(value, 2);
  };

  return (
    <div className="ops-stack">
      {run.status === 'failed' || run.error ? (
        <OpsCallout tone="danger">{run.error || t('financeOps:validation.runFailed')}</OpsCallout>
      ) : null}
      <div className="ops-row is-between">
        <div className="ops-row">
          <OpsBadge tone={run.status === 'completed' ? 'success' : run.status === 'failed' ? 'danger' : 'neutral'}>
            {labelOf(TRIAL_STATE_KEYS, run.status, t)}
          </OpsBadge>
          <OpsBadge tone={statusTone(overall)}>
            {t('financeOps:validation.overall')}：{OVERALL_KEYS[overall] ? t(OVERALL_KEYS[overall]) : overall}
          </OpsBadge>
          <span className="ops-small ops-muted">{t('financeOps:validation.runNo', { no: run.run_no })}</span>
        </div>
        <span className="ops-small ops-muted">{dt(run.finished_at ?? run.created_at)}</span>
      </div>
      {plainReasons.length > 0 ? (
        <OpsCallout tone="warn">
          <strong>{t('financeOps:validation.verdictReasons')}</strong>
          <ul className="ops-reasons">
            {plainReasons.map((reason, i) => (
              <li key={i}>{reason}</li>
            ))}
          </ul>
        </OpsCallout>
      ) : verdictReasons.length > 0 && overall !== 'pass' ? (
        <OpsCallout tone="warn">{t('financeOps:validation.reasonsInRaw')}</OpsCallout>
      ) : null}
      {verdictReasons.length > 0 && (
        <OpsDetails summary={t('financeOps:validation.rawReasons')}>
          <OpsJson value={{ reasons: verdictReasons, raw: Object.fromEntries(LAYERS.map((n) => [n, typedLayers[n]?.reasons ?? []])) }} maxHeight={200} />
        </OpsDetails>
      )}

      <div className="ops-grid">
        <OpsMetric label={t('financeOps:validation.totalReturn')} value={pctOf('total_return')} tone={(numberOf('total_return') ?? 0) > 0 ? 'profit' : (numberOf('total_return') ?? 0) < 0 ? 'loss' : undefined} />
        <OpsMetric label={t('financeOps:validation.maxDrawdown')} value={numberOf('max_drawdown') === undefined ? '—' : `${num((numberOf('max_drawdown') ?? 0) * 100, 2)}%`} />
        <OpsMetric label={t('financeOps:validation.netPnl')} value={num(numberOf('total_net_pnl'), 2)} />
        <OpsMetric label={t('financeOps:validation.trades')} value={numberOf('n_trades') === undefined ? '—' : String(numberOf('n_trades'))} />
        <OpsMetric label={t('financeOps:validation.winRate')} value={pctOf('win_rate')} />
        <OpsMetric label={t('financeOps:validation.fees')} value={num(numberOf('total_fees'), 2)} />
        <OpsMetric label={t('financeOps:validation.slippage')} value={num(numberOf('total_slippage'), 2)} />
        <OpsMetric label={t('financeOps:validation.impact')} value={num(numberOf('total_impact'), 2)} />
      </div>

      <OpsCard title={t('financeOps:validation.curveTitle')} subtitle={t('financeOps:validation.curveSub')}>
        {curve.points.length >= 2 ? (
          <>
            <EquityCurve points={curve.points} dated={curve.dated} rangeStart={rangeStart} rangeEnd={rangeEnd} />
            <div className="ops-chart-note">
              {t('financeOps:validation.curveNote', { count: curve.points.length })}
            </div>
          </>
        ) : (
          <OpsEmpty>{t('financeOps:validation.curveEmpty')}</OpsEmpty>
        )}
      </OpsCard>

      <div className="ops-stack">
        <div className="ops-row is-between">
          <h3 className="ops-card-title">{t('financeOps:validation.layersTitle')}</h3>
          <OpsBadge>{t('financeOps:validation.layersSub')}</OpsBadge>
        </div>
        {LAYERS.map((name) => (
          <LayerRow key={name} name={name} layer={layers[name] as ValidationLayer | undefined} />
        ))}
      </div>

      <OpsDetails summary={t('financeOps:validation.rawMetrics')}>
        <OpsJson value={metrics} maxHeight={260} />
      </OpsDetails>
    </div>
  );
}

function TrialDetail({ trialId }: { trialId: string }) {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const qc = useQueryClient();
  const detailQ = useValidationTrial(trialId);
  const [asOf, setAsOf] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const runMut = useMutation({
    mutationFn: (payload: { id: string; asOf?: string }) => runValidationTrial(payload.id, payload.asOf),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: opsKeys.validation() });
    },
  });

  const detail = detailQ.data;
  const runs = detail?.runs ?? [];
  const latest = runs[0];

  const submitRun = () => {
    setFormError(null);
    try {
      let iso: string | undefined;
      if (asOf) {
        const parsed = new Date(asOf);
        if (Number.isNaN(parsed.getTime())) throw new Error(t('financeOps:common.invalidDate'));
        iso = parsed.toISOString();
      }
      runMut.mutate({ id: trialId, asOf: iso });
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  if (detailQ.isLoading) return <OpsLoading label={t('financeOps:common.loading')} />;
  if (detailQ.error) return <OpsError message={errorMessage(detailQ.error)} onRetry={() => void detailQ.refetch()} retryLabel={t('financeOps:common.retry')} />;
  if (!detail) return null;

  return (
    <div className="ops-stack">
      <OpsCard
        title={detail.name}
        subtitle={t('financeOps:validation.trialMeta', {
          template: labelOf(TRIAL_TEMPLATE_KEYS, detail.template, t),
          symbols: detail.symbols.join(', '),
          start: detail.start_date,
          end: detail.end_date,
          capital: detail.initial_capital,
        })}
        actions={
          <div className="ops-actions">
            <OpsBadge>{labelOf(TRIAL_STATE_KEYS, detail.state, t)}</OpsBadge>
            <OpsField label={t('financeOps:validation.asOf')}>
              <OpsInput type="datetime-local" value={asOf} onChange={(e) => setAsOf(e.target.value)} />
            </OpsField>
            <OpsButton variant="primary" busy={runMut.isPending} onClick={submitRun}>
              {runMut.isPending ? t('financeOps:validation.running') : t('financeOps:validation.runSubmit')}
            </OpsButton>
          </div>
        }
      >
        <div className="ops-stack">
          <div className="ops-row">
            <span className="ops-small ops-muted">{t('financeOps:validation.updatedAt')} {dt(detail.updated_at)}</span>
            {detail.benchmark ? <span className="ops-chip">{t('financeOps:validation.benchmark')} {detail.benchmark}</span> : null}
            <span className="ops-chip">{t('financeOps:validation.slippageBps')} {detail.slippage_bps}</span>
            <span className="ops-chip">{t('financeOps:validation.impactBps')} {detail.impact_bps}</span>
          </div>
          {(formError || runMut.error) && <OpsCallout tone="danger">{formError || errorMessage(runMut.error)}</OpsCallout>}
          <OpsDetails summary={t('financeOps:validation.trialConfig')}>
            <OpsJson value={{ id: detail.id, params: detail.params, fee_config: detail.fee_config }} maxHeight={200} />
          </OpsDetails>
        </div>
      </OpsCard>

      {runs.length === 0 ? (
        <OpsEmpty>{t('financeOps:validation.noRuns')}</OpsEmpty>
      ) : (
        <>
          {runs.length > 1 && (
            <div className="ops-row">
              <span className="ops-small ops-muted">{t('financeOps:validation.runsCount', { count: runs.length })}</span>
            </div>
          )}
          {latest && <RunPanel key={latest.id} run={latest} rangeStart={detail.start_date} rangeEnd={detail.end_date} />}
        </>
      )}
    </div>
  );
}

export function ValidationView() {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const listQ = useValidationTrials();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const trials = listQ.data ?? [];
  const activeId = selectedId ?? trials[0]?.id ?? null;
  return (
    <div className="ops-stack">
      <OpsCard
        title={t('financeOps:validation.trialsTitle')}
        subtitle={t('financeOps:validation.trialsSub')}
        actions={<OpsBadge>{trials.length}</OpsBadge>}
      >
        {listQ.isLoading ? (
          <OpsLoading label={t('financeOps:common.loading')} />
        ) : listQ.error ? (
          <OpsError message={errorMessage(listQ.error)} onRetry={() => void listQ.refetch()} retryLabel={t('financeOps:common.retry')} />
        ) : !trials.length ? (
          <OpsEmpty>{t('financeOps:validation.trialsEmpty')}</OpsEmpty>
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
                    <span style={{ fontWeight: 600, fontSize: '0.85rem' }}>{trial.name}</span>
                    <OpsBadge>{labelOf(TRIAL_TEMPLATE_KEYS, trial.template, t)}</OpsBadge>
                    <OpsBadge tone={trial.state === 'completed' ? 'success' : trial.state === 'failed' ? 'danger' : 'neutral'}>
                      {labelOf(TRIAL_STATE_KEYS, trial.state, t)}
                    </OpsBadge>
                  </div>
                  <span className="ops-small ops-muted">{dt(trial.created_at)}</span>
                </div>
                <div className="ops-row" style={{ marginTop: 6 }}>
                  <div className="ops-chips">
                    {trial.symbols.map((symbol) => (
                      <span key={symbol} className="ops-chip ops-mono">{symbol}</span>
                    ))}
                  </div>
                  <span className="ops-small ops-muted">{trial.start_date} → {trial.end_date}</span>
                </div>
              </button>
            ))}
          </div>
        )}
      </OpsCard>
      <TrialCreateForm onCreated={(trial) => setSelectedId(trial.id)} />
      {activeId && <TrialDetail key={activeId} trialId={activeId} />}
    </div>
  );
}

