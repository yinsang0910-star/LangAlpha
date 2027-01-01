/**
 * Private assets & strategy/risk rule centre: browse/search active and
 * candidate assets, highlight candidates awaiting the owner's approval, inspect
 * versions and audit events, and run the full propose → approve/reject →
 * rollback loop. Quick cards seed a proposal for the common config scopes.
 */
import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  ASSET_KINDS,
  approveAsset,
  createPrivateAsset,
  errorMessage,
  listPrivateAssets,
  proposeAssetRevision,
  rejectAsset,
  rollbackAsset,
  type AssetListParams,
  type AssetProposalInput,
  type AssetStatusFilter,
  type AssetVersion,
  type PrivateAsset,
} from '../../hooks/financeOpsApi';
import {
  opsKeys,
  useAssetEvents,
  useAssetVersions,
  usePrivateAsset,
  usePrivateAssets,
} from '../../hooks/useFinanceOps';
import {
  OpsBadge,
  OpsButton,
  OpsCallout,
  OpsCard,
  OpsDetails,
  OpsEmpty,
  OpsError,
  OpsField,
  OpsInput,
  OpsJson,
  OpsLoading,
  OpsSelect,
  OpsTabs,
  OpsTextarea,
  useOpsFormatters,
  type BadgeTone,
} from './OpsParts';
import {
  ACTOR_KEYS,
  ASSET_EVENT_KEYS,
  ASSET_KIND_KEYS,
  ENV_KEYS,
  ORDER_TYPE_KEYS,
  VERSION_STATUS_KEYS,
  VERDICT_KEYS,
  labelOf,
  scopeLabels,
} from './labels';
import { isReadOnlyAutopilotConfig, summarizeAssetTitle } from './assetWords';

interface QuickCard {
  key: string;
  kind: string;
  scope: Record<string, unknown>;
  schema: 'risk' | 'ledger' | 'autopilot' | 'policy' | 'json';
}

const QUICK_CARDS: readonly QuickCard[] = [
  { key: 'risk', kind: 'parameter_threshold', scope: { risk: 'limits' }, schema: 'risk' },
  { key: 'ledger', kind: 'parameter_threshold', scope: { ledger: 'recon' }, schema: 'ledger' },
  { key: 'rotation', kind: 'parameter', scope: { rotation: 'config' }, schema: 'json' },
  { key: 'allocation', kind: 'parameter', scope: { allocation: 'config' }, schema: 'json' },
  { key: 'validation', kind: 'parameter', scope: { validation: 'gates' }, schema: 'json' },
  { key: 'autopilot', kind: 'parameter', scope: { autopilot: 'config' }, schema: 'autopilot' },
  { key: 'policy', kind: 'policy', scope: {}, schema: 'policy' },
];

const POLICY_EFFECTS = ['allow', 'require_approval', 'deny', 'notify'] as const;

// The documented "授权甲" fallback shape; priority is left to the server's
// own contract rather than hardcoded here.
const POLICY_SKELETON = {
  v: 1,
  name: '',
  when: { all: [] },
  effect: 'require_approval',
  reason: '',
};

const FIELD_LABEL_KEYS: Record<string, string> = {
  stop_loss_pct: 'financeOps:rules.field.stopLossPct',
  take_profit_pct: 'financeOps:rules.field.takeProfitPct',
  max_holding_days: 'financeOps:rules.field.maxHoldingDays',
  daily_drawdown_pct: 'financeOps:rules.field.dailyDrawdownPct',
  max_drawdown_pct: 'financeOps:rules.field.maxDrawdownPct',
  max_drawdown_halt_all: 'financeOps:rules.field.maxDrawdownHaltAll',
  snapshot_abs_tolerance: 'financeOps:rules.field.snapshotAbsTolerance',
  snapshot_rel_tolerance: 'financeOps:rules.field.snapshotRelTolerance',
  cash_swing_abs: 'financeOps:rules.field.cashSwingAbs',
  order_qty_epsilon: 'financeOps:rules.field.orderQtyEpsilon',
  enabled: 'financeOps:rules.field.enabled',
  trd_env: 'financeOps:rules.field.trdEnv',
  account_id: 'financeOps:rules.field.accountId',
  order_type: 'financeOps:rules.field.orderType',
  total_capital: 'financeOps:rules.field.totalCapital',
  days: 'financeOps:rules.field.days',
  symbols: 'financeOps:rules.field.symbols',
  name: 'financeOps:rules.field.name',
  effect: 'financeOps:rules.field.effect',
  priority: 'financeOps:rules.field.priority',
  reason: 'financeOps:rules.field.reason',
};

function fieldLabel(key: string, t: (k: string) => string): string {
  const localeKey = FIELD_LABEL_KEYS[key];
  return localeKey ? t(localeKey) : key;
}

