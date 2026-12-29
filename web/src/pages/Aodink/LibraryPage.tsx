/** 种子与资料：私有资产的种类筛选、搜索、详情、版本与提案审批。 */
import { useState, type FormEvent } from 'react';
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
  type PrivateAssetVersion,
} from '@/api/aodink';
import {Badge, EmptyBlock, ErrorBlock, LoadingBlock, PageHeader, Panel} from './parts';
import {
  ASSET_KINDS,
  assetStatusLabel,
  assetStatusTone,
  formatDateTime,
  kindLabel, errorText } from './labels';

export default function LibraryPage() {
  const queryClient = useQueryClient();
  const [kind, setKind] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [query, setQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'warn'; text: string } | null>(null);

  const listQuery = useQuery({
    queryKey: ['aodink', 'assets', kind, query],
    queryFn: () =>
      query
        ? searchPrivateAssets(query, { kind: kind || undefined, limit: 100 })
        : listPrivateAssets({ kind: kind || undefined, limit: 100 }),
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
      setNotice({ tone: 'ok', text: `已通过候选版本${vars.versionNo !== undefined ? ` v${vars.versionNo}` : ''}，该版本现已生效。` });
      refresh();
    },
  });

  const rejectMutation = useMutation({
    mutationFn: ({ assetId, versionNo }: { assetId: string; versionNo?: number }) =>
      rejectPrivateAsset(assetId, versionNo),
    onSuccess: (_asset, vars) => {
      setNotice({ tone: 'ok', text: `已驳回候选版本${vars.versionNo !== undefined ? ` v${vars.versionNo}` : ''}。` });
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
          通过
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
          驳回
        </Button>
      </div>
    );
  };

  return (
    <div className="aod-page">
      <PageHeader
        title="种子与资料"
        description="浏览你的私有资产：原则、框架、参数、策略版本与复盘记录；候选提案需要你审批后才会生效。"
      />

      {notice && (
        <div className={notice.tone === 'ok' ? 'aod-notice' : 'aod-notice aod-notice--warn'} role="status">
          {notice.text}
        </div>
      )}
      {(approveMutation.isError || rejectMutation.isError) && (
        <ErrorBlock message={`操作失败：${errorText(approveMutation.error ?? rejectMutation.error)}`} />
      )}

      <div className="aod-library">
        <nav className="aod-kind-list" aria-label="资产种类">
          <button type="button" className={`aod-kind-btn${kind === '' ? ' active' : ''}`} onClick={() => { setKind(''); setSelectedId(null); }}>
            全部
          </button>
          {ASSET_KINDS.map((k) => (
            <button
              key={k.value}
              type="button"
              className={`aod-kind-btn${kind === k.value ? ' active' : ''}`}
              onClick={() => { setKind(k.value); setSelectedId(null); }}
            >
              {k.label}
            </button>
          ))}
        </nav>

        <Panel title={`资产列表${query ? ` · 搜索“${query}”` : ''}`}>
          <form className="aod-search-row" onSubmit={handleSearch}>
            <input
              className="aod-input"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="搜索标题或正文…"
              aria-label="搜索私有资产"
            />
            <Button type="submit" size="sm" variant="outline" aria-label="搜索">
              <Search className="h-3.5 w-3.5" aria-hidden />
            </Button>
          </form>
          {listQuery.isPending ? (
            <LoadingBlock label="正在加载资产…" />
          ) : listQuery.isError ? (
            <ErrorBlock message={`资产加载失败：${errorText(listQuery.error)}`} onRetry={() => void listQuery.refetch()} />
          ) : assets.length === 0 ? (
            <EmptyBlock
              title={query ? '没有匹配的资产' : '暂无私有资产'}
              hint={kind ? `“${kindLabel(kind)}”分类下还没有生效资产。` : '可以先切换分类，或稍后由 Aodink 助手沉淀种子资产。'}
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
                      <div className="aod-row-sub">{kindLabel(asset.kind)} · v{asset.current_version_no} · 更新于 {formatDateTime(asset.updated_at)}</div>
                    </div>
                    <div className="aod-row-meta">
                      <Badge tone={assetStatusTone(asset.status)}>{assetStatusLabel(asset.status)}</Badge>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </Panel>

        <Panel title="资产详情">
          {!effectiveId ? (
            <EmptyBlock title="请选择一个资产" hint="点开资产可查看正文、结构化内容与全部版本。" />
          ) : detailQuery.isPending ? (
            <LoadingBlock label="正在加载资产详情…" />
          ) : detailQuery.isError ? (
            <ErrorBlock message={`资产详情加载失败：${errorText(detailQuery.error)}`} onRetry={() => void detailQuery.refetch()} />
          ) : detail ? (
            <div className="aod-list">
              <div className="aod-row">
                <div className="aod-row-main">
                  <div className="aod-row-title" style={{ whiteSpace: 'normal' }}>{detail.title}</div>
                  <div className="aod-row-sub">{kindLabel(detail.kind)} · 当前版本 v{detail.current_version_no}</div>
                </div>
                <div className="aod-row-meta">
                  <Badge tone={assetStatusTone(detail.status)}>{assetStatusLabel(detail.status)}</Badge>
                  <Badge tone={assetStatusTone(detail.version?.status ?? '')}>{assetStatusLabel(detail.version?.status ?? '')}</Badge>
                </div>
              </div>

              <dl className="aod-kv">
                <dt>资产 ID</dt>
                <dd>{detail.asset_id}</dd>
                <dt>创建者</dt>
                <dd>{detail.created_by}</dd>
                <dt>生效时间</dt>
                <dd>{formatDateTime(detail.effective_from)}{detail.effective_to ? ` ~ ${formatDateTime(detail.effective_to)}` : ''}</dd>
                <dt>作用域</dt>
                <dd>{Object.keys(detail.scope ?? {}).length ? JSON.stringify(detail.scope) : '—'}</dd>
              </dl>

              {detail.version?.body && <p className="aod-prose">{detail.version.body}</p>}
              {detail.version?.structured && Object.keys(detail.version.structured).length > 0 && (
                <pre className="aod-code">{JSON.stringify(detail.version.structured, null, 2)}</pre>
              )}

              <div>
                <div className="aod-label" style={{ marginBottom: 8 }}>版本历史</div>
                {versionsQuery.isPending ? (
                  <LoadingBlock label="正在加载版本…" />
                ) : versionsQuery.isError ? (
                  <ErrorBlock message={`版本加载失败：${errorText(versionsQuery.error)}`} onRetry={() => void versionsQuery.refetch()} />
                ) : versions.length === 0 ? (
                  <EmptyBlock title="暂无版本记录" />
                ) : (
                  <div className="aod-list">
                    {versions.map((v) => (
                      <div key={v.version_no} className="aod-layer">
                        <div className="aod-layer-head">
                          <span className="aod-layer-name">v{v.version_no} · {v.title}</span>
                          <Badge tone={assetStatusTone(v.status)}>{assetStatusLabel(v.status)}</Badge>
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
            <EmptyBlock title="暂无资产详情" />
          )}
        </Panel>
      </div>
    </div>
  );
}
