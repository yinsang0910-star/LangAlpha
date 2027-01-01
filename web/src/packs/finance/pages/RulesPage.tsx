import { useMemo } from 'react';
import { useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { AssetsView } from '../components/ops/AssetsPanel';
import { OpsPage } from '../components/ops/OpsParts';

/** `/rules` — private assets, strategy/risk rules and owner approvals. */
export default function RulesPage() {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const scopeRaw = params.get('scope');
  const initialScope = useMemo<Record<string, unknown> | undefined>(() => {
    if (!scopeRaw) return undefined;
    try {
      const parsed: unknown = JSON.parse(scopeRaw);
      return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : undefined;
    } catch {
      return undefined;
    }
  }, [scopeRaw]);
  return (
    <OpsPage
      kicker={t('financeOps:rules.kicker')}
      title={t('financeOps:rules.pageTitle')}
      subtitle={t('financeOps:rules.subtitle')}
    >
      <AssetsView initialScope={initialScope} />
    </OpsPage>
  );
}
