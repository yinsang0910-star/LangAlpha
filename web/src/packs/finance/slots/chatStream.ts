import type { ChatStreamPart } from '@/packs/slots/chatStream';
import type { AutopilotApprovalProposal } from '../hooks/financeOpsApi';
import { applyChartLayerEvent, invalidateReportedLayers } from '@/pages/MarketView/utils/chartLayerCache';
import type { ChartLayerArtifactPayload } from '@/pages/MarketView/types/chartLayer';

const chatStream: ChatStreamPart = {
  // The watch's chip and the Status panel re-read the watched symbols the call changed.
  refreshOnResult: { watch_market: 'refreshMarketWatch' },
  // Placing an order sets the wakeup that reports how it ends, which changes
  // the pending list as much as a schedule_wakeup call does.
  refreshOnArtifact: { order_wakeup: 'refreshWakeups' },
  artifacts: {
    // A stored layer goes straight to the charts' cache; the transcript's card
    // comes from its call's result.
    chart_layer: (payload, { queryClient, replay }) => {
      void applyChartLayerEvent(queryClient, payload as ChartLayerArtifactPayload | undefined, { replay });
    },
  },
  // Layers a command published after its hand-off came with no stream.
  reported: (source, queryClient) => invalidateReportedLayers(queryClient, source.chart_layers),
  // The backend's real field is `order` (order_governance.py order_approval).
  // A producer that sends an autopilot order uses `autopilot_order` (or the
  // camelCase key); both are carried so the same card can read either.
  approvalFields: (request) => {
    const extra = request as typeof request & {
      autopilot_order?: unknown;
      autopilotOrder?: unknown;
    };
    const autopilotOrder = extra.autopilot_order ?? extra.autopilotOrder ?? null;
    return { order: request.order ?? null, autopilotOrder: (autopilotOrder as AutopilotApprovalProposal | null) ?? null };
  },
  // The order gate's interrupt, and an order request whatever it is named.
  claimsInterrupt: (kind, request) => kind === 'order_approval' || !!request?.order,
};

export default chatStream;
