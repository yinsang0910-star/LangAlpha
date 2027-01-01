/**
 * The finance chat approval card, registered for the backend's real `order`
 * field on a stopped call (`order_governance.py` raises `order_approval` with
 * `order` on each action request; `chatStream.ts` copies it onto
 * `ToolApprovalState.order`).
 *
 * Paper and staged orders keep the receipt-shaped `OrderApprovalCard`. A live
 * order is display-only: its approve/reject handlers are stripped and the card
 * says so, so a click can never submit a real-money order from chat.
 */
import { useTranslation } from 'react-i18next';
import type { ApprovalCardProps } from '@/packs/slots/chat';
import { OrderApprovalCard } from '../../chat/orders/OrderApprovalCard';
import { OpsCallout } from './OpsParts';

export function AutopilotApprovalCard(props: ApprovalCardProps) {
  const { t } = useTranslation();
  const order = props.data.order;
  if (!order) return null;
  if (order.mode === 'live') {
    return (
      <div className="ops-stack">
        {props.data.status === 'pending' ? (
          <OpsCallout tone="warn">{t('financeOps:approval.realReadOnly')}</OpsCallout>
        ) : null}
        <OrderApprovalCard {...props} onApprove={undefined} onReject={undefined} />
      </div>
    );
  }
  return <OrderApprovalCard {...props} />;
}
