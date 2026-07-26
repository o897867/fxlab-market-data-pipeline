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


def cny(bil: float, signed: bool = False) -> str:
    """把『十亿美元』换成中国读法:≥1万亿用万亿,否则用亿。
    5917十亿→5.917万亿美元 · 73十亿→730亿美元 · 0.38十亿→3.8亿美元。"""
    sign = "+" if (signed and bil > 0) else "-" if (signed and bil < 0) else ""
    a = abs(bil)
    if a >= 1000:                                   # ≥ 1 万亿
        s = f"{a / 1000:.3f}".rstrip("0").rstrip(".") + "万亿"
    else:                                           # 亿(十亿×10)
        s = f"{a * 10:.1f}".rstrip("0").rstrip(".") + "亿"
    return f"{sign}{s}美元"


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
    "5. 单位原样保留:金额一律沿用事实里给出的中文单位(万亿美元/亿美元),利率用『%』、"
    "利差用『bp』;绝不换算单位(不得把万亿改亿、亿改万亿、或改成十亿/百万),数字原样。\n"
    "6. 排版必须手机易读:分成几个短段、每段单独成行(用换行分隔)、结论先行、每段一句话,"
    "绝不把内容挤成一整段。可在每行前用『·』或简短小标签(如「本周」「趋势」)。\n"
    "7. 只输出播报正文,纯中文,不加大标题、不加免责声明。"
)


def headline_weekly(w: dict) -> str:
    """结论先行(确定性,非 LLM):手机上一眼看完的一行。"""
    h = f"{w['stance']} · 净流动性 {cny(w['net_liquidity'])}(近一年 {w['pctile_1y']:.0f} 分位)"
    if w.get("trend"):
        h += f" · 4周{w['trend']}"
    return h


def _facts_weekly(w: dict) -> str:
    """把周频结论压成已带单位的事实行,喂给 DeepSeek(单位固定,杜绝换算误标)。"""
    lines = [
        f"截至周: {w['week_date']}",
        f"净流动性: {cny(w['net_liquidity'])}(近一年 {w['pctile_1y']:.0f}/100 分位)",
        f"本周环比: {cny(w['net_wow'], signed=True)}({w['net_wow_pct']:+.2f}%)→ {w['stance']}",
        f"主因: {w['driver']}",
        f"TGA: {cny(w['tga'])}(环比 {cny(w['d_tga'], signed=True)})",
        f"逆回购RRP: {cny(w['rrp'])}(环比 {cny(w['d_rrp'], signed=True)});{w['rrp_note']}",
        f"Fed总资产WALCL: {cny(w['walcl'])}(环比 {cny(w['d_walcl'], signed=True)},{w['qt']})",
        f"银行准备金: {cny(w['reserves'])}",
    ]
    if w.get("net_4wk") is not None:
        lines.append(f"4周累计: {cny(w['net_4wk'], signed=True)} → {w['trend']}")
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
    """确定性模板(回退用):分行结构化,手机易读。"""
    drv_note = ""
    if w["stance"] == "抽水" and w["driver"] == "TGA":
        drv_note = ",系财政部现金账户回补的季节性操作,属技术性因素、非货币政策转向"
    lines = [
        f"· 水位:净流动性 {cny(w['net_liquidity'])},近一年 {w['pctile_1y']:.0f} 分位。",
        f"· 本周:环比 {cny(w['net_wow'], signed=True)}({w['net_wow_pct']:+.2f}%),{w['stance']};"
        f"主因 {w['driver']} {cny(w['d_tga'], signed=True)}{drv_note}。",
        f"· 结构:逆回购 RRP {cny(w['rrp'])}({w['rrp_note']});Fed 总资产 {cny(w['walcl'])}"
        f"({w['qt']});准备金 {cny(w['reserves'])}。",
    ]
    if w.get("net_4wk") is not None:
        lines.append(f"· 趋势:近 4 周累计 {cny(w['net_4wk'], signed=True)},{w['trend']}。")
    return "\n".join(lines)


def _tpl_daily(cor: dict, triggers: list[dict]) -> str:
    """确定性模板(回退用):触发逐条成行 + 走廊一行。"""
    lines = [f"· 触发:{t['detail']}" for t in triggers] or ["· 无触发"]
    lines.append(f"· 走廊:SOFR−IORB {cor['sofr_vs_iorb_bp']:+.0f}bp,{cor['stress']}"
                 f"(上限 {cor['target_upper']} / IORB {cor['iorb']} / SOFR {cor['sofr']} / "
                 f"EFFR {cor['effr']} / 下限 {cor['target_lower']})。")
    return "\n".join(lines)


# ── 对外:两种播报 ───────────────────────────────────────────────────
def narrate_weekly(concl: dict) -> tuple[str, str]:
    """周报正文。返回 (文案, 来源 'deepseek'|'template'|'template(flagged:...)')。"""
    w = concl.get("weekly")
    if not w:
        return ("本周流动性数据不足。", "template")
    facts = _facts_weekly(w)
    user = ("把下面『已带单位的周频事实』组织成一条【手机易读】的流动性周报正文。要求:\n"
            "- 分成 4 个短段,各自单独成行,依次为「水位」「本周·主因」「结构」「趋势」;\n"
            "- 每段一句话、结论先行、简短直白;段与段之间换行;每行前可加『·』。\n"
            "- 单位/数字原样使用,遵守全部铁律。\n\n事实:\n" + facts)
    out = _call_llm(user)
    if out:
        viol = _scan_output(out, facts)
        if out.count("\n") < 2:                 # 挤成一团 → 视为不合格,回退结构化模板
            viol.append("格式未分段")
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
    user = ("把下面『已带单位的日频事实』组织成一条【手机易读】的简短提示:\n"
            "- 先用一行点出触发了什么(逐条成行),再用一行给当前走廊状态;\n"
            "- 分行、结论先行、简短;单位/数字原样,遵守全部铁律。\n\n事实:\n" + facts)
    out = _call_llm(user)
    if out:
        viol = _scan_output(out, facts)
        if out.count("\n") < 1:                 # 日频至少两行
            viol.append("格式未分段")
        if not viol:
            return (out, "deepseek")
        return (_tpl_daily(cor, triggers), f"template(flagged:{';'.join(viol)})")
    return (_tpl_daily(cor, triggers), "template")


if __name__ == "__main__":
    import liquidity_interpret
    c = liquidity_interpret.interpret()
    txt, src = narrate_weekly(c)
    print(f"[周报 · {src}]\n{txt}")
