import { PortfolioView } from '../components/ops/LedgerPanel';

/** `/portfolio` — simulated accounts, holdings, orders, ledger sync and reconciliation. */
export default function PortfolioPage() {
  return <PortfolioView />;
}

/** The same panel embedded as a tab inside `/plugins` → Brokerages. */
export function PortfolioEmbedded() {
  return <PortfolioView embedded />;
}
