"""
归因层 LLM 出口 · llm.py

统一走官方 anthropic SDK + Claude Opus 4.7 + adaptive thinking。
(与 MacroPulse 抽取层同一套 SDK/key;新闻摘要器仍走 DeepSeek,两条成本线独立。)

Opus 4.7 注意:thinking 必须显式 {type:"adaptive"}(省略=不思考);
temperature/top_p/budget_tokens 已移除,传了会 400——所以这里都不传。
思考内容默认 display=omitted(只读最终 text 的 JSON,不需要思考正文)。
"""
import os
import json
from pathlib import Path

import anthropic
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

MODEL = os.getenv("ATTRIBUTION_LLM_MODEL", "claude-opus-4-7")
MAX_TOKENS = int(os.getenv("ATTRIBUTION_MAX_TOKENS", "16000"))

_client = anthropic.Anthropic()   # 自动读 ANTHROPIC_API_KEY

# 用量累计 + Opus 4.7 价格(USD / MTok):input 5 / output 25 / cache_read 0.5 / cache_write 6.25
# searches:服务端 web_search 工具按次计费($10 / 1000 次),与 token 分开累计。
USAGE = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "calls": 0, "searches": 0}
_PRICE = {"input": 5.0, "output": 25.0, "cache_read": 0.5, "cache_write": 6.25}
_PRICE_PER_SEARCH = 10.0 / 1000     # USD / 次

# 服务端 web 搜索工具(Opus 4.7 支持 _20260209 版:自带动态过滤,不要再单独声明 code_execution)
WEB_SEARCH_TYPE = "web_search_20260209"


def cost_report() -> dict:
    usd = sum(USAGE[k] * _PRICE[k] for k in _PRICE) / 1e6
    usd += USAGE["searches"] * _PRICE_PER_SEARCH
    return {**USAGE, "usd": round(usd, 4)}


def text_of(resp) -> str:
    """从 Message 里取出所有 text 块拼接(跳过 thinking 块)。"""
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def parse_json(raw: str):
    """宽松解析:整段 JSON,或从混入文本里抠出 {...}。失败返回 None。"""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        s, e = raw.find("{"), raw.rfind("}")
        if s != -1 and e > s:
            try:
                return json.loads(raw[s:e + 1])
            except json.JSONDecodeError:
                pass
    return None


def create(system: str, messages: list, max_tokens: int = None, tools: list = None,
           effort: str = None, timeout: float = None):
    """底层多轮调用:返回完整 Message(含 thinking + text 块,供多轮回填)。

    tools 传服务端工具(如 web_search)时,工具在 Anthropic 侧执行,结果直接回到同一条
    response 的 content 里,不需要本地执行循环——只需处理 pause_turn 续跑。
    effort 控制思考深度(low/medium/high/xhigh/max)。**实测别往下压**:同一条 MDB
    2026-08-07,effort=high 能搜到并绑定催化(sector/medium),压到 medium + 半个
    token 预算后模型直接返回 insufficient_info——省下的钱换成了漏归因,不划算。
    timeout 给单次请求兜底(SDK 默认 10 分钟 × 2 次重试 = 最坏 30 分钟,cron 上不可接受)。
    """
    kwargs = {}
    if tools:
        kwargs["tools"] = tools
    if effort:
        kwargs["output_config"] = {"effort": effort}
    client = _client.with_options(timeout=timeout, max_retries=1) if timeout else _client
    resp = client.messages.create(
        model=MODEL,
        max_tokens=max_tokens or MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=system,
        messages=messages,
        **kwargs,
    )
    u = resp.usage
    USAGE["input"] += u.input_tokens or 0
    USAGE["output"] += u.output_tokens or 0
    USAGE["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
    USAGE["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
    USAGE["calls"] += 1
    return resp


def complete_json(system: str, user: str, max_tokens: int = None):
    """单轮:返回 (parsed_dict_or_None, raw_text)。"""
    try:
        resp = create(system, [{"role": "user", "content": user}], max_tokens)
    except anthropic.APIError as e:
        return None, f"ERROR {type(e).__name__}: {e}"
    raw = text_of(resp)
    return parse_json(raw), raw


def _collect_search_results(resp) -> tuple[list[dict], list[str]]:
    """从 response 里抽出 web_search 真实返回的结果。

    这是【证据白名单】的来源:模型只能引用这里出现过的 url,引不上的 cause 一律丢弃
    (与库内路径「绑不上 news_id 就丢弃」同一条纪律,换了证据源而已)。
    出错时 web_search_tool_result.content 是单个 error 对象而不是列表——必须分支,
    否则会把 error 当结果 iterate。
    """
    sources, errors = [], []
    for b in resp.content:
        if getattr(b, "type", None) != "web_search_tool_result":
            continue
        content = b.content
        if isinstance(content, list):
            for r in content:
                if getattr(r, "type", None) == "web_search_result":
                    sources.append({"url": r.url, "title": getattr(r, "title", None),
                                    "page_age": getattr(r, "page_age", None)})
        else:                                   # 单个 error 对象
            errors.append(getattr(content, "error_code", "unknown_error"))
    return sources, errors


def complete_json_with_search(system: str, user: str, max_searches: int = 5,
                              max_rounds: int = 3, max_tokens: int = 12000,
                              effort: str = "high", timeout: float = 420.0):
    """带服务端 web_search 的一问:模型自己搜、自己读,我们只收结果与来源。

    返回 (parsed_dict_or_None, raw_text, sources, meta)
      sources —— 搜索工具**实际返回过**的 url 列表(证据白名单)
      meta    —— {"searches": n, "rounds": n, "errors": [...], "stop_reason": ...}

    pause_turn:服务端工具循环触顶时 stop_reason=pause_turn,把 assistant content 原样
    回填再发一次即可续跑(不要额外加 "继续" 之类的 user 消息)。
    """
    tools = [{"type": WEB_SEARCH_TYPE, "name": "web_search", "max_uses": max_searches}]
    messages = [{"role": "user", "content": user}]
    sources: list[dict] = []
    errors: list[str] = []
    resp = None
    rounds = 0
    n_searches = 0
    try:
        while rounds < max_rounds:
            rounds += 1
            resp = create(system, messages, max_tokens, tools=tools,
                          effort=effort, timeout=timeout)
            s, e = _collect_search_results(resp)
            sources += s
            errors += e
            # 只数 web_search:_20260209 变体内部还会跑 code_execution 做动态过滤,
            # 那些也是 server_tool_use 块但不按搜索计费,混数会把成本记高。
            n_searches += sum(1 for b in resp.content
                              if getattr(b, "type", None) == "server_tool_use"
                              and getattr(b, "name", None) == "web_search")
            if resp.stop_reason != "pause_turn":
                break
            messages = messages[:1] + [{"role": "assistant", "content": resp.content}]
    except anthropic.APIError as ex:
        USAGE["searches"] += n_searches
        return None, f"ERROR {type(ex).__name__}: {ex}", sources, {
            "searches": n_searches, "rounds": rounds, "errors": errors, "stop_reason": "api_error"}

    # 去重保序
    seen, uniq = set(), []
    for s in sources:
        if s["url"] not in seen:
            seen.add(s["url"])
            uniq.append(s)
    USAGE["searches"] += n_searches
    raw = text_of(resp) if resp else ""
    return parse_json(raw), raw, uniq, {
        "searches": n_searches, "rounds": rounds, "errors": errors,
        "stop_reason": getattr(resp, "stop_reason", None)}
