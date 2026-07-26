"""美联储流动性监控 API —— 前端「流动性浮标」面板用。

读 collect_liquidity 落的表(liquidity_weekly / rate_corridor)+ liquidity_interpret 的
确定性结论,一次性返回:周频序列(画图/组件卡)+ 最新走廊利率 + 算好的解读。
纯读库,不调 LLM、不打外部 API。
"""
import os
import sqlite3

from fastapi import APIRouter, HTTPException

import liquidity_interpret

router = APIRouter(prefix="/api/liquidity", tags=["Liquidity"])
DB_PATH = os.getenv("DATABASE_PATH", "/root/shopback/ShopBack_PP/back-end/shopback_data.db")


@router.get("/snapshot")
async def snapshot(weeks: int = 60):
    """净流动性周频序列 + 最新利率走廊 + 确定性解读。weeks=回看周数。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT week_date, walcl, tga, rrp, reserves, net_liquidity "
            "FROM liquidity_weekly WHERE net_liquidity IS NOT NULL "
            "ORDER BY week_date DESC LIMIT ?", (weeks,)).fetchall()
        cor = conn.execute(
            "SELECT obs_date, target_upper, target_lower, effr, sofr, iorb, rrp_rate, "
            "sofr_vs_iorb_bp, effr_in_corridor FROM rate_corridor "
            "WHERE sofr IS NOT NULL AND iorb IS NOT NULL ORDER BY obs_date DESC LIMIT 1").fetchone()
    finally:
        conn.close()

    if not rows:
        raise HTTPException(503, "流动性数据暂不可用(尚未采集)")

    weekly = [dict(r) for r in reversed(rows)]            # 升序,画图用
    rates = dict(cor) if cor else None
    concl = liquidity_interpret.interpret()               # 确定性解读(周频+走廊)
    return {"weekly": weekly, "rates": rates,
            "interpret": concl, "unit": "USD_TN_from_billions"}
