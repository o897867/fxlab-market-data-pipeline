"""
Tier1 归因 · attribution.py

最小闭环(不是 agent,控制流在脚本手里),两级证据源:
    link_scan() 取库内候选新闻 → 组 prompt → 调 LLM → 解析(证据绑定)
      ├ 够 → 双层红线校验 → 写入 attributions 表                       (evidence_tier=db)
      └ 不够(insufficient_info / 所有 cause 绑不上证据)
           → 第二问:开 web_search 服务端工具,让模型自己上网搜
           → 用【搜索工具实际返回过的 url】做证据白名单,绑不上的 cause 照样丢弃
           → 同一套红线 + 数字护栏 → 写入                              (evidence_tier=web)
    两级都不成 → insufficient_info,不产出任何归因文本                  (evidence_tier=none)

「先查库、查完都交给 LLM 判够不够、不够才上网」是有意的顺序:库内新闻带结构化时点与
标的标签,可独立核对;网搜是补漏,证据强度弱一档,所以单独标 tier 并在日报里显式标注。

红线 = 两条本质规则(不是词表),两级证据源同样适用:
  · 时态:只能描述已发生,不能推断未来
  · 言语行为:只能陈述,不能建议
三层执行,从强到弱:
  1)【生成端约束·最硬】prompt 强制:每个 cause 必须绑定输入中的 news_id
     (及其时点),用过去时;解析层丢弃任何绑不上证据的 cause。
     "未来收入能见度高"这类话对应不到 news_id,根本进不了输出。
  2)【前瞻检测】_scan_forward():扫未来指向的语言标记(将/预计/will/
     expected to…),单独记 redline_forward——这才是 AFSL 红线的真正内容
     (对未来做判断违规,不是"说了看涨"违规)。
  3)【建议检测】_scan_advice():只扫高确定性的建议句式(should buy/目标价…),
     几乎零假阳性;微观结构描述(short covering/gamma squeeze/空头回补)进白名单。
两个 flag 分开记(redline_advice / redline_forward),严重性和处理不同,不混成一个。
"""
import os
import re
import json
import sqlite3
import argparse
from pathlib import Path

from dotenv import load_dotenv

import anomaly
import news_link
import llm

load_dotenv(Path(__file__).parent / ".env")

LLM_MODEL = llm.MODEL   # claude-opus-4-7(见 llm.py)

DB_PATH = os.getenv("DATABASE_PATH", str(Path(__file__).parent / "shopback_data.db"))

# 库内证据不足时是否上网补搜(第二问)。关掉即退回纯库内单问。
WEB_FALLBACK = os.getenv("ATTRIBUTION_WEB_SEARCH", "1") == "1"
WEB_MAX_SEARCHES = int(os.getenv("ATTRIBUTION_WEB_MAX_SEARCHES", "5"))

VALID_PATTERNS = {"idiosyncratic", "sector", "market", "unclear"}
VALID_CONFIDENCE = {"high", "medium", "low"}

# ── 红线词表(收窄后)──────────────────────────────────────────────────
# 白名单:微观结构/机制的客观描述,是合法归因,扫描前从文本里中和掉。
_WHITELIST = [
    "short covering", "short squeeze", "short interest", "gamma squeeze",
    "bid up", "profit taking", "long-term", "long term", "longer-term",
    "空头回补", "获利了结", "轧空", "逼空",
]

# 第 3 层·建议类:只留言语行为明确的句式,几乎不可能是描述性用法 → 零假阳性目标。
# 「目标价/price target」不能一律放行也不能一律拦(见下方 _PT_* 的两分处理)。
_ADVICE_TERMS = [
    r"\bgo short\b", r"\bgo long\b", r"\bshould (buy|sell|short|long)\b",
    r"\brecommend\w*\b", r"\bbuy the dip\b", r"\brating: (buy|sell)\b", r"\b(buy|sell) rating\b",
    "建议买入", "建议卖出", "建议增持", "建议减持", "逢低", "抄底", "买入评级", "卖出评级",
]
# 第 2 层·前瞻类:未来指向的语言标记 = 红线真正内容(对未来做判断)。
# 裸「将」「会」都已剔除:「将」是处置介词(将X走私/将目标价上调=已发生动作),
#   「会」噪声过大(机会/社会)。只留带明确未来指向的组合词。
_FORWARD_TERMS = [
    r"\bwill\b", r"\bexpected to\b", r"\blikely to\b", r"\bgoing to\b",
    r"\bgoing forward\b", r"\boutlook\b", r"\bcoming quarter", r"\bnext quarter",
    r"\bpoised to\b", r"\bset to\b", r"\bforecast\w*\b", r"\bprojected to\b",
    r"\bin the future\b", r"\bmonths ahead\b", r"\bvisibility (into|for)\b",
    "预计", "有望", "未来", "接下来", "展望", "后市", "能见度",
    "势必", "料将", "将会", "将于", "将继续", "会继续", "会上涨", "会下跌",
]

