/** 今日战报：账户净值和待办提示的总览。 */
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router';
import { ArrowRight } from 'lucide-react';
import {
  getLedgerSnapshot,
  listLedgerAccounts,
  listLedgerFindings,
  listPrivateAssets,
  listTrials,
  type LedgerAccount,
  type LedgerSnapshot,
} from '@/api/aodink';
import {Badge, EmptyBlock, ErrorBlock, LoadingBlock, PageHeader, Panel, StatCard} from './parts';
import { formatDateTime, formatMoney, trialStateLabel, trdEnvLabel, trdEnvTone, errorText } from './labels';

interface AccountRow {
  account: LedgerAccount;
  snapshot: LedgerSnapshot | null;
}

const sumOrNull = (rows: AccountRow[], pick: (s: LedgerSnapshot) => number | null | undefined): number | null => {
  const values = rows.map((r) => (r.snapshot ? pick(r.snapshot) : null)).filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  if (!values.length) return null;
  return values.reduce((a, b) => a + b, 0);
};

export default function TodayPage() {
  const navigate = useNavigate();

  const accountsQuery = useQuery({
    queryKey: ['aodink', 'today', 'accounts'],
    queryFn: async (): Promise<AccountRow[]> => {
      const accounts = await listLedgerAccounts();
      const snapshots = await Promise.all(
        accounts.map((account) => getLedgerSnapshot(account.acc_id, account.trd_env).catch(() => null)),
      );
      return accounts.map((account, i) => ({ account, snapshot: snapshots[i] }));
    },
  });

  const findingsQuery = useQuery({
    queryKey: ['aodink', 'today', 'findings'],
    queryFn: () => listLedgerFindings({ limit: 500 }),
  });

  const assetsQuery = useQuery({
    queryKey: ['aodink', 'today', 'assets'],
    queryFn: () => listPrivateAssets({ limit: 200 }),
  });

  const trialsQuery = useQuery({
    queryKey: ['aodink', 'today', 'trials'],
    queryFn: () => listTrials(),
  });

  const rows = accountsQuery.data ?? [];
  const totalAssets = sumOrNull(rows, (s) => s.total_assets);
  const totalCash = sumOrNull(rows, (s) => s.cash);
  const totalMarket = sumOrNull(rows, (s) => s.market_val);
  const currencies = [...new Set(rows.map((r) => r.snapshot?.currency).filter((c): c is string => !!c))];
  const currency = currencies.length === 1 ? currencies[0] : undefined;

  const pendingFindings = findingsQuery.data?.length ?? 0;
  const pendingAssets =
    assetsQuery.data?.filter((a) => a.status === 'candidate' || a.version?.status === 'candidate').length ?? 0;

  const trialCounts = (trialsQuery.data ?? []).reduce<Record<string, number>>((acc, t) => {
    acc[t.state] = (acc[t.state] ?? 0) + 1;
    return acc;
  }, {});
  const trialTotal = trialsQuery.data?.length ?? 0;

  return (
    <div className="aod-page">
      <PageHeader
        title="今日战报"
        description="账户总览与需要你留意的事项，数据直接来自账本、对账、私有资产与策略试炼。"
      />

      <section aria-label="账户总览">
        {accountsQuery.isPending ? (
          <LoadingBlock label="正在汇总账户数据…" />
        ) : accountsQuery.isError ? (
          <ErrorBlock message={`账户数据加载失败：${errorText(accountsQuery.error)}`} onRetry={() => void accountsQuery.refetch()} />
        ) : (
          <div className="aod-grid">
            <StatCard
              label="总净值"
              value={formatMoney(totalAssets, currency)}
              hint={currencies.length > 1 ? `含 ${currencies.length} 种币种，未折算` : rows.length ? `${rows.length} 个账户` : '暂无账户数据'}
              onClick={() => navigate('/aodink/accounts')}
            />
            <StatCard
              label="总现金"
              value={formatMoney(totalCash, currency)}
              hint="点击查看账户明细"
              onClick={() => navigate('/aodink/accounts')}
            />
            <StatCard
              label="持仓市值"
              value={formatMoney(totalMarket, currency)}
              hint="点击查看持仓"
              onClick={() => navigate('/aodink/accounts')}
            />
            <StatCard
              label="账户数"
              value={String(rows.length)}
              hint="实盘与模拟盘合计"
              onClick={() => navigate('/aodink/accounts')}
            />
          </div>
        )}
      </section>

      <div className="aod-grid aod-grid--2">
        <Panel title="待办与提示">
          <div className="aod-list">
            <button type="button" className="aod-row aod-row--interactive" onClick={() => navigate('/aodink/accounts')}>
              <div className="aod-row-main">
                <div className="aod-row-title">待处理对账发现</div>
                <div className="aod-row-sub">来自账本对账记录（最新 500 条内）</div>
              </div>
              <div className="aod-row-meta">
                {findingsQuery.isPending ? (
                  <span className="text-xs opacity-60">加载中…</span>
                ) : findingsQuery.isError ? (
                  <Badge tone="bad">读取失败</Badge>
                ) : (
                  <Badge tone={pendingFindings > 0 ? 'warn' : 'good'}>{pendingFindings}</Badge>
                )}
                <ArrowRight className="h-3.5 w-3.5 opacity-50" aria-hidden />
              </div>
            </button>
            <button type="button" className="aod-row aod-row--interactive" onClick={() => navigate('/aodink/library')}>
              <div className="aod-row-main">
                <div className="aod-row-title">待审批私有资产</div>
                <div className="aod-row-sub">处于候选状态的资产／版本</div>
              </div>
              <div className="aod-row-meta">
                {assetsQuery.isPending ? (
                  <span className="text-xs opacity-60">加载中…</span>
                ) : assetsQuery.isError ? (
                  <Badge tone="bad">读取失败</Badge>
                ) : (
                  <Badge tone={pendingAssets > 0 ? 'warn' : 'neutral'}>{pendingAssets}</Badge>
                )}
                <ArrowRight className="h-3.5 w-3.5 opacity-50" aria-hidden />
              </div>
            </button>
            <button type="button" className="aod-row aod-row--interactive" onClick={() => navigate('/aodink/strategies')}>
              <div className="aod-row-main">
                <div className="aod-row-title">策略试炼</div>
                <div className="aod-row-sub">
                  {trialsQuery.isPending
                    ? '加载中…'
                    : trialsQuery.isError
                      ? `读取失败：${errorText(trialsQuery.error)}`
                      : trialTotal === 0
                        ? '还没有试炼记录'
                        : Object.entries(trialCounts)
                            .map(([state, count]) => `${trialStateLabel(state)} ${count}`)
                            .join(' · ')}
                </div>
              </div>
              <div className="aod-row-meta">
                <Badge tone="info">{trialTotal}</Badge>
                <ArrowRight className="h-3.5 w-3.5 opacity-50" aria-hidden />
              </div>
            </button>
          </div>
        </Panel>

        <Panel title="账户状态">
          {accountsQuery.isPending ? (
            <LoadingBlock />
          ) : accountsQuery.isError ? (
            <ErrorBlock message={`账户数据加载失败：${errorText(accountsQuery.error)}`} onRetry={() => void accountsQuery.refetch()} />
          ) : rows.length === 0 ? (
            <EmptyBlock title="暂无账户" hint="在“账户与标的”页点击“同步”从券商拉取账户数据。" />
          ) : (
            <div className="aod-list">
              {rows.map(({ account, snapshot }) => (
                <button
                  key={`${account.acc_id}-${account.trd_env}`}
                  type="button"
                  className="aod-row aod-row--interactive"
                  onClick={() => navigate('/aodink/accounts')}
                >
                  <div className="aod-row-main">
                    <div className="aod-row-title">
                      账户 #{account.acc_id} · {account.acc_type ?? '未知类型'}
                    </div>
                    <div className="aod-row-sub">
                      {snapshot
                        ? `净值 ${formatMoney(snapshot.total_assets, snapshot.currency)} · 更新于 ${formatDateTime(snapshot.observed_at)}`
                        : '暂无快照'}
                    </div>
                  </div>
                  <div className="aod-row-meta">
                    <Badge tone={trdEnvTone(account.trd_env)}>{trdEnvLabel(account.trd_env)}</Badge>
                  </div>
                </button>
              ))}
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}
