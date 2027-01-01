/**
 * Native autopilot panel: config summary, run history and the per-ticket
 * "授权甲" approval queue backed by `/api/v1/autopilot/*`.
 */
import { useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  AUTOPILOT_ORDER_STATES,
  approveAutopilotOrder,
  errorMessage,
  isConfigMissing,
  reconcileAutopilotOrder,
  rejectAutopilotOrder,
  type AutopilotOrder,
  type AutopilotRun,
} from '../../hooks/financeOpsApi';
import {
  opsKeys,
  useAutopilotConfig,
  useAutopilotOrders,
  useAutopilotRuns,
} from '../../hooks/useFinanceOps';
import { describeRiskNote } from './autopilotWords';
import {
  ACTION_KEYS,
  AUTOPILOT_STATE_KEYS,
  ENV_KEYS,
  ORDER_TYPE_KEYS,
  RISK_STATUS_KEYS,
  RUN_STATUS_KEYS,
  SIDE_KEYS,
  TRIGGER_KEYS,
  VERDICT_KEYS,
  envModeLabel,
  isSimulate,
  labelOf,
} from './labels';
import {
  OpsBadge,
  OpsButton,
  OpsCallout,
  OpsCard,
  OpsDetails,
  OpsEmpty,
  OpsError,
  OpsField,
  OpsJson,
  OpsLoading,
  OpsMetric,
  OpsSelect,
  useOpsFormatters,
  type BadgeTone,
} from './OpsParts';

const RULES_LINK = `/rules?scope=${encodeURIComponent(JSON.stringify({ autopilot: 'config' }))}`;
const BROKER_STATES = new Set(['submitted', 'deduped', 'outcome_unknown', 'cancelling']);

function stateTone(state: string): BadgeTone {
  if (state === 'awaiting_approval') return 'accent';
  if (state === 'filled' || state === 'approved') return 'success';
  if (state === 'failed' || state === 'denied' || state === 'rejected' || state === 'outcome_unknown') return 'danger';
  if (state === 'dry_run' || state === 'cancelled') return 'neutral';
  return 'info';
}

function runTone(status: string): BadgeTone {
  if (status === 'done' || status === 'succeeded') return 'success';
  if (status === 'failed') return 'danger';
  if (status === 'running') return 'info';
  return 'neutral';
}

type ActionKind = 'approve' | 'reject' | 'reconcile';

function shortId(id: string): string {
  return id.length > 10 ? `…${id.slice(-6)}` : id;
}

function useOrderAction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, kind }: { id: string; kind: ActionKind }) =>
      kind === 'approve' ? approveAutopilotOrder(id) : kind === 'reject' ? rejectAutopilotOrder(id) : reconcileAutopilotOrder(id),
    onSettled: () => qc.invalidateQueries({ queryKey: opsKeys.autopilot() }),
  });
}

function OrderMeta({ order }: { order: AutopilotOrder }) {
  const { t } = useTranslation();
  const { num, dt } = useOpsFormatters();
  const verdict = (order.policy_verdict ?? {}) as Record<string, unknown>;
  const reasons = Array.isArray(verdict.reasons) ? verdict.reasons.map(String) : [];
  const verdictValue = typeof verdict.verdict === 'string' ? verdict.verdict : '';
  const simulate = isSimulate(order.trd_env);
  return (
    <>
      <div className="ops-row" style={{ marginTop: 6 }}>
        <span className="ops-chip">{t('financeOps:autopilot.account')} {order.account_id}</span>
        <OpsBadge tone={simulate ? 'success' : 'info'}>{labelOf(ENV_KEYS, order.trd_env, t)}</OpsBadge>
        <span className="ops-chip">{labelOf(ORDER_TYPE_KEYS, order.order_type, t)}</span>
        <span className="ops-chip">{labelOf(ACTION_KEYS, order.action, t)}</span>
      </div>
      <div className="ops-row" style={{ marginTop: 6 }}>
        <span className="ops-small ops-muted">{t('financeOps:autopilot.qty')} {num(order.qty, 2)}</span>
        <span className="ops-small ops-muted">{t('financeOps:autopilot.price')} {num(order.price, 4)}</span>
        <span className="ops-small ops-muted">{t('financeOps:autopilot.dealt')} {num(order.dealt_qty, 2)}</span>
        <span className="ops-small ops-muted">{dt(order.created_at)}</span>
      </div>
      {verdictValue ? (
        <div className="ops-small" style={{ marginTop: 6 }}>
          <span className="ops-muted">{t('financeOps:autopilot.policyVerdict')}：</span>
          <span>{labelOf(VERDICT_KEYS, verdictValue, t)}</span>
        </div>
      ) : null}
      {order.error ? <OpsBadge tone="danger">{t('financeOps:autopilot.hasError')}</OpsBadge> : null}
      <div style={{ marginTop: 8 }}>
        <OpsDetails summary={t('financeOps:autopilot.orderDetails')}>
          <OpsJson
            value={{ id: order.id, futu_order_id: order.futu_order_id, idempotency_key: order.idempotency_key, error: order.error, reasons, policy_verdict: order.policy_verdict }}
            maxHeight={180}
          />
        </OpsDetails>
      </div>
    </>
  );
}

