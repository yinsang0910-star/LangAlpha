/** 策略与复盘：策略试炼列表、五层验证详情与新建试炼。 */
import { useState, type FormEvent } from 'react';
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

const TEMPLATE_LABELS: Record<string, string> = { trend: '趋势跟踪', breakout: '突破' };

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
  const n = (key: string): number | undefined => {
    const v = metrics[key];
    return typeof v === 'number' && Number.isFinite(v) ? v : undefined;
  };
  const items: { label: string; value: string }[] = [];
  const trades = n('n_trades');
  if (trades !== undefined) items.push({ label: '交易次数', value: String(Math.round(trades)) });
  const totalReturn = n('total_return');
  if (totalReturn !== undefined) items.push({ label: '总收益率', value: formatPct(totalReturn) });
  const finalEquity = n('final_equity');
  if (finalEquity !== undefined) items.push({ label: '期末权益', value: formatMoney(finalEquity) });
  const maxDd = n('max_drawdown');
  if (maxDd !== undefined) items.push({ label: '最大回撤', value: formatPct(maxDd) });
  const winRate = n('win_rate');
  if (winRate !== undefined) items.push({ label: '胜率', value: formatPct(winRate) });
  const netPnl = n('total_net_pnl');
  if (netPnl !== undefined) items.push({ label: '净盈亏', value: formatMoney(netPnl) });
  const fees = n('total_fees');
  if (fees !== undefined) items.push({ label: '手续费', value: formatMoney(fees) });
  const slippage = n('total_slippage');
  if (slippage !== undefined) items.push({ label: '滑点成本', value: formatMoney(slippage) });
  const impact = n('total_impact');
  if (impact !== undefined) items.push({ label: '冲击成本', value: formatMoney(impact) });
  const meanNet = n('mean_net_return');
  if (meanNet !== undefined) items.push({ label: '平均单笔净收益', value: formatPct(meanNet) });
  const meanGross = n('mean_gross_return');
  if (meanGross !== undefined) items.push({ label: '平均单笔毛收益', value: formatPct(meanGross) });

  if (!items.length) return <EmptyBlock title="本次运行没有产出指标" />;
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
  if (run.status === 'failed') {
    return (
      <div className="aod-list">
        <div className="aod-state aod-state--error" role="alert">
          <span className="min-w-0 break-words">运行失败：{run.error ?? '未知错误'}</span>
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
          <div className="aod-row-title">第 {run.run_no} 次运行 · {runStatusLabel(run.status)}</div>
          <div className="aod-row-sub">完成于 {formatDateTime(run.finished_at ?? run.created_at)}</div>
        </div>
        <div className="aod-row-meta">
          <Badge tone={passed ? 'good' : 'bad'}>{passed ? '五层验证通过' : '五层验证未通过'}</Badge>
          {insufficient.length > 0 && <Badge tone="warn">数据不足：{insufficient.join('、')}</Badge>}
        </div>
      </div>

      {reasons.length > 0 && (
        <div className="aod-layer">
          <div className="aod-layer-head">
            <span className="aod-layer-name">未通过原因</span>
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
                <span className="aod-layer-name">{layerLabel(key)}</span>
                <Badge tone={layerStatusTone(status, passedLayer)}>{layerStatusLabel(status, passedLayer)}</Badge>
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
        <div className="aod-label" style={{ marginBottom: 8 }}>回测指标</div>
        <RunMetrics metrics={run.metrics ?? {}} />
      </div>
    </div>
  );
}

export default function StrategiesPage() {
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
      setNotice({ tone: 'ok', text: `已创建试炼「${created.name}」，可以点击“运行”开始验证。` });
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
        setNotice({ tone: 'warn', text: `运行失败：${run.error ?? '未知错误'}` });
      } else {
        const passed = run.verdict?.passed === true || run.layers?.passed === true;
        setNotice({ tone: passed ? 'ok' : 'warn', text: passed ? '运行完成：五层验证通过。' : '运行完成：五层验证未通过，请查看下方原因。' });
      }
      invalidateTrials();
    },
  });

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    setNotice(null);
    const trimmedName = name.trim();
    if (!trimmedName) return setFormError('请填写试炼名称。');
    const symbols = parseSymbols(symbolsText);
    if (symbols.length === 0) return setFormError('请至少填写一个标的代码，用逗号或空格分隔。');
    if (!startDate || !endDate) return setFormError('请填写开始和结束日期。');
    if (startDate > endDate) return setFormError('开始日期不能晚于结束日期。');
    const capitalValue = Number(capital);
    if (!Number.isFinite(capitalValue) || capitalValue <= 0) return setFormError('初始资金必须是大于 0 的数字。');
    let params: Record<string, unknown> = {};
    if (paramsText.trim()) {
      try {
        const parsed: unknown = JSON.parse(paramsText);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          return setFormError('策略参数必须是 JSON 对象，例如 {"ma_window": 20}。');
        }
        params = parsed as Record<string, unknown>;
      } catch {
        return setFormError('策略参数不是合法的 JSON。');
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

  const selectedSummary = trials.find((t) => t.id === effectiveId);

  return (
    <div className="aod-page">
      <PageHeader
        title="策略与复盘"
        description="策略试炼台账：新建试炼，运行回测并查看五层验证的逐层结论。"
        actions={
          <Button size="sm" onClick={() => setShowForm((v) => !v)}>
            <Plus className="mr-1 h-3.5 w-3.5" aria-hidden />
            {showForm ? '收起新建' : '新建试炼'}
          </Button>
        }
      />

      {notice && (
        <div className={notice.tone === 'ok' ? 'aod-notice' : 'aod-notice aod-notice--warn'} role="status">
          {notice.text}
        </div>
      )}

      {showForm && (
        <Panel title="新建试炼">
          <form onSubmit={handleSubmit} className="aod-list">
            <div className="aod-form-grid">
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-name">试炼名称</label>
                <input id="aod-trial-name" className="aod-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="例如 茅台趋势 2025" />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-template">策略模板</label>
                <select id="aod-trial-template" className="aod-input" value={template} onChange={(e) => setTemplate(e.target.value)}>
                  <option value="trend">trend · 趋势跟踪</option>
                  <option value="breakout">breakout · 突破</option>
                </select>
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-symbols">标的代码（逗号或空格分隔）</label>
                <input id="aod-trial-symbols" className="aod-input" value={symbolsText} onChange={(e) => setSymbolsText(e.target.value)} placeholder="例如 AAPL.US, 700.HK" />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-capital">初始资金</label>
                <input id="aod-trial-capital" className="aod-input" type="number" min="1" step="any" value={capital} onChange={(e) => setCapital(e.target.value)} />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-start">开始日期</label>
                <input id="aod-trial-start" className="aod-input" type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
              </div>
              <div className="aod-field">
                <label className="aod-label" htmlFor="aod-trial-end">结束日期</label>
                <input id="aod-trial-end" className="aod-input" type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
              </div>
              <div className="aod-field aod-field--wide">
                <label className="aod-label" htmlFor="aod-trial-params">策略参数（JSON 对象，留空使用模板默认值）</label>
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
              <div className="aod-form-error" role="alert">创建失败：{errorText(createMutation.error)}</div>
            )}
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={createMutation.isPending}>
                {createMutation.isPending ? '创建中…' : '创建试炼'}
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setShowForm(false)}>
                取消
              </Button>
            </div>
          </form>
        </Panel>
      )}

      <div className="aod-grid aod-grid--2" style={{ alignItems: 'start' }}>
        <Panel title="试炼列表">
          {trialsQuery.isPending ? (
            <LoadingBlock label="正在加载试炼…" />
          ) : trialsQuery.isError ? (
            <ErrorBlock message={`试炼列表加载失败：${errorText(trialsQuery.error)}`} onRetry={() => void trialsQuery.refetch()} />
          ) : trials.length === 0 ? (
            <EmptyBlock title="还没有策略试炼" hint="点击右上角“新建试炼”，填写标的与日期区间后创建。" />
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
                      {TEMPLATE_LABELS[trial.template] ?? trial.template} · {trial.symbols.join('、')} · {trial.start_date} ~ {trial.end_date}
                    </div>
                  </div>
                  <div className="aod-row-meta">
                    <Badge tone={stateTone(trial.state)}>{trialStateLabel(trial.state)}</Badge>
                  </div>
                </button>
              ))}
            </div>
          )}
        </Panel>

        <Panel
          title="试炼详情"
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
                {runMutation.isPending ? '运行中…' : '运行'}
              </Button>
            )
          }
        >
          {!effectiveId ? (
            <EmptyBlock title="请选择或新建一个试炼" hint="选中后这里会显示五层验证结果与回测指标。" />
          ) : detailQuery.isPending ? (
            <LoadingBlock label="正在加载试炼详情…" />
          ) : detailQuery.isError ? (
            <ErrorBlock message={`试炼详情加载失败：${errorText(detailQuery.error)}`} onRetry={() => void detailQuery.refetch()} />
          ) : detail ? (
            <div className="aod-list">
              <div className="aod-row">
                <div className="aod-row-main">
                  <div className="aod-row-title">{detail.name}</div>
                  <div className="aod-row-sub">
                    {TEMPLATE_LABELS[detail.template] ?? detail.template} · 初始资金 {formatMoney(detail.initial_capital)} · {detail.start_date} ~ {detail.end_date}
                  </div>
                </div>
                <div className="aod-row-meta">
                  <Badge tone={stateTone(detail.state)}>{trialStateLabel(detail.state)}</Badge>
                </div>
              </div>
              {selectedSummary && selectedSummary.params && Object.keys(selectedSummary.params).length > 0 && (
                <pre className="aod-code">{JSON.stringify(selectedSummary.params, null, 2)}</pre>
              )}
              {runMutation.isError && (
                <div className="aod-state aod-state--error" role="alert">
                  <span className="min-w-0 break-words">运行请求失败：{errorText(runMutation.error)}</span>
                </div>
              )}
              {!detail.runs?.length ? (
                <EmptyBlock title="尚未运行" hint="点击“运行”执行回测与五层验证，结果会保存在这里。" />
              ) : (
                <>
                  {latestRun && <RunDetail run={latestRun} />}
                  {olderRuns.length > 0 && (
                    <div>
                      <div className="aod-label" style={{ marginBottom: 8 }}>历史运行（{olderRuns.length}）</div>
                      <div className="aod-list">
                        {olderRuns.map((run) => (
                          <div key={run.id} className="aod-row">
                            <div className="aod-row-main">
                              <div className="aod-row-title">第 {run.run_no} 次 · {runStatusLabel(run.status)}</div>
                              <div className="aod-row-sub">{formatDateTime(run.finished_at ?? run.created_at)}</div>
                            </div>
                            <div className="aod-row-meta">
                              {run.status === 'failed' ? (
                                <Badge tone="bad">失败</Badge>
                              ) : (
                                <Badge tone={run.verdict?.passed ? 'good' : 'bad'}>
                                  {run.verdict?.passed ? '通过' : '未通过'}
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
            <EmptyBlock title="暂无试炼详情" />
          )}
        </Panel>
      </div>
    </div>
  );
}
