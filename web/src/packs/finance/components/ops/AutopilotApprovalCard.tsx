/**
 * The finance chat approval card.
 *
 * It is registered for the backend's real `order` field on a stopped call's
 * state (`order_governance.py` raises `order_approval` with `order` on each
 * action request; `chatStream.ts` copies it onto `ToolApprovalState.order`):
 * a real `OrderProposal` delegates to the long-standing receipt-shaped
 * `OrderApprovalCard`, so live streams and replays render exactly as before.
 *
 * An autopilot order awaiting the owner's per-ticket "授权甲" decision arrives
 * on `autopilotOrder` (from `autopilot_order` when a producer sends one). Its
 * writes are simulation-only: REAL orders are read-only, approve/reject apply
 * only before the broker holds the order, and reconcile only once it is in a
 * broker in-transit state.
 */
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { ApprovalCardProps } from '@/packs/slots/chat';
import type { OrderProposal } from '@/types/sse';
import {
  approveAutopilotOrder,
  errorMessage,
  reconcileAutopilotOrder,
  rejectAutopilotOrder,
  type AutopilotApprovalProposal,
} from '../../hooks/financeOpsApi';
import { OrderApprovalCard } from '../../chat/orders/OrderApprovalCard';
import {
  ACTION_KEYS,
  AUTOPILOT_STATE_KEYS,
  ENV_KEYS,
  ORDER_TYPE_KEYS,
  SIDE_KEYS,
  labelOf,
} from './labels';
import { OpsBadge, OpsButton, OpsCallout, OpsCard } from './OpsParts';

/** Backend autopilot.py: only these leave the owner a per-ticket decision. */
const DECISION_STATES = new Set(['proposed', 'awaiting_approval']);
/** Backend autopilot.py `_BROKER_STATES`: the only states reconcile_order accepts. */
const BROKER_STATES = new Set(['submitted', 'deduped', 'outcome_unknown', 'cancelling']);

type ActionKind = 'approve' | 'reject' | 'reconcile';

function asRealProposal(value: unknown): OrderProposal | null {
  if (!value || typeof value !== 'object') return null;
  return 'mode' in value && 'action' in value ? (value as OrderProposal) : null;
}

function asAutopilotProposal(value: unknown): AutopilotApprovalProposal | null {
  if (!value || typeof value !== 'object') return null;
  if ('mode' in value) return null;
  return 'symbol' in value || 'trd_env' in value || 'id' in value ? (value as AutopilotApprovalProposal) : null;
}

export function AutopilotApprovalCard(props: ApprovalCardProps) {
  const { data } = props;
  const autopilot = data.autopilotOrder ?? asAutopilotProposal(data.order);
  const real = asRealProposal(data.order);
  if (autopilot) return <AutopilotOrderCard {...props} order={autopilot} />;
  // The backend's real order interrupt (paper and live) keeps its receipt card.
  if (real) return <OrderApprovalCard {...props} />;
  return null;
}

