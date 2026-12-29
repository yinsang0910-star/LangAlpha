/** 账户与标的：账户列表、快照、持仓、订单、对账发现与手动同步。 */
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  getLedgerPositions,
  getLedgerSnapshot,
  listLedgerAccounts,
  listLedgerFindings,
  listLedgerOrders,
  listLedgerSyncRuns,
  syncLedger,
  type LedgerAccount,
  type LedgerFinding,
  type LedgerOrder,
  type LedgerPosition,
  type LedgerSnapshot,
} from '@/api/aodink';
import {Badge, EmptyBlock, ErrorBlock, LoadingBlock, PageHeader, Panel} from './parts';
import {
  findingKindLabel,
  formatDateTime,
  formatMoney,
  formatNumber,
  runStatusLabel,
  severityLabel,
  severityTone,
  trdEnvLabel,
  trdEnvTone, errorText } from './labels';
import type { TFn } from '@/lib/elapsed';

const is404 = (err: unknown): boolean => (err as { status?: number } | null)?.status === 404;

const accountKey = (a: LedgerAccount) => `${a.acc_id}:${a.trd_env}`;

const SIDE_KEYS: Record<string, string> = {
  BUY: 'aodink:accounts.side.buy',
  SELL: 'aodink:accounts.side.sell',
};

function sideLabel(side: string | null, t: TFn): string {
  if (!side) return '—';
  const key = SIDE_KEYS[side.toUpperCase()];
  return key ? t(key) : side;
}

const ORDER_STATUS_KEYS: Record<string, string> = {
  FILLED_ALL: 'aodink:accounts.orderStatus.FILLED_ALL',
  FILLED_PART: 'aodink:accounts.orderStatus.FILLED_PART',
  SUBMITTED: 'aodink:accounts.orderStatus.SUBMITTED',
  SUBMITTING: 'aodink:accounts.orderStatus.SUBMITTING',
  CANCELLED_ALL: 'aodink:accounts.orderStatus.CANCELLED_ALL',
  CANCELLED_PART: 'aodink:accounts.orderStatus.CANCELLED_PART',
  FAILED: 'aodink:accounts.orderStatus.FAILED',
  DISABLED: 'aodink:accounts.orderStatus.DISABLED',
  DELETED: 'aodink:accounts.orderStatus.DELETED',
  WAITING_SUBMIT: 'aodink:accounts.orderStatus.WAITING_SUBMIT',
};

function orderStatusLabel(status: string | null, t: TFn): string {
  if (!status) return '—';
  const key = ORDER_STATUS_KEYS[status.toUpperCase()];
  return key ? t(key) : status;
}

