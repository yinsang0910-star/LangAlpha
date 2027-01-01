/**
 * Native ledger panel backing both `/portfolio` and the Brokerages tab inside
 * `/plugins`. Reads accounts, the latest snapshot, positions, orders, sync runs
 * and reconciliation findings from the real `/api/v1/ledger/*` routes; account
 * ids are carried as strings throughout.
 */
import { useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  errorMessage,
  frozenCashOf,
  isSyncInProgress,
  syncLedger,
  type LedgerAccount,
  type LedgerFinding,
  type LedgerOrder,
  type LedgerPosition,
} from '../../hooks/financeOpsApi';
import {
  opsKeys,
  useLedgerAccounts,
  useLedgerFindings,
  useLedgerOrders,
  useLedgerPositions,
  useLedgerSnapshot,
  useSyncRuns,
} from '../../hooks/useFinanceOps';
import {
  OpsBadge,
  OpsButton,
  OpsCallout,
  OpsCard,
  OpsEmpty,
  OpsError,
  OpsJson,
  OpsLoading,
  OpsMetric,
  OpsPage,
  useOpsFormatters,
  type BadgeTone,
} from './OpsParts';

function envOf(account: LedgerAccount): 'simulate' | 'real' | 'other' {
  if (account.trd_env === 'SIMULATE') return 'simulate';
  if (account.trd_env === 'REAL') return 'real';
  return 'other';
}

function severityTone(severity: string): BadgeTone {
  const value = severity.toLowerCase();
  if (value === 'error' || value === 'critical' || value === 'high') return 'danger';
  if (value === 'warn' || value === 'warning' || value === 'medium') return 'warn';
  return 'neutral';
}

function runTone(status: string): BadgeTone {
  if (status === 'succeeded') return 'success';
  if (status === 'failed') return 'danger';
  if (status === 'partial') return 'warn';
  return 'neutral';
}

function syncCountsText(counts: Record<string, unknown> | undefined, t: (key: string, opts?: Record<string, unknown>) => string): string {
  if (!counts) return '';
  const parts = ['accounts', 'snapshots', 'positions', 'orders', 'findings']
    .map((key) => (typeof counts[key] === 'number' ? t(`financeOps:portfolio.count.${key}`, { count: counts[key] as number }) : null))
    .filter((part): part is string => !!part);
  return parts.join(' · ');
}

function AccountCard({
  account,
  selected,
  onSelect,
}: {
  account: LedgerAccount;
  selected: boolean;
  onSelect: () => void;
}) {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const env = envOf(account);
  return (
    <button type="button" className={`ops-item is-clickable${selected ? ' is-active' : ''}`} aria-current={selected} onClick={onSelect}>
      <div className="ops-row is-between">
        <span className="ops-mono">{account.acc_id}</span>
        {env === 'simulate' ? (
          <OpsBadge tone="success">{t('financeOps:portfolio.envSimulate')}</OpsBadge>
        ) : env === 'real' ? (
          <OpsBadge tone="info">{t('financeOps:portfolio.envReal')}</OpsBadge>
        ) : (
          <OpsBadge>{account.trd_env}</OpsBadge>
        )}
      </div>
      <div className="ops-row" style={{ marginTop: 8 }}>
        {(account.markets ?? []).map((market) => (
          <span key={market} className="ops-chip">{market}</span>
        ))}
        {account.sim_acc_type ? <span className="ops-chip">{account.sim_acc_type}</span> : null}
      </div>
      <div className="ops-small ops-muted" style={{ marginTop: 8 }}>
        {t('financeOps:portfolio.lastSeen')} {dt(account.last_seen)}
      </div>
    </button>
  );
}

