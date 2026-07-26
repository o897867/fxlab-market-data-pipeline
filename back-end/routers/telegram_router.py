"""Telegram 手动触发 webhook —— 客户在群里发指令即时取最新。

Telegram 每来一条消息 POST 到 /api/telegram/webhook,解析指令并回复:
  /latest 或 /异动    → 最新异动归因日报(读缓存文件,零 Opus 成本)
  /liq 或 /流动性     → 最新流动性周报(确定性解读+DeepSeek 润色,便宜)
  /start 或 /help    → 帮助

安全:校验 Telegram 的 X-Telegram-Bot-Api-Secret-Token 头(setWebhook 时设的密钥)。
防刷:每个 chat 8 秒冷却。群里 bot(privacy 默认开)只收 /指令,故以 slash 指令为准。
"""
import os
import time
from pathlib import Path

from fastapi import APIRouter, Request, Header, HTTPException

import notify

router = APIRouter(prefix="/api/telegram", tags=["Telegram"])

SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
BRIEF_FILE = Path(__file__).parent.parent / "logs" / "latest_brief.txt"
COOLDOWN = 8.0
_LAST: dict = {}

_HELP = ("🤖 *临象财经* · 可用指令\n"
         "/latest — 最新异动归因日报\n"
         "/liq — 最新流动性周报\n"
         "/help — 本帮助\n\n"
         "_每天早上会自动推送;上面指令可随时手动取最新。_")


def _latest_brief() -> str:
    if BRIEF_FILE.exists():
        return BRIEF_FILE.read_text(encoding="utf-8")
    return "暂无最新日报（每天早上 cron 生成后，/latest 即可取用）。"


def _liquidity_msg() -> str:
    try:
        import liquidity_interpret
        import liquidity_narrate as ln
        c = liquidity_interpret.interpret()
        if not c.get("weekly"):
            return "流动性数据暂不可用（尚未采集）。"
        txt, _ = ln.narrate_weekly(c)
        head = ln.headline_weekly(c["weekly"])
        return f"🌊 *流动性周报 · {c['weekly']['week_date']}*\n_{head}_\n\n{txt}"
    except Exception as e:  # noqa: BLE001
        return f"流动性生成失败：{type(e).__name__}"


@router.post("/webhook")
async def webhook(request: Request,
                  x_secret: str | None = Header(None, alias="X-Telegram-Bot-Api-Secret-Token")):
    if SECRET and x_secret != SECRET:
        raise HTTPException(403, "bad secret")
    upd = await request.json()
    msg = upd.get("message") or upd.get("channel_post") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    text = (msg.get("text") or "").strip()
    if not chat_id or not text:
        return {"ok": True}

    now = time.time()
    if now - _LAST.get(chat_id, 0) < COOLDOWN:
        return {"ok": True}          # 冷却期内忽略,防刷
    _LAST[chat_id] = now

    cmd = text.split()[0].lower().split("@")[0]   # /latest@L1nXiang_bot → /latest
    if cmd in ("/latest", "/异动", "/brief") or "异动" in text:
        notify.send_to(chat_id, _latest_brief())
    elif cmd in ("/liq", "/流动性", "/liquidity") or "流动" in text:
        notify.send_to(chat_id, _liquidity_msg())
    elif cmd in ("/start", "/help") or text in ("help", "帮助"):
        notify.send_to(chat_id, _HELP)
    # 其他消息不回复(群里噪声不打扰)
    return {"ok": True}
