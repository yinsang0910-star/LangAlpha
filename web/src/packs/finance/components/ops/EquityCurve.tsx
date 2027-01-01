/**
 * Net equity curve for a validation run, drawn with the app's own
 * lightweight-charts (the chart library the Market View already uses).
 */
import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { ColorType, CrosshairMode, LineSeries, createChart, type IChartApi, type Time } from 'lightweight-charts';
import { removeChartAfterCleanups } from '../../chartTeardown';
import type { EquityPoint } from '../../hooks/financeOpsApi';

function cssColor(el: HTMLElement, name: string, fallback: string): string {
  const value = getComputedStyle(el).getPropertyValue(name).trim();
  return value || fallback;
}

export function EquityCurve({ points, dated }: { points: readonly EquityPoint[]; dated: boolean }) {
  const { t } = useTranslation();
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el || points.length < 2) return;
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
      color: cssColor(el, '--color-profit', '#3FB950'),
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerVisible: true,
      priceFormat: { type: 'price', precision: 4, minMove: 0.0001 },
    });
    series.setData(points.map((p) => ({ time: p.time as Time, value: p.value })));
    chart.timeScale().fitContent();
    return () => removeChartAfterCleanups(chart);
  }, [points, dated]);

  if (points.length < 2) return null;
  return <div ref={ref} className="ops-chart" role="img" aria-label={t('financeOps:common.equityChart')} />;
}
