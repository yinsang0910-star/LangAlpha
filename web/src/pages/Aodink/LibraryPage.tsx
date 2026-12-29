/** 种子与资料：私有资产的种类/状态筛选、搜索、详情、版本与提案审批。 */
import { useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Search, X } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  approvePrivateAsset,
  getPrivateAsset,
  listPrivateAssetVersions,
  listPrivateAssets,
  rejectPrivateAsset,
  searchPrivateAssets,
  type AssetStatusFilter,
  type PrivateAssetVersion,
} from '@/api/aodink';
import {Badge, EmptyBlock, ErrorBlock, LoadingBlock, PageHeader, Panel} from './parts';
import {
  ASSET_KINDS,
  assetStatusLabel,
  assetStatusTone,
  formatDateTime,
  kindLabel, errorText } from './labels';

const STATUS_FILTERS: readonly { value: AssetStatusFilter; labelKey: string }[] = [
  { value: 'all', labelKey: 'aodink:library.status.all' },
  { value: 'candidate', labelKey: 'aodink:library.status.candidate' },
  { value: 'active', labelKey: 'aodink:library.status.active' },
];

export default function LibraryPage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [kind, setKind] = useState('');
  const [status, setStatus] = useState<AssetStatusFilter>('all');
  const [searchInput, setSearchInput] = useState('');
  const [query, setQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'warn'; text: string } | null>(null);

  const listQuery = useQuery({
    queryKey: ['aodink', 'assets', kind, status, query],
    queryFn: () =>
      query
        ? searchPrivateAssets(query, { kind: kind || undefined, status, limit: 100 })
        : listPrivateAssets({ kind: kind || undefined, status, limit: 100 }),
  });
  const assets = listQuery.data ?? [];
  const effectiveId = selectedId ?? assets[0]?.asset_id ?? null;

  const detailQuery = useQuery({
    queryKey: ['aodink', 'asset', effectiveId],
    queryFn: () => getPrivateAsset(effectiveId as string),
    enabled: !!effectiveId,
  });

  const versionsQuery = useQuery({
    queryKey: ['aodink', 'asset-versions', effectiveId],
    queryFn: () => listPrivateAssetVersions(effectiveId as string),
    enabled: !!effectiveId,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['aodink', 'assets'] });
    void queryClient.invalidateQueries({ queryKey: ['aodink', 'asset'] });
    void queryClient.invalidateQueries({ queryKey: ['aodink', 'asset-versions'] });
    void queryClient.invalidateQueries({ queryKey: ['aodink', 'today'] });
  };

  const approveMutation = useMutation({
    mutationFn: ({ assetId, versionNo }: { assetId: string; versionNo?: number }) =>
      approvePrivateAsset(assetId, versionNo),
    onSuccess: (_asset, vars) => {
      const version = vars.versionNo !== undefined ? ` v${vars.versionNo}` : '';
      setNotice({ tone: 'ok', text: t('aodink:library.approved', { version }) });
      refresh();
    },
  });

  const rejectMutation = useMutation({
    mutationFn: ({ assetId, versionNo }: { assetId: string; versionNo?: number }) =>
      rejectPrivateAsset(assetId, versionNo),
    onSuccess: (_asset, vars) => {
      const version = vars.versionNo !== undefined ? ` v${vars.versionNo}` : '';
      setNotice({ tone: 'ok', text: t('aodink:library.rejected', { version }) });
      refresh();
    },
  });

  const handleSearch = (event: FormEvent) => {
    event.preventDefault();
    setQuery(searchInput.trim());
    setSelectedId(null);
  };

  const detail = detailQuery.data;
  const versions = versionsQuery.data ?? [];

  const renderVersionActions = (version: PrivateAssetVersion, assetId: string) => {
    if (version.status !== 'candidate') return null;
    return (
      <div className="flex gap-2">
        <Button
          size="sm"
          onClick={() => {
            setNotice(null);
            approveMutation.mutate({ assetId, versionNo: version.version_no });
          }}
          disabled={approveMutation.isPending || rejectMutation.isPending}
        >
          <Check className="mr-1 h-3.5 w-3.5" aria-hidden />
          {t('aodink:library.approve')}
        </Button>
        <Button
          size="sm"
          variant="outline"
          onClick={() => {
            setNotice(null);
            rejectMutation.mutate({ assetId, versionNo: version.version_no });
          }}
          disabled={approveMutation.isPending || rejectMutation.isPending}
        >
          <X className="mr-1 h-3.5 w-3.5" aria-hidden />
          {t('aodink:library.reject')}
        </Button>
      </div>
    );
  };

  return (
    <div className="aod-page">
      <PageHeader title={t('aodink:library.title')} description={t('aodink:library.description')} />

      {notice && (
        <div className={notice.tone === 'ok' ? 'aod-notice' : 'aod-notice aod-notice--warn'} role="status">
          {notice.text}
        </div>
      )}
      {(approveMutation.isError || rejectMutation.isError) && (
        <ErrorBlock
          message={t('aodink:library.actionFailed', {
            error: errorText(approveMutation.error ?? rejectMutation.error, t('aodink:common.requestFailed')),
          })}
        />
      )}

      <div className="aod-library">
        <nav className="aod-kind-list" aria-label={t('aodink:library.kindsAria')}>
          <button type="button" className={`aod-kind-btn${kind === '' ? ' active' : ''}`} onClick={() => { setKind(''); setSelectedId(null); }}>
            {t('aodink:library.allKinds')}
          </button>
          {ASSET_KINDS.map((k) => (
            <button
              key={k.value}
              type="button"
              className={`aod-kind-btn${kind === k.value ? ' active' : ''}`}
              onClick={() => { setKind(k.value); setSelectedId(null); }}
            >
              {t(k.labelKey)}
            </button>
          ))}
        </nav>

        <Panel title={query ? t('aodink:library.listTitleSearch', { query }) : t('aodink:library.listTitle')}>
          <div className="aod-kind-list" role="group" aria-label={t('aodink:library.statusAria')}>
            {STATUS_FILTERS.map((option) => (
              <button
                key={option.value}
                type="button"
                className={`aod-kind-btn${status === option.value ? ' active' : ''}`}
                aria-pressed={status === option.value}
                onClick={() => { setStatus(option.value); setSelectedId(null); }}
              >
                {t(option.labelKey)}
              </button>
            ))}
          </div>
          <form className="aod-search-row" onSubmit={handleSearch}>
            <input
              className="aod-input"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder={t('aodink:library.searchPlaceholder')}
              aria-label={t('aodink:library.searchAria')}
            />
            <Button type="submit" size="sm" variant="outline" aria-label={t('aodink:library.search')}>
              <Search className="h-3.5 w-3.5" aria-hidden />
            </Button>
          </form>
          {listQuery.isPending ? (
            <LoadingBlock label={t('aodink:library.loadingAssets')} />
          ) : listQuery.isError ? (
            <ErrorBlock
              message={t('aodink:library.assetsFailed', { error: errorText(listQuery.error, t('aodink:common.requestFailed')) })}
              onRetry={() => void listQuery.refetch()}
            />
          ) : assets.length === 0 ? (
            <EmptyBlock
              title={query ? t('aodink:library.noMatches') : t('aodink:library.empty')}
              hint={kind ? t('aodink:library.emptyKind', { kind: kindLabel(kind, t) }) : t('aodink:library.emptyHint')}
            />
          ) : (
            <div className="aod-list">
              {assets.map((asset) => {
                const active = asset.asset_id === effectiveId;
                return (
                  <button
                    key={asset.asset_id}
                    type="button"
                    className={`aod-row aod-row--interactive${active ? ' aod-row--selected' : ''}`}
                    onClick={() => { setSelectedId(asset.asset_id); setNotice(null); }}
                  >
                    <div className="aod-row-main">
                      <div className="aod-row-title">{asset.title}</div>
                      <div className="aod-row-sub">
                        {t('aodink:library.assetRowSub', {
                          kind: kindLabel(asset.kind, t),
                          version: asset.current_version_no,
                          time: formatDateTime(asset.updated_at),
                        })}
                      </div>
                    </div>
                    <div className="aod-row-meta">
                      <Badge tone={assetStatusTone(asset.status)}>{assetStatusLabel(asset.status, t)}</Badge>
                      {asset.version?.status === 'candidate' && (
                        <Badge tone="warn">{assetStatusLabel('candidate', t)}</Badge>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </Panel>

        <Panel title={t('aodink:library.detailTitle')}>
          {!effectiveId ? (
            <EmptyBlock title={t('aodink:library.pickAsset')} hint={t('aodink:library.pickAssetHint')} />
          ) : detailQuery.isPending ? (
            <LoadingBlock label={t('aodink:library.loadingDetail')} />
          ) : detailQuery.isError ? (
            <ErrorBlock
              message={t('aodink:library.detailFailed', { error: errorText(detailQuery.error, t('aodink:common.requestFailed')) })}
              onRetry={() => void detailQuery.refetch()}
            />
          ) : detail ? (
            <div className="aod-list">
              <div className="aod-row">
                <div className="aod-row-main">
                  <div className="aod-row-title" style={{ whiteSpace: 'normal' }}>{detail.title}</div>
                  <div className="aod-row-sub">
                    {t('aodink:library.currentVersionSub', {
                      kind: kindLabel(detail.kind, t),
                      version: detail.current_version_no,
                    })}
                  </div>
                </div>
                <div className="aod-row-meta">
                  <Badge tone={assetStatusTone(detail.status)}>{assetStatusLabel(detail.status, t)}</Badge>
                  <Badge tone={assetStatusTone(detail.version?.status ?? '')}>{assetStatusLabel(detail.version?.status ?? '', t)}</Badge>
                </div>
              </div>

              <dl className="aod-kv">
                <dt>{t('aodink:library.assetId')}</dt>
                <dd>{detail.asset_id}</dd>
                <dt>{t('aodink:library.createdBy')}</dt>
                <dd>{detail.created_by}</dd>
                <dt>{t('aodink:library.effectiveWindow')}</dt>
                <dd>{formatDateTime(detail.effective_from)}{detail.effective_to ? ` ~ ${formatDateTime(detail.effective_to)}` : ''}</dd>
                <dt>{t('aodink:library.scope')}</dt>
                <dd>{Object.keys(detail.scope ?? {}).length ? JSON.stringify(detail.scope) : '—'}</dd>
              </dl>

              {detail.version?.body && <p className="aod-prose">{detail.version.body}</p>}
              {detail.version?.structured && Object.keys(detail.version.structured).length > 0 && (
                <pre className="aod-code">{JSON.stringify(detail.version.structured, null, 2)}</pre>
              )}

              <div>
                <div className="aod-label" style={{ marginBottom: 8 }}>{t('aodink:library.versionHistory')}</div>
                {versionsQuery.isPending ? (
                  <LoadingBlock label={t('aodink:library.loadingVersions')} />
                ) : versionsQuery.isError ? (
                  <ErrorBlock
                    message={t('aodink:library.versionsFailed', { error: errorText(versionsQuery.error, t('aodink:common.requestFailed')) })}
                    onRetry={() => void versionsQuery.refetch()}
                  />
                ) : versions.length === 0 ? (
                  <EmptyBlock title={t('aodink:library.noVersions')} />
                ) : (
                  <div className="aod-list">
                    {versions.map((v) => (
                      <div key={v.version_no} className="aod-layer">
                        <div className="aod-layer-head">
                          <span className="aod-layer-name">
                            {t('aodink:library.versionRow', { version: v.version_no, title: v.title })}
                          </span>
                          <Badge tone={assetStatusTone(v.status)}>{assetStatusLabel(v.status, t)}</Badge>
                        </div>
                        <div className="aod-row-sub">
                          {v.changed_by} · {formatDateTime(v.created_at)}
                          {v.change_reason ? ` · ${v.change_reason}` : ''}
                        </div>
                        {v.body && v.version_no !== detail.current_version_no && (
                          <p className="aod-prose">{v.body}</p>
                        )}
                        {renderVersionActions(v, detail.asset_id)}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          ) : (
            <EmptyBlock title={t('aodink:library.noDetail')} />
          )}
        </Panel>
      </div>
    </div>
  );
}
