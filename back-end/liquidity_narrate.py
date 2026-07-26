"""
流动性 DeepSeek 润色层 · liquidity_narrate.py

职责单一:把 liquidity_interpret 算好的**结论 dict** 组织成通顺中文。数字、判定全部来自输入,
DeepSeek 只做语言组织。复用新闻摘要那套 DeepSeek 客户端(OpenAI 兼容协议)。

硬约束(prompt 焊死 + 输出检测,越线丢弃回退确定性模板):
  ① 不许自己加数字——所有数字必须来自输入 dict(输出检测:出现输入里没有的数字→flag)
  ② 不许预测、不给操作建议
  ③ 不许关联任何资产价格方向——只描述流动性本身。检测:出现(股票/黄金/比特币/风险资产/
     纳指/美股…)+ 涨跌方向词的组合即 flag 回退模板
  ④ 抽水须区分性质:TGA 回补是财政季节性操作,非货币政策转向,解读要带出这层

任一越线 → 丢弃 LLM 输出,回退到本模块的确定性模板(模板本身零 LLM、数字直取 dict、绝不越线)。
"""
from __future__ import annotations

import os
import re
import json

import requests
from dotenv import load_dotenv

load_dotenv()

LLM_BASE = os.getenv("NEWS_LLM_BASE_URL", "https://api.deepseek.com/v1")
LLM_MODEL = os.getenv("NEWS_LLM_MODEL", "deepseek-v4-flash")
LLM_KEY = os.getenv(os.getenv("NEWS_LLM_KEY_ENV", "DEEPSEEK_API_KEY"), "")
LLM_TIMEOUT = 40

# ── 红线检测词表 ─────────────────────────────────────────────────────
# 资产词:流动性播报里就不该出现(它只讲流动性本身,不讲资产价格)
_ASSET_WORDS = ["股票", "股市", "个股", "黄金", "白银", "比特币", "BTC", "以太", "风险资产",
                "纳指", "纳斯达克", "标普", "道指", "美股", "港股", "A股", "原油", "美债",
                "国债", "债市", "汇市", "美元指数", "大宗商品"]
_DIR_WORDS = ["涨", "跌", "涨", "上涨", "下跌", "走高", "走低", "承压", "利好", "利空",
              "上行", "下行", "反弹", "回落", "飙", "挫", "跳水", "拉升", "受益", "施压", "提振"]
_ASSET_RE = re.compile("|".join(map(re.escape, _ASSET_WORDS)))
_DIR_RE = re.compile("|".join(map(re.escape, _DIR_WORDS)))
# 数字里不带符号(日期/连接词都当正数),避免把 2026-07-22 的连字符当负号
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
# 连接用小数(几周/几年/百分制分母等)恒放行,不算编造
_SAFE_NUMS = {0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 100.0}


def _nums(s: str) -> list[float]:
    return [float(m) for m in _NUM_RE.findall(s)]


def _scan_output(text: str, allowed_src: str) -> list[str]:
    """输出检测。allowed_src = 喂给 DeepSeek 的事实文本;输出里的数字必须来自它。
    返回越线原因列表(空=通过)。"""
    viol = []
    # ③ 资产价格关联:资产词(+ 方向词)——流动性播报本不该出现资产词
    if _ASSET_RE.search(text):
        m = _ASSET_RE.search(text).group(0)
        viol.append(f"资产价格关联({m}+方向词)" if _DIR_RE.search(text) else f"提及资产({m})")
    # ① 数字护栏:输出数字必须能在"喂进去的事实"里找到(±2% 容差,防四舍五入误伤)
    allowed = _nums(allowed_src)
    for f in _nums(text):
        if f in _SAFE_NUMS:
            continue
        if any(abs(f - a) <= max(0.02 * abs(a), 0.05) for a in allowed):
            continue
        viol.append(f"疑似编造数字:{f:g}")
        break
    return viol


# ── DeepSeek 调用 ────────────────────────────────────────────────────
_SYSTEM = (
    "你是一名流动性数据播报编辑。任务:把给定的 JSON 结论组织成一段通顺、简洁的中文播报。\n"
    "铁律(违反任一即失败):\n"
    "1. 只能使用 JSON 里已有的数字,绝不新增、推算、换算或杜撰任何数字。\n"
    "2. 绝不预测未来,绝不给任何操作/投资建议。\n"
    "3. 绝不提及或关联任何资产价格(股票/黄金/比特币/风险资产/纳指/美股/债券等)及其涨跌——"
    "只描述流动性本身的水平与变化。\n"
    "4. 若本周为『抽水』且主因是 TGA:必须点明这是财政部现金账户回补的季节性操作,"
    "属技术性/财政性因素,不是货币政策转向。\n"
    "5. 单位原样保留:存量一律用『十亿美元』,利率用『%』,利差用『bp』;"
    "绝不把十亿换算成亿或万亿,绝不改任何单位。\n"
    "6. 只输出播报正文,纯中文,不加标题、不加 markdown、不加免责声明。"
)


def headline_weekly(w: dict) -> str:
    """结论先行(确定性,非 LLM):手机上一眼看完的一行。"""
    h = f"{w['stance']} · 净流动性 {w['net_liquidity']:.0f} 十亿美元(近一年 {w['pctile_1y']:.0f} 分位)"
    if w.get("trend"):
        h += f" · 4周{w['trend']}"
    return h


