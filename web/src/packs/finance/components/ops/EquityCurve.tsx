/**
 * Net equity curve for a validation run, drawn with the app's own
 * lightweight-charts (the chart library the Market View already uses).
 *
 * The series, its last-value marker and the summary text share one tone:
 * a final value below 1.0 is a loss and is drawn in the loss colour.
 */
import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { ColorType, CrosshairMode, LineSeries, createChart, type IChartApi, type Time } from 'lightweight-charts';
import { removeChartAfterCleanups } from '../../chartTeardown';
import type { EquityPoint } from '../../hooks/financeOpsApi';
import { useOpsFormatters } from './OpsParts';

function cssColor(el: HTMLElement, name: string, fallback: string): string {
  const value = getComputedStyle(el).getPropertyValue(name).trim();
  return value || fallback;
}

function utcDate(time: number): string {
  return new Date(time * 1000).toISOString().slice(0, 10);
}

export function EquityCurve({
  points,
  dated,
  rangeStart,
  rangeEnd,
}: {
  points: readonly EquityPoint[];
  dated: boolean;
  /** Real window labels when the backend only stored an undated series. */
  rangeStart?: string;
  rangeEnd?: string;
}) {
  const { t } = useTranslation();
  const { signedPct } = useOpsFormatters();
  const ref = useRef<HTMLDivElement>(null);
  const last = points.length ? points[points.length - 1].value : 1;
  const tone = last > 1 ? 'profit' : last < 1 ? 'loss' : 'neutral';
  const startLabel = dated && points.length ? utcDate(points[0].time) : rangeStart ?? '';
  const endLabel = dated && points.length ? utcDate(points[points.length - 1].time) : rangeEnd ?? '';

  useEffect(() => {
    const el = ref.current;
    if (!el || points.length < 2) return;
    const lineColor =
      tone === 'profit'
        ? cssColor(el, '--color-profit', '#3FB950')
        : tone === 'loss'
          ? cssColor(el, '--color-loss', '#F85149')
          : cssColor(el, '--color-text-secondary', '#9B9FA6');
    const chart: IChartApi = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: 'rgba(0,0,0,0)' },
        textColor: cssColor(el, '--color-text-tertiary', '#9B9FA6'),
        fontFamily: cssColor(el, '--font-mono', 'ui-monospace, monospace'),
        fontSize: 11,
      },
      grid: {
        vertLines: { visible: false },
        horzLines: { color: cssColor(el, '--color-border-muted', 'rgba(128,128,128,0.14)') },
      },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.12, bottom: 0.1 } },
      timeScale: { borderVisible: false, timeVisible: false, secondsVisible: false, visible: dated, fixLeftEdge: true, fixRightEdge: true },
      crosshair: { mode: CrosshairMode.Magnet },
      handleScroll: false,
      handleScale: false,
    });
    const series = chart.addSeries(LineSeries, {
      color: lineColor,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerVisible: true,
      priceFormat: { type: 'price', precision: 4, minMove: 0.0001 },
    });
    series.setData(points.map((p) => ({ time: p.time as Time, value: p.value })));
    chart.timeScale().fitContent();
    return () => removeChartAfterCleanups(chart);
  }, [points, dated, tone]);

  if (points.length < 2) return null;
  return (
    <div className="ops-chart-wrap">
      <div ref={ref} className="ops-chart" role="img" aria-label={t('financeOps:common.equityChart')} />
      <div className="ops-chart-axis">
        <span className="ops-chart-tick is-start" data-testid="equity-range-start">{startLabel}</span>
        <span className={`ops-chart-last is-${tone}`} data-testid="equity-last">
          {t('financeOps:validation.curveLast', { value: last.toFixed(4), pct: signedPct(last - 1, 2) })}
        </span>
        <span className="ops-chart-tick is-end" data-testid="equity-range-end">{endLabel}</span>
      </div>
    </div>
  );
}
