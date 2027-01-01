/**
 * Shared building blocks for the native finance-ops panels: page shell, cards,
 * badges, buttons, form fields and number formatting. Every visible string is
 * passed in through `t()` by the page; these components own layout only.
 */
import type { ButtonHTMLAttributes, ReactNode, SelectHTMLAttributes, TextareaHTMLAttributes, InputHTMLAttributes } from 'react';
import { useTranslation } from 'react-i18next';
import { useLocale } from '@/hooks/useLocale';
import './ops.css';

export type BadgeTone = 'neutral' | 'success' | 'danger' | 'warn' | 'accent' | 'info';

export function OpsPage({
  kicker,
  title,
  subtitle,
  actions,
  embedded = false,
  children,
}: {
  kicker?: string;
  title: string;
  subtitle?: string;
  actions?: ReactNode;
  embedded?: boolean;
  children: ReactNode;
}) {
  return (
    <div className={embedded ? 'ops-embed' : 'ops-page'}>
      <div className="ops-shell">
        <header className="ops-head">
          <div>
            {kicker && <p className="ops-kicker">{kicker}</p>}
            <h1 className="ops-title">{title}</h1>
            {subtitle && <p className="ops-sub">{subtitle}</p>}
          </div>
          {actions && <div className="ops-actions">{actions}</div>}
        </header>
        {children}
      </div>
    </div>
  );
}

export function OpsCard({
  title,
  subtitle,
  actions,
  tone,
  flush = false,
  children,
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  tone?: 'accent' | 'danger';
  flush?: boolean;
  children: ReactNode;
}) {
  return (
    <section className={`ops-card${tone ? ` is-${tone}` : ''}${flush ? ' is-flush' : ''}`}>
      {(title || actions) && (
        <div className="ops-card-head" style={flush ? { padding: '14px 18px 0', marginBottom: 8 } : undefined}>
          <div>
            {title && <h2 className="ops-card-title">{title}</h2>}
            {subtitle && <p className="ops-card-sub">{subtitle}</p>}
          </div>
          {actions && <div className="ops-actions">{actions}</div>}
        </div>
      )}
      <div className="ops-card-body" style={flush ? { padding: '0 18px 14px' } : undefined}>{children}</div>
    </section>
  );
}

export function OpsBadge({ tone = 'neutral', children, title }: { tone?: BadgeTone; children: ReactNode; title?: string }) {
  return (
    <span className={`ops-badge${tone === 'neutral' ? '' : ` is-${tone}`}`} title={title}>
      {children}
    </span>
  );
}

export function OpsButton({
  variant = 'secondary',
  size = 'md',
  busy = false,
  disabled,
  children,
  className = '',
  type = 'button',
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger';
  size?: 'sm' | 'md';
  busy?: boolean;
}) {
  return (
    <button
      type={type}
      className={`ops-btn is-${variant}${size === 'sm' ? ' is-sm' : ''}${className ? ` ${className}` : ''}`}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      {...rest}
    >
      {busy && <span className="ops-spin" aria-hidden="true" />}
      {children}
    </button>
  );
}

export function OpsTabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: readonly { id: T; label: string; count?: number }[];
  value: T;
  onChange: (id: T) => void;
  label: string;
}) {
  return (
    <div className="ops-tabs" role="tablist" aria-label={label}>
      {tabs.map((tab) => (
        <button
          key={tab.id}
          type="button"
          role="tab"
          aria-selected={tab.id === value}
          className="ops-tab"
          onClick={() => onChange(tab.id)}
        >
          {tab.label}
          {tab.count !== undefined ? ` (${tab.count})` : ''}
        </button>
      ))}
    </div>
  );
}

export function OpsField({
  label,
  hint,
  wide = false,
  children,
}: {
  label: string;
  hint?: ReactNode;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <label className={`ops-field${wide ? ' is-wide' : ''}`}>
      <span className="ops-field-label">{label}</span>
      {children}
      {hint && <span className="ops-field-hint">{hint}</span>}
    </label>
  );
}

export function OpsInput(props: InputHTMLAttributes<HTMLInputElement>) {
  return <input className="ops-input" {...props} />;
}

export function OpsSelect(props: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className="ops-select" {...props} />;
}

export function OpsTextarea(props: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className="ops-textarea" spellCheck={false} {...props} />;
}

export function OpsEmpty({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="ops-empty">
      <div>{children}</div>
      {action}
    </div>
  );
}

export function OpsCallout({ tone, children }: { tone?: 'accent' | 'warn' | 'danger'; children: ReactNode }) {
  return <div className={`ops-callout${tone ? ` is-${tone}` : ''}`}>{children}</div>;
}

export function OpsLoading({ label }: { label: string }) {
  return (
    <div className="ops-empty" role="status" aria-live="polite">
      {label}
    </div>
  );
}

export function OpsError({ message, onRetry, retryLabel }: { message: string; onRetry?: () => void; retryLabel?: string }) {
  return (
    <OpsCallout tone="danger">
      <div className="ops-row is-between">
        <span>{message}</span>
        {onRetry && (
          <OpsButton size="sm" variant="secondary" onClick={onRetry}>
            {retryLabel}
          </OpsButton>
        )}
      </div>
    </OpsCallout>
  );
}

export function OpsMetric({
  label,
  value,
  sub,
  tone,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: 'profit' | 'loss';
}) {
  return (
    <div className={`ops-metric${tone ? ` is-${tone}` : ''}`}>
      <div className="ops-metric-label">{label}</div>
      <div className="ops-metric-value">{value}</div>
      {sub && <div className="ops-metric-sub">{sub}</div>}
    </div>
  );
}

export function OpsJson({ value, maxHeight }: { value: unknown; maxHeight?: number }) {
  return (
    <pre className="ops-json" style={maxHeight ? { maxHeight } : undefined}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function OpsDetails({ summary, children, open }: { summary: string; children: ReactNode; open?: boolean }) {
  return (
    <details className="ops-details" open={open}>
      <summary>{summary}</summary>
      <div style={{ marginTop: 10 }}>{children}</div>
    </details>
  );
}

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------

export function formatNumber(value: number | null | undefined, locale: string, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return new Intl.NumberFormat(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
}

export function formatSigned(value: number | null | undefined, locale: string, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const formatted = formatNumber(Math.abs(value), locale, digits);
  return value > 0 ? `+${formatted}` : value < 0 ? `-${formatted}` : formatted;
}

/** A ratio (0.12) as a percentage ("12.00%"). */
export function formatPercent(value: number | null | undefined, locale: string, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return new Intl.NumberFormat(locale, { style: 'percent', minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
}

/** A ratio as a signed percentage. */
export function formatSignedPercent(value: number | null | undefined, locale: string, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const body = formatPercent(Math.abs(value), locale, digits);
  return value > 0 ? `+${body}` : value < 0 ? `-${body}` : body;
}

export function formatDateTime(value: string | null | undefined, locale: string): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(date);
}

export function useOpsFormatters() {
  const locale = useLocale();
  const { t } = useTranslation();
  return {
    locale,
    t,
    num: (v: number | null | undefined, digits = 2) => formatNumber(v, locale, digits),
    signed: (v: number | null | undefined, digits = 2) => formatSigned(v, locale, digits),
    pct: (v: number | null | undefined, digits = 2) => formatPercent(v, locale, digits),
    signedPct: (v: number | null | undefined, digits = 2) => formatSignedPercent(v, locale, digits),
    dt: (v: string | null | undefined) => formatDateTime(v, locale),
  };
}