def _facts_weekly(w: dict) -> str:
    """把周频结论压成已带单位的事实行,喂给 DeepSeek(单位固定,杜绝换算误标)。"""
    lines = [
        f"截至周: {w['week_date']}",
        f"净流动性: {w['net_liquidity']:.0f} 十亿美元(近一年 {w['pctile_1y']:.0f}/100 分位)",
        f"本周环比: {w['net_wow']:+.0f} 十亿美元({w['net_wow_pct']:+.2f}%)→ {w['stance']}",
        f"主因: {w['driver']}",
        f"TGA: {w['tga']:.0f} 十亿美元(环比 {w['d_tga']:+.0f})",
        f"逆回购RRP: {w['rrp']:.2f} 十亿美元(环比 {w['d_rrp']:+.2f});{w['rrp_note']}",
        f"Fed总资产WALCL: {w['walcl']:.0f} 十亿美元(环比 {w['d_walcl']:+.0f},{w['qt']})",
        f"银行准备金: {w['reserves']:.0f} 十亿美元",
    ]
    if w.get("net_4wk") is not None:
        lines.append(f"4周累计: {w['net_4wk']:+.0f} 十亿美元 → {w['trend']}")
    return "\n".join(lines)


def _facts_daily(cor: dict, triggers: list[dict]) -> str:
    tg = "\n".join(f"触发: {t['detail']}" for t in triggers) or "触发: 无"
    return (tg + "\n"
            f"走廊: 上限 {cor['target_upper']}% / IORB {cor['iorb']}% / SOFR {cor['sofr']}% / "
            f"EFFR {cor['effr']}% / 下限 {cor['target_lower']}%\n"
            f"SOFR−IORB: {cor['sofr_vs_iorb_bp']:+.0f} bp → {cor['stress']}\n"
            f"EFFR 走廊位置: {cor['effr_in_corridor']} → {cor['effr_note']}")


def _call_llm(user: str) -> str | None:
    if not LLM_KEY:
        return None
    try:
        r = requests.post(
            f"{LLM_BASE}/chat/completions",
            headers={"Authorization": f"Bearer {LLM_KEY}", "Content-Type": "application/json"},
            json={"model": LLM_MODEL, "temperature": 0.3, "max_tokens": 512,
                  "messages": [{"role": "system", "content": _SYSTEM},
                               {"role": "user", "content": user}]},
            timeout=LLM_TIMEOUT)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception:  # noqa: BLE001 — LLM 失败静默回退模板
        return None


# ── 确定性模板(回退用;本身零 LLM、绝不越线)────────────────────────
def _tpl_weekly(w: dict) -> str:
    drv = w["driver"]
    drv_note = ""
    if w["stance"] == "抽水" and drv == "TGA":
        drv_note = "(财政部现金账户 TGA 回补的季节性操作,属技术性因素,非货币政策转向)"
    trend = f",但过去 4 周累计 {w['net_4wk']:+.0f} 十亿美元({w['trend']})" if w.get("net_4wk") is not None else ""
    return (f"截至 {w['week_date']},Fed 净流动性 {w['net_liquidity']:.0f} 十亿美元,"
            f"处于近一年 {w['pctile_1y']:.0f}/100 分位。本周环比 {w['net_wow']:+.0f} 十亿美元"
            f"({w['net_wow_pct']:+.2f}%),为{w['stance']}{trend}。主因是{drv}"
            f"{drv_note}:TGA {w['tga']:.0f}({w['d_tga']:+.0f})、逆回购 RRP {w['rrp']:.2f}"
            f"({w['d_rrp']:+.2f})、Fed 总资产 {w['walcl']:.0f}({w['d_walcl']:+.0f},{w['qt']})。"
            f"银行准备金 {w['reserves']:.0f} 十亿美元;{w['rrp_note']}。")


def _tpl_daily(cor: dict, triggers: list[dict]) -> str:
    tg = ";".join(t["detail"] for t in triggers) if triggers else "无触发"
    return (f"流动性日频提示({cor['obs_date']}):{tg}。当前走廊——上限 {cor['target_upper']}/"
            f"IORB {cor['iorb']}/SOFR {cor['sofr']}/EFFR {cor['effr']}/下限 {cor['target_lower']};"
            f"SOFR−IORB {cor['sofr_vs_iorb_bp']:+.0f}bp,{cor['stress']}。")


# ── 对外:两种播报 ───────────────────────────────────────────────────
def narrate_weekly(concl: dict) -> tuple[str, str]:
    """周报正文。返回 (文案, 来源 'deepseek'|'template'|'template(flagged:...)')。"""
    w = concl.get("weekly")
    if not w:
        return ("本周流动性数据不足。", "template")
    facts = _facts_weekly(w)
    user = ("把下面这些『已带单位的周频事实』组织成一段通顺中文播报(遵守全部铁律,"
            "单位原样保留、数字原样使用):\n" + facts)
    out = _call_llm(user)
    if out:
        viol = _scan_output(out, facts)
        if not viol:
            return (out, "deepseek")
        return (_tpl_weekly(w), f"template(flagged:{';'.join(viol)})")
    return (_tpl_weekly(w), "template")


def narrate_daily(concl: dict, triggers: list[dict]) -> tuple[str, str]:
    """日频异动播报。triggers 非空才该调用(平静日不推)。"""
    cor = concl.get("corridor")
    if not cor:
        return ("走廊数据不足。", "template")
    facts = _facts_daily(cor, triggers)
    user = ("把下面这些『已带单位的日频事实』组织成一段简短中文提示(遵守全部铁律,"
            "单位原样保留,重点说清触发了什么、当前走廊状态):\n" + facts)
    out = _call_llm(user)
    if out:
        viol = _scan_output(out, facts)
        if not viol:
            return (out, "deepseek")
        return (_tpl_daily(cor, triggers), f"template(flagged:{';'.join(viol)})")
    return (_tpl_daily(cor, triggers), "template")


if __name__ == "__main__":
    import liquidity_interpret
    c = liquidity_interpret.interpret()
    txt, src = narrate_weekly(c)
    print(f"[周报 · {src}]\n{txt}")