function PositionsCard({ accId, trdEnv, enabled }: { accId: string; trdEnv: string; enabled: boolean }) {
  const { t } = useTranslation();
  const { num, pct } = useOpsFormatters();
  const query = useLedgerPositions(accId, trdEnv, enabled);
  return (
    <OpsCard
      title={t('financeOps:portfolio.positionsTitle')}
      subtitle={t('financeOps:portfolio.positionsSub')}
      actions={<OpsBadge>{query.data?.length ?? 0}</OpsBadge>}
    >
      {query.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : query.error ? (
        <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !query.data?.length ? (
        <OpsEmpty>{t('financeOps:portfolio.positionsEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-table-wrap">
          <table className="ops-table">
            <thead>
              <tr>
                <th>{t('financeOps:portfolio.positionCode')}</th>
                <th className="is-num">{t('financeOps:portfolio.qty')}</th>
                <th className="is-num">{t('financeOps:portfolio.sellable')}</th>
                <th className="is-num">{t('financeOps:portfolio.cost')}</th>
                <th className="is-num">{t('financeOps:portfolio.marketValue')}</th>
              </tr>
            </thead>
            <tbody>
              {query.data.map((p: LedgerPosition) => {
                const frozen = p.can_sell_qty !== null && p.can_sell_qty !== undefined && p.can_sell_qty < p.qty;
                return (
                  <tr key={p.position_id}>
                    <td>
                      <div className="ops-row">
                        <span className="ops-mono">{p.code}</span>
                        {frozen ? (
                          <OpsBadge tone="warn" title={t('financeOps:portfolio.frozenHint', { qty: num(p.qty - (p.can_sell_qty ?? 0), 0) })}>
                            {t('financeOps:portfolio.frozenBadge', { qty: num(p.qty - (p.can_sell_qty ?? 0), 0) })}
                          </OpsBadge>
                        ) : null}
                      </div>
                      <div className="ops-small ops-muted">{p.currency ?? ''}</div>
                    </td>
                    <td className="is-num">{num(p.qty, 2)}</td>
                    <td className="is-num">{p.can_sell_qty === null || p.can_sell_qty === undefined ? '—' : num(p.can_sell_qty, 2)}</td>
                    <td className="is-num">{num(p.cost_price, 4)}</td>
                    <td className="is-num">{num(p.market_val, 2)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </OpsCard>
  );
}

function OrdersCard({ accId, trdEnv, enabled }: { accId: string; trdEnv: string; enabled: boolean }) {
  const { t } = useTranslation();
  const { num, dt } = useOpsFormatters();
  const query = useLedgerOrders(accId, trdEnv, enabled);
  return (
    <OpsCard
      title={t('financeOps:portfolio.ordersTitle')}
      subtitle={t('financeOps:portfolio.ordersSub')}
      actions={<OpsBadge>{query.data?.length ?? 0}</OpsBadge>}
    >
      {query.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : query.error ? (
        <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !query.data?.length ? (
        <OpsEmpty>{t('financeOps:portfolio.ordersEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-table-wrap">
          <table className="ops-table">
            <thead>
              <tr>
                <th>{t('financeOps:portfolio.code')}</th>
                <th>{t('financeOps:portfolio.side')}</th>
                <th className="is-num">{t('financeOps:portfolio.qty')}</th>
                <th className="is-num">{t('financeOps:portfolio.filled')}</th>
                <th className="is-num">{t('financeOps:portfolio.price')}</th>
                <th>{t('financeOps:portfolio.status')}</th>
                <th>{t('financeOps:portfolio.updatedAt')}</th>
              </tr>
            </thead>
            <tbody>
              {query.data.map((o: LedgerOrder) => (
                <tr key={`${o.order_id}-${o.trd_env}`}>
                  <td>
                    <span className="ops-mono">{o.code ?? '—'}</span>
                    <div className="ops-small ops-muted ops-mono">{o.order_id}</div>
                  </td>
                  <td>{o.side ?? '—'}</td>
                  <td className="is-num">{num(o.qty, 2)}</td>
                  <td className="is-num">{num(o.filled_qty, 2)}</td>
                  <td className="is-num">{num(o.price, 4)}</td>
                  <td><OpsBadge>{o.status ?? '—'}</OpsBadge></td>
                  <td className="is-muted">{dt(o.updated_at ?? o.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </OpsCard>
  );
}

function FindingsCard({ enabled }: { enabled: boolean }) {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const query = useLedgerFindings(enabled);
  return (
    <OpsCard
      title={t('financeOps:portfolio.findingsTitle')}
      subtitle={t('financeOps:portfolio.findingsSub')}
      actions={<OpsBadge tone={query.data?.length ? 'warn' : 'neutral'}>{query.data?.length ?? 0}</OpsBadge>}
    >
      {query.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : query.error ? (
        <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !query.data?.length ? (
        <OpsEmpty>{t('financeOps:portfolio.findingsEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-list">
          {query.data.map((finding: LedgerFinding) => (
            <div key={finding.finding_id} className="ops-item">
              <div className="ops-row is-between">
                <div className="ops-row">
                  <OpsBadge tone={severityTone(finding.severity)}>{finding.severity}</OpsBadge>
                  <span className="ops-mono">{finding.kind}</span>
                  <span className="ops-chip">{finding.trd_env}</span>
                  <span className="ops-chip ops-mono">{finding.acc_id}</span>
                </div>
                <span className="ops-small ops-muted">{dt(finding.created_at)}</span>
              </div>
              <div className="ops-small ops-muted" style={{ marginTop: 6 }}>
                {t('financeOps:portfolio.runId')} {finding.run_id}
              </div>
              {finding.detail && Object.keys(finding.detail).length > 0 && (
                <details className="ops-details" style={{ marginTop: 8 }}>
                  <summary>{t('financeOps:common.details')}</summary>
                  <div style={{ marginTop: 8 }}>
                    <OpsJson value={finding.detail} maxHeight={180} />
                  </div>
                </details>
              )}
            </div>
          ))}
        </div>
      )}
    </OpsCard>
  );
}

function SyncRunsCard({ enabled }: { enabled: boolean }) {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const query = useSyncRuns(enabled);
  return (
    <OpsCard title={t('financeOps:portfolio.runsTitle')} subtitle={t('financeOps:portfolio.runsSub')}>
      {query.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : query.error ? (
        <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !query.data?.length ? (
        <OpsEmpty>{t('financeOps:portfolio.runsEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-list">
          {query.data.map((run) => (
            <div key={run.run_id} className="ops-item">
              <div className="ops-row is-between">
                <div className="ops-row">
                  <OpsBadge tone={runTone(run.status)}>{run.status}</OpsBadge>
                  <span className="ops-mono">#{run.run_id}</span>
                </div>
                <span className="ops-small ops-muted">{dt(run.started_at)}</span>
              </div>
              <div className="ops-small ops-muted" style={{ marginTop: 6 }}>
                {syncCountsText(run.counts, t as (key: string, opts?: Record<string, unknown>) => string)}
              </div>
              {Array.isArray(run.errors) && run.errors.length > 0 ? (
                <div style={{ marginTop: 8 }}>
                  <OpsCallout tone="danger">{t('financeOps:portfolio.errorsCount', { count: run.errors.length })}</OpsCallout>
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </OpsCard>
  );
}

export function PortfolioView({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation();
  const { num, dt } = useOpsFormatters();
  const queryClient = useQueryClient();
  const accountsQ = useLedgerAccounts();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [syncNote, setSyncNote] = useState<{ tone: 'accent' | 'warn' | 'danger'; text: string } | null>(null);

  const accounts = useMemo(() => accountsQ.data ?? [], [accountsQ.data]);
  const selected = accounts.find((a) => a.acc_id === selectedId) ?? accounts[0] ?? null;
  const accId = selected ? selected.acc_id : null;
  const trdEnv = selected?.trd_env;
  const snapshotQ = useLedgerSnapshot(accId, trdEnv, !!accId);
  const snapshot = snapshotQ.data ?? null;

  const sync = useMutation({
    mutationFn: syncLedger,
    onSuccess: (result) => {
      const counts = syncCountsText(result.counts, t as (key: string, opts?: Record<string, unknown>) => string);
      setSyncNote({ tone: 'accent', text: t('financeOps:portfolio.syncDone', { run: result.run_id, status: result.status, counts }) });
      void queryClient.invalidateQueries({ queryKey: opsKeys.ledger() });
    },
    onError: (err) => {
      if (isSyncInProgress(err)) {
        setSyncNote({ tone: 'warn', text: t('financeOps:portfolio.syncInProgress') });
        void queryClient.invalidateQueries({ queryKey: opsKeys.ledger() });
        return;
      }
      setSyncNote({ tone: 'danger', text: errorMessage(err) || t('financeOps:portfolio.syncFailed') });
    },
  });

  const frozen = frozenCashOf(snapshot);
  const currency = snapshot?.currency ?? '';
  const money = (value: number | null | undefined) => (value === null || value === undefined ? '—' : `${num(value, 2)}${currency ? ` ${currency}` : ''}`);

  return (
    <OpsPage
      embedded={embedded}
      kicker={t('financeOps:portfolio.kicker')}
      title={t('financeOps:portfolio.title')}
      subtitle={t('financeOps:portfolio.subtitle')}
      actions={
        <OpsButton variant="primary" busy={sync.isPending} onClick={() => { setSyncNote(null); sync.mutate(); }}>
          {sync.isPending ? t('financeOps:portfolio.syncing') : t('financeOps:portfolio.syncNow')}
        </OpsButton>
      }
    >
      {syncNote && <OpsCallout tone={syncNote.tone}>{syncNote.text}</OpsCallout>}

      <OpsCard
        title={t('financeOps:portfolio.accountsTitle')}
        subtitle={t('financeOps:portfolio.accountsSub')}
        actions={<OpsBadge>{accounts.length}</OpsBadge>}
      >
        {accountsQ.isLoading ? (
          <OpsLoading label={t('financeOps:common.loading')} />
        ) : accountsQ.error ? (
          <OpsError message={errorMessage(accountsQ.error)} onRetry={() => void accountsQ.refetch()} retryLabel={t('financeOps:common.retry')} />
        ) : !accounts.length ? (
          <OpsEmpty action={<OpsButton variant="primary" onClick={() => { setSyncNote(null); sync.mutate(); }}>{t('financeOps:portfolio.syncNow')}</OpsButton>}>
            {t('financeOps:portfolio.accountsEmpty')}
          </OpsEmpty>
        ) : (
          <div className="ops-grid" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))' }}>
            {accounts.map((account) => (
              <AccountCard
                key={`${account.trd_env}-${account.acc_id}`}
                account={account}
                selected={account.acc_id === selected?.acc_id && account.trd_env === selected?.trd_env}
                onSelect={() => setSelectedId(account.acc_id)}
              />
            ))}
          </div>
        )}
      </OpsCard>

      {selected && (
        <>
          {snapshotQ.isLoading ? (
            <OpsLoading label={t('financeOps:common.loading')} />
          ) : snapshotQ.error ? (
            <OpsError message={errorMessage(snapshotQ.error)} onRetry={() => void snapshotQ.refetch()} retryLabel={t('financeOps:common.retry')} />
          ) : !snapshot ? (
            <OpsCallout tone="warn">{t('financeOps:portfolio.noSnapshot')}</OpsCallout>
          ) : (
            <div className="ops-grid">
              <OpsMetric label={t('financeOps:portfolio.totalAssets')} value={money(snapshot.total_assets)} />
              <OpsMetric label={t('financeOps:portfolio.cash')} value={money(snapshot.cash)} />
              <OpsMetric
                label={t('financeOps:portfolio.frozen')}
                value={frozen === null ? '—' : `${num(frozen, 2)}${currency ? ` ${currency}` : ''}`}
                sub={frozen === null ? t('financeOps:common.notProvided') : undefined}
              />
              <OpsMetric label={t('financeOps:portfolio.marketVal')} value={money(snapshot.market_val)} />
              <OpsMetric label={t('financeOps:portfolio.currency')} value={snapshot.currency || '—'} sub={dt(snapshot.observed_at)} />
            </div>
          )}

          <PositionsCard accId={selected.acc_id} trdEnv={selected.trd_env} enabled />
          <OrdersCard accId={selected.acc_id} trdEnv={selected.trd_env} enabled />
          <div className="ops-grid-2">
            <FindingsCard enabled />
            <SyncRunsCard enabled />
          </div>
        </>
      )}
    </OpsPage>
  );
}
