import React, { useState, useEffect, lazy, Suspense } from 'react';
import { useLanguage } from '../hooks/useLanguage.jsx';
import ThemeToggle from '../components/ThemeToggle.jsx';
import LanguageSelector from '../components/LanguageSelector.jsx';
import './Workspace.css';

const OptionLens = lazy(() => import('./OptionLens.jsx'));
const Analytics = lazy(() => import('./Analytics.jsx'));
const News = lazy(() => import('./News.jsx'));
const MacroPulse = lazy(() => import('./MacroPulse.jsx'));
const Liquidity = lazy(() => import('./Liquidity.jsx'));
const Fortune = lazy(() => import('./Fortune.jsx'));

const OPEN_ACCOUNT_URL = 'https://portal.cnfxhero.com/register?node=MjE4MzQw&language=zh-Hans';
const API = import.meta.env.VITE_API_URL || '';

/* Sidebar panels — the four data surfaces plus Fortune. */
const PANELS = [
  {
    key: 'option-lens', cn: '期权透镜', en: 'Options Lens', tab: { cn: '期权', en: 'Options' },
    icon: (<><path d="M3 17l5-5 4 3 6-8" /><path d="M14 4h5v5" /></>),
    eyebrow: { cn: '期权透镜 · OPTIONS LENS', en: 'OPTIONS LENS' },
    title: { cn: '看懂市场在为你的股票押什么', en: 'See what the market is pricing for your stock' },
  },
  {
    key: 'analytics', cn: '数据分析', en: 'Analytics', tab: { cn: '分析', en: 'Data' },
    icon: (<><path d="M3 3v18h18" /><rect x="7" y="10" width="3" height="7" /><rect x="12" y="6" width="3" height="11" /><rect x="17" y="13" width="3" height="4" /></>),
    eyebrow: { cn: '数据分析 · ANALYTICS', en: 'ANALYTICS' },
    title: { cn: '数据说的话，比人说的干净', en: 'What the data says, cleaner than talk' },
  },
  {
    key: 'news', cn: '财经动态', en: 'Newsfeed', tab: { cn: '动态', en: 'News' },
    icon: (<><path d="M4 5h13v14H6a2 2 0 0 1-2-2z" /><path d="M17 8h3v9a2 2 0 0 1-2 2" /><path d="M7 9h7M7 12h7M7 15h4" /></>),
    eyebrow: { cn: '财经动态 · NEWSFEED', en: 'NEWSFEED' },
    title: { cn: '市场速览 · 由 AI 摘要，每日更新', en: 'Market brief · AI-summarized, daily' },
  },
  {
    key: 'macro-pulse', cn: '宏观脉搏', en: 'MacroPulse', tab: { cn: '宏观', en: 'Macro' },
    icon: (<><path d="M3 12h4l2 6 4-14 2 8h6" /></>),
    eyebrow: { cn: '宏观脉搏 · MACROPULSE', en: 'MACROPULSE' },
    title: { cn: '措辞会变，市场会验证', en: 'Wording changes, the market verifies' },
  },
  {
    key: 'liquidity', cn: '流动性浮标', en: 'Liquidity', tab: { cn: '流动', en: 'Flow' },
    icon: (<><path d="M3 8c2-2.5 4-2.5 6 0s4 2.5 6 0 4-2.5 6 0" /><path d="M3 13c2-2.5 4-2.5 6 0s4 2.5 6 0 4-2.5 6 0" /><path d="M3 18c2-2.5 4-2.5 6 0s4 2.5 6 0 4-2.5 6 0" /></>),
    eyebrow: { cn: '流动性浮标 · FED LIQUIDITY', en: 'FED LIQUIDITY' },
    title: { cn: '美联储在放水，还是抽水', en: 'Is the Fed adding or draining' },
  },
  {
    key: 'fortune', cn: '每日一卦', en: 'Fortune',
    icon: (<><path d="M4 7h16M4 12h6M14 12h6M4 17h16" /></>),
    eyebrow: { cn: '每日一卦 · FORTUNE', en: 'FORTUNE' },
    title: { cn: '交易玄机 · 纯属娱乐', en: 'Daily hexagram · for entertainment' },
  },
];

