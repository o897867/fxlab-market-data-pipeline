"""
每日归因日报 · daily_brief.py

第 3 步分发闭环 —— 完整链路(cron 每天早上跑一次):
    collect_price incremental(拉最新小时线,含盘后)
      → 定位最近交易日
      → news_link 时间对齐 → Tier1 归因(Opus 4.7 + thinking,落 attributions)
      → 冲突检测器(纯代码)标出「值得二次验证」的
      → 对被标的升级 Tier2 调查(Opus 自主查证据,最多 MAX_INVESTIGATIONS 条)
      → 格式化日报(标注调查痕迹:哪条升级了、改判成什么)
      → Telegram 推送 + 记录当日 token 成本
任一步异常 → send_alert 告警。

红线沿用 attribution/investigate:只归因已发生、不预测方向、不给建议。
"""
import re
import sys
import sqlite3
import traceback
from pathlib import Path

import collect_price
import collect_liquidity
import anomaly
import news_link
import attribution
import conflict_detector
import investigate
import option_signals
import notify
import llm

import watchlist
WATCHLIST = watchlist.WATCHLIST
BENCH = set(watchlist.BENCH)
MAX_INVESTIGATIONS = 3   # 每天最多升级几条调查(封顶成本/延迟;flag 罕见,大盘日才可能多)

PATTERN_CN = {"idiosyncratic": "个股事件", "sector": "板块事件", "market": "大盘事件", "unclear": "待定"}
CONF_CN = {"high": "高", "medium": "中", "low": "低"}
SESSION_CN = {"pre": "盘前", "regular": "盘中", "post": "盘后", "overnight": "隔夜"}
OUTCOME_CN = {"confirmed": "维持原判", "revised": "改判", "refuted": "驳回", "still_insufficient": "仍不足"}