function PositionsTable({ positions }: { positions: LedgerPosition[] }) {
  const { t } = useTranslation();
  if (!positions.length) return <EmptyBlock title={t('aodink:accounts.noPositions')} hint={t('aodink:accounts.noPositionsHint')} />;
  return (
    <div className="aod-table-wrap">
      <table className="aod-table">
        <thead>
          <tr>
            <th>{t('aodink:accounts.col.code')}</th>
            <th className="num">{t('aodink:accounts.col.qty')}</th>
            <th className="num">{t('aodink:accounts.col.canSellQty')}</th>
            <th className="num">{t('aodink:accounts.col.costPrice')}</th>
            <th className="num">{t('aodink:accounts.col.price')}</th>
            <th className="num">{t('aodink:accounts.col.marketVal')}</th>
            <th>{t('aodink:accounts.col.currency')}</th>
          </tr>
        </thead>
        <tbody>
          {positions.map((p) => (
            <tr key={p.position_id}>
              <td>{p.code}</td>
              <td className="num">{formatNumber(p.qty, 0)}</td>
              <td className="num">{formatNumber(p.can_sell_qty, 0)}</td>
              <td className="num">{formatNumber(p.cost_price, 3)}</td>
              <td className="num">{formatNumber(p.nominal_price, 3)}</td>
              <td className="num">{formatMoney(p.market_val, p.currency)}</td>
              <td className="muted">{p.currency ?? '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function OrdersTable({ orders }: { orders: LedgerOrder[] }) {
  const { t } = useTranslation();
  if (!orders.length) return <EmptyBlock title={t('aodink:accounts.noOrders')} hint={t('aodink:accounts.noOrdersHint')} />;
  return (
    <div className="aod-table-wrap">
      <table className="aod-table">
        <thead>
          <tr>
            <th>{t('aodink:accounts.col.orderId')}</th>
            <th>{t('aodink:accounts.col.code')}</th>
            <th>{t('aodink:accounts.col.side')}</th>
            <th className="num">{t('aodink:accounts.col.qty')}</th>
            <th className="num">{t('aodink:accounts.col.price')}</th>
            <th className="num">{t('aodink:accounts.col.filledQty')}</th>
            <th>{t('aodink:accounts.col.status')}</th>
            <th>{t('aodink:accounts.col.updatedAt')}</th>
          </tr>
        </thead>
        <tbody>
          {orders.map((o) => (
            <tr key={`${o.order_id}-${o.updated_at ?? ''}`}>
              <td className="muted">{o.order_id}</td>
              <td>{o.code ?? '—'}</td>
              <td>{sideLabel(o.side, t)}</td>
              <td className="num">{formatNumber(o.qty, 0)}</td>
              <td className="num">{formatNumber(o.price, 3)}</td>
              <td className="num">{formatNumber(o.filled_qty, 0)}</td>
              <td>{orderStatusLabel(o.status, t)}</td>
              <td className="muted">{formatDateTime(o.updated_at ?? o.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function FindingsList({ findings }: { findings: LedgerFinding[] }) {
  const { t } = useTranslation();
  if (!findings.length) return <EmptyBlock title={t('aodink:accounts.noFindings')} hint={t('aodink:accounts.noFindingsHint')} />;
  return (
    <div className="aod-list">
      {findings.map((f) => (
        <div key={f.finding_id} className="aod-row" style={{ alignItems: 'flex-start' }}>
          <div className="aod-row-main" style={{ whiteSpace: 'normal' }}>
            <div className="aod-row-title">
              {t('aodink:accounts.findingRow', { id: f.finding_id, kind: findingKindLabel(f.kind, t) })}
            </div>
            <div className="aod-row-sub" style={{ whiteSpace: 'normal' }}>
              {f.created_at ? formatDateTime(f.created_at) : ''}
            </div>
            {Object.keys(f.detail ?? {}).length > 0 && (
              <pre className="aod-code" style={{ marginTop: 8 }}>{JSON.stringify(f.detail, null, 2)}</pre>
            )}
          </div>
          <div className="aod-row-meta">
            <Badge tone={severityTone(f.severity)}>{severityLabel(f.severity, t)}</Badge>
            <Badge tone={trdEnvTone(f.trd_env)}>{trdEnvLabel(f.trd_env, t)}</Badge>
          </div>
        </div>
      ))}
    </div>
  );
}

export default function AccountsPage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);

  const accountsQuery = useQuery({
    queryKey: ['aodink', 'ledger', 'accounts'],
    queryFn: () => listLedgerAccounts(),
  });
  const accounts = accountsQuery.data ?? [];
  const selected = accounts.find((a) => accountKey(a) === selectedKey) ?? accounts[0] ?? null;

  const snapshotQuery = useQuery({
    queryKey: ['aodink', 'ledger', 'snapshot', selected?.acc_id, selected?.trd_env],
    queryFn: () => getLedgerSnapshot(selected!.acc_id, selected!.trd_env).catch((e) => (is404(e) ? null : Promise.reject(e))),
    enabled: !!selected,
  });
  const positionsQuery = useQuery({
    queryKey: ['aodink', 'ledger', 'positions', selected?.acc_id, selected?.trd_env],
    queryFn: () =>
      getLedgerPositions(selected!.acc_id, selected!.trd_env)
        .then((r) => r.positions)
        .catch((e) => (is404(e) ? [] : Promise.reject(e))),
    enabled: !!selected,
  });
  const ordersQuery = useQuery({
    queryKey: ['aodink', 'ledger', 'orders', selected?.acc_id, selected?.trd_env],
    queryFn: () => listLedgerOrders(selected!.acc_id, selected!.trd_env, 200),
    enabled: !!selected,
  });
  const findingsQuery = useQuery({
    queryKey: ['aodink', 'ledger', 'findings', selected?.acc_id, selected?.trd_env],
    queryFn: () => listLedgerFindings({ acc_id: selected!.acc_id, trd_env: selected!.trd_env, limit: 200 }),
    enabled: !!selected,
  });
  const runsQuery = useQuery({
    queryKey: ['aodink', 'ledger', 'sync-runs'],
    queryFn: () => listLedgerSyncRuns(20),
  });

  const syncMutation = useMutation({
    mutationFn: syncLedger,
    onSuccess: (result) => {
      const countText = Object.entries(result.counts ?? {})
        .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
        .join('，');
      setSyncNotice(
        t('aodink:accounts.syncDone', {
          status: runStatusLabel(result.status, t),
          runId: result.run_id,
          counts: countText ? `；${countText}` : '',
          errors: result.errors?.length ? t('aodink:accounts.syncErrors', { n: result.errors.length }) : '',
        }),
      );
      void queryClient.invalidateQueries({ queryKey: ['aodink', 'ledger'] });
      void queryClient.invalidateQueries({ queryKey: ['aodink', 'today'] });
    },
  });

  const snapshot: LedgerSnapshot | null | undefined = snapshotQuery.data;

  return (
    <div className="aod-page">
      <PageHeader
        title={t('aodink:accounts.title')}
        description={t('aodink:accounts.description')}
        actions={
          <Button
            size="sm"
            onClick={() => {
              setSyncNotice(null);
              syncMutation.mutate();
            }}
            disabled={syncMutation.isPending}
          >
            <RefreshCw className={`mr-1 h-3.5 w-3.5${syncMutation.isPending ? ' animate-spin' : ''}`} aria-hidden />
            {syncMutation.isPending ? t('aodink:accounts.syncing') : t('aodink:accounts.sync')}
          </Button>
        }
      />

      {syncNotice && (
        <div className="aod-notice" role="status" style={{ overflowWrap: 'anywhere' }}>{syncNotice}</div>
      )}
      {syncMutation.isError && (
        <ErrorBlock
          message={t('aodink:accounts.syncFailed', {
            error: errorText(syncMutation.error, t('aodink:common.requestFailed')),
          })}
        />
      )}

      <div className="aod-grid aod-grid--2" style={{ alignItems: 'start' }}>
        <Panel title={t('aodink:accounts.accountsTitle')}>
          {accountsQuery.isPending ? (
            <LoadingBlock label={t('aodink:accounts.loadingAccounts')} />
          ) : accountsQuery.isError ? (
            <ErrorBlock
              message={t('aodink:accounts.accountsFailed', {
                error: errorText(accountsQuery.error, t('aodink:common.requestFailed')),
              })}
              onRetry={() => void accountsQuery.refetch()}
            />
          ) : accounts.length === 0 ? (
            <EmptyBlock title={t('aodink:accounts.noAccounts')} hint={t('aodink:accounts.noAccountsHint')} />
          ) : (
            <div className="aod-list">
              {accounts.map((account) => {
                const key = accountKey(account);
                const active = selected ? accountKey(selected) === key : false;
                return (
                  <button
                    key={key}
                    type="button"
                    className={`aod-row aod-row--interactive${active ? ' aod-row--selected' : ''}`}
                    onClick={() => setSelectedKey(key)}
                  >
                    <div className="aod-row-main">
                      <div className="aod-row-title">{t('aodink:accounts.accountRow', { id: account.acc_id })}</div>
                      <div className="aod-row-sub">
                        {account.acc_type ?? t('aodink:common.unknownType')}
                        {account.markets?.length ? ` · ${account.markets.join('、')}` : ''}
                      </div>
                    </div>
                    <div className="aod-row-meta">
                      <Badge tone={trdEnvTone(account.trd_env)}>{trdEnvLabel(account.trd_env, t)}</Badge>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </Panel>

        <div className="aod-list">
          <Panel
            title={selected ? t('aodink:accounts.snapshotTitle', { id: selected.acc_id }) : t('aodink:accounts.snapshot')}
            actions={selected && <Badge tone={trdEnvTone(selected.trd_env)}>{trdEnvLabel(selected.trd_env, t)}</Badge>}
          >
            {!selected ? (
              <EmptyBlock title={t('aodink:accounts.pickAccount')} hint={t('aodink:accounts.pickAccountHint')} />
            ) : snapshotQuery.isPending ? (
              <LoadingBlock label={t('aodink:accounts.loadingSnapshot')} />
            ) : snapshotQuery.isError ? (
              <ErrorBlock
                message={t('aodink:accounts.snapshotFailed', {
                  error: errorText(snapshotQuery.error, t('aodink:common.requestFailed')),
                })}
                onRetry={() => void snapshotQuery.refetch()}
              />
            ) : !snapshot ? (
              <EmptyBlock title={t('aodink:accounts.noSnapshot')} hint={t('aodink:accounts.noSnapshotHint')} />
            ) : (
              <div className="aod-list">
                <div className="aod-metrics">
                  <div className="aod-metric">
                    <div className="aod-metric-label">{t('aodink:accounts.totalAssets')}</div>
                    <div className="aod-metric-value">{formatMoney(snapshot.total_assets, snapshot.currency)}</div>
                  </div>
                  <div className="aod-metric">
                    <div className="aod-metric-label">{t('aodink:accounts.cash')}</div>
                    <div className="aod-metric-value">{formatMoney(snapshot.cash, snapshot.currency)}</div>
                  </div>
                  <div className="aod-metric">
                    <div className="aod-metric-label">{t('aodink:accounts.positionValue')}</div>
                    <div className="aod-metric-value">{formatMoney(snapshot.market_val, snapshot.currency)}</div>
                  </div>
                  <div className="aod-metric">
                    <div className="aod-metric-label">{t('aodink:accounts.snapshotTime')}</div>
                    <div className="aod-metric-value" style={{ fontSize: '0.78rem' }}>{formatDateTime(snapshot.observed_at)}</div>
                  </div>
                </div>
                <dl className="aod-kv">
                  <dt>{t('aodink:accounts.accountType')}</dt>
                  <dd>{selected.acc_type ?? '—'}{selected.sim_acc_type ? ` / ${selected.sim_acc_type}` : ''}</dd>
                  <dt>{t('aodink:accounts.markets')}</dt>
                  <dd>{selected.markets?.length ? selected.markets.join('、') : '—'}</dd>
                  <dt>{t('aodink:accounts.tradeEnv')}</dt>
                  <dd>
                    {t('aodink:accounts.tradeEnvValue', {
                      label: trdEnvLabel(selected.trd_env, t),
                      env: selected.trd_env,
                    })}
                  </dd>
                </dl>
              </div>
            )}
          </Panel>

          <Panel title={t('aodink:accounts.positionsTitle')}>
            {!selected ? (
              <EmptyBlock title={t('aodink:accounts.pickAccount')} />
            ) : positionsQuery.isPending ? (
              <LoadingBlock label={t('aodink:accounts.loadingPositions')} />
            ) : positionsQuery.isError ? (
              <ErrorBlock
                message={t('aodink:accounts.positionsFailed', {
                  error: errorText(positionsQuery.error, t('aodink:common.requestFailed')),
                })}
                onRetry={() => void positionsQuery.refetch()}
              />
            ) : (
              <PositionsTable positions={positionsQuery.data ?? []} />
            )}
          </Panel>
        </div>
      </div>

      <Panel title={t('aodink:accounts.ordersTitle')}>
        {!selected ? (
          <EmptyBlock title={t('aodink:accounts.pickAccount')} />
        ) : ordersQuery.isPending ? (
          <LoadingBlock label={t('aodink:accounts.loadingOrders')} />
        ) : ordersQuery.isError ? (
          <ErrorBlock
            message={t('aodink:accounts.ordersFailed', {
              error: errorText(ordersQuery.error, t('aodink:common.requestFailed')),
            })}
            onRetry={() => void ordersQuery.refetch()}
          />
        ) : (
          <OrdersTable orders={ordersQuery.data ?? []} />
        )}
      </Panel>

      <div className="aod-grid aod-grid--2" style={{ alignItems: 'start' }}>
        <Panel title={t('aodink:accounts.findingsTitle')}>
          {!selected ? (
            <EmptyBlock title={t('aodink:accounts.pickAccount')} />
          ) : findingsQuery.isPending ? (
            <LoadingBlock label={t('aodink:accounts.loadingFindings')} />
          ) : findingsQuery.isError ? (
            <ErrorBlock
              message={t('aodink:accounts.findingsFailed', {
                error: errorText(findingsQuery.error, t('aodink:common.requestFailed')),
              })}
              onRetry={() => void findingsQuery.refetch()}
            />
          ) : (
            <FindingsList findings={findingsQuery.data ?? []} />
          )}
        </Panel>

        <Panel title={t('aodink:accounts.syncRunsTitle')}>
          {runsQuery.isPending ? (
            <LoadingBlock label={t('aodink:accounts.loadingRuns')} />
          ) : runsQuery.isError ? (
            <ErrorBlock
              message={t('aodink:accounts.runsFailed', {
                error: errorText(runsQuery.error, t('aodink:common.requestFailed')),
              })}
              onRetry={() => void runsQuery.refetch()}
            />
          ) : (runsQuery.data ?? []).length === 0 ? (
            <EmptyBlock title={t('aodink:accounts.noRuns')} hint={t('aodink:accounts.noRunsHint')} />
          ) : (
            <div className="aod-list">
              {(runsQuery.data ?? []).map((run) => (
                <div key={run.run_id} className="aod-row">
                  <div className="aod-row-main">
                    <div className="aod-row-title">{t('aodink:accounts.runRow', { id: run.run_id })}</div>
                    <div className="aod-row-sub">{formatDateTime(run.started_at)} → {formatDateTime(run.finished_at)}</div>
                  </div>
                  <div className="aod-row-meta">
                    <Badge tone={run.status === 'completed' ? 'good' : run.status === 'failed' ? 'bad' : 'warn'}>
                      {runStatusLabel(run.status, t)}
                    </Badge>
                  </div>
                </div>
              ))}
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}