/* Wall-clock in America/New_York, used for market status + close countdown. */
function useNyClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York', weekday: 'short',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).formatToParts(now).reduce((a, p) => (a[p.type] = p.value, a), {});
  const h = Number(parts.hour === '24' ? 0 : parts.hour);
  const mins = h * 60 + Number(parts.minute);
  const wd = parts.weekday;
  const isWeekday = !(wd === 'Sat' || wd === 'Sun');
  const OPEN = 9 * 60 + 30, CLOSE = 16 * 60;
  const open = isWeekday && mins >= OPEN && mins < CLOSE;
  let countdown = '—';
  if (open) {
    let s = (CLOSE - mins) * 60 - Number(parts.second);
    const p = n => String(n).padStart(2, '0');
    countdown = `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
  }
  const p = n => String(n).padStart(2, '0');
  const local = `${p(now.getHours())}:${p(now.getMinutes())}`;
  return { open, countdown, local };
}

/* Top-bar ticker fed by the same indices endpoint the Home page uses. */
function useTicker() {
  const [rows, setRows] = useState([]);
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await fetch(`${API}/api/market/indices`);
        if (!res.ok) return;
        const data = await res.json();
        if (!cancelled && data?.indices) setRows(data.indices.slice(0, 3));
      } catch { /* ticker is decorative — ignore */ }
    })();
    return () => { cancelled = true; };
  }, []);
  return rows;
}

const Workspace = ({ active, onNavigate }) => {
  const { currentLanguage } = useLanguage();
  const cn = currentLanguage === 'zh-CN';
  const { open, countdown, local } = useNyClock();
  const ticker = useTicker();
  const [drawerOpen, setDrawerOpen] = useState(false);

  const panel = PANELS.find(p => p.key === active) || PANELS[0];

  useEffect(() => { setDrawerOpen(false); }, [active]);

  const go = (key) => {
    if (key === 'weekly-mindmap') { window.location.href = '/weekly-mindmap'; return; }
    onNavigate && onNavigate(key);
  };

  const fmtNum = n => (n == null ? '—' : Number(n).toLocaleString('en-US', { maximumFractionDigits: n >= 1000 ? 0 : 2 }));
  const chgTxt = c => (c == null ? '' : `${c > 0 ? '+' : c < 0 ? '−' : ''}${Math.abs(c).toFixed(2)}%`);

  const renderPanel = () => {
    switch (active) {
      case 'analytics': return <Analytics onNavigate={onNavigate} embedded />;
      case 'news': return <News onNavigate={onNavigate} embedded />;
      case 'macro-pulse': return <MacroPulse embedded />;
      case 'liquidity': return <Liquidity embedded />;
      case 'fortune': return <Fortune onNavigate={onNavigate} embedded />;
      case 'option-lens':
      default: return <OptionLens embedded />;
    }
  };

  return (
    <div className={`lx-ws${drawerOpen ? ' lx-ws--drawer-open' : ''}`}>
      <div className="lx-ws__scrim" onClick={() => setDrawerOpen(false)} />

      {/* ── Sidebar ── */}
      <aside className="lx-ws__side">
        <button className="lx-ws__brand" onClick={() => go('home')}>
          <span className="lx-ws__mark">临</span>
          <span className="lx-ws__brand-tx">
            <span className="lx-ws__name">{cn ? <>临象<span className="lt">财经</span></> : <>LinXiang<span className="lt">Finance</span></>}</span>
            <span className="lx-ws__sub">RETAIL INTELLIGENCE</span>
          </span>
        </button>

        <div className="lx-ws__label">{cn ? '工作台 · Workspace' : 'Workspace'}</div>
        <nav className="lx-ws__nav">
          {PANELS.map(p => (
            <button
              key={p.key}
              className={`lx-ws__item${active === p.key ? ' on' : ''}`}
              onClick={() => go(p.key)}
            >
              <span className="lx-ws__ic">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">{p.icon}</svg>
              </span>
              <span className="lx-ws__item-tx">
                <span className="lx-ws__item-cn">{cn ? p.cn : p.en}</span>
                <span className="lx-ws__item-en">{cn ? p.en : p.cn}</span>
              </span>
            </button>
          ))}
        </nav>

        <div className="lx-ws__label lx-ws__label--more">{cn ? '更多 · More' : 'More'}</div>
        <nav className="lx-ws__nav lx-ws__nav--sub">
          <button className="lx-ws__item lx-ws__item--sub" onClick={() => go('home')}>
            <span className="lx-ws__ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d="M3 11l9-8 9 8" /><path d="M5 10v10h14V10" /></svg></span>
            <span className="lx-ws__item-tx"><span className="lx-ws__item-cn">{cn ? '首页' : 'Home'}</span></span>
          </button>
          <button className="lx-ws__item lx-ws__item--sub" onClick={() => go('weekly-mindmap')}>
            <span className="lx-ws__ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><circle cx="6" cy="6" r="2.4" /><circle cx="18" cy="6" r="2.4" /><circle cx="12" cy="18" r="2.4" /><path d="M8 7l3 9M16 7l-3 9" /></svg></span>
            <span className="lx-ws__item-tx"><span className="lx-ws__item-cn">{cn ? '每周周报' : 'Weekly'}</span></span>
          </button>
        </nav>

        <div className="lx-ws__spacer" />

        <div className="lx-ws__status">
          <div className="row"><span className="k">NYSE</span>
            {open
              ? <span className="live"><span className="live__dot" />{cn ? '开盘中' : 'Open'}</span>
              : <span className="k" style={{ color: 'var(--text-tertiary)' }}>{cn ? '休市' : 'Closed'}</span>}
          </div>
          <div className="row"><span className="k">{cn ? '收盘倒计时' : 'To close'}</span><span className="v mono">{countdown}</span></div>
          <div className="row"><span className="k">{cn ? '本地时间' : 'Local'}</span><span className="v mono">{local}</span></div>
        </div>

        <a className="lx-ws__acct" href={OPEN_ACCOUNT_URL} target="_blank" rel="noopener noreferrer">
          <span className="lx-ws__avatar">临</span>
          <span className="lx-ws__acct-tx">
            <span className="nm">{cn ? '访客' : 'Guest'}</span>
            <span className="rl">{cn ? '免费版 · 点击开户' : 'Free · open account'}</span>
          </span>
        </a>
      </aside>

      {/* ── Main ── */}
      <div className="lx-ws__main">
        <header className="lx-ws__topbar">
          <button className="lx-ws__burger" aria-label="Menu" onClick={() => setDrawerOpen(true)}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
          </button>

          <div className="lx-ws__tb-title">
            <div className="lx-ws__tb-eyebrow">{cn ? panel.eyebrow.cn : panel.eyebrow.en}</div>
            <div className="lx-ws__tb-h">{cn ? panel.title.cn : panel.title.en}</div>
          </div>

          <div className="lx-ws__tb-r">
            {ticker.length > 0 && (
              <div className="lx-ws__ticker">
                {ticker.map(ix => (
                  <span key={ix.code} className="lx-ws__nt">
                    <span className="k">{ix.short || ix.name}</span>
                    <span className="mono">{fmtNum(ix.last)}</span>
                    <span className={`c mono ${ix.change_pct >= 0 ? 'up' : 'dn'}`}>{chgTxt(ix.change_pct)}</span>
                  </span>
                ))}
              </div>
            )}
            <div className="lx-ws__tb-toggles">
              <ThemeToggle />
              <LanguageSelector />
            </div>
            <a className="lx-ws__tb-cta" href={OPEN_ACCOUNT_URL} target="_blank" rel="noopener noreferrer">
              {cn ? '立即开户 →' : 'Open account →'}
            </a>
          </div>
        </header>

        <main className="lx-ws__stage" key={active}>
          <Suspense fallback={<div className="lx-ws__loading">{cn ? '加载中…' : 'Loading…'}</div>}>
            {renderPanel()}
          </Suspense>
        </main>
      </div>

      {/* ── Bottom tab bar (mobile primary nav) ── */}
      <nav className="lx-ws__tabbar">
        {PANELS.filter(p => ['option-lens', 'analytics', 'news', 'liquidity'].includes(p.key)).map(p => (
          <button
            key={p.key}
            className={`lx-ws__tab${active === p.key ? ' on' : ''}`}
            onClick={() => go(p.key)}
            aria-label={cn ? p.cn : p.en}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">{p.icon}</svg>
            <span className="lx-ws__tab-l">{cn ? p.tab.cn : p.tab.en}</span>
          </button>
        ))}
      </nav>
    </div>
  );
};

export default Workspace;