function AutopilotOrderCard({
  order,
  data,
  onApprove,
  onReject,
  resultPending,
  resultLost,
}: ApprovalCardProps & { order: AutopilotApprovalProposal }) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState<ActionKind | null>(null);
  const [outcome, setOutcome] = useState<{ tone: 'accent' | 'danger'; text: string } | null>(null);
  const [afterState, setAfterState] = useState<string | null>(null);

  const settled = data.status === 'approved' || data.status === 'rejected';
  const canAct = !!onApprove || !!onReject;
  const simulate = order.trd_env === 'SIMULATE';
  const baseState = order.state ?? (data.status === 'approved' ? 'approved' : data.status === 'rejected' ? 'rejected' : 'proposed');
  const shownState = afterState ?? baseState;
  const hasId = typeof order.id === 'string' && order.id.length > 0;
  const showDecision = simulate && canAct && !settled && !afterState && hasId && DECISION_STATES.has(shownState);
  const showReconcile = simulate && canAct && !settled && !afterState && hasId && BROKER_STATES.has(shownState);

  const act = async (kind: ActionKind) => {
    if (!simulate || !hasId) return;
    if (kind === 'reconcile' ? !BROKER_STATES.has(shownState) : !DECISION_STATES.has(shownState)) return;
    setBusy(kind);
    setOutcome(null);
    try {
      const row =
        kind === 'approve'
          ? await approveAutopilotOrder(order.id)
          : kind === 'reject'
            ? await rejectAutopilotOrder(order.id)
            : await reconcileAutopilotOrder(order.id);
      setAfterState(row.state);
      if (kind === 'approve') onApprove?.();
      if (kind === 'reject') onReject?.();
      setOutcome({ tone: 'accent', text: t('financeOps:approval.done', { state: labelOf(AUTOPILOT_STATE_KEYS, row.state, t) }) });
    } catch (err) {
      setOutcome({ tone: 'danger', text: errorMessage(err) || t('financeOps:approval.failed') });
    } finally {
      setBusy(null);
    }
  };

  return (
    <OpsCard
      tone={shownState === 'awaiting_approval' || shownState === 'proposed' ? 'accent' : undefined}
      title={
        <span className="ops-row">
          <span>{t('financeOps:approval.title')}</span>
          <span className="ops-mono">{order.symbol}</span>
        </span>
      }
      subtitle={t('financeOps:approval.sub')}
      actions={
        <OpsBadge tone={!simulate ? 'info' : shownState === 'filled' ? 'success' : shownState === 'awaiting_approval' ? 'accent' : 'info'}>
          {labelOf(AUTOPILOT_STATE_KEYS, shownState, t)}
        </OpsBadge>
      }
    >
      <div className="ops-stack">
        <div className="ops-row">
          <OpsBadge tone={!simulate ? 'info' : 'success'}>{labelOf(ENV_KEYS, order.trd_env, t)}</OpsBadge>
          <OpsBadge tone={order.side === 'SELL' ? 'danger' : 'success'}>{labelOf(SIDE_KEYS, order.side, t)}</OpsBadge>
          <span className="ops-chip">{t('financeOps:autopilot.qty')} {order.qty}</span>
          {order.price !== null && order.price !== undefined ? (
            <span className="ops-chip">{t('financeOps:autopilot.price')} {order.price}</span>
          ) : null}
          {order.order_type ? <span className="ops-chip">{labelOf(ORDER_TYPE_KEYS, order.order_type, t)}</span> : null}
          {order.account_id ? <span className="ops-chip ops-mono">{order.account_id}</span> : null}
          {order.action ? <span className="ops-chip">{labelOf(ACTION_KEYS, order.action, t)}</span> : null}
        </div>
        {order.reason ? <OpsCallout tone="accent">{order.reason}</OpsCallout> : null}
        {!simulate ? <OpsCallout tone="warn">{t('financeOps:approval.realReadOnly')}</OpsCallout> : null}
        {outcome && <OpsCallout tone={outcome.tone}>{outcome.text}</OpsCallout>}
        {resultLost && !outcome ? <OpsCallout tone="warn">{t('financeOps:approval.resultLost')}</OpsCallout> : null}
        {simulate && !canAct ? (
          <div className="ops-small ops-muted">{t('financeOps:approval.replayNote')}</div>
        ) : simulate && (showDecision || showReconcile) ? (
          <div className="ops-actions">
            {showDecision && (
              <>
                <OpsButton variant="primary" size="sm" busy={busy === 'approve' || resultPending} onClick={() => void act('approve')}>
                  {t('financeOps:approval.approve')}
                </OpsButton>
                <OpsButton variant="danger" size="sm" busy={busy === 'reject'} onClick={() => void act('reject')}>
                  {t('financeOps:approval.reject')}
                </OpsButton>
              </>
            )}
            {showReconcile && (
              <OpsButton variant="secondary" size="sm" busy={busy === 'reconcile'} onClick={() => void act('reconcile')}>
                {t('financeOps:approval.reconcile')}
              </OpsButton>
            )}
          </div>
        ) : null}
      </div>
    </OpsCard>
  );
}
