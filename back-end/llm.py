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
USAGE = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "calls": 0}
_PRICE = {"input": 5.0, "output": 25.0, "cache_read": 0.5, "cache_write": 6.25}


def cost_report() -> dict:
    usd = sum(USAGE[k] * _PRICE[k] for k in _PRICE) / 1e6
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


def create(system: str, messages: list, max_tokens: int = None):
    """底层多轮调用:返回完整 Message(含 thinking + text 块,供多轮回填)。"""
    resp = _client.messages.create(
        model=MODEL,
        max_tokens=max_tokens or MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=system,
        messages=messages,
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
