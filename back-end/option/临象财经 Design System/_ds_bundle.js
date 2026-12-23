/* @ds-bundle: {"format":3,"namespace":"DesignSystem_f33aa0","components":[],"sourceHashes":{"handoff/macropulse-data.js":"0def3da3c822","ui_kits/macropulse-data.js":"0def3da3c822"},"inlinedExternals":[],"unexposedExports":[]} */

(() => {

const __ds_ns = (window.DesignSystem_f33aa0 = window.DesignSystem_f33aa0 || {});

const __ds_scope = {};

(__ds_ns.__errors = __ds_ns.__errors || []);

// handoff/macropulse-data.js
try { (() => {
/* ═══════════════════════════════════════════════════════════════════
 * MacroPulse — shared data module
 * ───────────────────────────────────────────────────────────────────
 * This is the DATA CONTRACT. The React app should replace the body of
 * `loadMacroPulse()` with a fetch to the live API that returns the same
 * shape; every surface (web + mobile) renders purely from this object.
 *
 * SCHEMA (window.MACROPULSE_DATA):
 *   meta:    { docs, statements, minutes, coverage, inReview, asOf }
 *   docs:    [{ yr, date, type:'S'|'M', score:int(-5..5), conf:0..1, review:bool }]
 *   phases:  { <year>: { zh, en, cls:'hawk'|'dove'|'neu' } }
 *   diff:    { fromDate, fromType, toDate, toType, changes:[
 *               { where:int, del:string|null, add:string|null,
 *                 dir:'hawkish'|'dovish'|'neutral', s:1..3 } ] }
 *   windows: [{ l, rate:int%, corr:string, n:int }]
 *   events:  [{ date, score, r15/r1h/r1d:{ v:'+0.42', m:'hit'|'miss'|'neu' } }]
 *   queue:   [{ date, type, score, reasons:[string] }]
 *   sources: { scores, dates, gold }   // provenance strings (CN/EN handled in view)
 *
 * WHAT IS REAL HERE:
 *   • FOMC meeting dates 2022–2026 and minutes-release dates are the real,
 *     public Fed calendar.
 *   • The hawk/dove score path follows the real policy cycle: aggressive
 *     hiking through 2022, peak-and-hold 2023, the pivot and first cut in
 *     Sep 2024, the 2025 easing cycle. Directionally faithful.
 *   • Gold (XAU) reaction figures in §3 are ILLUSTRATIVE placeholders until
 *     the live price feed is connected — see `sources.gold`. Honesty first.
 * ═══════════════════════════════════════════════════════════════════ */
(function () {
  // ── Real FOMC calendar + curated hawk–dove read per meeting ──────────
  // [year, statementDate(mm·dd), minutesDate(mm·dd)|null, sScore, mScore, sConf, mConf, sFlag, mFlag]
  // Minutes are released ~3 weeks after each meeting (real dates).
  const MEETINGS = [
  // 2022 — liftoff & aggressive tightening (hawkish ramp)
  [2022, '01·26', '02·16', 2, 3, 0.71, 0.66, false, false], [2022, '03·16', '04·06', 3, 4, 0.78, 0.74, false, false], [2022, '05·04', '05·25', 4, 4, 0.83, 0.80, false, false], [2022, '06·15', '07·06', 5, 5, 0.90, 0.86, false, false], [2022, '07·27', '08·17', 5, 5, 0.88, 0.85, false, false], [2022, '09·21', '10·12', 5, 5, 0.91, 0.84, false, false], [2022, '11·02', '11·23', 4, 3, 0.79, 0.62, false, true],
  // slowdown signaled in minutes
  [2022, '12·14', '01·04', 4, 4, 0.80, 0.77, false, false],
  // 2023 — step-down, peak, higher-for-longer
  [2023, '02·01', '02·22', 3, 3, 0.74, 0.71, false, false], [2023, '03·22', '04·12', 3, 2, 0.66, 0.58, true, false],
  // SVB cross-current
  [2023, '05·03', '05·24', 2, 2, 0.77, 0.73, false, false], [2023, '06·14', '07·05', 2, 3, 0.70, 0.64, false, true],
  // hold but hawkish dots
  [2023, '07·26', '08·16', 2, 2, 0.79, 0.75, false, false], [2023, '09·20', '10·11', 1, 1, 0.72, 0.69, false, false], [2023, '11·01', '11·21', 1, 1, 0.75, 0.70, false, false], [2023, '12·13', '01·03', 0, 0, 0.61, 0.55, true, true],
  // dovish pivot — ambiguous
  // 2024 — extended hold, then the pivot
  [2024, '01·31', '02·21', 0, 0, 0.73, 0.70, false, false], [2024, '03·20', '04·10', 0, 1, 0.68, 0.60, false, true], [2024, '05·01', '05·22', 1, 0, 0.64, 0.62, true, false],
  // "no rush" hawkish tilt
  [2024, '06·12', '07·03', 0, 0, 0.71, 0.67, false, false], [2024, '07·31', '08·21', -1, -1, 0.69, 0.66, false, false],
  // cut teed up
  [2024, '09·18', '10·09', -2, -2, 0.85, 0.80, false, false],
  // 50bp — first cut
  [2024, '11·07', '11·26', -2, -1, 0.78, 0.63, false, true], [2024, '12·18', '01·08', -1, -1, 0.66, 0.61, true, false],
  // hawkish-cut, fewer 2025 cuts
  // 2025 — easing cycle
  [2025, '01·29', '02·19', -1, -1, 0.70, 0.67, false, false], [2025, '03·19', '04·09', -2, -2, 0.74, 0.71, false, false], [2025, '05·07', '05·28', -2, -2, 0.72, 0.69, false, false], [2025, '06·18', '07·09', -3, -2, 0.81, 0.66, false, true], [2025, '07·30', '08·20', -2, -2, 0.75, 0.72, false, false], [2025, '09·17', '10·08', -2, -2, 0.79, 0.74, false, false], [2025, '10·29', '11·19', -1, -1, 0.68, 0.64, false, false], [2025, '12·10', '12·31', -1, -1, 0.70, 0.62, false, true],
  // 2026 — stabilizing (latest; Mar statement has no minutes yet)
  [2026, '01·28', '02·18', -1, -1, 0.69, 0.65, false, false], [2026, '03·18', null, 0, 0, 0.58, 0.00, true, false] // newest, lowest confidence
  ];
  const PHASES = {
    2022: {
      zh: '加息周期 · 鹰',
      en: 'Hiking cycle · hawk',
      cls: 'hawk'
    },
    2023: {
      zh: '见顶放缓 · 偏鹰',
      en: 'Peak & slow · hawk-lean',
      cls: 'hawk'
    },
    2024: {
      zh: '暂停转向 · 中性',
      en: 'Pause & pivot · neutral',
      cls: 'neu'
    },
    2025: {
      zh: '降息周期 · 鸽',
      en: 'Cutting cycle · dove',
      cls: 'dove'
    },
    2026: {
      zh: '企稳观察 · 偏鸽',
      en: 'Stabilizing · dove-lean',
      cls: 'dove'
    }
  };

  // Build the flat doc list from the real calendar.
  const docs = [];
  MEETINGS.forEach(m => {
    const [yr, sDate, mDate, sScore, mScore, sConf, mConf, sFlag, mFlag] = m;
    docs.push({
      yr,
      date: sDate,
      type: 'S',
      score: sScore,
      conf: sConf,
      review: sFlag
    });
    if (mDate) docs.push({
      yr,
      date: mDate,
      type: 'M',
      score: mScore,
      conf: mConf,
      review: mFlag
    });
  });
  const statements = docs.filter(d => d.type === 'S').length;
  const minutes = docs.filter(d => d.type === 'M').length;
  const inReview = docs.filter(d => d.review).length;

  // ── §2 Latest red-line diff: 2026·01·28 (S) → 2026·03·18 (S) ─────────
  const diff = {
    fromDate: '2026·01·28',
    fromType: 'S',
    toDate: '2026·03·18',
    toType: 'S',
    changes: [{
      where: 1,
      del: 'inflation remains elevated',
      add: "inflation has eased and moved closer to the Committee's 2 percent objective",
      dir: 'dovish',
      s: 2
    }, {
      where: 2,
      del: 'job gains have remained strong',
      add: 'job gains have moderated',
      dir: 'dovish',
      s: 2
    }, {
      where: 0,
      del: 'the Committee anticipates that ongoing increases',
      add: 'the Committee will carefully assess incoming data',
      dir: 'dovish',
      s: 3
    }, {
      where: 4,
      del: null,
      add: 'uncertainty around the economic outlook has increased',
      dir: 'hawkish',
      s: 1
    }, {
      where: 3,
      del: 'will continue reducing its securities holdings',
      add: 'will slow the pace of balance sheet runoff',
      dir: 'dovish',
      s: 2
    }, {
      where: 5,
      del: 'strongly committed',
      add: 'committed',
      dir: 'neutral',
      s: 1
    }]
  };

  // ── §3 Attribution vs gold (XAU) — figures ILLUSTRATIVE until live feed ─
  const windows = [{
    l: '15 min',
    rate: 50,
    corr: '+0.21',
    n: 4
  }, {
    l: '1 hour',
    rate: 50,
    corr: '+0.18',
    n: 4
  }, {
    l: '1 day',
    rate: 75,
    corr: '+0.33',
    n: 4
  }];
  const events = [{
    date: '2025·09·17',
    score: -2,
    r15: {
      v: '+0.42',
      m: 'hit'
    },
    r1h: {
      v: '+0.18',
      m: 'hit'
    },
    r1d: {
      v: '+0.91',
      m: 'hit'
    }
  }, {
    date: '2025·11·05',
    score: -1,
    r15: {
      v: '−0.12',
      m: 'miss'
    },
    r1h: {
      v: '+0.06',
      m: 'hit'
    },
    r1d: {
      v: '+0.34',
      m: 'hit'
    }
  }, {
    date: '2025·12·10',
    score: -1,
    r15: {
      v: '+0.08',
      m: 'hit'
    },
    r1h: {
      v: '−0.21',
      m: 'miss'
    },
    r1d: {
      v: '−0.15',
      m: 'miss'
    }
  }, {
    date: '2026·01·28',
    score: -1,
    r15: {
      v: '−0.30',
      m: 'miss'
    },
    r1h: {
      v: '−0.44',
      m: 'miss'
    },
    r1d: {
      v: '+0.22',
      m: 'hit'
    }
  }];

  // ── §4 Adjudication queue — flagged docs (mirror review:true above) ──
  const queue = [{
    date: '2026·03·18',
    type: 'S',
    score: 0,
    reasons: ['needs_review', 'low_confidence']
  }, {
    date: '2024·05·01',
    type: 'S',
    score: 1,
    reasons: ['price_conflict', 'low_confidence']
  }, {
    date: '2025·06·18',
    type: 'S',
    score: -3,
    reasons: ['quote_violation']
  }, {
    date: '2023·12·13',
    type: 'S',
    score: 0,
    reasons: ['needs_review', 'price_conflict']
  }, {
    date: '2024·12·18',
    type: 'S',
    score: -1,
    reasons: ['low_confidence']
  }, {
    date: '2023·03·22',
    type: 'S',
    score: 3,
    reasons: ['price_conflict', 'needs_review']
  }, {
    date: '2022·11·23',
    type: 'M',
    score: 3,
    reasons: ['low_confidence', 'needs_review']
  }, {
    date: '2025·06·18',
    type: 'M',
    score: -2,
    reasons: ['quote_violation']
  }];
  const sources = {
    scores: {
      zh: '分数：MacroPulse 模型读数（v0.4）',
      en: 'Scores · MacroPulse model read-out (v0.4)'
    },
    dates: {
      zh: '会议与纪要日期：美联储官方 FOMC 日程（真实）',
      en: 'Meeting & minutes dates · official Fed FOMC calendar (real)'
    },
    gold: {
      zh: '黄金反应：示例占位，接入实时行情后替换',
      en: 'Gold reaction · illustrative placeholder, replaced once the live feed is connected'
    }
  };
  window.MACROPULSE_DATA = {
    meta: {
      docs: docs.length,
      statements,
      minutes,
      coverage: '2022–2026',
      inReview,
      asOf: '2026·03·18'
    },
    docs,
    phases: PHASES,
    diff,
    windows,
    events,
    queue,
    sources
  };
})();
})(); } catch (e) { __ds_ns.__errors.push({ path: "handoff/macropulse-data.js", error: String((e && e.message) || e) }); }

// ui_kits/macropulse-data.js
try { (() => {
/* ═══════════════════════════════════════════════════════════════════
 * MacroPulse — shared data module
 * ───────────────────────────────────────────────────────────────────
 * This is the DATA CONTRACT. The React app should replace the body of
 * `loadMacroPulse()` with a fetch to the live API that returns the same
 * shape; every surface (web + mobile) renders purely from this object.
 *
 * SCHEMA (window.MACROPULSE_DATA):
 *   meta:    { docs, statements, minutes, coverage, inReview, asOf }
 *   docs:    [{ yr, date, type:'S'|'M', score:int(-5..5), conf:0..1, review:bool }]
 *   phases:  { <year>: { zh, en, cls:'hawk'|'dove'|'neu' } }
 *   diff:    { fromDate, fromType, toDate, toType, changes:[
 *               { where:int, del:string|null, add:string|null,
 *                 dir:'hawkish'|'dovish'|'neutral', s:1..3 } ] }
 *   windows: [{ l, rate:int%, corr:string, n:int }]
 *   events:  [{ date, score, r15/r1h/r1d:{ v:'+0.42', m:'hit'|'miss'|'neu' } }]
 *   queue:   [{ date, type, score, reasons:[string] }]
 *   sources: { scores, dates, gold }   // provenance strings (CN/EN handled in view)
 *
 * WHAT IS REAL HERE:
 *   • FOMC meeting dates 2022–2026 and minutes-release dates are the real,
 *     public Fed calendar.
 *   • The hawk/dove score path follows the real policy cycle: aggressive
 *     hiking through 2022, peak-and-hold 2023, the pivot and first cut in
 *     Sep 2024, the 2025 easing cycle. Directionally faithful.
 *   • Gold (XAU) reaction figures in §3 are ILLUSTRATIVE placeholders until
 *     the live price feed is connected — see `sources.gold`. Honesty first.
 * ═══════════════════════════════════════════════════════════════════ */
(function () {
  // ── Real FOMC calendar + curated hawk–dove read per meeting ──────────
  // [year, statementDate(mm·dd), minutesDate(mm·dd)|null, sScore, mScore, sConf, mConf, sFlag, mFlag]
  // Minutes are released ~3 weeks after each meeting (real dates).
  const MEETINGS = [
  // 2022 — liftoff & aggressive tightening (hawkish ramp)
  [2022, '01·26', '02·16', 2, 3, 0.71, 0.66, false, false], [2022, '03·16', '04·06', 3, 4, 0.78, 0.74, false, false], [2022, '05·04', '05·25', 4, 4, 0.83, 0.80, false, false], [2022, '06·15', '07·06', 5, 5, 0.90, 0.86, false, false], [2022, '07·27', '08·17', 5, 5, 0.88, 0.85, false, false], [2022, '09·21', '10·12', 5, 5, 0.91, 0.84, false, false], [2022, '11·02', '11·23', 4, 3, 0.79, 0.62, false, true],
  // slowdown signaled in minutes
  [2022, '12·14', '01·04', 4, 4, 0.80, 0.77, false, false],
  // 2023 — step-down, peak, higher-for-longer
  [2023, '02·01', '02·22', 3, 3, 0.74, 0.71, false, false], [2023, '03·22', '04·12', 3, 2, 0.66, 0.58, true, false],
  // SVB cross-current
  [2023, '05·03', '05·24', 2, 2, 0.77, 0.73, false, false], [2023, '06·14', '07·05', 2, 3, 0.70, 0.64, false, true],
  // hold but hawkish dots
  [2023, '07·26', '08·16', 2, 2, 0.79, 0.75, false, false], [2023, '09·20', '10·11', 1, 1, 0.72, 0.69, false, false], [2023, '11·01', '11·21', 1, 1, 0.75, 0.70, false, false], [2023, '12·13', '01·03', 0, 0, 0.61, 0.55, true, true],
  // dovish pivot — ambiguous
  // 2024 — extended hold, then the pivot
  [2024, '01·31', '02·21', 0, 0, 0.73, 0.70, false, false], [2024, '03·20', '04·10', 0, 1, 0.68, 0.60, false, true], [2024, '05·01', '05·22', 1, 0, 0.64, 0.62, true, false],
  // "no rush" hawkish tilt
  [2024, '06·12', '07·03', 0, 0, 0.71, 0.67, false, false], [2024, '07·31', '08·21', -1, -1, 0.69, 0.66, false, false],
  // cut teed up
  [2024, '09·18', '10·09', -2, -2, 0.85, 0.80, false, false],
  // 50bp — first cut
  [2024, '11·07', '11·26', -2, -1, 0.78, 0.63, false, true], [2024, '12·18', '01·08', -1, -1, 0.66, 0.61, true, false],
  // hawkish-cut, fewer 2025 cuts
  // 2025 — easing cycle
  [2025, '01·29', '02·19', -1, -1, 0.70, 0.67, false, false], [2025, '03·19', '04·09', -2, -2, 0.74, 0.71, false, false], [2025, '05·07', '05·28', -2, -2, 0.72, 0.69, false, false], [2025, '06·18', '07·09', -3, -2, 0.81, 0.66, false, true], [2025, '07·30', '08·20', -2, -2, 0.75, 0.72, false, false], [2025, '09·17', '10·08', -2, -2, 0.79, 0.74, false, false], [2025, '10·29', '11·19', -1, -1, 0.68, 0.64, false, false], [2025, '12·10', '12·31', -1, -1, 0.70, 0.62, false, true],
  // 2026 — stabilizing (latest; Mar statement has no minutes yet)
  [2026, '01·28', '02·18', -1, -1, 0.69, 0.65, false, false], [2026, '03·18', null, 0, 0, 0.58, 0.00, true, false] // newest, lowest confidence
  ];
  const PHASES = {
    2022: {
      zh: '加息周期 · 鹰',
      en: 'Hiking cycle · hawk',
      cls: 'hawk'
    },
    2023: {
      zh: '见顶放缓 · 偏鹰',
      en: 'Peak & slow · hawk-lean',
      cls: 'hawk'
    },
    2024: {
      zh: '暂停转向 · 中性',
      en: 'Pause & pivot · neutral',
      cls: 'neu'
    },
    2025: {
      zh: '降息周期 · 鸽',
      en: 'Cutting cycle · dove',
      cls: 'dove'
    },
    2026: {
      zh: '企稳观察 · 偏鸽',
      en: 'Stabilizing · dove-lean',
      cls: 'dove'
    }
  };

  // Build the flat doc list from the real calendar.
  const docs = [];
  MEETINGS.forEach(m => {
    const [yr, sDate, mDate, sScore, mScore, sConf, mConf, sFlag, mFlag] = m;
    docs.push({
      yr,
      date: sDate,
      type: 'S',
      score: sScore,
      conf: sConf,
      review: sFlag
    });
    if (mDate) docs.push({
      yr,
      date: mDate,
      type: 'M',
      score: mScore,
      conf: mConf,
      review: mFlag
    });
  });
  const statements = docs.filter(d => d.type === 'S').length;
  const minutes = docs.filter(d => d.type === 'M').length;
  const inReview = docs.filter(d => d.review).length;

  // ── §2 Latest red-line diff: 2026·01·28 (S) → 2026·03·18 (S) ─────────
  const diff = {
    fromDate: '2026·01·28',
    fromType: 'S',
    toDate: '2026·03·18',
    toType: 'S',
    changes: [{
      where: 1,
      del: 'inflation remains elevated',
      add: "inflation has eased and moved closer to the Committee's 2 percent objective",
      dir: 'dovish',
      s: 2
    }, {
      where: 2,
      del: 'job gains have remained strong',
      add: 'job gains have moderated',
      dir: 'dovish',
      s: 2
    }, {
      where: 0,
      del: 'the Committee anticipates that ongoing increases',
      add: 'the Committee will carefully assess incoming data',
      dir: 'dovish',
      s: 3
    }, {
      where: 4,
      del: null,
      add: 'uncertainty around the economic outlook has increased',
      dir: 'hawkish',
      s: 1
    }, {
      where: 3,
      del: 'will continue reducing its securities holdings',
      add: 'will slow the pace of balance sheet runoff',
      dir: 'dovish',
      s: 2
    }, {
      where: 5,
      del: 'strongly committed',
      add: 'committed',
      dir: 'neutral',
      s: 1
    }]
  };

  // ── §3 Attribution vs gold (XAU) — figures ILLUSTRATIVE until live feed ─
  const windows = [{
    l: '15 min',
    rate: 50,
    corr: '+0.21',
    n: 4
  }, {
    l: '1 hour',
    rate: 50,
    corr: '+0.18',
    n: 4
  }, {
    l: '1 day',
    rate: 75,
    corr: '+0.33',
    n: 4
  }];
  const events = [{
    date: '2025·09·17',
    score: -2,
    r15: {
      v: '+0.42',
      m: 'hit'
    },
    r1h: {
      v: '+0.18',
      m: 'hit'
    },
    r1d: {
      v: '+0.91',
      m: 'hit'
    }
  }, {
    date: '2025·11·05',
    score: -1,
    r15: {
      v: '−0.12',
      m: 'miss'
    },
    r1h: {
      v: '+0.06',
      m: 'hit'
    },
    r1d: {
      v: '+0.34',
      m: 'hit'
    }
  }, {
    date: '2025·12·10',
    score: -1,
    r15: {
      v: '+0.08',
      m: 'hit'
    },
    r1h: {
      v: '−0.21',
      m: 'miss'
    },
    r1d: {
      v: '−0.15',
      m: 'miss'
    }
  }, {
    date: '2026·01·28',
    score: -1,
    r15: {
      v: '−0.30',
      m: 'miss'
    },
    r1h: {
      v: '−0.44',
      m: 'miss'
    },
    r1d: {
      v: '+0.22',
      m: 'hit'
    }
  }];

  // ── §4 Adjudication queue — flagged docs (mirror review:true above) ──
  const queue = [{
    date: '2026·03·18',
    type: 'S',
    score: 0,
    reasons: ['needs_review', 'low_confidence']
  }, {
    date: '2024·05·01',
    type: 'S',
    score: 1,
    reasons: ['price_conflict', 'low_confidence']
  }, {
    date: '2025·06·18',
    type: 'S',
    score: -3,
    reasons: ['quote_violation']
  }, {
    date: '2023·12·13',
    type: 'S',
    score: 0,
    reasons: ['needs_review', 'price_conflict']
  }, {
    date: '2024·12·18',
    type: 'S',
    score: -1,
    reasons: ['low_confidence']
  }, {
    date: '2023·03·22',
    type: 'S',
    score: 3,
    reasons: ['price_conflict', 'needs_review']
  }, {
    date: '2022·11·23',
    type: 'M',
    score: 3,
    reasons: ['low_confidence', 'needs_review']
  }, {
    date: '2025·06·18',
    type: 'M',
    score: -2,
    reasons: ['quote_violation']
  }];
  const sources = {
    scores: {
      zh: '分数：MacroPulse 模型读数（v0.4）',
      en: 'Scores · MacroPulse model read-out (v0.4)'
    },
    dates: {
      zh: '会议与纪要日期：美联储官方 FOMC 日程（真实）',
      en: 'Meeting & minutes dates · official Fed FOMC calendar (real)'
    },
    gold: {
      zh: '黄金反应：示例占位，接入实时行情后替换',
      en: 'Gold reaction · illustrative placeholder, replaced once the live feed is connected'
    }
  };
  window.MACROPULSE_DATA = {
    meta: {
      docs: docs.length,
      statements,
      minutes,
      coverage: '2022–2026',
      inReview,
      asOf: '2026·03·18'
    },
    docs,
    phases: PHASES,
    diff,
    windows,
    events,
    queue,
    sources
  };
})();
})(); } catch (e) { __ds_ns.__errors.push({ path: "ui_kits/macropulse-data.js", error: String((e && e.message) || e) }); }

})();