function OrderActions({
  order,
  busy,
  onAction,
}: {
  order: AutopilotOrder;
  busy: ActionKind | null;
  onAction: (order: AutopilotOrder, kind: ActionKind) => void;
}) {
  const { t } = useTranslation();
  // Real-money orders are read-only here: no approve, reject or reconcile may
  // ever reach the broker for a REAL account.
  if (!isSimulate(order.trd_env)) return null;
  // autopilot.py accepts decisions only from awaiting_approval; proposed or a
  // missing state must never offer approve/reject.
  const awaiting = order.state === 'awaiting_approval';
  const reconcilable = BROKER_STATES.has(order.state);
  if (!awaiting && !reconcilable) return null;
  return (
    <div className="ops-actions">
      {awaiting && (
        <>
          <OpsButton variant="primary" size="sm" busy={busy === 'approve'} onClick={() => onAction(order, 'approve')}>
            {t('financeOps:autopilot.approve')}
          </OpsButton>
          <OpsButton variant="danger" size="sm" busy={busy === 'reject'} onClick={() => onAction(order, 'reject')}>
            {t('financeOps:autopilot.reject')}
          </OpsButton>
        </>
      )}
      {reconcilable && (
        <OpsButton variant="secondary" size="sm" busy={busy === 'reconcile'} onClick={() => onAction(order, 'reconcile')}>
          {t('financeOps:autopilot.reconcile')}
        </OpsButton>
      )}
    </div>
  );
}

