/** Aodink 中文工作台外壳：左侧四项导航、顶栏、右侧 Aodink 助手面板。 */
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router';
import {
  ArrowUpRight,
  FlaskConical,
  MessageSquareText,
  Sparkles,
  Sunset,
  Wallet,
  X,
  Library,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import TodayPage from './TodayPage';
import StrategiesPage from './StrategiesPage';
import AccountsPage from './AccountsPage';
import LibraryPage from './LibraryPage';
import './aodink.css';

const NAV_ITEMS = [
  { to: '/aodink/today', labelKey: 'aodink:nav.today', icon: Sunset },
  { to: '/aodink/strategies', labelKey: 'aodink:nav.strategies', icon: FlaskConical },
  { to: '/aodink/accounts', labelKey: 'aodink:nav.accounts', icon: Wallet },
  { to: '/aodink/library', labelKey: 'aodink:nav.library', icon: Library },
] as const;

function AodinkAssistant({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <>
      <div className="aod-assistant-backdrop" onClick={onClose} aria-hidden />
      <aside className="aod-assistant" role="dialog" aria-label={t('aodink:workbench.assistant')} aria-modal="true">
        <div className="aod-assistant-head">
          <div className="aod-assistant-title">
            <Sparkles className="h-4 w-4" aria-hidden />
            {t('aodink:assistant.title')}
          </div>
          <button type="button" className="aod-icon-btn" onClick={onClose} aria-label={t('aodink:assistant.close')}>
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
        <div className="aod-assistant-body">
          <div className="aod-assistant-msg">
            <strong>{t('aodink:assistant.greetingStrong')}</strong>
            <br />
            {t('aodink:assistant.greeting')}
          </div>
          <div className="aod-assistant-msg" style={{ background: 'transparent', borderStyle: 'dashed' }}>
            {t('aodink:assistant.startHint')}
          </div>
          <button type="button" className="aod-assistant-prompt" onClick={() => navigate('/aodink/today')}>
            <Sunset className="h-3.5 w-3.5" aria-hidden />
            {t('aodink:assistant.promptToday')}
          </button>
          <button type="button" className="aod-assistant-prompt" onClick={() => navigate('/aodink/strategies')}>
            <FlaskConical className="h-3.5 w-3.5" aria-hidden />
            {t('aodink:assistant.promptStrategies')}
          </button>
          <button type="button" className="aod-assistant-prompt" onClick={() => navigate('/aodink/library')}>
            <Library className="h-3.5 w-3.5" aria-hidden />
            {t('aodink:assistant.promptLibrary')}
          </button>
        </div>
        <div className="aod-assistant-foot">
          <Button onClick={() => navigate('/chat')} className="w-full">
            <MessageSquareText className="mr-1.5 h-4 w-4" aria-hidden />
            {t('aodink:assistant.openChat')}
            <ArrowUpRight className="ml-1.5 h-3.5 w-3.5" aria-hidden />
          </Button>
          <p className="aod-stat-hint">{t('aodink:assistant.chatHint')}</p>
        </div>
      </aside>
    </>
  );
}

export default function AodinkWorkbench() {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const [assistantOpen, setAssistantOpen] = useState(false);

  const current = NAV_ITEMS.find((item) => location.pathname.startsWith(item.to));
  const currentLabel = current ? t(current.labelKey) : '';

  return (
    <div className="aodink-workbench">
      <aside className="aod-sidebar" aria-label={t('aodink:nav.label')}>
        <div className="aod-brand">
          <span className="aod-brand-name">{t('aodink:workbench.brand')}</span>
          <span className="aod-brand-sub">{t('aodink:workbench.brandSub')}</span>
        </div>
        <nav className="aod-nav">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = current?.to === item.to;
            return (
              <button
                key={item.to}
                type="button"
                className={`aod-nav-item${active ? ' active' : ''}`}
                aria-current={active ? 'page' : undefined}
                onClick={() => navigate(item.to)}
              >
                <Icon aria-hidden />
                <span>{t(item.labelKey)}</span>
              </button>
            );
          })}
        </nav>
        <div className="aod-sidebar-foot">
          <button type="button" className="aod-assistant-trigger" onClick={() => setAssistantOpen(true)}>
            <Sparkles className="h-4 w-4 shrink-0" aria-hidden />
            <span>{t('aodink:workbench.assistant')}</span>
          </button>
        </div>
      </aside>

      <div className="aod-main">
        <header className="aod-topbar">
          <span className="aod-topbar-title">{t('aodink:workbench.title')}</span>
          <span className="aod-topbar-sub">{current ? `· ${currentLabel}` : ''}</span>
          <div className="aod-topbar-spacer" />
          <Button size="sm" variant="outline" onClick={() => setAssistantOpen(true)}>
            <Sparkles className="mr-1.5 h-3.5 w-3.5" aria-hidden />
            {t('aodink:workbench.assistant')}
          </Button>
        </header>
        <main className="aod-content">
          <Routes>
            <Route path="/aodink" element={<Navigate to="/aodink/today" replace />} />
            <Route path="/aodink/today" element={<TodayPage />} />
            <Route path="/aodink/strategies" element={<StrategiesPage />} />
            <Route path="/aodink/accounts" element={<AccountsPage />} />
            <Route path="/aodink/library" element={<LibraryPage />} />
            <Route path="*" element={<Navigate to="/aodink/today" replace />} />
          </Routes>
        </main>
      </div>

      {assistantOpen && <AodinkAssistant onClose={() => setAssistantOpen(false)} />}
    </div>
  );
}