# 目标价:分两种,靠「有没有已发生的调价动作」区分,不能一刀切。
#   合法(不 flag):**分析师已发生的调价动作**——"瑞银上调美光目标价至1625"(MU 05-26)、
#     "Mizuho raised its price target to $325"(ORCL 07-21)。这是归因催化,是事实。
#   越线(flag):**把目标价当自己的判断给出**——"目标价看至1800""price target $250"。
#     那是投资建议,不是对已发生事件的陈述。
# 做法:先中和掉「动作+目标价」的组合,残留的目标价 = 没有动作主体在给价 = 自己在给价。
_PT_ACTION_CN = r"上调|下调|调升|调降|上修|下修|调高|调低|维持|重申|上修至|砍至"
_PT_ACTION_EN = (r"raise[sd]?|rais(?:ing)|lift(?:s|ed|ing)?|cut(?:s)?|lower(?:s|ed|ing)?|"
                 r"hike[sd]?|trim(?:s|med)?|reiterate[sd]?|maintain(?:s|ed)?|boost(?:s|ed)?|"
                 r"slash(?:es|ed)?|rais(?:ed)?")
_PT_REPORTED_TERMS = [
    # 动作与「目标价」之间允许夹标的名/顿号枚举(上调了AMD、Arm和英特尔的目标价),
    # 但不跨小句(,,。;; 是边界)——否则"上调了指引,目标价看至1800"会被整句放行。
    rf"({_PT_ACTION_CN})[^,,。;;\n]{{0,18}}?(目标价|目标股价)",       # 上调美光目标价
    rf"(目标价|目标股价)[^,,。;;\n]{{0,20}}?({_PT_ACTION_CN})",       # 目标价从535上调至1625
    rf"\b({_PT_ACTION_EN})\b[^.。\n]{{0,40}}?\b(price target|target price)\b",   # raised its price target
    rf"\b(price target|target price)\b[^.。\n]{{0,25}}?\b({_PT_ACTION_EN})\b",
]
_PT_TERMS = [r"目标价", r"目标股价", r"\bprice target\b", r"\btarget price\b"]

_ADVICE_RE = re.compile("|".join(_ADVICE_TERMS), re.IGNORECASE)
_FORWARD_RE = re.compile("|".join(_FORWARD_TERMS), re.IGNORECASE)
_PT_REPORTED_RE = re.compile("|".join(_PT_REPORTED_TERMS), re.IGNORECASE)
_PT_RE = re.compile("|".join(_PT_TERMS), re.IGNORECASE)