function ConfigCard() {
  const { t } = useTranslation();
  const { num, dt } = useOpsFormatters();
  const query = useAutopilotConfig();
  if (query.isLoading) return <OpsLoading label={t('financeOps:common.loading')} />;
  if (query.error) {
    if (isConfigMissing(query.error)) {
      return (
        <OpsCard title={t('financeOps:autopilot.configTitle')}>
          <OpsEmpty
            action={
              <Link to={RULES_LINK} className="ops-btn is-primary">
                {t('financeOps:common.openRules')}
              </Link>
            }
          >
            {t('financeOps:autopilot.configMissing')}
          </OpsEmpty>
        </OpsCard>
      );
    }
    return <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />;
  }
  const cfg = query.data;
  if (!cfg) return null;
  const riskEntries = Object.entries(cfg.risk ?? {});
  return (
    <OpsCard
      title={t('financeOps:autopilot.configTitle')}
      subtitle={t('financeOps:autopilot.configSub')}
      actions={
        isSimulate(cfg.trd_env) ? (
          <>
            <OpsBadge tone={cfg.enabled ? 'success' : 'neutral'}>
              {cfg.enabled ? t('financeOps:autopilot.enabled') : t('financeOps:autopilot.disabled')}
            </OpsBadge>
            <OpsBadge tone="success">
              {cfg.enabled ? envModeLabel(cfg.trd_env, t) : labelOf(ENV_KEYS, cfg.trd_env, t)}
            </OpsBadge>
          </>
        ) : (
          <>
            <OpsBadge tone="info">{labelOf(ENV_KEYS, cfg.trd_env, t)}</OpsBadge>
            <OpsBadge>{t('financeOps:autopilot.configReadOnly')}</OpsBadge>
          </>
        )
      }
    >
      <div className="ops-stack">
        <div className="ops-grid">
          <OpsMetric label={t('financeOps:autopilot.account')} value={<span className="ops-mono">{cfg.account_id}</span>} />
          <OpsMetric label={t('financeOps:autopilot.totalCapital')} value={num(cfg.total_capital, 2)} />
          <OpsMetric label={t('financeOps:autopilot.days')} value={String(cfg.days)} />
          <OpsMetric label={t('financeOps:autopilot.orderType')} value={labelOf(ORDER_TYPE_KEYS, cfg.order_type, t)} />
        </div>
        <div className="ops-row">
          <span className="ops-small ops-muted">{t('financeOps:autopilot.symbols')}</span>
          <div className="ops-chips">
            {cfg.symbols.map((s) => (
              <span key={s} className="ops-chip ops-mono">{s}</span>
            ))}
            {cfg.symbols.length === 0 && <span className="ops-muted">—</span>}
          </div>
        </div>
        <div className="ops-row">
          <span className="ops-small ops-muted">{t('financeOps:autopilot.lotSize')}</span>
          <div className="ops-chips">
            {Object.entries(cfg.lot_size).map(([market, lot]) => (
              <span key={market} className="ops-chip">{market} · {lot}</span>
            ))}
          </div>
        </div>
        <div className="ops-row">
          <span className="ops-small ops-muted">{t('financeOps:autopilot.risk')}</span>
          <div className="ops-chips">
            {riskEntries.length === 0 && <span className="ops-muted">{t('financeOps:autopilot.riskUnset')}</span>}
            {riskEntries.map(([key, value]) => (
              <span key={key} className="ops-chip">{key} = {String(value)}</span>
            ))}
          </div>
        </div>
        <div className="ops-row">
          <span className="ops-small ops-muted">{t('financeOps:autopilot.holdings')}</span>
          <div className="ops-chips">
            {Object.keys(cfg.holdings ?? {}).length === 0 && <span className="ops-muted">{t('financeOps:autopilot.holdingsNone')}</span>}
            {Object.entries(cfg.holdings ?? {}).map(([code, qty]) => (
              <span key={code} className="ops-chip ops-mono">{code} × {qty}</span>
            ))}
          </div>
        </div>
        <div className="ops-row">
          <OpsBadge tone={cfg.rotation_config ? 'success' : 'neutral'}>
            {t('financeOps:autopilot.rotationConfig')} {cfg.rotation_config ? t('financeOps:autopilot.embedded') : t('financeOps:autopilot.fromAsset')}
          </OpsBadge>
          <OpsBadge tone={cfg.allocation_config ? 'success' : 'neutral'}>
            {t('financeOps:autopilot.allocationConfig')} {cfg.allocation_config ? t('financeOps:autopilot.embedded') : t('financeOps:autopilot.fromAsset')}
          </OpsBadge>
          {cfg.paper_trial_id && (
            <span className="ops-chip">
              {t('financeOps:autopilot.paperTrial')} {shortId(cfg.paper_trial_id)}
            </span>
          )}
        </div>
        <OpsDetails summary={t('financeOps:common.rawConfig')}>
          <OpsJson value={cfg} />
        </OpsDetails>
      </div>
    </OpsCard>
  );
}

