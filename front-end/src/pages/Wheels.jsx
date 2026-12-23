import React, { useState, useEffect, useRef, useCallback } from 'react';
import './Wheels.css';

const API = import.meta.env.VITE_API_URL || '';
const TOTAL = 10;
const CARDS = Array.from({ length: TOTAL }, (_, i) => i + 1);

/* 本机记忆:一人一抽的「便利层」。真正拦得住的是后端的 name_key 唯一索引,
   这里只是让同一个人刷新页面时直接看到结果,不用白点一次。清缓存能绕过它——
   绕过后后端照样返回 ALREADY_DRAWN,所以不构成漏洞。 */
const LS_KEY = 'wheels_identity';

const readLocal = () => {
  try { return JSON.parse(localStorage.getItem(LS_KEY) || 'null'); } catch { return null; }
};
const writeLocal = (v) => {
  try { localStorage.setItem(LS_KEY, JSON.stringify(v)); } catch { /* 隐私模式下静默失败 */ }
};

/* 抽中时炸开的粒子:角度/距离/延迟都预先随机好,交给 CSS 变量驱动动画 */
const makeParticles = (n) =>
  Array.from({ length: n }, (_, i) => ({
    id: i,
    angle: Math.random() * 360,
    dist: 120 + Math.random() * 220,
    delay: Math.random() * 0.35,
    size: 4 + Math.random() * 8,
    hue: [45, 48, 42, 38, 52][i % 5],
  }));

