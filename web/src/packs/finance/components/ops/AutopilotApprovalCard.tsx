/**
 * Chat approval card for an autopilot order awaiting the owner's per-ticket
 * "授权甲" decision. Claimed by the `autopilotOrder` field of a stopped call's
 * state; the buttons call the real approve/reject routes, then settle the
 * interrupted tool call through the props the chat hands every approval card.
 */
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  approveAutopilotOrder,
  errorMessage,
  reconcileAutopilotOrder,
  rejectAutopilotOrder,
  type AutopilotApprovalProposal,
} from '../../hooks/financeOpsApi';
import type { ApprovalCardProps } from '@/packs/slots/chat';
import { ACTION_KEYS, AUTOPILOT_STATE_KEYS, SIDE_KEYS, labelOf } from './labels';
import { OpsBadge, OpsButton, OpsCallout, OpsCard } from './OpsParts';

export function AutopilotApprovalCard({ data, onApprove, onReject, resultPending, resultLost }: ApprovalCardProps) {
  const { t } = useTranslation();
  const order = (data as unknown as { autopilotOrder?: AutopilotApprovalProposal | null }).autopilotOrder;
  const [busy, setBusy] = useState<'approve' | 'reject' | 'reconcile' | null>(null);
  const [outcome, setOutcome] = useState<{ tone: 'accent' | 'danger'; text: string } | null>(null);
  const [state, setState] = useState<string | null>(null);

  if (!order) return null;
  const settled = data.status === 'approved' || data.status === 'rejected';
  const canAct = !!onApprove || !!onReject;
  const shownState = state ?? (settled ? (data.status === 'approved' ? 'approved' : 'rejected') : 'awaiting_approval');

  const act = async (kind: 'approve' | 'reject' | 'reconcile') => {
    setBusy(kind);
    setOutcome(null);
    try {
      const row =
        kind === 'approve'
          ? await approveAutopilotOrder(order.id)
          : kind === 'reject'
            ? await rejectAutopilotOrder(order.id)
            : await reconcileAutopilotOrder(order.id);
      setState(row.state);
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
      tone={shownState === 'awaiting_approval' ? 'accent' : undefined}
      title={
        <span className="ops-row">
          <span>{t('financeOps:approval.title')}</span>
          <span className="ops-mono">{order.symbol}</span>
        </span>
      }
      subtitle={t('financeOps:approval.sub')}
      actions={
        <OpsBadge tone={shownState === 'awaiting_approval' ? 'accent' : shownState === 'filled' ? 'success' : 'info'}>
          {labelOf(AUTOPILOT_STATE_KEYS, shownState, t)}
        </OpsBadge>
      }
    >
      <div className="ops-stack">
        <div className="ops-row">
          <OpsBadge tone={order.side === 'SELL' ? 'danger' : 'success'}>{labelOf(SIDE_KEYS, order.side, t)}</OpsBadge>
          <span className="ops-chip">{t('financeOps:autopilot.qty')} {order.qty}</span>
          {order.price !== null && order.price !== undefined ? (
            <span className="ops-chip">{t('financeOps:autopilot.price')} {order.price}</span>
          ) : null}
          {order.order_type ? <span className="ops-chip">{order.order_type}</span> : null}
          {order.trd_env ? <span className="ops-chip">{order.trd_env}</span> : null}
          {order.account_id ? <span className="ops-chip ops-mono">{order.account_id}</span> : null}
          {order.action ? <span className="ops-chip">{labelOf(ACTION_KEYS, order.action, t)}</span> : null}
        </div>
        {order.reason ? <OpsCallout tone="accent">{order.reason}</OpsCallout> : null}
        {outcome && <OpsCallout tone={outcome.tone}>{outcome.text}</OpsCallout>}
        {resultLost && !outcome ? <OpsCallout tone="warn">{t('financeOps:approval.resultLost')}</OpsCallout> : null}
        {!settled && canAct && !state ? (
          <div className="ops-actions">
            <OpsButton variant="primary" size="sm" busy={busy === 'approve' || resultPending} onClick={() => void act('approve')}>
              {t('financeOps:approval.approve')}
            </OpsButton>
            <OpsButton variant="danger" size="sm" busy={busy === 'reject'} onClick={() => void act('reject')}>
              {t('financeOps:approval.reject')}
            </OpsButton>
            <OpsButton variant="secondary" size="sm" busy={busy === 'reconcile'} onClick={() => void act('reconcile')}>
              {t('financeOps:approval.reconcile')}
            </OpsButton>
          </div>
        ) : !canAct ? (
          <div className="ops-small ops-muted">{t('financeOps:approval.replayNote')}</div>
        ) : null}
      </div>
    </OpsCard>
  );
}
