/** 策略与复盘：策略试炼列表、五层验证详情与新建试炼。 */
import { useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Play, Plus } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  createTrial,
  getTrial,
  listTrials,
  runTrial,
  type LayerResult,
  type TrialDetail,
  type TrialRun,
} from '@/api/aodink';
import {Badge, EmptyBlock, ErrorBlock, LoadingBlock, PageHeader, Panel} from './parts';
import {
  LAYER_ORDER,
  formatDateTime,
  formatMoney,
  formatPct,
  layerLabel,
  layerStatusLabel,
  layerStatusTone,
  runStatusLabel,
  trialStateLabel, errorText } from './labels';
import type { TFn } from '@/lib/elapsed';

const TEMPLATE_LABELS: Record<string, string> = {
  trend: 'aodink:strategies.template.trend',
  breakout: 'aodink:strategies.template.breakout',
};

const templateLabel = (template: string, t: TFn): string => {
  const key = TEMPLATE_LABELS[template];
  return key ? t(key) : template;
};

const TEMPLATE_PARAM_HINT: Record<string, string> = {
  trend: '{"ma_window": 20, "lookback": 20, "min_return": 0.03, "target_weight": 1.0}',
  breakout: '{"breakout_window": 20, "volume_ratio": 1.5, "stop_loss": 0.05, "take_profit": 0.15}',
};

const stateTone = (state: string): 'good' | 'bad' | 'warn' | 'info' | 'neutral' => {
  if (state === 'validated') return 'good';
  if (state === 'rejected' || state === 'retired') return 'bad';
  if (state === 'backtesting') return 'info';
  if (state === 'paper' || state === 'promoted') return 'good';
  return 'neutral';
};

