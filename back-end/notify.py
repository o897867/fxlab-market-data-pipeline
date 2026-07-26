"""
Telegram 单向推送 · notify.py

日报和失败告警的出口。无 token 时自动降级为 dry-run(打印到 stdout),
所以流水线在没配 token 时也能端到端跑通、只是不真发。

配置(.env):
    TELEGRAM_BOT_TOKEN=<@BotFather 给的 token>
    TELEGRAM_CHAT_ID=<你的 chat id;给 bot 发条消息后访问
        https://api.telegram.org/bot<token>/getUpdates 可看到>
"""
import os
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
API = "https://api.telegram.org"
TIMEOUT = 20


def _send(text: str, parse_mode: str | None = "Markdown") -> bool:
    """底层发送。无 token/chat → dry-run 打印并返回 False(表示未真发)。"""
    if not BOT_TOKEN or not CHAT_ID:
        print("── [DRY-RUN,未配 TELEGRAM_BOT_TOKEN/CHAT_ID] ──")
        print(text)
        print("── end dry-run ──")
        return False
    try:
        # Telegram 单条上限 4096 字符,超了截断(日报正常远小于此)
        payload = {"chat_id": CHAT_ID, "text": text[:4096], "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        r = requests.post(f"{API}/bot{BOT_TOKEN}/sendMessage", json=payload, timeout=TIMEOUT)
        if r.status_code != 200:
            # Markdown 解析失败时退回纯文本重发一次
            if parse_mode:
                return _send(text, parse_mode=None)
            print(f"[notify] Telegram {r.status_code}: {r.text[:200]}")
            return False
        return True
    except requests.RequestException as e:
        print(f"[notify] 发送异常: {e}")
        return False


def send_to(chat_id, text: str, parse_mode: str | None = "Markdown") -> bool:
    """发到指定 chat(webhook 手动触发时回复触发者/群)。"""
    if not BOT_TOKEN:
        print("[notify] 未配 TELEGRAM_BOT_TOKEN"); return False
    try:
        payload = {"chat_id": chat_id, "text": text[:4096], "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        r = requests.post(f"{API}/bot{BOT_TOKEN}/sendMessage", json=payload, timeout=TIMEOUT)
        if r.status_code != 200 and parse_mode:
            return send_to(chat_id, text, parse_mode=None)
        return r.status_code == 200
    except requests.RequestException as e:
        print(f"[notify] send_to 异常: {e}"); return False


def send_brief(text: str) -> bool:
    """推送日报。"""
    return _send(text)


def send_alert(text: str) -> bool:
    """推送失败告警(采集挂了/API 报错等)。纯文本,避免 Markdown 二次失败。"""
    return _send(f"⚠️ 归因流水线告警\n{text}", parse_mode=None)


if __name__ == "__main__":
    import sys
    msg = " ".join(sys.argv[1:]) or "notify.py self-test"
    ok = send_brief(msg)
    print(f"\nsent={ok}  (token配置={'是' if BOT_TOKEN else '否'})")