function statusTone(status: string): BadgeTone {
  if (status === 'active' || status === 'approved') return 'success';
  if (status === 'candidate') return 'accent';
  if (status === 'rejected' || status === 'expired') return 'danger';
  return 'neutral';
}

function readObject(text: string): Record<string, unknown> {
  try {
    const value = JSON.parse(text);
    return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

function schemaOf(asset: PrivateAsset | null | undefined, kind: string, scope: Record<string, unknown>): QuickCard['schema'] {
  const current = (asset?.scope ?? scope) as Record<string, unknown>;
  if (current.risk === 'limits') return 'risk';
  if (current.ledger === 'recon') return 'ledger';
  if (current.autopilot === 'config') return 'autopilot';
  if (kind === 'policy' || kind === 'constraint') return 'policy';
  return 'json';
}

interface FormSeed {
  nonce: number;
  asset?: PrivateAsset;
  kind: string;
  scope: Record<string, unknown>;
  structured?: Record<string, unknown>;
}

function ProposalForm({ seed, onClose, onDone }: { seed: FormSeed; onClose: () => void; onDone: (asset: PrivateAsset) => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const asset = seed.asset;
  const revision = !!asset;
  const [kind, setKind] = useState(asset?.kind ?? seed.kind);
  const [title, setTitle] = useState(asset ? asset.version.title : '');
  const [body, setBody] = useState(asset ? asset.version.body : '');
  const [scopeText, setScopeText] = useState(JSON.stringify(asset ? asset.scope : seed.scope, null, 2));
  const [structuredText, setStructuredText] = useState(JSON.stringify(asset ? asset.version.structured : seed.structured ?? {}, null, 2));
  const [evidenceText, setEvidenceText] = useState(JSON.stringify(asset ? asset.version.evidence ?? [] : [], null, 2));
  const [reason, setReason] = useState(asset?.version.change_reason ?? '');
  const [effectiveFrom, setEffectiveFrom] = useState('');
  const [effectiveTo, setEffectiveTo] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const schema = schemaOf(asset, kind, seed.scope);
  const structuredObj = readObject(structuredText);
  const scopeObj = revision && asset ? asset.scope : readObject(scopeText);
  const readOnlyAutopilot = isReadOnlyAutopilotConfig(scopeObj, structuredObj);

  const setField = (key: string, value: unknown) => {
    const next = { ...structuredObj };
    if (value === undefined || value === null || value === '') delete next[key];
    else next[key] = value;
    setStructuredText(JSON.stringify(next, null, 2));
  };

  const mutation = useMutation({
    mutationFn: (payload: AssetProposalInput) => {
      if (readOnlyAutopilot) throw new Error(t('financeOps:rules.realAutopilotBlocked'));
      return revision && asset ? proposeAssetRevision(asset.asset_id, payload) : createPrivateAsset(payload);
    },
    onSuccess: (saved) => {
      void qc.invalidateQueries({ queryKey: opsKeys.assets() });
      onDone(saved);
    },
  });

  const submit = () => {
    setFormError(null);
    try {
      if (readOnlyAutopilot) throw new Error(t('financeOps:rules.realAutopilotBlocked'));
      if (!title.trim()) throw new Error(t('financeOps:rules.titleRequired'));
      let structured: unknown;
      try {
        structured = structuredText.trim() ? JSON.parse(structuredText) : {};
      } catch {
        throw new Error(t('financeOps:common.invalidJson', { field: t('financeOps:rules.structured') }));
      }
      if (!structured || typeof structured !== 'object' || Array.isArray(structured)) {
        throw new Error(t('financeOps:common.expectObject', { field: t('financeOps:rules.structured') }));
      }
      let scope: unknown = {};
      if (!revision) {
        try {
          scope = scopeText.trim() ? JSON.parse(scopeText) : {};
        } catch {
          throw new Error(t('financeOps:common.invalidJson', { field: t('financeOps:rules.scope') }));
        }
        if (!scope || typeof scope !== 'object' || Array.isArray(scope)) {
          throw new Error(t('financeOps:common.expectObject', { field: t('financeOps:rules.scope') }));
        }
      }
      let evidence: unknown = [];
      try {
        evidence = evidenceText.trim() ? JSON.parse(evidenceText) : [];
      } catch {
        throw new Error(t('financeOps:common.invalidJson', { field: t('financeOps:rules.evidence') }));
      }
      if (!Array.isArray(evidence)) throw new Error(t('financeOps:common.expectArray', { field: t('financeOps:rules.evidence') }));
      const isoOrNull = (value: string, label: string): string | null | undefined => {
        if (!value) return undefined;
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) throw new Error(t('financeOps:common.invalidDate'));
        void label;
        return date.toISOString();
      };
      const from = isoOrNull(effectiveFrom, 'effective_from');
      const to = isoOrNull(effectiveTo, 'effective_to');
      const payload: AssetProposalInput = {
        title: title.trim(),
        body,
        structured: structured as Record<string, unknown>,
        evidence: evidence as Array<Record<string, unknown>>,
        ...(reason.trim() ? { change_reason: reason.trim() } : {}),
        ...(from ? { effective_from: from } : {}),
        ...(to ? { effective_to: to } : {}),
        ...(revision ? {} : { kind, scope: scope as Record<string, unknown> }),
      };
      mutation.mutate(payload);
    } catch (err) {
      setFormError(errorMessage(err));
    }
  };

  const numField = (key: string, label: string, hint?: string) => {
    const value = structuredObj[key];
    return (
      <OpsField key={key} label={label} hint={hint}>
        <OpsInput
          type="number"
          inputMode="decimal"
          value={typeof value === 'number' ? String(value) : ''}
          onChange={(e) => {
            const raw = e.target.value.trim();
            if (!raw) return setField(key, '');
            const n = Number(raw);
            setField(key, Number.isFinite(n) ? n : raw);
          }}
        />
      </OpsField>
    );
  };

  const textField = (key: string, label: string, hint?: string, placeholder?: string) => {
    const value = structuredObj[key];
    return (
      <OpsField key={key} label={label} hint={hint}>
        <OpsInput
          value={typeof value === 'string' ? value : ''}
          placeholder={placeholder}
          onChange={(e) => setField(key, e.target.value)}
        />
      </OpsField>
    );
  };

  return (
    <OpsCard
      tone={revision ? undefined : 'accent'}
      title={revision ? t('financeOps:rules.reviseTitle', { title: summarizeAssetTitle(asset?.title ?? '').short || asset?.title || '' }) : t('financeOps:rules.newTitle')}
      subtitle={revision ? t('financeOps:rules.reviseSub') : t('financeOps:rules.newSub')}
      actions={<OpsButton size="sm" variant="ghost" onClick={onClose}>{t('financeOps:common.cancel')}</OpsButton>}
    >
      <div className="ops-stack">
        <div className="ops-form-grid">
          {!revision && (
            <OpsField label={t('financeOps:rules.kind')}>
              <OpsSelect value={kind} onChange={(e) => setKind(e.target.value)}>
                {ASSET_KINDS.map((k) => (
                  <option key={k} value={k}>{labelOf(ASSET_KIND_KEYS, k, t)}</option>
                ))}
              </OpsSelect>
            </OpsField>
          )}
          <OpsField label={t('financeOps:rules.title')} hint={t('financeOps:rules.required')}>
            <OpsInput value={title} onChange={(e) => setTitle(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:rules.changeReason')} hint={t('financeOps:rules.changeReasonHint')}>
            <OpsInput value={reason} onChange={(e) => setReason(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:rules.effectiveFrom')} hint={t('financeOps:compare.optional')}>
            <OpsInput type="datetime-local" value={effectiveFrom} onChange={(e) => setEffectiveFrom(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:rules.effectiveTo')} hint={t('financeOps:compare.optional')}>
            <OpsInput type="datetime-local" value={effectiveTo} onChange={(e) => setEffectiveTo(e.target.value)} />
          </OpsField>
          <OpsField label={t('financeOps:rules.body')} wide>
            <OpsTextarea value={body} onChange={(e) => setBody(e.target.value)} style={{ fontFamily: 'inherit', minHeight: 64 }} />
          </OpsField>
        </div>

        {schema === 'risk' && (
          <div className="ops-form-grid">
            {numField('stop_loss_pct', fieldLabel('stop_loss_pct', t), t('financeOps:rules.fractionHint'))}
            {numField('take_profit_pct', fieldLabel('take_profit_pct', t), t('financeOps:rules.fractionHint'))}
            {numField('max_holding_days', fieldLabel('max_holding_days', t), t('financeOps:rules.daysHint'))}
            {numField('daily_drawdown_pct', fieldLabel('daily_drawdown_pct', t), t('financeOps:rules.fractionHint'))}
            {numField('max_drawdown_pct', fieldLabel('max_drawdown_pct', t), t('financeOps:rules.fractionHint'))}
            <label className="ops-check">
              <input
                type="checkbox"
                checked={structuredObj.max_drawdown_halt_all === true}
                onChange={(e) => setField('max_drawdown_halt_all', e.target.checked)}
              />
              {fieldLabel('max_drawdown_halt_all', t)}
            </label>
          </div>
        )}
        {schema === 'ledger' && (
          <div className="ops-form-grid">
            {numField('snapshot_abs_tolerance', fieldLabel('snapshot_abs_tolerance', t))}
            {numField('snapshot_rel_tolerance', fieldLabel('snapshot_rel_tolerance', t))}
            {numField('cash_swing_abs', fieldLabel('cash_swing_abs', t))}
            {numField('order_qty_epsilon', fieldLabel('order_qty_epsilon', t))}
          </div>
        )}
        {schema === 'autopilot' && (
          <div className="ops-form-grid">
            <label className="ops-check">
              <input type="checkbox" checked={structuredObj.enabled === true} onChange={(e) => setField('enabled', e.target.checked)} />
              {fieldLabel('enabled', t)}
            </label>
            <OpsField label={fieldLabel('trd_env', t)}>
              <OpsSelect value={typeof structuredObj.trd_env === 'string' ? structuredObj.trd_env : ''} onChange={(e) => setField('trd_env', e.target.value)}>
                <option value="">—</option>
                <option value="SIMULATE">{labelOf(ENV_KEYS, 'SIMULATE', t)}</option>
                <option value="REAL">{labelOf(ENV_KEYS, 'REAL', t)}</option>
              </OpsSelect>
            </OpsField>
            {textField('account_id', fieldLabel('account_id', t))}
            {textField('order_type', fieldLabel('order_type', t), undefined, labelOf(ORDER_TYPE_KEYS, 'NORMAL', t))}
            {numField('total_capital', fieldLabel('total_capital', t))}
            {numField('days', fieldLabel('days', t), t('financeOps:rules.daysHint'))}
            <OpsField label={fieldLabel('symbols', t)} hint={t('financeOps:common.commaHint')}>
              <OpsInput
                value={Array.isArray(structuredObj.symbols) ? (structuredObj.symbols as unknown[]).join(', ') : ''}
                placeholder="HK.00700, US.AAPL"
                onChange={(e) => {
                  const list = e.target.value.split(/[\s,，]+/).map((s) => s.trim()).filter(Boolean);
                  setField('symbols', list.length ? list : '');
                }}
              />
            </OpsField>
          </div>
        )}
        {schema === 'policy' && (
          <div className="ops-form-grid">
            {textField('name', fieldLabel('name', t))}
            <OpsField label={fieldLabel('effect', t)}>
              <OpsSelect value={typeof structuredObj.effect === 'string' ? structuredObj.effect : ''} onChange={(e) => setField('effect', e.target.value)}>
                <option value="">—</option>
                {POLICY_EFFECTS.map((effect) => (
                  <option key={effect} value={effect}>{labelOf(VERDICT_KEYS, effect, t)}</option>
                ))}
              </OpsSelect>
            </OpsField>
            {numField('priority', fieldLabel('priority', t))}
            {textField('reason', fieldLabel('reason', t))}
          </div>
        )}

        <OpsDetails summary={t('financeOps:rules.advancedJson')} open={schema === 'json'}>
          <div className="ops-stack">
            <OpsField
              label={t('financeOps:rules.scope')}
              wide
              hint={revision ? t('financeOps:rules.scopeRevisionHint') : t('financeOps:rules.scopeHint')}
            >
              <OpsTextarea value={scopeText} readOnly={revision} onChange={(e) => setScopeText(e.target.value)} />
            </OpsField>
            <span className="ops-field-hint">{t('financeOps:rules.structuredHint')}</span>
            <OpsTextarea value={structuredText} onChange={(e) => setStructuredText(e.target.value)} />
          </div>
        </OpsDetails>
        <OpsDetails summary={t('financeOps:rules.evidence')}>
          <OpsTextarea value={evidenceText} onChange={(e) => setEvidenceText(e.target.value)} />
        </OpsDetails>

        {readOnlyAutopilot && <OpsCallout tone="warn">{t('financeOps:rules.realAutopilotReadOnly')}</OpsCallout>}
        {(formError || mutation.error) && <OpsCallout tone="danger">{formError || errorMessage(mutation.error)}</OpsCallout>}
        <div className="ops-actions">
          <OpsButton variant="primary" busy={mutation.isPending} disabled={readOnlyAutopilot} onClick={submit}>
            {mutation.isPending ? t('financeOps:rules.submitting') : t('financeOps:rules.submit')}
          </OpsButton>
          <span className="ops-small ops-muted">{t('financeOps:rules.approvalNote')}</span>
        </div>
      </div>
    </OpsCard>
  );
}

function AssetDetail({
  assetId,
  onRevise,
}: {
  assetId: string;
  onRevise: (asset: PrivateAsset) => void;
}) {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const qc = useQueryClient();
  const assetQ = usePrivateAsset(assetId);
  const versionsQ = useAssetVersions(assetId);
  const eventsQ = useAssetEvents(assetId);
  const [rejectReason, setRejectReason] = useState('');
  const [rollbackReason, setRollbackReason] = useState('');
  const [feedback, setFeedback] = useState<{ tone: 'accent' | 'danger'; text: string } | null>(null);

  const refresh = () => void qc.invalidateQueries({ queryKey: opsKeys.assets() });
  const decision = useMutation({
    mutationFn: async (kind: 'approve' | 'reject' | 'rollback') => {
      const asset = assetQ.data;
      if (!asset) throw new Error(t('financeOps:rules.assetMissing'));
      const candidate = versionsQ.data?.find((v) => v.status === 'candidate');
      const current = candidate ?? asset.version;
      if (isReadOnlyAutopilotConfig(asset.scope, current.structured)) {
        throw new Error(t('financeOps:rules.realAutopilotBlocked'));
      }
      const versionNo = candidate?.version_no ?? (asset.version.status === 'candidate' ? asset.version.version_no : undefined);
      if (kind === 'approve') return approveAsset(assetId, versionNo ? { version_no: versionNo } : {});
      if (kind === 'reject') return rejectAsset(assetId, { ...(versionNo ? { version_no: versionNo } : {}), ...(rejectReason.trim() ? { reason: rejectReason.trim() } : {}) });
      throw new Error(t('financeOps:rules.rollbackTargetMissing'));
    },
    onSuccess: (row) => {
      setFeedback({ tone: 'accent', text: t('financeOps:rules.decisionDone', { status: row.status, version: row.current_version_no }) });
      setRejectReason('');
      refresh();
    },
    onError: (err) => setFeedback({ tone: 'danger', text: errorMessage(err) || t('financeOps:rules.decisionFailed') }),
  });
  const rollback = useMutation({
    mutationFn: (versionNo: number) => {
      const asset = assetQ.data;
      if (!asset) throw new Error(t('financeOps:rules.assetMissing'));
      const target = versionsQ.data?.find((v) => v.version_no === versionNo);
      if (isReadOnlyAutopilotConfig(asset.scope, asset.version.structured)
        || isReadOnlyAutopilotConfig(asset.scope, target?.structured)) {
        throw new Error(t('financeOps:rules.realAutopilotBlocked'));
      }
      return rollbackAsset(assetId, { to_version_no: versionNo, ...(rollbackReason.trim() ? { reason: rollbackReason.trim() } : {}) });
    },
    onSuccess: (row) => {
      setFeedback({ tone: 'accent', text: t('financeOps:rules.rollbackDone', { version: row.current_version_no }) });
      refresh();
    },
    onError: (err) => setFeedback({ tone: 'danger', text: errorMessage(err) || t('financeOps:rules.decisionFailed') }),
  });

  if (assetQ.isLoading) return <OpsLoading label={t('financeOps:common.loading')} />;
  if (assetQ.error) return <OpsError message={errorMessage(assetQ.error)} onRetry={() => void assetQ.refetch()} retryLabel={t('financeOps:common.retry')} />;
  const asset = assetQ.data;
  if (!asset) return null;
  const candidate = versionsQ.data?.find((v) => v.status === 'candidate') ?? (asset.version.status === 'candidate' ? asset.version : undefined);
  const version = candidate ?? asset.version;
  const busy = decision.isPending || rollback.isPending;
  const summary = summarizeAssetTitle(asset.title);
  const readOnlyVersion = (v: AssetVersion) => isReadOnlyAutopilotConfig(asset.scope, v.structured);
  const readOnlyAutopilot = readOnlyVersion(version);
  const rollbackBlocked = readOnlyAutopilot || readOnlyVersion(asset.version);

  return (
    <OpsCard
      title={summary.short || asset.title}
      actions={
        <div className="ops-actions">
          <OpsBadge>{labelOf(ASSET_KIND_KEYS, asset.kind, t)}</OpsBadge>
          <OpsBadge tone={statusTone(version.status)}>{labelOf(VERSION_STATUS_KEYS, version.status, t)}</OpsBadge>
        </div>
      }
    >
      <div className="ops-stack">
        {feedback && <OpsCallout tone={feedback.tone}>{feedback.text}</OpsCallout>}
        <div className="ops-row">
          <span className="ops-chip">{t('financeOps:rules.version')} v{version.version_no}</span>
          <span className="ops-chip">{t('financeOps:rules.createdBy')} {labelOf(ACTOR_KEYS, asset.created_by, t)}</span>
          <span className="ops-chip">{t('financeOps:rules.updatedAt')} {dt(asset.updated_at)}</span>
          {scopeLabels(asset.scope, t).map((chip) => (
            <span key={chip} className="ops-chip">{chip}</span>
          ))}
        </div>

        {readOnlyAutopilot ? (
          <OpsCallout tone="warn">{t('financeOps:rules.realAutopilotReadOnly')}</OpsCallout>
        ) : candidate ? (
          <OpsCallout tone="accent">
            <div className="ops-row is-between">
              <span>{t('financeOps:rules.candidateNote', { version: version.version_no })}</span>
              <div className="ops-actions">
                <OpsButton variant="primary" size="sm" busy={busy} onClick={() => decision.mutate('approve')}>
                  {t('financeOps:rules.approve')}
                </OpsButton>
                <OpsButton variant="danger" size="sm" busy={busy} onClick={() => decision.mutate('reject')}>
                  {t('financeOps:rules.reject')}
                </OpsButton>
              </div>
            </div>
            <div style={{ marginTop: 8 }}>
              <OpsInput
                placeholder={t('financeOps:rules.rejectReason')}
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
              />
            </div>
          </OpsCallout>
        ) : null}

        <div className="ops-actions">
          {!readOnlyAutopilot && (
            <OpsButton size="sm" variant="secondary" onClick={() => onRevise(asset)}>
              {t('financeOps:rules.revise')}
            </OpsButton>
          )}
          <OpsButton size="sm" variant="ghost" onClick={() => void assetQ.refetch()}>
            {t('financeOps:common.refresh')}
          </OpsButton>
        </div>

        <div className="ops-small ops-muted">{t('financeOps:rules.basis')}</div>
        {version.body ? (
          <>
            <div className="ops-callout" style={{ whiteSpace: 'pre-wrap' }}>
              {version.body.length > 220 ? `${version.body.slice(0, 220)}…` : version.body}
            </div>
            {version.body.length > 220 ? (
              <OpsDetails summary={t('financeOps:rules.fullBody')}>
                <div className="ops-callout" style={{ whiteSpace: 'pre-wrap' }}>{version.body}</div>
              </OpsDetails>
            ) : null}
          </>
        ) : (
          <div className="ops-small ops-muted">{t('financeOps:rules.noBasisText')}</div>
        )}
        {Array.isArray(version.evidence) && version.evidence.length > 0 && (
          <OpsDetails summary={t('financeOps:rules.evidence')}>
            <OpsJson value={version.evidence} maxHeight={180} />
          </OpsDetails>
        )}
        <OpsDetails summary={t('financeOps:rules.technicalJson')}>
          <OpsJson
            value={{
              asset_id: asset.asset_id,
              fullTitle: summary.full,
              versionTitle: version.title,
              changeReason: version.change_reason ?? null,
              scope: asset.scope,
              structured: version.structured,
              evidence: version.evidence,
            }}
            maxHeight={240}
          />
        </OpsDetails>

        <hr className="ops-divider" />
        <OpsCard title={t('financeOps:rules.versionsTitle')} subtitle={t('financeOps:rules.versionsSub')}>
          {versionsQ.isLoading ? (
            <OpsLoading label={t('financeOps:common.loading')} />
          ) : !versionsQ.data?.length ? (
            <OpsEmpty>{t('financeOps:rules.versionsEmpty')}</OpsEmpty>
          ) : (
            <div className="ops-list">
              {versionsQ.data.map((v: AssetVersion) => {
                const rollbackable = !rollbackBlocked
                  && !readOnlyVersion(v)
                  && (v.status === 'superseded' || (v.status === 'active' && v.version_no !== asset.current_version_no));
                return (
                  <div key={v.version_no} className="ops-item">
                    <div className="ops-row is-between">
                      <div className="ops-row">
                        <OpsBadge tone={statusTone(v.status)}>{labelOf(VERSION_STATUS_KEYS, v.status, t)}</OpsBadge>
                        <span className="ops-chip">{t('financeOps:rules.version')} v{v.version_no}</span>
                        <span className="ops-small ops-muted">{dt(v.created_at)}</span>
                      </div>
                      {rollbackable && (
                        <OpsButton size="sm" variant="secondary" busy={rollback.isPending} onClick={() => rollback.mutate(v.version_no)}>
                          {t('financeOps:rules.rollback')}
                        </OpsButton>
                      )}
                    </div>
                    <div className="ops-row" style={{ marginTop: 6 }}>
                      <span className="ops-small">{summarizeAssetTitle(v.title).short || v.title}</span>
                    </div>
                    {rollbackable && (
                      <div style={{ marginTop: 6 }}>
                        <OpsInput
                          placeholder={t('financeOps:rules.rollbackReason')}
                          value={rollbackReason}
                          onChange={(e) => setRollbackReason(e.target.value)}
                        />
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </OpsCard>

        <OpsCard title={t('financeOps:rules.eventsTitle')} subtitle={t('financeOps:rules.eventsSub')}>
          {eventsQ.isLoading ? (
            <OpsLoading label={t('financeOps:common.loading')} />
          ) : !eventsQ.data?.length ? (
            <OpsEmpty>{t('financeOps:rules.eventsEmpty')}</OpsEmpty>
          ) : (
            <div className="ops-list">
              {eventsQ.data.map((event) => (
                <div key={event.event_id} className="ops-item">
                  <div className="ops-row is-between">
                    <div className="ops-row">
                      <OpsBadge>{labelOf(ASSET_EVENT_KEYS, event.event, t)}</OpsBadge>
                      <span className="ops-small ops-muted">{labelOf(ACTOR_KEYS, event.actor, t)}</span>
                    </div>
                    <span className="ops-small ops-muted">{dt(event.at)}</span>
                  </div>
                  {event.detail && Object.keys(event.detail).length > 0 && (
                    <div style={{ marginTop: 6 }}>
                      <OpsDetails summary={t('financeOps:rules.eventDetail')}>
                        <OpsJson value={event.detail} maxHeight={140} />
                      </OpsDetails>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </OpsCard>
      </div>
    </OpsCard>
  );
}

export function AssetsView({ initialScope }: { initialScope?: Record<string, unknown> } = {}) {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const [status, setStatus] = useState<AssetStatusFilter>('candidate');
  const [kind, setKind] = useState<string>('all');
  const [queryInput, setQueryInput] = useState('');
  const [appliedQuery, setAppliedQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [formSeed, setFormSeed] = useState<FormSeed | null>(null);
  const [quickBusy, setQuickBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const params: AssetListParams & { q?: string } = {
    status,
    kinds: kind === 'all' ? undefined : [kind],
    ...(appliedQuery ? { q: appliedQuery } : {}),
    limit: 100,
  };
  // A link from a "config missing" panel names the scope it wants configured:
  // open the proposal form seeded with that scope's current asset, if any.
  useEffect(() => {
    if (!initialScope || Object.keys(initialScope).length === 0) return;
    let cancelled = false;
    void listPrivateAssets({ status: 'all', scope: initialScope, limit: 5 })
      .then((rows) => {
        if (cancelled) return;
        const found = rows[0];
        setFormSeed({
          nonce: Date.now(),
          asset: found,
          kind: found?.kind ?? 'parameter',
          scope: found?.scope ?? initialScope,
          structured: found ? undefined : {},
        });
      })
      .catch((err) => {
        if (!cancelled) setActionError(errorMessage(err));
      });
    return () => {
      cancelled = true;
    };
  }, [initialScope]);
  const listQ = usePrivateAssets(params);
  const assets = listQ.data ?? [];

  const openForm = (next: FormSeed) => {
    setActionError(null);
    setFormSeed(next);
  };

  const openQuick = async (card: QuickCard) => {
    setActionError(null);
    setQuickBusy(card.key);
    try {
      let found: PrivateAsset | undefined;
      if (Object.keys(card.scope).length) {
        const rows = await listPrivateAssets({ status: 'all', scope: card.scope, limit: 5 });
        found = rows[0];
      } else {
        const rows = await listPrivateAssets({ status: 'all', kinds: ['policy', 'constraint'], limit: 50 });
        found = rows.find((a) => Object.keys(a.scope ?? {}).length === 0 && a.kind === 'policy');
      }
      openForm({
        nonce: Date.now(),
        asset: found,
        kind: found?.kind ?? card.kind,
        scope: found?.scope ?? card.scope,
        structured: found ? undefined : card.schema === 'policy' ? POLICY_SKELETON : {},
      });
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setQuickBusy(null);
    }
  };

  const openRevision = (asset: PrivateAsset) => {
    openForm({ nonce: Date.now(), asset, kind: asset.kind, scope: asset.scope });
  };

  const statusTabs: { id: AssetStatusFilter; label: string }[] = [
    { id: 'candidate', label: t('financeOps:rules.filterCandidate') },
    { id: 'active', label: t('financeOps:rules.filterActive') },
    { id: 'all', label: t('financeOps:rules.filterAll') },
  ];

  return (
    <div className="ops-stack">
      <OpsCard
        title={t('financeOps:rules.quickTitle')}
        subtitle={t('financeOps:rules.quickSub')}
      >
        {actionError && <OpsCallout tone="danger">{actionError}</OpsCallout>}
        <div className="ops-quick-grid">
          {QUICK_CARDS.map((card) => (
            <button
              key={card.key}
              type="button"
              className="ops-item is-clickable"
              disabled={quickBusy !== null}
              onClick={() => void openQuick(card)}
            >
              <div className="ops-row is-between">
                <span style={{ fontWeight: 600, fontSize: '0.8125rem' }}>{t(`financeOps:rules.quick.${card.key}.title`)}</span>
                {quickBusy === card.key ? (
                  <span className="ops-spin" aria-hidden="true" />
                ) : (
                  <span className="ops-chip">
                    {Object.keys(card.scope).length
                      ? scopeLabels(card.scope, t)[0] ?? labelOf(ASSET_KIND_KEYS, card.kind, t)
                      : labelOf(ASSET_KIND_KEYS, card.kind, t)}
                  </span>
                )}
              </div>
              <div className="ops-small ops-muted" style={{ marginTop: 6 }}>{t(`financeOps:rules.quick.${card.key}.desc`)}</div>
            </button>
          ))}
        </div>
      </OpsCard>

      {formSeed && (
        <ProposalForm
          key={formSeed.nonce}
          seed={formSeed}
          onClose={() => setFormSeed(null)}
          onDone={(asset) => {
            setFormSeed(null);
            setSelectedId(asset.asset_id);
            setStatus('all');
          }}
        />
      )}

      <OpsCard
        title={t('financeOps:rules.listTitle')}
        subtitle={t('financeOps:rules.listSub')}
        actions={
          <div className="ops-actions">
            <OpsTabs
              label={t('financeOps:rules.filterStatus')}
              value={status}
              onChange={(next) => setStatus(next)}
              tabs={statusTabs}
            />
          </div>
        }
      >
        <div className="ops-stack">
          <div className="ops-row">
            <form
              className="ops-row"
              style={{ flex: '1 1 240px' }}
              onSubmit={(e) => {
                e.preventDefault();
                setAppliedQuery(queryInput.trim());
              }}
            >
              <OpsInput
                value={queryInput}
                placeholder={t('financeOps:rules.searchPlaceholder')}
                onChange={(e) => setQueryInput(e.target.value)}
                aria-label={t('financeOps:rules.searchPlaceholder')}
              />
              <OpsButton type="submit" size="sm" variant="secondary">{t('financeOps:rules.search')}</OpsButton>
              {appliedQuery && (
                <OpsButton
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setQueryInput('');
                    setAppliedQuery('');
                  }}
                >
                  {t('financeOps:rules.clearSearch')}
                </OpsButton>
              )}
            </form>
            <OpsField label={t('financeOps:rules.filterKind')}>
              <OpsSelect value={kind} onChange={(e) => setKind(e.target.value)}>
                <option value="all">{t('financeOps:rules.allKinds')}</option>
                {ASSET_KINDS.map((k) => (
                  <option key={k} value={k}>{labelOf(ASSET_KIND_KEYS, k, t)}</option>
                ))}
              </OpsSelect>
            </OpsField>
          </div>
          {appliedQuery ? (
            <div className="ops-small ops-muted">{t('financeOps:rules.searchMode', { q: appliedQuery })}</div>
          ) : null}

          <div className="ops-assets-layout">
            <div className="ops-list">
              {listQ.isLoading ? (
                <OpsLoading label={t('financeOps:common.loading')} />
              ) : listQ.error ? (
                <OpsError message={errorMessage(listQ.error)} onRetry={() => void listQ.refetch()} retryLabel={t('financeOps:common.retry')} />
              ) : !assets.length ? (
                <OpsEmpty>{t('financeOps:rules.listEmpty')}</OpsEmpty>
              ) : (
                assets.map((asset) => {
                  const isCandidate = asset.version?.status === 'candidate';
                  const isSelected = asset.asset_id === selectedId;
                  const summary = summarizeAssetTitle(asset.title);
                  const readOnlyConfig = isReadOnlyAutopilotConfig(asset.scope, asset.version?.structured);
                  return (
                    <button
                      key={asset.asset_id}
                      type="button"
                      className={`ops-item is-clickable${isCandidate && !readOnlyConfig ? ' is-accent' : ''}${isSelected ? ' is-active' : ''}`}
                      aria-current={isSelected}
                      title={summary.full}
                      onClick={() => setSelectedId(asset.asset_id)}
                    >
                      <div className="ops-row is-between">
                        <span style={{ fontWeight: 600, fontSize: '0.85rem' }}>{summary.short || asset.title}</span>
                        {readOnlyConfig ? (
                          <OpsBadge tone="info">{t('financeOps:rules.realAutopilotReadOnly')}</OpsBadge>
                        ) : isCandidate ? (
                          <OpsBadge tone="accent">{t('financeOps:rules.pendingApproval')}</OpsBadge>
                        ) : (
                          <OpsBadge tone={statusTone(asset.version?.status ?? asset.status)}>
                            {labelOf(VERSION_STATUS_KEYS, asset.version?.status ?? asset.status, t)}
                          </OpsBadge>
                        )}
                      </div>
                      <div className="ops-row" style={{ marginTop: 6 }}>
                        <OpsBadge>{labelOf(ASSET_KIND_KEYS, asset.kind, t)}</OpsBadge>
                        <span className="ops-chip">v{asset.version?.version_no ?? asset.current_version_no}</span>
                        {scopeLabels(asset.scope, t).map((chip) => (
                          <span key={chip} className="ops-chip">{chip}</span>
                        ))}
                      </div>
                      <div className="ops-small ops-muted" style={{ marginTop: 6 }}>{dt(asset.updated_at)}</div>
                    </button>
                  );
                })
              )}
            </div>
            <div>
              {selectedId ? (
                <AssetDetail assetId={selectedId} onRevise={openRevision} />
              ) : (
                <OpsEmpty>{t('financeOps:rules.selectHint')}</OpsEmpty>
              )}
            </div>
          </div>
        </div>
      </OpsCard>
    </div>
  );
}