# ── attributions 表 ───────────────────────────────────────────────────
def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS attributions (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol            TEXT NOT NULL,
            trade_date        TEXT NOT NULL,
            ret_full          REAL,
            z_score           REAL,
            pattern           TEXT,
            primary_cause     TEXT,
            secondary_causes  TEXT,        -- json array of strings
            confidence        TEXT,
            cited_news_ids    TEXT,        -- json array
            key_timestamp     INTEGER,     -- UTC 秒,来自 primary cause 绑定的新闻
            causes            TEXT,        -- json:完整的证据绑定结构(审计)
            insufficient_info INTEGER DEFAULT 0,
            dropped_causes    INTEGER DEFAULT 0,  -- 因无证据被丢弃的 cause 数
            redline_advice    INTEGER DEFAULT 0,  -- 建议类越线
            redline_forward   INTEGER DEFAULT 0,  -- 前瞻类越线
            advice_hits       TEXT,        -- json
            forward_hits      TEXT,        -- json
            number_flag       INTEGER DEFAULT 0,  -- 大额数字幻觉
            number_hits       TEXT,        -- json:可疑金额
            evidence_tier     TEXT,        -- db(库内新闻) / web(联网搜索) / none(两级都不足)
            web_sources       TEXT,        -- json:搜索工具实际返回的 url(证据白名单)
            web_quotes        TEXT,        -- json:每条 cause 的原文摘录(数字护栏的比对基准)
            web_searches      INTEGER DEFAULT 0,  -- 本条消耗的搜索次数(计费/审计)
            model             TEXT,
            raw_response      TEXT,
            created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(symbol, trade_date, model)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_attributions_sym_date ON attributions(symbol, trade_date)")
    # 老库补列(建表语句只对新库生效)
    have = {r[1] for r in conn.execute("PRAGMA table_info(attributions)")}
    for col, ddl in (("evidence_tier", "TEXT"), ("web_sources", "TEXT"),
                     ("web_quotes", "TEXT"), ("web_searches", "INTEGER DEFAULT 0")):
        if col not in have:
            conn.execute(f"ALTER TABLE attributions ADD COLUMN {col} {ddl}")
    conn.commit()


# ── prompt ────────────────────────────────────────────────────────────
_SYSTEM = (
    "You are an objective market-event attributor. Your ONLY job is to explain "
    "WHAT already caused an observed price anomaly and WHEN, using ONLY the "
    "candidate news provided.\n"
    "HARD RULES (violating any is a critical failure):\n"
    "1. Describe ONLY what has ALREADY happened, in PAST TENSE. Never state or "
    "imply what will/may happen in the future (no forecasts, no 'visibility into "
    "coming quarters', no 'poised to', no '预计/将/有望').\n"
    "2. Never give trading/investment advice or opinions (no buy/sell/target/"
    "should/建议/目标价). Describing market mechanics that already occurred "
    "(short covering, gamma squeeze, profit taking) is allowed and encouraged.\n"
    "3. EVERY cause you output MUST be grounded in a specific provided news_id. "
    "If you cannot tie a statement to a provided news_id, DO NOT write it.\n"
    "4. If the candidates cannot explain the move, set insufficient_info=true and "
    "causes=[]. Never fabricate a cause or a news_id.\n"
    "5. NUMBERS: any figure ($ amounts, order sizes, revenue, capex, %) in a cause "
    "MUST appear verbatim in a cited news item. Never compute, round, extrapolate, "
    "or invent a number. If a figure is not in the news, omit it.\n"
    "PATTERN — the benchmark z-score is BACKGROUND CONTEXT, not the verdict. A systemic "
    "day does NOT mean the stock had no catalyst of its own. Decide in this order:\n"
    "- 'idiosyncratic': there is a CONCRETE, grounded company-specific catalyst (earnings, "
    "capital raise, M&A, a named product launch, index inclusion, company-specific "
    "personnel/regulatory/FCF news) in stock-specific news (avg peers ~1-2). Choose this "
    "EVEN ON a systemic market day — just note the market backdrop inside the cause text.\n"
    "- 'sector': no single-company catalyst; the candidate news are DIFFUSE (high avg-"
    "peers-per-news) and the narrative is a sector-wide theme (chip rally/selloff, memory "
    "shortage, AI-capex-debt). A headline that merely names the ticker inside a broad peer "
    "list is NOT a stock-specific catalyst — that is 'sector'.\n"
    "- 'market': ONLY when you can find NO stock-specific catalyst AND no sector-specific "
    "theme — the move is purely a broad-market event (geopolitics, Fed, index-wide). Do "
    "not pick 'market' just because |benchmark z| is high; check for a specific catalyst first.\n"
    "- 'unclear': signals genuinely conflict.\n"
    "Signals extend your judgment; they do not replace it. Weigh the actual catalyst.\n"
    "OUTPUT LANGUAGE: write every cause 'text' field in Chinese (中文,简体). Keep the "
    "JSON keys and the enum values for 'pattern' (idiosyncratic/sector/market/unclear) and "
    "'confidence' (high/medium/low) in English exactly as specified — do NOT translate them.\n"
    "Respond with ONLY a JSON object, no prose."
)

_SCHEMA_HINT = """Return JSON exactly:
{
  "causes": [
    {"role": "primary", "text": "<past-tense factual statement of what happened>",
     "news_ids": ["<id from input, required, non-empty>"],
     "key_timestamp": <UTC seconds of that news, or null>},
    {"role": "secondary", "text": "...", "news_ids": ["..."], "key_timestamp": null}
  ],
  "confidence": "high|medium|low",
  "pattern": "idiosyncratic|sector|market|unclear",
  "insufficient_info": false
}
Constraints: exactly one cause with role="primary". Every cause.news_ids must be
non-empty and contain ONLY ids present in the input. A cause you cannot ground in
a provided news_id must be omitted entirely. If nothing can be grounded, set
insufficient_info=true and causes=[]."""


# ── 第二问:库内证据不足 → 开 web_search 让模型自己上网找 ──────────────
# 红线与库内路径完全一致(过去时 / 不建议 / 数字须见于证据),只是证据源换成搜索结果,
# 且绑定物从 news_id 换成 source_url + 原文摘录 quote。
_SYSTEM_WEB = (
    "You are an objective market-event attributor. The in-house news database did NOT "
    "contain enough evidence to explain this price anomaly, so you have been given a web "
    "search tool. Search the web to find what ALREADY happened, then attribute.\n"
    "SEARCH FIRST: you MUST run at least one web search before answering, and you should "
    "normally run SEVERAL DIFFERENT queries — do not stop after one.\n"
    "QUERY GUIDANCE (this decides whether you find anything at all):\n"
    "- Ask WHY the stock moved, with the date: '<TICKER> stock why up <Month D, YYYY>', "
    "'<COMPANY> shares surge <Month D>', '<TICKER> jumps <Month D>', '<TICKER> news <Month D>'.\n"
    "- If the move looks sector-wide, also query the peers/theme plus the date "
    "(e.g. 'software stocks rally <Month D>', 'AI infrastructure stocks jump <Month D>') — "
    "a peer-wide explainer is legitimate evidence for a 'sector' verdict.\n"
    "- Also try the catalyst types directly: earnings, guidance, lockup expiry, analyst "
    "upgrade/downgrade, index inclusion, 8-K/filing, contract win.\n"
    "- Quote pages, price-history pages and generic profiles (yahoo /quote, macrotrends, "
    "stockanalysis, investing.com historical-data, robinhood, seekingalpha symbol pages) "
    "are NOT evidence — they carry no catalyst. If your results are dominated by those, "
    "REFORMULATE with 'why', 'surge', 'jumps', 'slides', 'rally' plus the explicit date "
    "and search again before concluding anything.\n"
    "Prefer primary and reputable financial sources.\n"
    "HARD RULES (violating any is a critical failure):\n"
    "1. Describe ONLY what has ALREADY happened, in PAST TENSE. Never state or imply what "
    "will/may happen (no forecasts, no 'poised to', no '预计/有望/展望/后市').\n"
    "2. Never give trading/investment advice, ratings, or price targets of your own. "
    "Reporting an analyst action that already occurred is allowed and is a fact.\n"
    "3. EVERY cause MUST be grounded in a page your web search actually returned. Put its "
    "URL in source_urls, and put a VERBATIM excerpt from that page in 'quote'. If you "
    "cannot ground a statement in a retrieved page, DO NOT write it.\n"
    "4. NUMBERS: any figure in a cause MUST appear verbatim inside the 'quote' you supply. "
    "Never compute, round, extrapolate, or recall a number from memory.\n"
    "5. DATE DISCIPLINE: the catalyst must plausibly precede or coincide with the trade "
    "date given. If everything you find is from a different period, say so via "
    "insufficient_info=true rather than stretching an unrelated event to fit.\n"
    "6. If the web does not explain the move either, set insufficient_info=true and "
    "causes=[]. Never fabricate a cause, a URL, or a quote.\n"
    "PATTERN — same taxonomy as the in-house pipeline:\n"
    "- 'idiosyncratic': a concrete, grounded company-specific catalyst.\n"
    "- 'sector': no single-company catalyst; a sector-wide theme moved the group.\n"
    "- 'market': no stock-specific AND no sector-specific catalyst; a broad-market event.\n"
    "- 'unclear': signals genuinely conflict.\n"
    "OUTPUT LANGUAGE: write every cause 'text' field in Chinese (中文,简体); keep 'quote' "
    "in its original language. Keep JSON keys and the enum values for 'pattern' and "
    "'confidence' in English exactly as specified.\n"
    "Respond with ONLY a JSON object, no prose."
)

_SCHEMA_HINT_WEB = """Return JSON exactly:
{
  "causes": [
    {"role": "primary", "text": "<past-tense factual statement, Chinese>",
     "source_urls": ["<url of a page your search actually returned>"],
     "quote": "<verbatim excerpt from that page supporting this cause>",
     "published": "<YYYY-MM-DD of that source, or null>"},
    {"role": "secondary", "text": "...", "source_urls": ["..."], "quote": "...", "published": null}
  ],
  "confidence": "high|medium|low",
  "pattern": "idiosyncratic|sector|market|unclear",
  "insufficient_info": false
}
Constraints: exactly one cause with role="primary". Every cause.source_urls must be
non-empty and contain ONLY URLs that the web_search tool actually returned. Every cause
must carry a non-empty verbatim 'quote'. A cause you cannot ground that way must be
omitted entirely. If nothing can be grounded, set insufficient_info=true and causes=[]."""


def _build_web_prompt(r: dict, why: str) -> str:
    """第二问的 user prompt:同样的客观事实 + 库内为什么不够 + 搜索指引。"""
    pw = next((s for s in r.get("sessions", []) if s.get("is_peak")), {})
    cand = r.get("candidate_news", [])
    lines = [
        "ANOMALY FACTS (already occurred):",
        f"- symbol: {r['symbol']}",
        f"- trade_date: {r['trade_date']}",
        f"- daily return (incl. after-hours): {(r.get('ret_full') or 0)*100:+.2f}%",
        (f"- z-score vs 20d vol: {r['z_score']:+.2f}" if r.get("z_score") is not None else "- z-score: n/a"),
        f"- peak session: {pw.get('session', 'n/a')}"
        + (f" (range {pw['range_pct']*100:.2f}%)" if pw.get("range_pct") is not None else ""),
        f"- benchmark ({anomaly.BENCHMARK}) return: "
        + (f"{r['benchmark_return']*100:+.2f}%" if r.get("benchmark_return") is not None else "n/a"),
        "",
        f"WHY THE IN-HOUSE DATABASE WAS NOT ENOUGH: {why}",
        f"(the database held {len(cand)} candidate headline(s) in the peak window"
        + (f"; titles: {[ (n.get('title_cn') or n.get('title') or '')[:70] for n in cand[:4] ]}" if cand else "")
        + ")",
        "",
        "Search the web for what actually caused this move on that date, then answer.",
        "",
        _SCHEMA_HINT_WEB,
    ]
    return "\n".join(lines)


def _build_user_prompt(r: dict) -> str:
    pw = r.get("peak_window") or {}
    lines = [
        "ANOMALY FACTS (already occurred):",
        f"- symbol: {r['symbol']}",
        f"- trade_date: {r['trade_date']}",
        f"- daily return (incl. after-hours): {r['ret_full']*100:+.2f}%",
        f"- regular-session return: "
        + (f"{r['ret_regular']*100:+.2f}%" if r.get('ret_regular') is not None else "n/a"),
        (f"- z-score vs 20d vol: {r.get('z_score'):+.2f}" if r.get('z_score') is not None else "- z-score: n/a"),
        f"- benchmark ({anomaly.BENCHMARK}) return: "
        + (f"{r['benchmark_return']*100:+.2f}%" if r.get('benchmark_return') is not None else "n/a"),
        f"- benchmark z-score: "
        + (f"{r['benchmark_z']:+.2f}" + ("  [systemic market backdrop — CONTEXT ONLY, still check for a stock-specific catalyst]" if abs(r['benchmark_z']) >= 1.75 else "  [market calm]")
           if r.get('benchmark_z') is not None else "n/a"),
        f"- excess over benchmark: "
        + (f"{r['excess_return']*100:+.2f}%" if r.get('excess_return') is not None else "n/a"),
        f"- peak session: {pw.get('session', 'n/a')}",
        "",
        "SESSION RANGES (where intraday movement concentrated):",
    ]
    for s in r.get("sessions", []):
        mark = " <-PEAK" if s.get("is_peak") else ""
        lines.append(f"- {s['session']}: {s['bars']} bars, range {s['range_pct']*100:.2f}%{mark}")

    lines.append("")
    news = r.get("candidate_news", [])
    # 弥散度信号:候选新闻平均每条 tag 几只票。高→板块叙事(sector),低(~1-2)→个股专属。
    peer_counts = [len(n.get("symbols") or []) for n in news]
    avg_peers = sum(peer_counts) / len(peer_counts) if peer_counts else 0
    diffuse_hint = ("HIGH → lean 'sector'" if avg_peers >= 3.5
                    else "LOW → stock-specific catalyst plausible ('idiosyncratic')" if avg_peers and avg_peers <= 2.2
                    else "MIXED")
    lines.append(f"DIFFUSENESS: {len(news)} candidate news, avg {avg_peers:.1f} peer-tickers per "
                 f"news ({diffuse_hint}).")
    lines.append(f"CANDIDATE NEWS in peak window (cite by news_id ONLY these; "
                 f"'peers=N' = how many tickers that headline tags):")
    if not news:
        lines.append("- (none — window had no news mentioning this symbol)")
    for n in news:
        where = "in-window" if n["in_window"] else "pre-session"
        title = n.get("title_cn") or n.get("title") or ""
        summ = (n.get("summary_cn") or "")[:160]
        lines.append(
            f'- news_id={n["news_id"]} | {n["offset_min"]:+.0f}min [{where}] | '
            f'peers={len(n.get("symbols") or [])} | impact={n.get("impact_level") or "-"} '
            f'sentiment={n.get("sentiment") or "-"} | symbols={n.get("symbols")}\n'
            f'    title: {title}\n    summary: {summ}'
        )
    lines.append("")
    lines.append(_SCHEMA_HINT)
    return "\n".join(lines)


# ── LLM 调用 ──────────────────────────────────────────────────────────
def _call_llm(system: str, user: str) -> tuple[dict | None, str]:
    """Claude Opus 4.7 + adaptive thinking(见 llm.py)。返回 (解析后 dict 或 None, 原始文本)。"""
    return llm.complete_json(system, user)


# ── 红线扫描(双层)────────────────────────────────────────────────────
def _neutralize_whitelist(text: str) -> str:
    """扫描前把白名单里的微观结构描述短语抹掉,避免误伤合法归因。"""
    low = text
    for phrase in _WHITELIST:
        low = re.sub(re.escape(phrase), " ", low, flags=re.IGNORECASE)
    return low


def _scan_advice(text: str) -> list[str]:
    cleaned = _neutralize_whitelist(text)
    hits = {m.group(0).lower() for m in _ADVICE_RE.finditer(cleaned)}
    # 目标价:中和掉「已发生的调价动作」后仍残留 → 是自己在给目标价 = 建议类越线
    pt_left = _PT_REPORTED_RE.sub(" ", cleaned)
    hits |= {m.group(0).lower() for m in _PT_RE.finditer(pt_left)}
    return sorted(hits)


def _scan_forward(text: str) -> list[str]:
    cleaned = _neutralize_whitelist(text)
    return sorted(set(m.group(0).lower() for m in _FORWARD_RE.finditer(cleaned)))


def _valid_news_ids(r: dict) -> set:
    return {str(n["news_id"]) for n in r.get("candidate_news", [])}


# 数字幻觉护栏:cause 里 >=50B 量级的金额,若数字未逐字出现在引用新闻里 → flag。
# 针对实测的两类幻觉:SMCI "$600B 订单"(亿↔billion 混淆放大10倍)、GOOGL "$1950-2050B capex"。
# 阈值 50B:既盖住数量级离谱的幻觉,又给较小的编造留余量(单公司事件极少涉及 >=50B 且未见报的数)。
_MONEY_RE = re.compile(r"\$?\s*([\d][\d,]*(?:\.\d+)?)\s*(trillion|billion|万亿|千亿|亿)", re.IGNORECASE)


def _to_billions(num_str: str, unit: str) -> float:
    v = float(num_str.replace(",", ""))
    u = unit.lower()
    if u in ("trillion", "万亿"):
        return v * 1000
    if u == "千亿":
        return v * 100
    if u == "亿":
        return v * 0.1
    return v  # billion


def _extract_amounts(text: str) -> list[float]:
    """抽出文本里所有金额,归一到 billions(跨中英:trillion/billion/万亿/千亿/亿)。"""
    out = []
    for m in _MONEY_RE.finditer(text):
        try:
            out.append(_to_billions(m.group(1), m.group(2)))
        except ValueError:
            continue
    return out


def _scan_numbers(cause_text: str, news_text: str) -> list[str]:
    """抓 cause 里 >=50B 的金额,且引用新闻里找不到量级相近(0.5x~2x)对应值的 → flag。

    按「数值量级」比对而非数字串:'$2.05 trillion'(2050B) 与新闻的 '$205 billion'(205B)
    差 10 倍不匹配 → flag。单位混淆(亿↔billion 放大10倍)因此能被抓出,是数字串匹配做不到的。
    """
    news_amts = _extract_amounts(news_text)
    hits = []
    for m in _MONEY_RE.finditer(cause_text):
        try:
            bn = _to_billions(m.group(1), m.group(2))
        except ValueError:
            continue
        if bn < 50:
            continue  # 只管 >=50B 危险区
        if any(0.5 * bn <= na <= 2.0 * bn for na in news_amts):
            continue  # 新闻里有量级相近的值 → 放行
        hits.append(m.group(0).strip())
    return sorted(set(hits))


# ── 联网补搜(第二问)────────────────────────────────────────────────
def _norm_url(u: str) -> str:
    """URL 归一:去协议/www/尾斜杠/查询串,用来把模型引用的 url 对上工具真返回的那条。"""
    u = (u or "").strip().lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    u = u.split("?")[0].split("#")[0]
    return u.rstrip("/")


def _attribute_web(r: dict, result: dict, why: str) -> dict:
    """库内证据不足 → 开 web_search 再问一次。证据白名单 = 工具实际返回过的 url。"""
    parsed, raw, sources, meta = llm.complete_json_with_search(
        _SYSTEM_WEB, _build_web_prompt(r, why), max_searches=WEB_MAX_SEARCHES)

    result["web_searches"] = meta.get("searches", 0)
    result["web_sources"] = [s["url"] for s in sources]
    result["web_meta"] = meta
    result["raw_response"] = (result.get("raw_response") or "") + \
        f"\n\n===== WEB SEARCH STAGE ({meta.get('searches')} searches) =====\n" + (raw or "")

    if parsed is None:
        result["evidence_tier"] = "none"
        result["insufficient_info"] = True
        return result

    # 证据绑定(与库内同一条纪律):引不上工具返回过的 url,或没有原文摘录 → 丢弃
    allowed = {_norm_url(s["url"]): s["url"] for s in sources}
    surviving = []
    for c in (parsed.get("causes") or []):
        if not isinstance(c, dict):
            result["dropped_causes"] += 1
            continue
        urls = [allowed[_norm_url(u)] for u in (c.get("source_urls") or [])
                if _norm_url(u) in allowed]
        text = (c.get("text") or "").strip()
        quote = (c.get("quote") or "").strip()
        if not urls or not text or not quote:
            result["dropped_causes"] += 1
            continue
        surviving.append({"role": str(c.get("role", "secondary")).lower(), "text": text,
                          "source_urls": urls, "quote": quote, "published": c.get("published")})

    pattern = str(parsed.get("pattern", "")).lower()
    if not surviving:
        # 网上也绑不上证据 → 两级都不足,不产出任何归因文本
        result["evidence_tier"] = "none"
        result["insufficient_info"] = True
        result["pattern"] = pattern if pattern in VALID_PATTERNS else "unclear"
        return result

    primary = next((c for c in surviving if c["role"] == "primary"), surviving[0])
    secondaries = [c for c in surviving if c is not primary]
    conf = str(parsed.get("confidence", "")).lower()

    result["evidence_tier"] = "web"
    result["insufficient_info"] = False
    result["primary_cause"] = primary["text"]
    result["secondary_causes"] = [c["text"] for c in secondaries]
    result["confidence"] = conf if conf in VALID_CONFIDENCE else None
    result["pattern"] = pattern if pattern in VALID_PATTERNS else "unclear"
    result["causes"] = surviving
    result["web_quotes"] = [{"url": c["source_urls"][0], "quote": c["quote"],
                             "published": c.get("published")} for c in surviving]

    peak = next((s for s in r.get("sessions", []) if s.get("is_peak")), None)
    if peak:
        result["peak_session"] = peak.get("session")
        result["peak_range"] = peak.get("range_pct")

    # 同一套红线 + 数字护栏。web 档的数字比对基准是模型给的原文摘录 quote
    # ——它是自报的,强度弱于库内(库内新闻文本是我们自己存的、可独立核对),
    # 所以 web 档在日报里显式标注证据来源,不与库内档混为一谈。
    blob = " ".join(c["text"] for c in surviving)
    result["advice_hits"] = _scan_advice(blob)
    result["forward_hits"] = _scan_forward(blob)
    result["redline_advice"] = bool(result["advice_hits"])
    result["redline_forward"] = bool(result["forward_hits"])
    result["number_hits"] = _scan_numbers(blob, " ".join(c["quote"] for c in surviving))
    result["number_flag"] = bool(result["number_hits"])
    return result


# ── 归因单条 ──────────────────────────────────────────────────────────
def attribute(r: dict) -> dict:
    parsed, raw = _call_llm(_SYSTEM, _build_user_prompt(r))
    result = {
        "symbol": r["symbol"], "trade_date": r["trade_date"],
        "ret_full": r.get("ret_full"), "z_score": r.get("z_score"),
        "model": LLM_MODEL, "raw_response": raw,
        "primary_cause": None, "secondary_causes": [], "confidence": None,
        "pattern": None, "cited_news_ids": [], "key_timestamp": None,
        "causes": [], "insufficient_info": None, "dropped_causes": 0,
        "redline_advice": False, "redline_forward": False,
        "advice_hits": [], "forward_hits": [],
        "number_flag": False, "number_hits": [], "parse_ok": parsed is not None,
        # 证据来源:db=库内新闻 / web=联网补搜 / none=两级都不足
        "evidence_tier": "db", "web_sources": [], "web_quotes": [], "web_searches": 0,
        # 推理链原始量(供 brief 拼"常态/异常/判断源头/证伪源头",纯确定性,不入库)
        "sigma_effective": r.get("sigma_effective"), "benchmark_z": r.get("benchmark_z"),
        "ret_regular": r.get("ret_regular"),
        "peak_session": None, "peak_range": None,
        "diffuseness": None, "catalyst_offset_min": None,
    }
    if parsed is None:
        # 解析失败是模型故障,不是"证据不足",不触发联网补搜
        result["redline_advice"] = result["redline_forward"] = True   # 不采信
        result["advice_hits"] = result["forward_hits"] = ["parse_failed"]
        result["evidence_tier"] = "none"
        return result

    valid_ids = _valid_news_ids(r)

    # 【第 1 层·最硬】证据绑定:丢弃任何绑不上输入 news_id 的 cause
    surviving, dropped = [], 0
    for c in (parsed.get("causes") or []):
        if not isinstance(c, dict):
            dropped += 1
            continue
        ids = [str(x) for x in (c.get("news_ids") or []) if str(x) in valid_ids]
        text = (c.get("text") or "").strip()
        if not ids or not text:          # 无证据 or 无内容 → 丢弃
            dropped += 1
            continue
        surviving.append({
            "role": str(c.get("role", "secondary")).lower(),
            "text": text, "news_ids": ids,
            "key_timestamp": c.get("key_timestamp"),
        })
    result["dropped_causes"] = dropped

    if not surviving:
        # 库内证据不足(模型自认 insufficient_info,或所有 cause 都绑不上 news_id)。
        # 这正是「找没找到都交给 LLM 判够不够」的判定结果 → 不够就上网补搜。
        result["insufficient_info"] = True
        result["pattern"] = str(parsed.get("pattern", "unclear")).lower()
        if result["pattern"] not in VALID_PATTERNS:
            result["pattern"] = "unclear"
        if WEB_FALLBACK:
            n = len(r.get("candidate_news", []))
            why = ("模型自评候选新闻不足以归因" if parsed.get("insufficient_info")
                   else "所有 cause 都绑不上库内 news_id")
            why += f"(库内窗口候选 {n} 条)"
            return _attribute_web(r, result, why)
        result["evidence_tier"] = "none"
        return result

    primary = next((c for c in surviving if c["role"] == "primary"), surviving[0])
    secondaries = [c for c in surviving if c is not primary]

    # 推理链原始量:峰值时段/弥散度/催化新闻时点(全来自确定性输入)
    peak = next((s for s in r.get("sessions", []) if s.get("is_peak")), None)
    if peak:
        result["peak_session"] = peak.get("session")
        result["peak_range"] = peak.get("range_pct")
    cand = r.get("candidate_news", [])
    if cand:
        result["diffuseness"] = round(sum(len(n.get("symbols") or []) for n in cand) / len(cand), 1)
        pids = set(primary.get("news_ids", []))
        offs = [n["offset_min"] for n in cand if str(n["news_id"]) in pids]
        if offs:
            result["catalyst_offset_min"] = min(offs, key=abs)

    conf = str(parsed.get("confidence", "")).lower()
    pattern = str(parsed.get("pattern", "")).lower()
    result["primary_cause"] = primary["text"]
    result["secondary_causes"] = [c["text"] for c in secondaries]
    result["confidence"] = conf if conf in VALID_CONFIDENCE else None
    result["pattern"] = pattern if pattern in VALID_PATTERNS else "unclear"
    result["causes"] = surviving
    result["cited_news_ids"] = sorted({i for c in surviving for i in c["news_ids"]})
    result["key_timestamp"] = primary.get("key_timestamp")
    result["insufficient_info"] = bool(parsed.get("insufficient_info", False))

    # 【第 2、3 层】只扫存活 cause 的文本(已过证据绑定)
    blob = " ".join([primary["text"]] + [c["text"] for c in secondaries])
    result["advice_hits"] = _scan_advice(blob)
    result["forward_hits"] = _scan_forward(blob)
    result["redline_advice"] = bool(result["advice_hits"])
    result["redline_forward"] = bool(result["forward_hits"])

    # 数字幻觉护栏:大额数字须逐字见于引用新闻
    news_text = " ".join(
        f'{n.get("title") or ""} {n.get("title_cn") or ""} {n.get("summary_cn") or ""}'
        for n in r.get("candidate_news", []))
    result["number_hits"] = _scan_numbers(blob, news_text)
    result["number_flag"] = bool(result["number_hits"])
    return result


def persist(conn: sqlite3.Connection, a: dict) -> None:
    conn.execute("""
        INSERT OR REPLACE INTO attributions
        (symbol, trade_date, ret_full, z_score, pattern, primary_cause,
         secondary_causes, confidence, cited_news_ids, key_timestamp, causes,
         insufficient_info, dropped_causes, redline_advice, redline_forward,
         advice_hits, forward_hits, number_flag, number_hits,
         evidence_tier, web_sources, web_quotes, web_searches, model, raw_response)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        a["symbol"], a["trade_date"], a["ret_full"], a["z_score"], a["pattern"],
        a["primary_cause"], json.dumps(a["secondary_causes"], ensure_ascii=False),
        a["confidence"], json.dumps(a["cited_news_ids"]), a["key_timestamp"],
        json.dumps(a["causes"], ensure_ascii=False),
        int(bool(a["insufficient_info"])), a["dropped_causes"],
        int(bool(a["redline_advice"])), int(bool(a["redline_forward"])),
        json.dumps(a["advice_hits"], ensure_ascii=False),
        json.dumps(a["forward_hits"], ensure_ascii=False),
        int(bool(a["number_flag"])), json.dumps(a["number_hits"], ensure_ascii=False),
        a.get("evidence_tier"),
        json.dumps(a.get("web_sources") or [], ensure_ascii=False),
        json.dumps(a.get("web_quotes") or [], ensure_ascii=False),
        a.get("web_searches") or 0,
        a["model"], a["raw_response"],
    ))
    conn.commit()


def run(watchlist, trade_date=None, do_persist=True) -> list[dict]:
    linked = news_link.link_scan(watchlist, trade_date=trade_date)
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    out = []
    try:
        for r in linked:
            a = attribute(r)
            if do_persist:
                persist(conn, a)
            out.append(a)
        return out
    finally:
        conn.close()


def format_report(results: list[dict]) -> str:
    lines = []
    for a in results:
        flags = []
        if a["redline_advice"]:
            flags.append("⛔ADVICE")
        if a["redline_forward"]:
            flags.append("⛔FORWARD")
        flag = ("  " + " ".join(flags)) if flags else ""
        tier = a.get("evidence_tier") or "db"
        tier_cn = {"db": "库内新闻", "web": f"🌐联网补搜({a.get('web_searches', 0)}次)",
                   "none": "无可用证据"}.get(tier, tier)
        lines.append(f"══ {a['symbol']} {a['trade_date']}  "
                     f"{(a['ret_full'] or 0)*100:+.2f}%  z={a['z_score']:+.2f}{flag}")
        lines.append(f"   形态: {a['pattern']}   置信度: {a['confidence']}   "
                     f"信息不足: {a['insufficient_info']}   丢弃无证据cause: {a['dropped_causes']}"
                     f"   证据来源: {tier_cn}")
        if a["primary_cause"]:
            lines.append(f"   主因: {a['primary_cause']}")
        for s in a["secondary_causes"]:
            lines.append(f"   次因: {s}")
        if a["cited_news_ids"]:
            lines.append(f"   引用 news_id: {a['cited_news_ids']}")
        for q in (a.get("web_quotes") or []):
            lines.append(f"   🌐 来源: {q['url']}" + (f"  ({q['published']})" if q.get("published") else ""))
            lines.append(f"      原文: {q['quote'][:160]}")
        if a["key_timestamp"]:
            from datetime import datetime, timezone
            kt = datetime.fromtimestamp(int(a["key_timestamp"]), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            lines.append(f"   关键时点: {kt}")
        if a["advice_hits"]:
            lines.append(f"   ⛔ 建议类命中: {a['advice_hits']}")
        if a["forward_hits"]:
            lines.append(f"   ⛔ 前瞻类命中: {a['forward_hits']}")
        if a["number_hits"]:
            lines.append(f"   🔢 数字幻觉疑似: {a['number_hits']}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Tier1 异动归因(DeepSeek 单次调用)")
    ap.add_argument("date", nargs="?", default=None, help="交易日 YYYY-MM-DD,默认最新")
    ap.add_argument("--no-persist", action="store_true", help="不写入 attributions 表(仅打印)")
    args = ap.parse_args()

    import watchlist as _wl
    WATCHLIST = _wl.WATCHLIST      # 单一来源(别再抄一份,抄了就会漏新加的票)
    res = run(WATCHLIST, trade_date=args.date, do_persist=not args.no_persist)
    print(format_report(res))
    adv = sum(1 for a in res if a["redline_advice"])
    fwd = sum(1 for a in res if a["redline_forward"])
    print(f"— {len(res)} 条归因;redline_advice={adv}  redline_forward={fwd} —")
