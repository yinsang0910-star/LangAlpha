/** 账户与标的：账户列表、快照、持仓、订单、对账发现与手动同步。 */
import { useState } from 'react';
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

const is404 = (err: unknown): boolean => (err as { status?: number } | null)?.status === 404;

const accountKey = (a: LedgerAccount) => `${a.acc_id}:${a.trd_env}`;

function sideLabel(side: string | null): string {
  if (!side) return '—';
  const s = side.toUpperCase();
  if (s === 'BUY') return '买入';
  if (s === 'SELL') return '卖出';
  return side;
}

function orderStatusLabel(status: string | null): string {
  if (!status) return '—';
  const s = status.toUpperCase();
  const map: Record<string, string> = {
    FILLED_ALL: '全部成交',
    FILLED_PART: '部分成交',
    SUBMITTED: '已提交',
    SUBMITTING: '提交中',
    CANCELLED_ALL: '已撤单',
    CANCELLED_PART: '部分撤单',
    FAILED: '失败',
    DISABLED: '已禁用',
    DELETED: '已删除',
    WAITING_SUBMIT: '待提交',
  };
  return map[s] ?? status;
}

function PositionsTable({ positions }: { positions: LedgerPosition[] }) {
  if (!positions.length) return <EmptyBlock title="暂无持仓" hint="最新快照中没有持仓记录。" />;
  return (
    <div className="aod-table-wrap">
      <table className="aod-table">
        <thead>
          <tr>
            <th>代码</th>
            <th className="num">数量</th>
            <th className="num">可卖数量</th>
            <th className="num">成本价</th>
            <th className="num">现价</th>
            <th className="num">市值</th>
            <th>币种</th>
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
  if (!orders.length) return <EmptyBlock title="暂无订单" hint="该账户还没有同步到订单记录。" />;
  return (
    <div className="aod-table-wrap">
      <table className="aod-table">
        <thead>
          <tr>
            <th>订单号</th>
            <th>代码</th>
            <th>方向</th>
            <th className="num">数量</th>
            <th className="num">价格</th>
            <th className="num">成交量</th>
            <th>状态</th>
            <th>更新时间</th>
          </tr>
        </thead>
        <tbody>
          {orders.map((o) => (
            <tr key={`${o.order_id}-${o.updated_at ?? ''}`}>
              <td className="muted">{o.order_id}</td>
              <td>{o.code ?? '—'}</td>
              <td>{sideLabel(o.side)}</td>
              <td className="num">{formatNumber(o.qty, 0)}</td>
              <td className="num">{formatNumber(o.price, 3)}</td>
              <td className="num">{formatNumber(o.filled_qty, 0)}</td>
              <td>{orderStatusLabel(o.status)}</td>
              <td className="muted">{formatDateTime(o.updated_at ?? o.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function FindingsList({ findings }: { findings: LedgerFinding[] }) {
  if (!findings.length) return <EmptyBlock title="没有对账发现" hint="最近一次同步未发现账实不一致。" />;
  return (
    <div className="aod-list">
      {findings.map((f) => (
        <div key={f.finding_id} className="aod-row" style={{ alignItems: 'flex-start' }}>
          <div className="aod-row-main" style={{ whiteSpace: 'normal' }}>
            <div className="aod-row-title">
              #{f.finding_id} · {findingKindLabel(f.kind)}
            </div>
            <div className="aod-row-sub" style={{ whiteSpace: 'normal' }}>
              {f.created_at ? formatDateTime(f.created_at) : ''}
            </div>
            {Object.keys(f.detail ?? {}).length > 0 && (
              <pre className="aod-code" style={{ marginTop: 8 }}>{JSON.stringify(f.detail, null, 2)}</pre>
            )}
          </div>
          <div className="aod-row-meta">
            <Badge tone={severityTone(f.severity)}>{severityLabel(f.severity)}</Badge>
            <Badge tone="neutral">{f.trd_env}</Badge>
          </div>
        </div>
      ))}
    </div>
  );
}

export default function AccountsPage() {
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
      const errorText2 = result.errors?.length ? `，错误 ${result.errors.length} 条` : '';
      setSyncNotice(`同步完成：${runStatusLabel(result.status)}（运行 #${result.run_id}）${countText ? `；${countText}` : ''}${errorText2}`);
      void queryClient.invalidateQueries({ queryKey: ['aodink', 'ledger'] });
      void queryClient.invalidateQueries({ queryKey: ['aodink', 'today'] });
    },
  });

  const snapshot: LedgerSnapshot | null | undefined = snapshotQuery.data;

  return (
    <div className="aod-page">
      <PageHeader
        title="账户与标的"
        description="券商账户账本：查看最新快照、持仓、订单、对账发现，并手动触发一次同步。"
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
            {syncMutation.isPending ? '同步中…' : '同步'}
          </Button>
        }
      />

      {syncNotice && (
        <div className="aod-notice" role="status" style={{ overflowWrap: 'anywhere' }}>{syncNotice}</div>
      )}
      {syncMutation.isError && (
        <ErrorBlock message={`同步失败：${errorText(syncMutation.error)}`} />
      )}

      <div className="aod-grid aod-grid--2" style={{ alignItems: 'start' }}>
        <Panel title="账户列表">
          {accountsQuery.isPending ? (
            <LoadingBlock label="正在加载账户…" />
          ) : accountsQuery.isError ? (
            <ErrorBlock message={`账户列表加载失败：${errorText(accountsQuery.error)}`} onRetry={() => void accountsQuery.refetch()} />
          ) : accounts.length === 0 ? (
            <EmptyBlock title="暂无账户" hint="点击右上角“同步”从券商拉取账户。" />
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
                      <div className="aod-row-title">账户 #{account.acc_id}</div>
                      <div className="aod-row-sub">
                        {account.acc_type ?? '未知类型'}
                        {account.markets?.length ? ` · ${account.markets.join('、')}` : ''}
                      </div>
                    </div>
                    <div className="aod-row-meta">
                      <Badge tone={trdEnvTone(account.trd_env)}>{trdEnvLabel(account.trd_env)}</Badge>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </Panel>

        <div className="aod-list">
          <Panel
            title={selected ? `账户 #${selected.acc_id} 快照` : '快照'}
            actions={selected && <Badge tone={trdEnvTone(selected.trd_env)}>{trdEnvLabel(selected.trd_env)}</Badge>}
          >
            {!selected ? (
              <EmptyBlock title="请选择一个账户" hint="从左侧账户列表中选择后查看详情。" />
            ) : snapshotQuery.isPending ? (
              <LoadingBlock label="正在加载快照…" />
            ) : snapshotQuery.isError ? (
              <ErrorBlock message={`快照加载失败：${errorText(snapshotQuery.error)}`} onRetry={() => void snapshotQuery.refetch()} />
            ) : !snapshot ? (
              <EmptyBlock title="该账户暂无快照" hint="点击“同步”获取最新资金快照。" />
            ) : (
              <div className="aod-list">
                <div className="aod-metrics">
                  <div className="aod-metric">
                    <div className="aod-metric-label">总资产</div>
                    <div className="aod-metric-value">{formatMoney(snapshot.total_assets, snapshot.currency)}</div>
                  </div>
                  <div className="aod-metric">
                    <div className="aod-metric-label">现金</div>
                    <div className="aod-metric-value">{formatMoney(snapshot.cash, snapshot.currency)}</div>
                  </div>
                  <div className="aod-metric">
                    <div className="aod-metric-label">持仓市值</div>
                    <div className="aod-metric-value">{formatMoney(snapshot.market_val, snapshot.currency)}</div>
                  </div>
                  <div className="aod-metric">
                    <div className="aod-metric-label">快照时间</div>
                    <div className="aod-metric-value" style={{ fontSize: '0.78rem' }}>{formatDateTime(snapshot.observed_at)}</div>
                  </div>
                </div>
                <dl className="aod-kv">
                  <dt>账户类型</dt>
                  <dd>{selected.acc_type ?? '—'}{selected.sim_acc_type ? ` / ${selected.sim_acc_type}` : ''}</dd>
                  <dt>市场</dt>
                  <dd>{selected.markets?.length ? selected.markets.join('、') : '—'}</dd>
                  <dt>交易环境</dt>
                  <dd>{trdEnvLabel(selected.trd_env)}（{selected.trd_env}）</dd>
                </dl>
              </div>
            )}
          </Panel>

          <Panel title="持仓">
            {!selected ? (
              <EmptyBlock title="请选择一个账户" />
            ) : positionsQuery.isPending ? (
              <LoadingBlock label="正在加载持仓…" />
            ) : positionsQuery.isError ? (
              <ErrorBlock message={`持仓加载失败：${errorText(positionsQuery.error)}`} onRetry={() => void positionsQuery.refetch()} />
            ) : (
              <PositionsTable positions={positionsQuery.data ?? []} />
            )}
          </Panel>
        </div>
      </div>

      <Panel title="订单">
        {!selected ? (
          <EmptyBlock title="请选择一个账户" />
        ) : ordersQuery.isPending ? (
          <LoadingBlock label="正在加载订单…" />
        ) : ordersQuery.isError ? (
          <ErrorBlock message={`订单加载失败：${errorText(ordersQuery.error)}`} onRetry={() => void ordersQuery.refetch()} />
        ) : (
          <OrdersTable orders={ordersQuery.data ?? []} />
        )}
      </Panel>

      <div className="aod-grid aod-grid--2" style={{ alignItems: 'start' }}>
        <Panel title="对账发现">
          {!selected ? (
            <EmptyBlock title="请选择一个账户" />
          ) : findingsQuery.isPending ? (
            <LoadingBlock label="正在加载对账发现…" />
          ) : findingsQuery.isError ? (
            <ErrorBlock message={`对账发现加载失败：${errorText(findingsQuery.error)}`} onRetry={() => void findingsQuery.refetch()} />
          ) : (
            <FindingsList findings={findingsQuery.data ?? []} />
          )}
        </Panel>

        <Panel title="同步记录">
          {runsQuery.isPending ? (
            <LoadingBlock label="正在加载同步记录…" />
          ) : runsQuery.isError ? (
            <ErrorBlock message={`同步记录加载失败：${errorText(runsQuery.error)}`} onRetry={() => void runsQuery.refetch()} />
          ) : (runsQuery.data ?? []).length === 0 ? (
            <EmptyBlock title="暂无同步记录" hint="点击“同步”后会在这里显示每次同步的结果。" />
          ) : (
            <div className="aod-list">
              {(runsQuery.data ?? []).map((run) => (
                <div key={run.run_id} className="aod-row">
                  <div className="aod-row-main">
                    <div className="aod-row-title">运行 #{run.run_id}</div>
                    <div className="aod-row-sub">{formatDateTime(run.started_at)} → {formatDateTime(run.finished_at)}</div>
                  </div>
                  <div className="aod-row-meta">
                    <Badge tone={run.status === 'completed' ? 'good' : run.status === 'failed' ? 'bad' : 'warn'}>
                      {runStatusLabel(run.status)}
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