def latest_trade_date() -> str | None:
    conn = anomaly.get_conn()
    try:
        row = conn.execute(
            "SELECT MAX(trade_date) FROM price_bars WHERE symbol NOT IN ('NQ1!','ES1!')"
        ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _reasoning_lines(a: dict) -> list[str]:
    """常态/异常/判断源头/证伪源头 —— 全是确定性数据,零 LLM。"""
    out = []
    ret = (a.get("ret_full") or 0) * 100
    sig, bz, diff = a.get("sigma_effective"), a.get("benchmark_z"), a.get("diffuseness")
    if sig:
        out.append(f"   常态±{sig*100:.1f}% → 异常{ret:+.1f}%({abs(a.get('z_score') or 0):.1f}σ)")
    if a.get("peak_session"):
        ps = SESSION_CN.get(a["peak_session"], a["peak_session"])
        off = a.get("catalyst_offset_min")
        tail = f"催化新闻{off:+.0f}min发布" if off is not None else "催化新闻"
        out.append(f"   判断源头: {ps}段 · {tail}")
    fal = []
    if bz is not None:
        fal.append(f"大盘z{bz:+.1f}" + ("(系统性,需按大盘解读)" if abs(bz) >= 1.75 else "(平静→排除大盘)"))
    if diff is not None:
        fal.append(f"弥散{diff}" + ("(高→板块特征)" if diff >= 3.5 else "(仅涉本股→排除板块)" if diff <= 2.2 else "(混合)"))
    if fal:
        out.append(f"   证伪源头: {' · '.join(fal)}")
    return out


def _ref_close(conn, symbol: str, date: str) -> float | None:
    """当日正股真实收盘(price_bars 最后一根 close)——用于交叉核对期权快照 underlying。"""
    row = conn.execute(
        "SELECT close FROM price_bars WHERE symbol=? AND trade_date=? ORDER BY ts DESC LIMIT 1",
        (symbol, date)).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def run_pipeline(date: str):
    """跑完整链路,返回挂好 Tier1 + 冲突flag + Tier2调查 + 期权维度的结果列表。"""
    linked = news_link.link_scan(WATCHLIST, trade_date=date)   # 仅异动
    cohort = [x for x in linked if x["symbol"] not in BENCH]

    conn = sqlite3.connect(anomaly.DB_PATH)
    attribution.init_db(conn)
    results = []
    try:
        for r in linked:
            a = attribution.attribute(r)          # Tier1(Opus 4.7)
            attribution.persist(conn, a)
            conf = conflict_detector.detect_conflicts(a, r, cohort)
            a["_inv_flags"] = [c["type"] for c in conf["investigation"]]
            a["_comp_flags"] = [c["type"] for c in conf["compliance"]]
            # 期权维度(纯确定性,不经 LLM;只对个股,拿正股真实收盘交叉核对快照)
            if a["symbol"] not in BENCH:
                try:
                    a["_opt"] = option_signals.compute(
                        a["symbol"], date, ref_price=_ref_close(conn, a["symbol"], date))
                except Exception as e:  # noqa: BLE001 — 期权维度失败不该拖垮日报
                    a["_opt"] = {"available": False, "error": f"{type(e).__name__}: {e}"}
            results.append(a)
    finally:
        conn.close()

    # Tier2 调查:被标的个股,按 |z| 排序,封顶 MAX_INVESTIGATIONS 条
    flagged = [a for a in results if a["symbol"] not in BENCH and a["_inv_flags"]]
    flagged.sort(key=lambda a: -abs(a.get("z_score") or 0))
    for a in flagged[:MAX_INVESTIGATIONS]:
        case = {"symbol": a["symbol"], "date": date, "flags": a["_inv_flags"],
                "tier1": {"pattern": a.get("pattern"), "confidence": a.get("confidence"),
                          "primary_cause": a.get("primary_cause")}}
        try:
            a["_inv"] = investigate.investigate(case)
        except Exception as e:  # noqa: BLE001 — 单条调查失败不该拖垮整份日报
            a["_inv"] = {"error": f"{type(e).__name__}: {e}"}
    return results


def format_brief(date: str, results: list[dict]) -> str:
    stocks = [a for a in results if a["symbol"] not in BENCH]
    bench = [a for a in results if a["symbol"] in BENCH]
    n_inv = sum(1 for a in stocks if a.get("_inv", {}).get("verdict"))
    n_revised = sum(1 for a in stocks
                    if (a.get("_inv", {}).get("verdict") or {}).get("outcome") in ("revised", "refuted"))

    lines = [f"*异动归因 · {date}*  _(Opus 4.7)_"]
    if bench:
        tags = [f"{b['symbol']} z={b['z_score']:+.1f}" for b in bench if b.get("z_score") is not None]
        if tags:
            lines.append(f"_大盘: {' , '.join(tags)}_")
    if not stocks:
        lines.append("\n今日无个股异动。")
        return "\n".join(lines)

    lines.append("")
    for a in sorted(stocks, key=lambda x: -abs(x.get("z_score") or 0)):
        ret = (a.get("ret_full") or 0) * 100
        arrow = "▲" if ret > 0 else "▼"
        pat_cn = PATTERN_CN.get(a.get("pattern"), a.get("pattern") or "?")
        conf_cn = CONF_CN.get(a.get("confidence"), "")
        head = f"{arrow} *{a['symbol']}*  {ret:+.1f}%   z={a.get('z_score', 0):+.1f}   「{pat_cn}」"
        if conf_cn:
            head += f"置信{conf_cn}"
        lines.append(head)

        if a.get("insufficient_info"):
            lines.append("   _库内新闻与联网补搜均未找到可支撑的证据,未归因_"
                         if a.get("evidence_tier") == "none" and a.get("web_searches")
                         else "   _候选新闻不足,未归因_")
        elif a.get("primary_cause"):
            lines.extend(_reasoning_lines(a))
            lines.append(f"   {a['primary_cause']}")
            # 证据来自联网补搜 —— 强度弱于库内新闻,显式标注来源域名供人工复核
            if a.get("evidence_tier") == "web":
                doms = []
                for q in (a.get("web_quotes") or []):
                    d = re.sub(r"^https?://(www\.)?", "", q.get("url", "")).split("/")[0]
                    if d and d not in doms:
                        doms.append(d)
                lines.append(f"   🌐 _证据来自联网补搜(库内无匹配新闻):{'、'.join(doms) or '见记录'}_")

        # 期权维度(意外/已预期 + crush 指纹 + OI 墙)—— 独立于新闻归因,即便信息不足也给
        opt = a.get("_opt")
        if opt and opt.get("phrase"):
            lines.append(f"   🎯 {opt['phrase']}")

        # 合规红线
        rl = []
        if a.get("redline_advice"):
            rl.append("建议")
        if a.get("redline_forward"):
            rl.append("前瞻")
        if a.get("number_flag"):
            rl.append("数字存疑")
        if rl:
            lines.append(f"   ⚠️ {'/'.join(rl)}(已标记,勿直接采信)")

        # Tier2 调查痕迹 —— 判断 Tier2 值不值的每日观察窗口
        inv = a.get("_inv")
        if inv:
            if inv.get("error"):
                lines.append(f"   🔬 调查异常: {inv['error']}")
            elif inv.get("verdict"):
                v = inv["verdict"]
                oc = OUTCOME_CN.get(v.get("outcome"), v.get("outcome"))
                cap = "·触顶未收敛" if inv.get("hit_cap") else ""
                lines.append(f"   🔬 已调查({','.join(a['_inv_flags'])},{inv.get('rounds')}轮{cap})→ {oc}")
                if v.get("outcome") in ("revised", "refuted"):
                    vp = PATTERN_CN.get(v.get("pattern"), v.get("pattern"))
                    lines.append(f"      改判「{vp}」({CONF_CN.get(v.get('confidence'), '')}): {v.get('primary_cause')}")
        lines.append("")

    lines.append(f"_调查 {n_inv} 条 · 改判 {n_revised} 条 · 仅客观归因,不含方向判断或操作建议。_")
    return "\n".join(lines)


def save_latest(date: str, brief: str, results: list[dict] | None = None) -> None:
    """把最新日报存文件,供 Telegram /latest 手动触发时零成本取用(不重跑 Opus)。
    休市/无个股异动的空日报**不覆盖**缓存——保证 /latest 永远返回最近一份「有内容的」日报,
    而不是今天没开市的空结果。"""
    if results is not None:
        stocks = [a for a in results if a["symbol"] not in BENCH]
        if not stocks:
            return                         # 无个股异动 → 保留上一份有内容的缓存
    p = Path(__file__).parent / "logs" / "latest_brief.txt"
    p.parent.mkdir(exist_ok=True)
    p.write_text(f"{brief}\n\n_（最新一期 · 交易日 {date}）_", encoding="utf-8")


def _log_cost(date: str) -> dict:
    """把当日实际 token 消耗(Tier1+Tier2 合计)追加到 logs/attribution_cost.csv。"""
    r = llm.cost_report()
    p = Path(__file__).parent / "logs" / "attribution_cost.csv"
    p.parent.mkdir(exist_ok=True)
    new = not p.exists()
    with open(p, "a") as f:
        if new:
            f.write("trade_date,calls,input_tok,output_tok,usd\n")
        f.write(f"{date},{r['calls']},{r['input']},{r['output']},{r['usd']}\n")
    return r


def main():
    try:
        collect_price.collect("incremental", collect_price.WATCHLIST)
        # 流动性数据先落库(FRED 10 series + NY Fed SRF),供解读层/推送用;失败不拖垮日报
        try:
            lq = collect_liquidity.collect("incremental")
            print(f"[daily_brief] liquidity: weekly {lq['weekly']} · corridor {lq['corridor']} · srf {lq['srf']}")
            # 线1 日频触发 + 线2 周报(独立 Telegram 消息,与个股日报分开)
            import liquidity_push
            lp = liquidity_push.run(send=True)
            print(f"[daily_brief] liquidity_push: {lp}")
        except Exception as e:  # noqa: BLE001
            notify.send_alert(f"流动性采集/推送 失败(不阻塞日报): {type(e).__name__}: {e}")
        date = latest_trade_date()
        if not date:
            notify.send_alert("price_bars 无数据,无法生成日报")
            return

        results = run_pipeline(date)
        brief = format_brief(date, results)
        save_latest(date, brief, results)   # 缓存供 /latest;空日报不覆盖
        sent = notify.send_brief(brief)
        cost = _log_cost(date)
        print(f"[daily_brief] date={date} anomalies={len(results)} sent={sent} "
              f"cost=${cost['usd']}({cost['calls']}调用)")

    except Exception as e:
        tb = traceback.format_exc()[-600:]
        notify.send_alert(f"daily_brief 失败: {type(e).__name__}: {e}\n{tb}")
        print(tb, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
