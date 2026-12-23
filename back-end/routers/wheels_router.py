#!/usr/bin/env python3
"""
运时大轮盘 · wheels_router.py

10 张牌(1–10),全场共用一副。每人凭名字抽一张,抽走即从池子里消失,
所有人看到的剩余数是同一份。抽到 1 或 2 的人获得「和 jessie 邻座」的机会。

两种模式(存在 wheel_config 表里,可运行时切换):
  test —— 测试模式:带管理令牌可以指定抽哪张、重置牌池、撤销单条记录
  live —— 正式模式:指定牌号的接口直接 403,重置仍需令牌且会留痕

防重复抽取是两层的,只有第一层是真的:
  ① 后端权威 —— name_key 上有 UNIQUE 索引,靠数据库约束兜底。
     即使两个请求同时打进来,也只有一个能插入成功,另一个撞唯一键 → 返回他原来那张。
  ② 前端便利 —— localStorage 记住本机抽过,省得白点一次。清缓存/换浏览器就没了,
     所以它只是体验优化,绝不当安全边界。

模块隔离:表名统一 wheel_ 前缀,路由前缀 /api/wheels,不与现有业务耦合。
"""

import os
import json
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Header, Query
from pydantic import BaseModel, Field

from database import get_db_connection

router = APIRouter(prefix="/api/wheels", tags=["Wheels"])

TOTAL_CARDS = 10
ALL_CARDS = list(range(1, TOTAL_CARDS + 1))
WINNING_CARDS = {1, 2}          # 抽到这两张 = 和 jessie 邻座
WIN_MESSAGE = "恭喜你，你将获得和jessie邻座的机会"
MAX_NAME_LEN = 24

# 管理令牌:优先读环境变量;没有就落一个到 wheel_config,重启不变
_ADMIN_TOKEN_ENV = os.getenv("WHEELS_ADMIN_TOKEN", "").strip()


