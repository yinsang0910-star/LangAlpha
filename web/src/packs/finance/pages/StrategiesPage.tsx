import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ValidationView } from '../components/ops/ValidationPanel';
import { PaperTrialView } from '../components/ops/PaperTrialPanel';
import { OpsPage, OpsTabs } from '../components/ops/OpsParts';

type View = 'validation' | 'paper';

/** `/strategies` — five-layer strategy validation (L0–L4) and 30-trade paper trials. */
export default function StrategiesPage() {
  const { t } = useTranslation();
  const [view, setView] = useState<View>('validation');
  return (
    <OpsPage
      kicker={t('financeOps:strategies.kicker')}
      title={t('financeOps:strategies.title')}
      subtitle={t('financeOps:strategies.subtitle')}
      actions={
        <OpsTabs
          label={t('financeOps:strategies.tabsLabel')}
          value={view}
          onChange={setView}
          tabs={[
            { id: 'validation', label: t('financeOps:strategies.tabValidation') },
            { id: 'paper', label: t('financeOps:strategies.tabPaper') },
          ]}
        />
      }
    >
      {view === 'validation' ? <ValidationView /> : <PaperTrialView />}
    </OpsPage>
  );
}
