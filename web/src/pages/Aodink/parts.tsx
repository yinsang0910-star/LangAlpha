/** Shared primitives for the Aodink workbench pages. */
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertCircle, Inbox, Loader2, RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

export type BadgeTone = 'neutral' | 'good' | 'bad' | 'warn' | 'info';

export function Badge({ children, tone = 'neutral' }: { children: ReactNode; tone?: BadgeTone }) {
  return <span className="aod-badge" data-tone={tone}>{children}</span>;
}

export function PageHeader({ title, description, actions }: { title: string; description?: string; actions?: ReactNode }) {
  return (
    <header className="aod-page-header">
      <div className="min-w-0">
        <h1 className="aod-page-title">{title}</h1>
        {description && <p className="aod-page-desc">{description}</p>}
      </div>
      {actions && <div className="aod-page-actions">{actions}</div>}
    </header>
  );
}

export function Panel({
  title,
  actions,
  children,
  className,
}: {
  title?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={cn('aod-panel', className)}>
      {(title || actions) && (
        <div className="aod-panel-head">
          {title && <h2 className="aod-panel-title">{title}</h2>}
          {actions && <div className="aod-panel-actions">{actions}</div>}
        </div>
      )}
      <div className="aod-panel-body">{children}</div>
    </section>
  );
}

export function LoadingBlock({ label }: { label?: string }) {
  const { t } = useTranslation();
  return (
    <div className="aod-state" role="status">
      <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
      <span>{label ?? t('aodink:common.loading')}</span>
    </div>
  );
}

export function ErrorBlock({ message, onRetry }: { message: string; onRetry?: () => void }) {
  const { t } = useTranslation();
  return (
    <div className="aod-state aod-state--error" role="alert">
      <AlertCircle className="h-4 w-4 shrink-0" aria-hidden />
      <span className="min-w-0 break-words">{message}</span>
      {onRetry && (
        <Button size="sm" variant="outline" onClick={onRetry} className="ml-auto shrink-0">
          <RefreshCw className="mr-1 h-3.5 w-3.5" aria-hidden />
          {t('aodink:common.retry')}
        </Button>
      )}
    </div>
  );
}

export function EmptyBlock({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="aod-state aod-state--empty">
      <Inbox className="h-5 w-5 shrink-0" aria-hidden />
      <div className="min-w-0">
        <p className="aod-empty-title">{title}</p>
        {hint && <p className="aod-empty-hint">{hint}</p>}
      </div>
    </div>
  );
}

export function StatCard({
  label,
  value,
  hint,
  onClick,
}: {
  label: string;
  value: string;
  hint?: string;
  onClick?: () => void;
}) {
  const content = (
    <>
      <span className="aod-stat-label">{label}</span>
      <span className="aod-stat-value">{value}</span>
      {hint && <span className="aod-stat-hint">{hint}</span>}
    </>
  );
  if (onClick) {
    return (
      <button type="button" className="aod-stat aod-stat--link" onClick={onClick}>
        {content}
      </button>
    );
  }
  return <div className="aod-stat">{content}</div>;
}