# ── 建表 ────────────────────────────────────────────────────────────────────
def _init_tables(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS wheel_draws (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT    NOT NULL,          -- 展示用原名
            name_key   TEXT    NOT NULL UNIQUE,   -- 归一化后的名字,防重复的真正依据
            card       INTEGER NOT NULL UNIQUE,   -- 一张牌只能被一个人拿走
            forced     INTEGER NOT NULL DEFAULT 0,-- 是否测试模式下指定的
            created_at TEXT    NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS wheel_config (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    conn.commit()


def _get_cfg(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM wheel_config WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _set_cfg(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO wheel_config (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def _conn() -> sqlite3.Connection:
    conn = get_db_connection()
    _init_tables(conn)
    return conn


def _mode(conn: sqlite3.Connection) -> str:
    m = _get_cfg(conn, "mode", "")
    if m not in ("test", "live"):
        m = "test"                       # 默认落在测试模式,避免没配置就直接上线
        _set_cfg(conn, "mode", m)
    return m


def _admin_token(conn: sqlite3.Connection) -> str:
    if _ADMIN_TOKEN_ENV:
        return _ADMIN_TOKEN_ENV
    tok = _get_cfg(conn, "admin_token", "")
    if not tok:
        tok = secrets.token_urlsafe(24)
        _set_cfg(conn, "admin_token", tok)
    return tok


def _check_admin(conn: sqlite3.Connection, token: Optional[str], authorization: Optional[str]) -> bool:
    supplied = (token or "").strip()
    if not supplied and authorization:
        supplied = authorization.replace("Bearer ", "").replace("bearer ", "").strip()
    if not supplied:
        return False
    return secrets.compare_digest(supplied, _admin_token(conn))


# ── 名字归一化 ──────────────────────────────────────────────────────────────
def _clean_name(name: str) -> str:
    import unicodedata
    return " ".join(unicodedata.normalize("NFKC", str(name or "")).split()).strip()


def _name_key(name: str) -> str:
    """「张三」「 张三 」「ZhangSan」「zhangsan」算同一个人,防止换个写法再抽一次。"""
    import unicodedata
    return "".join(unicodedata.normalize("NFKC", str(name or "")).split()).lower()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── 请求模型 ────────────────────────────────────────────────────────────────
class DrawRequest(BaseModel):
    name: str = Field(..., description="抽卡人的名字")
    force: Optional[int] = Field(None, ge=1, le=TOTAL_CARDS, description="指定牌号,仅测试模式+管理令牌")


class ModeRequest(BaseModel):
    mode: str = Field(..., description="test 或 live")


class UndoRequest(BaseModel):
    name: str


# ── 公开接口 ────────────────────────────────────────────────────────────────
def _public_state(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        "SELECT name, card, created_at FROM wheel_draws ORDER BY id"
    ).fetchall()
    taken = {r["card"]: r["name"] for r in rows}
    return {
        "mode": _mode(conn),
        "total": TOTAL_CARDS,
        "remaining": TOTAL_CARDS - len(rows),
        "winning_cards": sorted(WINNING_CARDS),
        "win_message": WIN_MESSAGE,
        "cards": [
            {"card": n, "taken": n in taken, "by": taken.get(n)}
            for n in ALL_CARDS
        ],
        "draws": [
            {
                "name": r["name"],
                "card": r["card"],
                "at": r["created_at"],
                "win": r["card"] in WINNING_CARDS,
            }
            for r in rows
        ],
    }


@router.get("/state", summary="牌池当前状态(公开)")
async def get_state():
    conn = _conn()
    try:
        return _public_state(conn)
    finally:
        conn.close()


@router.get("/me", summary="查这个名字抽过没有")
async def get_me(name: str = Query(..., description="要查询的名字")):
    """前端进页面时调一次,做权威校验 —— localStorage 被清掉也能认出老用户。"""
    key = _name_key(name)
    if not key:
        raise HTTPException(status_code=400, detail="请先输入名字")
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT name, card, created_at FROM wheel_draws WHERE name_key = ?", (key,)
        ).fetchone()
        if not row:
            return {"drawn": False}
        return {
            "drawn": True,
            "name": row["name"],
            "card": row["card"],
            "win": row["card"] in WINNING_CARDS,
            "at": row["created_at"],
        }
    finally:
        conn.close()


@router.post("/draw", summary="抽一张牌")
async def draw(
    req: DrawRequest,
    token: Optional[str] = Query(None, description="管理令牌,仅指定牌号时需要"),
    authorization: Optional[str] = Header(None),
):
    name = _clean_name(req.name)
    if not name:
        raise HTTPException(status_code=400, detail="请先输入你的名字")
    if len(name) > MAX_NAME_LEN:
        raise HTTPException(status_code=400, detail=f"名字最长 {MAX_NAME_LEN} 个字")

    key = _name_key(name)
    conn = _conn()
    try:
        mode = _mode(conn)

        # 已经抽过 → 原样奉还,不发新牌
        existing = conn.execute(
            "SELECT name, card, created_at FROM wheel_draws WHERE name_key = ?", (key,)
        ).fetchone()
        if existing:
            return {
                "ok": False,
                "error": "ALREADY_DRAWN",
                "message": f"{existing['name']} 已经抽过了，一人只能抽一次",
                "name": existing["name"],
                "card": existing["card"],
                "win": existing["card"] in WINNING_CARDS,
                "at": existing["created_at"],
                "remaining": TOTAL_CARDS - conn.execute(
                    "SELECT COUNT(*) c FROM wheel_draws").fetchone()["c"],
            }

        taken = {r["card"] for r in conn.execute("SELECT card FROM wheel_draws").fetchall()}
        pool = [c for c in ALL_CARDS if c not in taken]
        if not pool:
            raise HTTPException(status_code=410, detail="10 张牌已经全部抽完了")

        forced = False
        if req.force is not None:
            # 指定牌号:必须同时满足「测试模式」+「持管理令牌」,两个条件缺一不可
            if not _check_admin(conn, token, authorization):
                raise HTTPException(status_code=403, detail="指定牌号需要管理令牌")
            if mode != "test":
                raise HTTPException(status_code=403, detail="正式模式下不能指定牌号")
            if req.force not in pool:
                raise HTTPException(status_code=409, detail=f"第 {req.force} 张已经被抽走了")
            card = req.force
            forced = True
        else:
            # secrets.choice 用的是密码学随机源,不是 random 那种可预测序列
            card = secrets.choice(pool)

        try:
            conn.execute(
                "INSERT INTO wheel_draws (name, name_key, card, forced, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, key, card, 1 if forced else 0, _now()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            # 并发下的兜底:两个请求同时抽,唯一键会挡掉后来的那个。
            # 撞 name_key → 他刚抽过;撞 card → 这张刚被别人拿走,让他重试。
            conn.rollback()
            again = conn.execute(
                "SELECT name, card, created_at FROM wheel_draws WHERE name_key = ?", (key,)
            ).fetchone()
            if again:
                return {
                    "ok": False,
                    "error": "ALREADY_DRAWN",
                    "message": f"{again['name']} 已经抽过了，一人只能抽一次",
                    "name": again["name"],
                    "card": again["card"],
                    "win": again["card"] in WINNING_CARDS,
                    "at": again["created_at"],
                }
            raise HTTPException(status_code=409, detail="手慢了，这张刚被别人抽走，请再试一次")

        remaining = TOTAL_CARDS - conn.execute(
            "SELECT COUNT(*) c FROM wheel_draws").fetchone()["c"]
        win = card in WINNING_CARDS
        return {
            "ok": True,
            "name": name,
            "card": card,
            "win": win,
            "message": WIN_MESSAGE if win else None,
            "forced": forced,
            "remaining": remaining,
            "at": _now(),
        }
    finally:
        conn.close()


# ── 管理接口(全部需要令牌;令牌不对一律 404,不暴露端点存在)────────────────
def _require_admin(conn, token, authorization):
    if not _check_admin(conn, token, authorization):
        raise HTTPException(status_code=404, detail="Not Found")


@router.get("/admin/state", summary="管理视图:完整记录")
async def admin_state(
    token: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    conn = _conn()
    try:
        _require_admin(conn, token, authorization)
        rows = conn.execute(
            "SELECT id, name, name_key, card, forced, created_at FROM wheel_draws ORDER BY id"
        ).fetchall()
        return {
            **_public_state(conn),
            "raw_draws": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@router.post("/admin/mode", summary="切换 测试/正式 模式")
async def admin_mode(
    req: ModeRequest,
    token: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    conn = _conn()
    try:
        _require_admin(conn, token, authorization)
        want = req.mode.strip().lower()
        if want not in ("test", "live"):
            raise HTTPException(status_code=400, detail="mode 只能是 test 或 live")
        prev = _mode(conn)
        _set_cfg(conn, "mode", want)
        return {"ok": True, "mode": want, "previous": prev}
    finally:
        conn.close()


@router.post("/admin/reset", summary="清空牌池(测试用)")
async def admin_reset(
    token: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    conn = _conn()
    try:
        _require_admin(conn, token, authorization)
        n = conn.execute("SELECT COUNT(*) c FROM wheel_draws").fetchone()["c"]
        conn.execute("DELETE FROM wheel_draws")
        _set_cfg(conn, "last_reset_at", _now())
        conn.commit()
        return {"ok": True, "cleared": n}
    finally:
        conn.close()


@router.post("/admin/undo", summary="撤销某个名字的抽卡记录")
async def admin_undo(
    req: UndoRequest,
    token: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
):
    conn = _conn()
    try:
        _require_admin(conn, token, authorization)
        key = _name_key(req.name)
        row = conn.execute(
            "SELECT id, name, card FROM wheel_draws WHERE name_key = ?", (key,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="没有这个名字的记录")
        conn.execute("DELETE FROM wheel_draws WHERE id = ?", (row["id"],))
        conn.commit()
        return {"ok": True, "removed": {"name": row["name"], "card": row["card"]}}
    finally:
        conn.close()