function RunsCard() {
  const { t } = useTranslation();
  const { dt } = useOpsFormatters();
  const query = useAutopilotRuns();
  return (
    <OpsCard
      title={t('financeOps:autopilot.runsTitle')}
      subtitle={t('financeOps:autopilot.runsSub')}
      actions={<OpsBadge>{query.data?.length ?? 0}</OpsBadge>}
    >
      {query.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : query.error ? (
        <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !query.data?.length ? (
        <OpsEmpty>{t('financeOps:autopilot.runsEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-list">
          {query.data.map((run: AutopilotRun) => {
            const risk = (run.summary?.risk ?? null) as Record<string, unknown> | null;
            const notes = Array.isArray(risk?.notes) ? risk.notes.map(String) : [];
            const orders = Array.isArray(run.summary?.orders) ? run.summary.orders.length : null;
            const skipped = run.summary?.skipped === true;
            return (
              <div key={run.id} className="ops-item">
                <div className="ops-row is-between">
                  <div className="ops-row">
                    <OpsBadge tone={runTone(run.status)}>{labelOf(RUN_STATUS_KEYS, run.status, t)}</OpsBadge>
                    <OpsBadge>{labelOf(TRIGGER_KEYS, run.trigger, t)}</OpsBadge>
                    {skipped ? <OpsBadge tone="warn">{t('financeOps:autopilot.skippedRun')}</OpsBadge> : null}
                    {typeof risk?.status === 'string' ? (
                      <OpsBadge tone={risk.status === 'active' ? 'success' : risk.status === 'invalid' ? 'danger' : 'neutral'}>
                        {t('financeOps:autopilot.riskStatus')} {labelOf(RISK_STATUS_KEYS, risk.status, t)}
                      </OpsBadge>
                    ) : null}
                  </div>
                  <span className="ops-small ops-muted">{dt(run.started_at)}</span>
                </div>
                {orders !== null ? (
                  <div className="ops-small ops-muted" style={{ marginTop: 6 }}>
                    {t('financeOps:autopilot.ordersInRun', { count: orders })}
                  </div>
                ) : null}
                {notes.length > 0 ? (
                  <ul className="ops-reasons">
                    {notes.map((note, i) => (
                      <li key={i}>{describeRiskNote(note, t)}</li>
                    ))}
                  </ul>
                ) : null}
                {run.error ? <OpsBadge tone="danger">{t('financeOps:autopilot.hasError')}</OpsBadge> : null}
                <div style={{ marginTop: 8 }}>
                  <OpsDetails summary={t('financeOps:common.details')}>
                    <OpsJson value={{ id: run.id, reason: run.summary?.reason, error: run.error, summary: run.summary }} maxHeight={220} />
                  </OpsDetails>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </OpsCard>
  );
}

function ApprovalQueue({
  busyOf,
  onAction,
  feedback,
}: {
  busyOf: (id: string) => ActionKind | null;
  onAction: (order: AutopilotOrder, kind: ActionKind) => void;
  feedback: ReactNode;
}) {
  const { t } = useTranslation();
  const query = useAutopilotOrders('awaiting_approval');
  return (
    <OpsCard
      tone={query.data?.length ? 'accent' : undefined}
      title={t('financeOps:autopilot.approvalTitle')}
      subtitle={t('financeOps:autopilot.approvalSub')}
      actions={<OpsBadge tone="accent">{t('financeOps:autopilot.approvalBadge')} · {query.data?.length ?? 0}</OpsBadge>}
    >
      {feedback}
      {query.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : query.error ? (
        <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !query.data?.length ? (
        <OpsEmpty>{t('financeOps:autopilot.approvalEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-list is-scroll">
          {query.data.map((order) => (
            <div key={order.id} className="ops-item is-accent">
              <div className="ops-row is-between">
                <div className="ops-row">
                  <span className="ops-mono" style={{ fontSize: '0.875rem', fontWeight: 600 }}>{order.symbol}</span>
                  <OpsBadge tone={SIDE_KEYS[order.side] ? (order.side === 'SELL' ? 'danger' : 'success') : 'neutral'}>
                    {labelOf(SIDE_KEYS, order.side, t)}
                  </OpsBadge>
                  <OpsBadge tone="accent">{labelOf(AUTOPILOT_STATE_KEYS, order.state, t)}</OpsBadge>
                </div>
                <OrderActions order={order} busy={busyOf(order.id)} onAction={onAction} />
              </div>
              <OrderMeta order={order} />
            </div>
          ))}
        </div>
      )}
    </OpsCard>
  );
}

function OrdersCard({
  busyOf,
  onAction,
  feedback,
}: {
  busyOf: (id: string) => ActionKind | null;
  onAction: (order: AutopilotOrder, kind: ActionKind) => void;
  feedback: ReactNode;
}) {
  const { t } = useTranslation();
  const [filter, setFilter] = useState<string>('all');
  const query = useAutopilotOrders(filter === 'all' ? undefined : filter);
  const orders = query.data ?? [];
  return (
    <OpsCard
      title={t('financeOps:autopilot.ordersTitle')}
      subtitle={t('financeOps:autopilot.ordersSub')}
      actions={
        <OpsField label={t('financeOps:autopilot.filterState')}>
          <OpsSelect value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="all">{t('financeOps:autopilot.filterAll')}</option>
            {AUTOPILOT_ORDER_STATES.map((state) => (
              <option key={state} value={state}>{labelOf(AUTOPILOT_STATE_KEYS, state, t)}</option>
            ))}
          </OpsSelect>
        </OpsField>
      }
    >
      {feedback}
      {query.isLoading ? (
        <OpsLoading label={t('financeOps:common.loading')} />
      ) : query.error ? (
        <OpsError message={errorMessage(query.error)} onRetry={() => void query.refetch()} retryLabel={t('financeOps:common.retry')} />
      ) : !orders.length ? (
        <OpsEmpty>{t('financeOps:autopilot.ordersEmpty')}</OpsEmpty>
      ) : (
        <div className="ops-list is-scroll" style={{ maxHeight: 420 }}>
          {orders.map((order) => (
            <div key={order.id} className={`ops-item${order.state === 'awaiting_approval' ? ' is-accent' : ''}`}>
              <div className="ops-row is-between">
                <div className="ops-row">
                  <span className="ops-mono" style={{ fontWeight: 600 }}>{order.symbol}</span>
                  <OpsBadge tone={order.side === 'SELL' ? 'danger' : order.side === 'BUY' ? 'success' : 'neutral'}>
                    {labelOf(SIDE_KEYS, order.side, t)}
                  </OpsBadge>
                  <OpsBadge tone={stateTone(order.state)}>{labelOf(AUTOPILOT_STATE_KEYS, order.state, t)}</OpsBadge>
                </div>
                <OrderActions order={order} busy={busyOf(order.id)} onAction={onAction} />
              </div>
              <OrderMeta order={order} />
            </div>
          ))}
        </div>
      )}
    </OpsCard>
  );
}

export function AutopilotView() {
  const { t } = useTranslation();
  const action = useOrderAction();
  const [feedback, setFeedback] = useState<{ tone: 'accent' | 'danger'; text: string } | null>(null);
  const { dt } = useOpsFormatters();

  const runAction = async (order: AutopilotOrder, kind: ActionKind) => {
    // Guard execution as well as rendering: only a simulated awaiting order
    // may be approved/rejected, and only a simulated broker-state order reconciled.
    if (kind === 'reconcile') {
      if (!(BROKER_STATES.has(order.state) && isSimulate(order.trd_env))) return;
    } else if (!(order.state === 'awaiting_approval' && isSimulate(order.trd_env))) {
      return;
    }
    const id = order.id;
    setFeedback(null);
    try {
      const row = await action.mutateAsync({ id, kind });
      setFeedback({
        tone: 'accent',
        text: t('financeOps:autopilot.actionDone', {
          id: shortId(id),
          state: labelOf(AUTOPILOT_STATE_KEYS, row.state, t),
          time: dt(row.decided_at ?? row.updated_at),
        }),
      });
    } catch (err) {
      setFeedback({ tone: 'danger', text: errorMessage(err) || t('financeOps:autopilot.actionFailed') });
    }
  };

  const busyOf = (id: string): ActionKind | null =>
    action.isPending && action.variables?.id === id ? action.variables.kind : null;
  const onAction = (order: AutopilotOrder, kind: ActionKind) => void runAction(order, kind);
  const feedbackNode = feedback ? <OpsCallout tone={feedback.tone}>{feedback.text}</OpsCallout> : null;

  return (
    <div className="ops-stack">
      <ConfigCard />
      <ApprovalQueue busyOf={busyOf} onAction={onAction} feedback={feedbackNode} />
      <OrdersCard busyOf={busyOf} onAction={onAction} feedback={null} />
      <RunsCard />
    </div>
  );
}