function parseSymbols(text: string): string[] {
  return text
    .split(/[\s,，、;；]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

interface RunMetricsProps {
  metrics: Record<string, unknown>;
}

function RunMetrics({ metrics }: RunMetricsProps) {
  const { t } = useTranslation();
  const n = (key: string): number | undefined => {
    const v = metrics[key];
    return typeof v === 'number' && Number.isFinite(v) ? v : undefined;
  };
  const items: { label: string; value: string }[] = [];
  const trades = n('n_trades');
  if (trades !== undefined) items.push({ label: t('aodink:strategies.metric.nTrades'), value: String(Math.round(trades)) });
  const totalReturn = n('total_return');
  if (totalReturn !== undefined) items.push({ label: t('aodink:strategies.metric.totalReturn'), value: formatPct(totalReturn) });
  const finalEquity = n('final_equity');
  if (finalEquity !== undefined) items.push({ label: t('aodink:strategies.metric.finalEquity'), value: formatMoney(finalEquity) });
  const maxDd = n('max_drawdown');
  if (maxDd !== undefined) items.push({ label: t('aodink:strategies.metric.maxDrawdown'), value: formatPct(maxDd) });
  const winRate = n('win_rate');
  if (winRate !== undefined) items.push({ label: t('aodink:strategies.metric.winRate'), value: formatPct(winRate) });
  const netPnl = n('total_net_pnl');
  if (netPnl !== undefined) items.push({ label: t('aodink:strategies.metric.netPnl'), value: formatMoney(netPnl) });
  const fees = n('total_fees');
  if (fees !== undefined) items.push({ label: t('aodink:strategies.metric.fees'), value: formatMoney(fees) });
  const slippage = n('total_slippage');
  if (slippage !== undefined) items.push({ label: t('aodink:strategies.metric.slippage'), value: formatMoney(slippage) });
  const impact = n('total_impact');
  if (impact !== undefined) items.push({ label: t('aodink:strategies.metric.impact'), value: formatMoney(impact) });
  const meanNet = n('mean_net_return');
  if (meanNet !== undefined) items.push({ label: t('aodink:strategies.metric.meanNet'), value: formatPct(meanNet) });
  const meanGross = n('mean_gross_return');
  if (meanGross !== undefined) items.push({ label: t('aodink:strategies.metric.meanGross'), value: formatPct(meanGross) });

  if (!items.length) return <EmptyBlock title={t('aodink:strategies.noMetrics')} />;
  return (
    <div className="aod-metrics">
      {items.map((item) => (
        <div key={item.label} className="aod-metric">
          <div className="aod-metric-label">{item.label}</div>
          <div className="aod-metric-value">{item.value}</div>
        </div>
      ))}
    </div>
  );
}

function asLayer(value: unknown): LayerResult | null {
  if (value && typeof value === 'object' && !Array.isArray(value)) return value as LayerResult;
  return null;
}

function RunDetail({ run }: { run: TrialRun }) {
  const { t } = useTranslation();
  if (run.status === 'failed') {
    return (
      <div className="aod-list">
        <div className="aod-state aod-state--error" role="alert">
          <span className="min-w-0 break-words">
            {t('aodink:strategies.runError', { error: run.error ?? t('aodink:common.unknown') })}
          </span>
        </div>
      </div>
    );
  }
  const passed = run.verdict?.passed === true || run.layers?.passed === true;
  const reasons = run.verdict?.reasons ?? [];
  const insufficient = run.verdict?.insufficient_layers ?? [];
  return (
    <div className="aod-list">
      <div className="aod-row">
        <div className="aod-row-main">
          <div className="aod-row-title">
            {t('aodink:strategies.runHead', { no: run.run_no, status: runStatusLabel(run.status, t) })}
          </div>
          <div className="aod-row-sub">
            {t('aodink:strategies.finishedAt', { time: formatDateTime(run.finished_at ?? run.created_at) })}
          </div>
        </div>
        <div className="aod-row-meta">
          <Badge tone={passed ? 'good' : 'bad'}>
            {passed ? t('aodink:strategies.verdictPassed') : t('aodink:strategies.verdictFailed')}
          </Badge>
          {insufficient.length > 0 && (
            <Badge tone="warn">{t('aodink:strategies.insufficientLayers', { layers: insufficient.join('、') })}</Badge>
          )}
        </div>
      </div>

      {reasons.length > 0 && (
        <div className="aod-layer">
          <div className="aod-layer-head">
            <span className="aod-layer-name">{t('aodink:strategies.failedReasons')}</span>
          </div>
          <ul className="aod-layer-reasons">
            {reasons.map((reason, i) => (
              <li key={i}>{reason}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="aod-metrics">
        {LAYER_ORDER.map((key) => {
          const layer = asLayer(run.layers?.[key]);
          const passedLayer = layer?.passed;
          const status = layer?.status;
          const layerReasons = layer?.reasons ?? [];
          return (
            <div key={key} className="aod-layer">
              <div className="aod-layer-head">
                <span className="aod-layer-name">{layerLabel(key, t)}</span>
                <Badge tone={layerStatusTone(status, passedLayer)}>{layerStatusLabel(status, passedLayer, t)}</Badge>
              </div>
              {layerReasons.length > 0 && (
                <ul className="aod-layer-reasons">
                  {layerReasons.map((reason, i) => (
                    <li key={i}>{reason}</li>
                  ))}
                </ul>
              )}
            </div>
          );
        })}
      </div>

      <div>
        <div className="aod-label" style={{ marginBottom: 8 }}>{t('aodink:strategies.metricsTitle')}</div>
        <RunMetrics metrics={run.metrics ?? {}} />
      </div>
    </div>
  );
}

export default function StrategiesPage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'warn'; text: string } | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [showForm, setShowForm] = useState(false);

  const [name, setName] = useState('');
  const [template, setTemplate] = useState('trend');
  const [paramsText, setParamsText] = useState('');
  const [symbolsText, setSymbolsText] = useState('');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [capital, setCapital] = useState('100000');

  const trialsQuery = useQuery({
    queryKey: ['aodink', 'trials'],
    queryFn: () => listTrials(),
  });

  const trials = trialsQuery.data ?? [];
  const effectiveId = selectedId ?? trials[0]?.id ?? null;

  const detailQuery = useQuery({
    queryKey: ['aodink', 'trial', effectiveId],
    queryFn: () => getTrial(effectiveId as string),
    enabled: !!effectiveId,
  });

  const invalidateTrials = () => {
    void queryClient.invalidateQueries({ queryKey: ['aodink', 'trials'] });
    void queryClient.invalidateQueries({ queryKey: ['aodink', 'trial'] });
  };

  const createMutation = useMutation({
    mutationFn: createTrial,
    onSuccess: (created: TrialDetail) => {
      setNotice({ tone: 'ok', text: t('aodink:strategies.created', { name: created.name }) });
      setSelectedId(created.id);
      setShowForm(false);
      setFormError(null);
      setName('');
      setParamsText('');
      setSymbolsText('');
      invalidateTrials();
    },
  });

  const runMutation = useMutation({
    mutationFn: runTrial,
    onSuccess: (run) => {
      if (run.status === 'failed') {
        setNotice({
          tone: 'warn',
          text: t('aodink:strategies.runFailed', { error: run.error ?? t('aodink:common.unknown') }),
        });
      } else {
        const passed = run.verdict?.passed === true || run.layers?.passed === true;
        setNotice({
          tone: passed ? 'ok' : 'warn',
          text: passed ? t('aodink:strategies.runPassed') : t('aodink:strategies.runFailedNotice'),
        });
      }
      invalidateTrials();
    },
  });

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    setNotice(null);
    const trimmedName = name.trim();
    if (!trimmedName) return setFormError(t('aodink:strategies.errorName'));
    const symbols = parseSymbols(symbolsText);
    if (symbols.length === 0) return setFormError(t('aodink:strategies.errorSymbols'));
    if (!startDate || !endDate) return setFormError(t('aodink:strategies.errorDates'));
    if (startDate > endDate) return setFormError(t('aodink:strategies.errorDateOrder'));
    const capitalValue = Number(capital);
    if (!Number.isFinite(capitalValue) || capitalValue <= 0) return setFormError(t('aodink:strategies.errorCapital'));
    let params: Record<string, unknown> = {};
    if (paramsText.trim()) {
      try {
        const parsed: unknown = JSON.parse(paramsText);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          return setFormError(t('aodink:strategies.errorParamsObject'));
        }
        params = parsed as Record<string, unknown>;
      } catch {
        return setFormError(t('aodink:strategies.errorParamsJson'));
      }
    }
    createMutation.mutate({
      name: trimmedName,
      template,
      params,
      symbols,
      start_date: startDate,
      end_date: endDate,
      initial_capital: capitalValue,
    });
  };

  const detail = detailQuery.data;
  const latestRun = detail?.runs?.[0];
  const olderRuns = detail?.runs?.slice(1) ?? [];

  const selectedSummary = trials.find((item) => item.id === effectiveId);

  return (
    <div className="aod-page">
      <PageHeader
        title={t('aodink:strategies.title')}
        description={t('aodink:strategies.description')}
        actions={
          <Button size="sm" onClick={() => setShowForm((v) => !v)}>
            <Plus className="mr-1 h-3.5 w-3.5" aria-hidden />
            {showForm ? t('aodink:strategies.collapseForm') : t('aodink:strategies.newTrial')}
          </Button>
        }
      />

      {notice && (
        <div className={notice.tone === 'ok' ? 'aod-notice' : 'aod-notice aod-notice--warn'} role="status">
          {notice.text}
        </div>
      )}

      {showForm && (
        <Panel title={t('aodink:strategies.formTitle')}>
          <form onSubmit={handleSubmit} className="aod-list">
            <div className="aod-form-grid">
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-name">{t('aodink:strategies.nameLabel')}</label>
                <input
                  id="aod-trial-name"
                  className="aod-input"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={t('aodink:strategies.namePlaceholder')}
                />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-template">{t('aodink:strategies.templateLabel')}</label>
                <select id="aod-trial-template" className="aod-input" value={template} onChange={(e) => setTemplate(e.target.value)}>
                  <option value="trend">{t('aodink:strategies.templateOption.trend')}</option>
                  <option value="breakout">{t('aodink:strategies.templateOption.breakout')}</option>
                </select>
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-symbols">{t('aodink:strategies.symbolsLabel')}</label>
                <input
                  id="aod-trial-symbols"
                  className="aod-input"
                  value={symbolsText}
                  onChange={(e) => setSymbolsText(e.target.value)}
                  placeholder={t('aodink:strategies.symbolsPlaceholder')}
                />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-capital">{t('aodink:strategies.capitalLabel')}</label>
                <input
                  id="aod-trial-capital"
                  className="aod-input"
                  type="number"
                  min="1"
                  step="any"
                  value={capital}
                  onChange={(e) => setCapital(e.target.value)}
                />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-start">{t('aodink:strategies.startLabel')}</label>
                <input
                  id="aod-trial-start"
                  className="aod-input"
                  type="date"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-end">{t('aodink:strategies.endLabel')}</label>
                <input
                  id="aod-trial-end"
                  className="aod-input"
                  type="date"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                />
              </div>
              <div className="aod-field aod-field--wide">
                <label className="aod-label" htmlFor="aod-trial-params">{t('aodink:strategies.paramsLabel')}</label>
                <textarea
                  id="aod-trial-params"
                  className="aod-textarea"
                  value={paramsText}
                  onChange={(e) => setParamsText(e.target.value)}
                  placeholder={TEMPLATE_PARAM_HINT[template] ?? '{}'}
                  spellCheck={false}
                />
              </div>
            </div>
            {formError && <div className="aod-form-error" role="alert">{formError}</div>}
            {createMutation.isError && (
              <div className="aod-form-error" role="alert">
                {t('aodink:strategies.createFailed', {
                  error: errorText(createMutation.error, t('aodink:common.requestFailed')),
                })}
              </div>
            )}
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={createMutation.isPending}>
                {createMutation.isPending ? t('aodink:strategies.creating') : t('aodink:strategies.create')}
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setShowForm(false)}>
                {t('aodink:strategies.cancel')}
              </Button>
            </div>
          </form>
        </Panel>
      )}

      <div className="aod-grid aod-grid--2" style={{ alignItems: 'start' }}>
        <Panel title={t('aodink:strategies.trialsTitle')}>
          {trialsQuery.isPending ? (
            <LoadingBlock label={t('aodink:strategies.loadingTrials')} />
          ) : trialsQuery.isError ? (
            <ErrorBlock
              message={t('aodink:strategies.trialsFailed', {
                error: errorText(trialsQuery.error, t('aodink:common.requestFailed')),
              })}
              onRetry={() => void trialsQuery.refetch()}
            />
          ) : trials.length === 0 ? (
            <EmptyBlock title={t('aodink:strategies.noTrials')} hint={t('aodink:strategies.noTrialsHint')} />
          ) : (
            <div className="aod-list">
              {trials.map((trial) => (
                <button
                  key={trial.id}
                  type="button"
                  className={`aod-row aod-row--interactive${trial.id === effectiveId ? ' aod-row--selected' : ''}`}
                  onClick={() => {
                    setSelectedId(trial.id);
                    setNotice(null);
                  }}
                >
                  <div className="aod-row-main">
                    <div className="aod-row-title">{trial.name}</div>
                    <div className="aod-row-sub">
                      {t('aodink:strategies.trialRowSub', {
                        template: templateLabel(trial.template, t),
                        symbols: trial.symbols.join('、'),
                        start: trial.start_date,
                        end: trial.end_date,
                      })}
                    </div>
                  </div>
                  <div className="aod-row-meta">
                    <Badge tone={stateTone(trial.state)}>{trialStateLabel(trial.state, t)}</Badge>
                  </div>
                </button>
              ))}
            </div>
          )}
        </Panel>

        <Panel
          title={t('aodink:strategies.detailTitle')}
          actions={
            effectiveId && (
              <Button
                size="sm"
                onClick={() => {
                  setNotice(null);
                  runMutation.mutate(effectiveId);
                }}
                disabled={runMutation.isPending}
              >
                <Play className="mr-1 h-3.5 w-3.5" aria-hidden />
                {runMutation.isPending ? t('aodink:strategies.running') : t('aodink:strategies.run')}
              </Button>
            )
          }
        >
          {!effectiveId ? (
            <EmptyBlock title={t('aodink:strategies.pickTrial')} hint={t('aodink:strategies.pickTrialHint')} />
          ) : detailQuery.isPending ? (
            <LoadingBlock label={t('aodink:strategies.loadingDetail')} />
          ) : detailQuery.isError ? (
            <ErrorBlock
              message={t('aodink:strategies.detailFailed', {
                error: errorText(detailQuery.error, t('aodink:common.requestFailed')),
              })}
              onRetry={() => void detailQuery.refetch()}
            />
          ) : detail ? (
            <div className="aod-list">
              <div className="aod-row">
                <div className="aod-row-main">
                  <div className="aod-row-title">{detail.name}</div>
                  <div className="aod-row-sub">
                    {t('aodink:strategies.detailSub', {
                      template: templateLabel(detail.template, t),
                      capital: formatMoney(detail.initial_capital),
                      start: detail.start_date,
                      end: detail.end_date,
                    })}
                  </div>
                </div>
                <div className="aod-row-meta">
                  <Badge tone={stateTone(detail.state)}>{trialStateLabel(detail.state, t)}</Badge>
                </div>
              </div>
              {selectedSummary && selectedSummary.params && Object.keys(selectedSummary.params).length > 0 && (
                <pre className="aod-code">{JSON.stringify(selectedSummary.params, null, 2)}</pre>
              )}
              {runMutation.isError && (
                <div className="aod-state aod-state--error" role="alert">
                  <span className="min-w-0 break-words">
                    {t('aodink:strategies.runRequestFailed', {
                      error: errorText(runMutation.error, t('aodink:common.requestFailed')),
                    })}
                  </span>
                </div>
              )}
              {!detail.runs?.length ? (
                <EmptyBlock title={t('aodink:strategies.notRun')} hint={t('aodink:strategies.notRunHint')} />
              ) : (
                <>
                  {latestRun && <RunDetail run={latestRun} />}
                  {olderRuns.length > 0 && (
                    <div>
                      <div className="aod-label" style={{ marginBottom: 8 }}>
                        {t('aodink:strategies.history', { n: olderRuns.length })}
                      </div>
                      <div className="aod-list">
                        {olderRuns.map((run) => (
                          <div key={run.id} className="aod-row">
                            <div className="aod-row-main">
                              <div className="aod-row-title">
                                {t('aodink:strategies.runRow', { no: run.run_no, status: runStatusLabel(run.status, t) })}
                              </div>
                              <div className="aod-row-sub">{formatDateTime(run.finished_at ?? run.created_at)}</div>
                            </div>
                            <div className="aod-row-meta">
                              {run.status === 'failed' ? (
                                <Badge tone="bad">{t('aodink:strategies.failed')}</Badge>
                              ) : (
                                <Badge tone={run.verdict?.passed ? 'good' : 'bad'}>
                                  {run.verdict?.passed ? t('aodink:strategies.passed') : t('aodink:strategies.notPassed')}
                                </Badge>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          ) : (
            <EmptyBlock title={t('aodink:strategies.noDetail')} />
          )}
        </Panel>
      </div>
    </div>
  );
}
