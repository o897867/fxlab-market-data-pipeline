import React, { useState, useEffect, useMemo, useRef } from 'react';
import { useLanguage } from '../hooks/useLanguage.jsx';
import './Liquidity.css';

const API = import.meta.env.VITE_API_URL || '';

/* 中国读法:十亿美元 → 万亿(≥1万亿)/ 亿。5917十亿=5.917万亿 · 73十亿=730亿 · 0.38十亿=3.8亿 */
const cny = (bil, signed = false) => {
  if (bil == null || isNaN(bil)) return '—';
  const s = signed ? (bil > 0 ? '+' : bil < 0 ? '−' : '') : '';
  const a = Math.abs(bil);
  if (a >= 1000) return s + (a / 1000).toFixed(3).replace(/\.?0+$/, '') + '万亿';
  return s + (a * 10).toFixed(1).replace(/\.0$/, '') + '亿';
};
const sgn = x => (x > 0 ? '+' : x < 0 ? '−' : '');
const tn = x => (x > 0 ? 'up' : x < 0 ? 'down' : 'flat');
const arw = x => (x > 0 ? '▲' : x < 0 ? '▼' : '■');
const f2 = x => x.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const Liquidity = ({ embedded }) => {
  const { currentLanguage } = useLanguage();
  const cn = currentLanguage === 'zh-CN';
  const [data, setData] = useState(null);
  const [tab, setTab] = useState(0);
  const [rangeI, setRangeI] = useState(5);
  const chartRef = useRef(null);
  const [chartW, setChartW] = useState(900);

  // 测量图表容器真实宽度 → SVG 按实际像素 1:1 渲染,避免拉伸模糊
  useEffect(() => {
    const el = chartRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const measure = () => { const w = el.clientWidth; if (w > 0) setChartW(w); };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [tab]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await fetch(`${API}/api/liquidity/snapshot?weeks=60`);
        if (!res.ok) return;
        const d = await res.json();
        if (!cancelled) setData(d);
      } catch { /* panel shows loading */ }
    })();
    return () => { cancelled = true; };
  }, []);

  const m = useMemo(() => {
    if (!data?.weekly?.length || !data?.rates) return null;
    const w = data.weekly;
    const dates = w.map(r => r.week_date);
    const walcl = w.map(r => r.walcl), tga = w.map(r => r.tga), rrp = w.map(r => r.rrp);
    const res = w.map(r => r.reserves), netliq = w.map(r => r.net_liquidity);
    const N = w.length, L = N - 1, P = N - 2;
    const nl = netliq[L], dNet = nl - netliq[P], dNetPct = (dNet / netliq[P]) * 100;
    const pct = (netliq.filter(v => v <= nl).length / N) * 100;
    const rt = data.rates;
    const rrpR = rt.rrp_rate, iorb = rt.iorb, effr = rt.effr, sofr = rt.sofr;
    const spread = (sofr - iorb) * 100, corr = (iorb - rrpR) * 100;
    const sofrPos = (sofr - rrpR) / (iorb - rrpR), breach = sofr > iorb;

    const COMP = [
      { label: '美联储总资产', code: 'WALCL', s: walcl, sign: 1, bdg: 'FED', col: 'blue', note: '扩表放水，缩表抽水' },
      { label: '财政部一般账户', code: 'WTREGEN', s: tga, sign: -1, bdg: 'TGA', col: 'amber', note: 'TGA 上升＝财政部吸走存款，抽水' },
      { label: '隔夜逆回购', code: 'RRPONTSYD', s: rrp, sign: -1, bdg: 'RRP', col: 'green', note: 'RRP 下降＝货基资金回流银行，放水' },
      { label: '银行准备金', code: 'WRBWFRBL', s: res, sign: 1, bdg: 'RES', col: 'blue', note: '结果项；准备金充裕度直接读数' },
    ];
    const rows = COMP.map(c => {
      const level = c.s[L], delta = c.s[L] - c.s[P];
      return { ...c, level, delta, pctd: (delta / c.s[P]) * 100, impact: delta * c.sign };
    });
    const maxImp = Math.max(...rows.map(r => Math.abs(r.impact))) || 1;
    const netImp = rows.slice(0, 3).reduce((a, r) => a + r.impact, 0);

    const RANGES = [['1周', 1], ['1个月', 4], ['3个月', 13], ['6个月', 26], ['今年以来', null], ['1年', 52], ['全部', N - 1]];
    const rangePct = k => {
      let i;
      if (k === null) { const y = dates[L].slice(0, 4); i = dates.findIndex(d => d.slice(0, 4) === y); if (i < 0) i = 0; }
      else i = Math.max(0, L - k);
      return (nl - netliq[i]) / netliq[i] * 100;
    };
    return { dates, walcl, tga, rrp, res, netliq, N, L, P, nl, dNet, dNetPct, pct,
      rrpR, iorb, effr, sofr, spread, corr, sofrPos, breach, rows, maxImp, netImp, RANGES, rangePct };
  }, [data]);

  if (!m) return <div className="lx-liq"><div className="liq-load">{cn ? '加载流动性数据…' : 'Loading liquidity…'}</div></div>;

  const { dates, netliq, N, L, P, nl, dNet, dNetPct, pct, rrpR, iorb, effr, sofr,
    spread, corr, sofrPos, breach, rows, maxImp, netImp, RANGES, rangePct } = m;
  const asof = data.rates.obs_date;
  const week = dates[L];

  /* ── 自动解读文案(确定性,由真实数字拼) ── */
  const drv = [...rows.slice(0, 3)].sort((a, b) => Math.abs(b.impact) - Math.abs(a.impact));
  const [da, db] = drv;
  const tight = breach ? 'SOFR 已上破 IORB 上沿，回购市场出现明显融资压力'
    : (sofrPos > 0.75 ? 'SOFR 贴近走廊上沿，货币市场边际收紧' : '货币市场利率仍居走廊中部，融资条件平稳');
  const commentary =
    `本周净流动性${dNet < 0 ? '下降' : '回升'} ${Math.abs(dNetPct).toFixed(2)}%（${cny(dNet, true)}美元）至 ${(nl / 1000).toFixed(3)} 万亿美元，处于近一年 ${pct.toFixed(0)} 分位。` +
    `主因${da.label}${da.impact < 0 ? '抽水' : '放水'} ${cny(Math.abs(da.impact))}美元，${db.label}${Math.sign(db.impact) !== Math.sign(da.impact) ? '对冲' : '同向'} ${cny(Math.abs(db.impact))}美元。` +
    `利差方面，SOFR−IORB 为 ${sgn(spread)}${Math.abs(spread).toFixed(0)}bp，${tight}。准备金 ${cny(rows[3].level)}美元（${cny(rows[3].delta, true)}美元），距市场普遍认定的充裕下限仍有缓冲，但需关注季末与缴税窗口的叠加效应。`;

  /* ── 状态 ── */
  let lvl, sc, desc;
  if (breach) { lvl = '紧张'; sc = 'amber'; desc = 'SOFR 上破 IORB，回购市场出现抵押品／现金错配。此形态多伴随准备金触及充裕下限，需关注 SRF 用量与月末跳升。'; }
  else if (sofrPos > 0.75) { lvl = '偏紧'; sc = 'red'; desc = 'SOFR 位于走廊上四分位，货币市场边际收紧，尚未构成系统性压力。'; }
  else if (sofrPos > 0.4) { lvl = '中性'; sc = 'muted'; desc = '利率居走廊中部，融资条件平稳。'; }
  else { lvl = '宽松'; sc = 'green'; desc = '利率贴近 RRP 下沿，体系内现金过剩。'; }
  const bpf = x => `${sgn(x * 100)}${Math.abs(x * 100).toFixed(0)} bp`;

  /* ── 走廊坐标 ── */
  const lo = rrpR - 0.06, hi = Math.max(iorb, sofr) + 0.08, pos = v => ((v - lo) / (hi - lo)) * 100;

  /* ── 主图 SVG(按容器真实宽度渲染,像素 1:1 不模糊) ── */
  const W = Math.max(320, Math.round(chartW)), H = Math.round(Math.max(240, Math.min(380, W * 0.30)));
  const pl = 2, pr = 74, pt = 16, pb = 26, iw = W - pl - pr, ih = H - pt - pb;
  const yLo = Math.min(...netliq), yHi = Math.max(...netliq), pad = (yHi - yLo) * 0.28;
  const y0 = yLo - pad, y1 = yHi + pad;
  const X = i => pl + (iw * i) / (N - 1), Y = v => pt + ih * (1 - (v - y0) / (y1 - y0));
  const linePath = netliq.map((v, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`).join(' ');
  const down = dNet < 0, lc = down ? 'var(--red)' : 'var(--green)';
  const gridY = Array.from({ length: 6 }, (_, k) => y0 + ((y1 - y0) * k) / 5);
  const step = Math.max(1, Math.floor(N / (W < 560 ? 3 : 6)));
  const xTicks = []; for (let i = 0; i < N; i += step) xTicks.push(i);
  const py = Y(netliq[P]), ly = Y(nl);
  const dLabel = d => { const dt = new Date(d + 'T00:00:00Z'); return dt.toLocaleDateString('en-US', { month: 'short', year: '2-digit', timeZone: 'UTC' }); };

  const TABS = ['概览', '走廊压力', '组件明细', '自动解读'];
  const showChart = tab === 0;
  const showComm = tab === 0 || tab === 3;
  const showCorr = tab === 0 || tab === 1;
  const showComp = tab === 0 || tab === 2;

  return (
    <div className="lx-liq">
      <div className="wrap">
        {/* 报价头 */}
        <div className="quote">
          <div className="disc">NL<small>净流动性</small></div>
          <div className="qbody">
            <h1 className="qtitle">{cn ? '美联储净流动性' : 'Fed Net Liquidity'}</h1>
            <div className="qchips">
              <span className="chip"><b className="num" style={{ fontWeight: 600 }}>NETLIQ</b> · <span className="src">F</span> FRED / NY Fed</span>
            </div>
            <div className="qval">
              <span className="big">{(nl / 1000).toFixed(3)}</span>
              <span className="unit">万亿美元</span>
              <span className={`dlt ${tn(dNet)}`}>{cny(dNet, true)} {sgn(dNetPct)}{Math.abs(dNetPct).toFixed(2)}%</span>
            </div>
            <div className="qsub">
              {week} {cn ? '周三口径' : 'Wed'} · {cn ? '近一年' : '1yr'} <b className="num">{pct.toFixed(0)}</b> {cn ? '分位' : 'pct'} · SOFR−IORB <b className={`num ${breach ? 'amb' : ''}`}>{sgn(spread)}{Math.abs(spread).toFixed(0)}bp</b>
            </div>
          </div>
        </div>

        {/* 标签栏 */}
        <div className="tabs">
          {TABS.map((t, i) => (
            <button className={`tab${tab === i ? ' on' : ''}`} key={i} onClick={() => setTab(i)}>{t}</button>
          ))}
        </div>

        {/* 主图 */}
        {showChart && (
          <div className="chartzone" ref={chartRef}>
            <svg className="cv" width={W} height={H} viewBox={`0 0 ${W} ${H}`}>
              <defs>
                <linearGradient id="liqar" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stopColor={down ? 'rgba(242,54,69,.30)' : 'rgba(8,153,129,.30)'} />
                  <stop offset="1" stopColor={down ? 'rgba(242,54,69,0)' : 'rgba(8,153,129,0)'} />
                </linearGradient>
              </defs>
              {gridY.map((v, k) => <line key={k} x1={pl} x2={pl + iw} y1={Y(v).toFixed(1)} y2={Y(v).toFixed(1)} stroke="var(--grid)" />)}
              {gridY.map((v, k) => <text key={'yl' + k} x={pl + iw + 9} y={Y(v) + 3.5} className="num" fontSize="10.5" fill="var(--muted)">{f2(v / 1000)}</text>)}
              <line x1={pl} x2={pl + iw} y1={py} y2={py} stroke="var(--muted)" strokeWidth="1" strokeDasharray="3 3" opacity=".7" />
              <path d={`${linePath} L${X(N - 1)} ${pt + ih} L${pl} ${pt + ih} Z`} fill="url(#liqar)" />
              <path d={linePath} fill="none" stroke={lc} strokeWidth="1.6" strokeLinejoin="round" />
              <line x1={pl} x2={pl + iw} y1={ly} y2={ly} stroke={lc} strokeWidth="1" strokeDasharray="2 3" opacity=".5" />
              <rect x={pl + iw + 4} y={ly - 9} width="70" height="18" rx="2" fill={lc} />
              <text x={pl + iw + 39} y={ly + 4} className="num" fontSize="10.5" fontWeight="600" fill="#fff" textAnchor="middle">{(nl / 1000).toFixed(3)}</text>
              {xTicks.map((i, k) => (
                <text key={'xl' + k} x={X(i)} y={pt + ih + 17} fontSize="10.5" fill="var(--muted)" textAnchor={i === 0 ? 'start' : (i + step >= N ? 'end' : 'middle')}>{dLabel(dates[i])}</text>
              ))}
            </svg>
            <div className="ranges">
              {RANGES.map(([k, n], i) => {
                const p = rangePct(n);
                return (
                  <button className={`rg${rangeI === i ? ' on' : ''}`} key={i} onClick={() => setRangeI(i)}>
                    <span className="k">{k}</span>
                    <span className={`p ${tn(p)}`}>{sgn(p)}{Math.abs(p).toFixed(2)}%</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* 自动解读 */}
        {showComm && (
          <div className="sec">
            <div className="sech"><h2>自动解读</h2><span className="meta">{cn ? '程序生成 · 依据' : 'Auto · as of'} {week} {cn ? '数据' : ''}</span></div>
            <div className="comm">
              <div className="hd"><span className="k"><i />{cn ? '本周流动性纪要' : 'Weekly liquidity note'}</span><span className="t">{week}</span></div>
              <p>{commentary}</p>
            </div>
          </div>
        )}

        {/* 利率走廊压力 */}
        {showCorr && (
          <div className="sec">
            <div className="sech"><h2>利率走廊压力</h2><span className="meta">RRP <b>{rrpR.toFixed(2)}%</b> — IORB <b>{iorb.toFixed(2)}%</b> · {cn ? '截至' : 'as of'} {asof}</span></div>
            <div className="corrgrid">
              <div className="pane">
                <div className="crail">
                  <div className={`cband${breach ? ' alert' : ''}`} style={{ left: `${pos(rrpR).toFixed(2)}%`, width: `${(pos(iorb) - pos(rrpR)).toFixed(2)}%` }} />
                  <div className="cedge" style={{ left: `${pos(rrpR).toFixed(2)}%` }}><span className="cap">RRP 下沿<b>{rrpR.toFixed(2)}%</b></span></div>
                  <div className="cedge" style={{ left: `${pos(iorb).toFixed(2)}%` }}><span className="cap">IORB 上沿<b>{iorb.toFixed(2)}%</b></span></div>
                  {[['EFFR', effr, 'blue'], ['SOFR', sofr, breach ? 'amber' : 'green']].map(([k, v, c]) => (
                    <div className="cmk" key={k} style={{ left: `${pos(v).toFixed(2)}%`, background: `var(--${c})` }}>
                      <span className="tagl" style={{ background: `var(--${c})` }}><span className="k">{k}</span>{v.toFixed(2)}%</span>
                    </div>
                  ))}
                </div>
                <div className="legend">
                  <span><i style={{ background: 'var(--blue)', opacity: .4 }} />走廊区间 {corr.toFixed(0)}bp</span>
                  <span><i style={{ background: 'var(--blue)' }} /><b>EFFR</b> 联邦基金有效利率</span>
                  <span><i style={{ background: `var(--${breach ? 'amber' : 'green'})` }} /><b>SOFR</b> 担保隔夜融资利率</span>
                  <span className="push">越贴近上沿＝越收紧</span>
                </div>
              </div>
              <div className="pane stat">
                <div className="k">货币市场状态</div>
                <div className="lvl" style={{ color: `var(--${sc})` }}>{lvl}</div>
                <div className="gbar"><i style={{ width: `${Math.min(Math.max(sofrPos, 0), 1.15) * 100 / 1.15}%`, background: `var(--${sc})` }} /></div>
                <div className="d">{desc}</div>
                <div className="grows">
                  <div className="grow"><span>SOFR 走廊位置</span><b style={{ color: `var(--${sc})` }}>{(sofrPos * 100).toFixed(0)}%</b></div>
                  <div className="grow"><span>SOFR − IORB</span><b>{bpf(sofr - iorb)}</b></div>
                  <div className="grow"><span>EFFR − IORB</span><b>{bpf(effr - iorb)}</b></div>
                  <div className="grow"><span>SOFR − EFFR</span><b>{bpf(sofr - effr)}</b></div>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 组件对比 */}
        {showComp && (
          <div className="sec">
            <div className="sech"><h2>与净流动性比较</h2><span className="meta">符号已折算为流动性方向 · 抽水 DRAIN / 放水 ADD</span></div>
            <div className="compare">
              {rows.map((r, i) => {
                const word = r.impact > 0 ? '放水' : r.impact < 0 ? '抽水' : '持平';
                const bw = (Math.abs(r.impact) / maxImp) * 46;
                return (
                  <div className="cc" key={i}>
                    <div className="r1">
                      <div className="bdg" style={{ background: `var(--${r.col})` }}>{r.bdg}</div>
                      <div className="nm"><div className="a">{r.code}</div><div className="b">{r.label}</div></div>
                    </div>
                    <div className="r2"><span className="v">{cny(r.level)}</span><span className="u">美元</span></div>
                    <div className="fbar">
                      <span className="mid" />
                      {r.impact >= 0
                        ? <i style={{ left: '50%', width: `${bw.toFixed(1)}%`, background: 'var(--green)' }} />
                        : <i style={{ right: '50%', width: `${bw.toFixed(1)}%`, background: 'var(--red)' }} />}
                    </div>
                    <div className="r3">
                      <span className={`d ${tn(r.delta)}`}>{cny(r.delta, true)}美元 {sgn(r.pctd)}{Math.abs(r.pctd).toFixed(2)}%</span>
                      <span className={`tagp ${tn(r.impact)}`}>{word} {cny(Math.abs(r.impact))}</span>
                    </div>
                    <div className="note">{r.note}</div>
                  </div>
                );
              })}
            </div>
            <div className="total">
              <span className="k">WALCL − TGA − RRP 三项合计 · 本周净流动性变化</span>
              <span className={`v ${tn(netImp)}`}>{arw(netImp)} {cny(netImp, true)}美元</span>
            </div>
          </div>
        )}

        <div className="foot">
          <span>SOURCE · FRED H.4.1 / U.S. TREASURY DTS / FRBNY REFERENCE RATES</span>
          <span>{cn ? '客观统计，不构成投资建议' : 'Objective stats — not investment advice'}</span>
        </div>
      </div>
    </div>
  );
};

export default Liquidity;
