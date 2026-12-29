/** 今日战报：账户净值和待办提示的总览。 */
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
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
  const { t } = useTranslation();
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
    queryKey: ['aodink', 'today', 'assets', 'candidate'],
    queryFn: () => listPrivateAssets({ status: 'candidate', limit: 200 }),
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
  const pendingAssets = assetsQuery.data?.length ?? 0;

  const trialCounts = (trialsQuery.data ?? []).reduce<Record<string, number>>((acc, item) => {
    acc[item.state] = (acc[item.state] ?? 0) + 1;
    return acc;
  }, {});
  const trialTotal = trialsQuery.data?.length ?? 0;

  return (
    <div className="aod-page">
      <PageHeader title={t('aodink:today.title')} description={t('aodink:today.description')} />

      <section aria-label={t('aodink:today.summaryAria')}>
        {accountsQuery.isPending ? (
          <LoadingBlock label={t('aodink:today.loadingSummary')} />
        ) : accountsQuery.isError ? (
          <ErrorBlock
            message={t('aodink:today.accountsFailed', { error: errorText(accountsQuery.error, t('aodink:common.requestFailed')) })}
            onRetry={() => void accountsQuery.refetch()}
          />
        ) : (
          <div className="aod-grid">
            <StatCard
              label={t('aodink:today.totalNetValue')}
              value={formatMoney(totalAssets, currency)}
              hint={
                currencies.length > 1
                  ? t('aodink:today.currencyMixed', { n: currencies.length })
                  : rows.length
                    ? t('aodink:today.accountCountHint', { n: rows.length })
                    : t('aodink:today.noAccountData')
              }
              onClick={() => navigate('/aodink/accounts')}
            />
            <StatCard
              label={t('aodink:today.totalCash')}
              value={formatMoney(totalCash, currency)}
              hint={t('aodink:today.viewAccountDetail')}
              onClick={() => navigate('/aodink/accounts')}
            />
            <StatCard
              label={t('aodink:today.positionValue')}
              value={formatMoney(totalMarket, currency)}
              hint={t('aodink:today.viewPositions')}
              onClick={() => navigate('/aodink/accounts')}
            />
            <StatCard
              label={t('aodink:today.accountCount')}
              value={String(rows.length)}
              hint={t('aodink:today.realPlusSim')}
              onClick={() => navigate('/aodink/accounts')}
            />
          </div>
        )}
      </section>

      <div className="aod-grid aod-grid--2">
        <Panel title={t('aodink:today.todosTitle')}>
          <div className="aod-list">
            <button type="button" className="aod-row aod-row--interactive" onClick={() => navigate('/aodink/accounts')}>
              <div className="aod-row-main">
                <div className="aod-row-title">{t('aodink:today.pendingFindings')}</div>
                <div className="aod-row-sub">{t('aodink:today.pendingFindingsHint')}</div>
              </div>
              <div className="aod-row-meta">
                {findingsQuery.isPending ? (
                  <span className="text-xs opacity-60">{t('aodink:today.trialsLoading')}</span>
                ) : findingsQuery.isError ? (
                  <Badge tone="bad">{t('aodink:today.readFailed')}</Badge>
                ) : (
                  <Badge tone={pendingFindings > 0 ? 'warn' : 'good'}>{pendingFindings}</Badge>
                )}
                <ArrowRight className="h-3.5 w-3.5 opacity-50" aria-hidden />
              </div>
            </button>
            <button type="button" className="aod-row aod-row--interactive" onClick={() => navigate('/aodink/library')}>
              <div className="aod-row-main">
                <div className="aod-row-title">{t('aodink:today.pendingAssets')}</div>
                <div className="aod-row-sub">{t('aodink:today.pendingAssetsHint')}</div>
              </div>
              <div className="aod-row-meta">
                {assetsQuery.isPending ? (
                  <span className="text-xs opacity-60">{t('aodink:today.trialsLoading')}</span>
                ) : assetsQuery.isError ? (
                  <Badge tone="bad">{t('aodink:today.readFailed')}</Badge>
                ) : (
                  <Badge tone={pendingAssets > 0 ? 'warn' : 'neutral'}>{pendingAssets}</Badge>
                )}
                <ArrowRight className="h-3.5 w-3.5 opacity-50" aria-hidden />
              </div>
            </button>
            <button type="button" className="aod-row aod-row--interactive" onClick={() => navigate('/aodink/strategies')}>
              <div className="aod-row-main">
                <div className="aod-row-title">{t('aodink:today.trials')}</div>
                <div className="aod-row-sub">
                  {trialsQuery.isPending
                    ? t('aodink:today.trialsLoading')
                    : trialsQuery.isError
                      ? t('aodink:today.trialsReadFailed', { error: errorText(trialsQuery.error, t('aodink:common.requestFailed')) })
                      : trialTotal === 0
                        ? t('aodink:today.noTrials')
                        : Object.entries(trialCounts)
                            .map(([state, count]) => `${trialStateLabel(state, t)} ${count}`)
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

        <Panel title={t('aodink:today.accountStatusTitle')}>
          {accountsQuery.isPending ? (
            <LoadingBlock />
          ) : accountsQuery.isError ? (
            <ErrorBlock
              message={t('aodink:today.accountsFailed', { error: errorText(accountsQuery.error, t('aodink:common.requestFailed')) })}
              onRetry={() => void accountsQuery.refetch()}
            />
          ) : rows.length === 0 ? (
            <EmptyBlock title={t('aodink:today.noAccounts')} hint={t('aodink:today.noAccountsHint')} />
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
                      {t('aodink:today.accountRow', {
                        id: account.acc_id,
                        type: account.acc_type ?? t('aodink:common.unknownType'),
                      })}
                    </div>
                    <div className="aod-row-sub">
                      {snapshot
                        ? t('aodink:today.snapshotLine', {
                            value: formatMoney(snapshot.total_assets, snapshot.currency),
                            time: formatDateTime(snapshot.observed_at),
                          })
                        : t('aodink:today.noSnapshot')}
                    </div>
                  </div>
                  <div className="aod-row-meta">
                    <Badge tone={trdEnvTone(account.trd_env)}>{trdEnvLabel(account.trd_env, t)}</Badge>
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
