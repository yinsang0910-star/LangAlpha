/** Aodink 中文工作台外壳：左侧四项导航、顶栏、右侧 Aodink 助手面板。 */
import { useEffect, useState } from 'react';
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
  { to: '/aodink/today', label: '今日战报', icon: Sunset },
  { to: '/aodink/strategies', label: '策略与复盘', icon: FlaskConical },
  { to: '/aodink/accounts', label: '账户与标的', icon: Wallet },
  { to: '/aodink/library', label: '种子与资料', icon: Library },
] as const;

function AodinkAssistant({ onClose }: { onClose: () => void }) {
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
      <aside className="aod-assistant" role="dialog" aria-label="Aodink 助手" aria-modal="true">
        <div className="aod-assistant-head">
          <div className="aod-assistant-title">
            <Sparkles className="h-4 w-4" aria-hidden />
            我是 Aodink 助手
          </div>
          <button type="button" className="aod-icon-btn" onClick={onClose} aria-label="关闭助手面板">
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
        <div className="aod-assistant-body">
          <div className="aod-assistant-msg">
            <strong>我是 Aodink 助手。</strong>
            <br />
            我可以结合你的私有资产、账户账本与策略试炼，解释数据、复盘策略并给出下一步建议。对话由现有 agent 实际执行，不会在这里编造回答。
          </div>
          <div className="aod-assistant-msg" style={{ background: 'transparent', borderStyle: 'dashed' }}>
            想从哪件事开始？
          </div>
          <button type="button" className="aod-assistant-prompt" onClick={() => navigate('/aodink/today')} >
            <Sunset className="h-3.5 w-3.5" aria-hidden />
            看看今天的账户与待办汇总
          </button>
          <button type="button" className="aod-assistant-prompt" onClick={() => navigate('/aodink/strategies')}>
            <FlaskConical className="h-3.5 w-3.5" aria-hidden />
            解读最近的策略试炼结果
          </button>
          <button type="button" className="aod-assistant-prompt" onClick={() => navigate('/aodink/library')}>
            <Library className="h-3.5 w-3.5" aria-hidden />
            审批新的候选资产提案
          </button>
        </div>
        <div className="aod-assistant-foot">
          <Button onClick={() => navigate('/chat')} className="w-full">
            <MessageSquareText className="mr-1.5 h-4 w-4" aria-hidden />
            打开对话页，与 Aodink 助手对话
            <ArrowUpRight className="ml-1.5 h-3.5 w-3.5" aria-hidden />
          </Button>
          <p className="aod-stat-hint">对话在现有的 Chat 页面中继续，Aodink 助手沿用同一套 agent 能力。</p>
        </div>
      </aside>
    </>
  );
}

export default function AodinkWorkbench() {
  const location = useLocation();
  const navigate = useNavigate();
  const [assistantOpen, setAssistantOpen] = useState(false);

  const current = NAV_ITEMS.find((item) => location.pathname.startsWith(item.to));

  return (
    <div className="aodink-workbench">
      <aside className="aod-sidebar" aria-label="Aodink 工作台导航">
        <div className="aod-brand">
          <span className="aod-brand-name">Aodink</span>
          <span className="aod-brand-sub">中文工作台</span>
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
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>
        <div className="aod-sidebar-foot">
          <button type="button" className="aod-assistant-trigger" onClick={() => setAssistantOpen(true)}>
            <Sparkles className="h-4 w-4 shrink-0" aria-hidden />
            <span>Aodink 助手</span>
          </button>
        </div>
      </aside>

      <div className="aod-main">
        <header className="aod-topbar">
          <span className="aod-topbar-title">Aodink 工作台</span>
          <span className="aod-topbar-sub">{current ? `· ${current.label}` : ''}</span>
          <div className="aod-topbar-spacer" />
          <Button size="sm" variant="outline" onClick={() => setAssistantOpen(true)}>
            <Sparkles className="mr-1.5 h-3.5 w-3.5" aria-hidden />
            Aodink 助手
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