export default function Wheels() {
  const [phase, setPhase] = useState('loading');   // loading|name|ready|spinning|reveal|done
  const [name, setName] = useState('');
  const [pool, setPool] = useState(null);          // /api/wheels/state
  const [result, setResult] = useState(null);      // {card, win, name, at}
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [spinDeg, setSpinDeg] = useState(0);
  const [flipped, setFlipped] = useState(false);
  const [particles, setParticles] = useState([]);

  const timers = useRef([]);
  const after = (ms, fn) => { timers.current.push(setTimeout(fn, ms)); };
  useEffect(() => () => timers.current.forEach(clearTimeout), []);

  const loadPool = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/wheels/state`);
      if (r.ok) setPool(await r.json());
    } catch { /* 网络抖动不打断界面 */ }
  }, []);

  /* 开局:先拉牌池,再用后端权威校验本机记住的名字 */
  useEffect(() => {
    (async () => {
      await loadPool();
      const saved = readLocal();
      if (saved?.name) {
        try {
          const r = await fetch(`${API}/api/wheels/me?name=${encodeURIComponent(saved.name)}`);
          const d = await r.json();
          if (d.drawn) {
            setName(saved.name);
            setResult({ card: d.card, win: d.win, name: d.name, at: d.at });
            setFlipped(true);
            if (d.win) setParticles(makeParticles(46));
            setPhase('done');
            return;
          }
        } catch { /* 查不到就当没抽过 */ }
        setName(saved.name);
      }
      setPhase('name');
    })();
  }, [loadPool]);

  /* 轮询剩余数,让「还剩几张」是全场共享的实时视图 */
  useEffect(() => {
    if (phase === 'spinning' || phase === 'reveal') return;
    const t = setInterval(loadPool, 4000);
    return () => clearInterval(t);
  }, [phase, loadPool]);

  const enterWheel = async () => {
    const n = name.trim();
    if (!n) { setError('请先输入你的名字'); return; }
    if (n.length > 24) { setError('名字最长 24 个字'); return; }
    setError('');
    setBusy(true);
    try {
      // 进场前再问一次后端:这个名字是不是已经抽过了
      const r = await fetch(`${API}/api/wheels/me?name=${encodeURIComponent(n)}`);
      const d = await r.json();
      if (d.drawn) {
        setResult({ card: d.card, win: d.win, name: d.name, at: d.at });
        setFlipped(true);
        if (d.win) setParticles(makeParticles(46));
        writeLocal({ name: d.name });
        setPhase('done');
        return;
      }
      setPhase('ready');
    } catch {
      setError('连不上服务器，稍后再试');
    } finally {
      setBusy(false);
    }
  };

  const doDraw = async () => {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const r = await fetch(`${API}/api/wheels/draw`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ name: name.trim() }),
      });
      const d = await r.json();

      if (!r.ok) {
        setError(d.detail || d.message || '抽卡失败，请重试');
        setBusy(false);
        return;
      }
      if (d.error === 'ALREADY_DRAWN') {
        // 后端权威拦截:本机记录被清掉也照样拦住
        setResult({ card: d.card, win: d.win, name: d.name, at: d.at });
        setFlipped(true);
        if (d.win) setParticles(makeParticles(46));
        writeLocal({ name: d.name });
        setPhase('done');
        setBusy(false);
        return;
      }

      // 已知结果,开始转 —— 让轮盘停在这张牌上
      const idx = d.card - 1;
      const spins = 5;                                   // 多转几圈才有份量
      const target = spins * 360 - idx * 36;
      setResult({ card: d.card, win: d.win, name: d.name, at: d.at, message: d.message });
      writeLocal({ name: d.name });
      setPhase('spinning');
      setSpinDeg(target);

      after(3400, () => {
        setPhase('reveal');
        after(260, () => setFlipped(true));
        if (d.win) after(700, () => setParticles(makeParticles(46)));
        after(1500, () => { setPhase('done'); loadPool(); setBusy(false); });
      });
    } catch {
      setError('连不上服务器，稍后再试');
      setBusy(false);
    }
  };

  const remaining = pool?.remaining ?? TOTAL;
  const takenSet = new Set((pool?.cards || []).filter((c) => c.taken).map((c) => c.card));

  return (
    <div className={`wheels ${result?.win && phase === 'done' ? 'is-win' : ''}`}>
      <div className="wheels-aurora" aria-hidden="true" />

      <header className="wheels-head">
        <div className="wheels-eyebrow">FXLAB · 限时抽取</div>
        <h1 className="wheels-title">运时大轮盘</h1>
        <div className="wheels-remain">
          <span className="wheels-remain-num">{remaining}</span>
          <span className="wheels-remain-txt">／ {TOTAL} 张剩余</span>
        </div>
      </header>

      {/* ── 输入名字 ── */}
      {phase === 'name' && (
        <div className="wheels-stage wheels-enter">
          <p className="wheels-lead">输入你的名字，从 10 张牌里抽走属于你的那一张</p>
          <div className="wheels-input-wrap">
            <input
              className="wheels-input"
              value={name}
              maxLength={24}
              placeholder="你的名字"
              onChange={(e) => { setName(e.target.value); setError(''); }}
              onKeyDown={(e) => e.key === 'Enter' && enterWheel()}
              autoFocus
            />
            <button className="wheels-cta" onClick={enterWheel} disabled={busy}>
              {busy ? '核对中…' : '进入轮盘'}
            </button>
          </div>
          {error && <div className="wheels-error">{error}</div>}
          <div className="wheels-hint">一人只能抽一次，抽完即从牌池消失</div>
        </div>
      )}

      {/* ── 轮盘 / 抽卡 ── */}
      {(phase === 'ready' || phase === 'spinning') && (
        <div className="wheels-stage">
          <div className="wheel-zone">
            <div className="wheel-pointer" aria-hidden="true" />
            <div
              className={`wheel ${phase === 'spinning' ? 'spinning' : 'idling'}`}
              style={{ transform: `rotate(${spinDeg}deg)` }}
            >
              {CARDS.map((c, i) => (
                <div
                  key={c}
                  className={`wheel-card ${takenSet.has(c) ? 'gone' : ''}`}
                  style={{ transform: `rotate(${i * 36}deg) translateY(-158px)` }}
                >
                  <div className="wheel-card-inner" style={{ transform: `rotate(${-i * 36 - spinDeg}deg)` }}>
                    <span className="wheel-card-back">✦</span>
                  </div>
                </div>
              ))}
              <div className="wheel-hub" aria-hidden="true" />
            </div>
          </div>

          <button
            className={`wheels-draw ${phase === 'spinning' ? 'is-spinning' : ''}`}
            onClick={doDraw}
            disabled={busy || phase === 'spinning' || remaining === 0}
          >
            {remaining === 0 ? '已抽完'
              : phase === 'spinning' ? '命运轮转中…'
              : '抽 卡'}
          </button>
          {error && <div className="wheels-error">{error}</div>}
          <div className="wheels-who">抽卡人：<b>{name}</b></div>
        </div>
      )}

      {/* ── 翻牌 / 结果 ── */}
      {(phase === 'reveal' || phase === 'done') && result && (
        <div className="wheels-stage">
          <div className="reveal-zone">
            {result.win && (
              <div className="burst" aria-hidden="true">
                {particles.map((p) => (
                  <span
                    key={p.id}
                    className="particle"
                    style={{
                      '--a': `${p.angle}deg`,
                      '--d': `${p.dist}px`,
                      '--delay': `${p.delay}s`,
                      '--size': `${p.size}px`,
                      '--hue': p.hue,
                    }}
                  />
                ))}
              </div>
            )}

            <div className={`bigcard ${flipped ? 'flipped' : ''} ${result.win ? 'win' : ''}`}>
              <div className="bigcard-face bigcard-back"><span>✦</span></div>
              <div className="bigcard-face bigcard-front">
                <div className="bigcard-num">{result.card}</div>
                <div className="bigcard-sub">{result.win ? '中 奖' : '号 牌'}</div>
              </div>
            </div>
          </div>

          {phase === 'done' && (
            <div className="result-copy">
              {result.win ? (
                <div className="win-msg">
                  <div className="win-glow">恭喜你，你将获得和jessie邻座的机会</div>
                  <div className="win-sub">{result.name} · 第 {result.card} 号</div>
                </div>
              ) : (
                <div className="lose-msg">
                  <div className="lose-main">{result.name}，你抽到第 <b>{result.card}</b> 号</div>
                  <div className="lose-sub">这次没中，1 号和 2 号才是邻座名额</div>
                </div>
              )}
              <div className="wheels-hint">你已经抽过了，一人一次</div>
            </div>
          )}
        </div>
      )}

      {/* ── 战况 ── */}
      {pool?.draws?.length > 0 && phase !== 'spinning' && (
        <div className="roster">
          <div className="roster-title">已抽走 {pool.draws.length} 张</div>
          <div className="roster-list">
            {pool.draws.map((d) => (
              <div key={d.name + d.card} className={`roster-item ${d.win ? 'win' : ''}`}>
                <span className="roster-card">{d.card}</span>
                <span className="roster-name">{d.name}</span>
                {d.win && <span className="roster-tag">邻座</span>}
              </div>
            ))}
          </div>
        </div>
      )}

      {phase === 'loading' && <div className="wheels-stage"><div className="wheels-lead">载入中…</div></div>}
    </div>
  );
}
