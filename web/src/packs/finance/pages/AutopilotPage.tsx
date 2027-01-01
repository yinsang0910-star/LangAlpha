import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AutopilotView } from '../components/ops/AutopilotPanel';
import { RotationView } from '../components/ops/RotationPanel';
import { OpsPage, OpsTabs } from '../components/ops/OpsParts';

type View = 'orders' | 'rotation';

/** `/autopilot` — autopilot scheduling, per-ticket approval, rotation and allocation. */
export default function AutopilotPage() {
  const { t } = useTranslation();
  const [view, setView] = useState<View>('orders');
  return (
    <OpsPage
      kicker={t('financeOps:autopilot.kicker')}
      title={t('financeOps:autopilot.title')}
      subtitle={t('financeOps:autopilot.subtitle')}
      actions={
        <OpsTabs
          label={t('financeOps:autopilot.tabsLabel')}
          value={view}
          onChange={setView}
          tabs={[
            { id: 'orders', label: t('financeOps:autopilot.tabOrders') },
            { id: 'rotation', label: t('financeOps:autopilot.tabRotation') },
          ]}
        />
      }
    >
      {view === 'orders' ? <AutopilotView /> : <RotationView />}
    </OpsPage>
  );
}
