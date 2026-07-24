-- 事实宽表：事件研究的最终产物。
-- 粒度 = 1 行 / 一个事件日（既有黄金相关情绪新闻、又有有效金价波动率的交易日）。
-- t=0 即 event_date。每行携带情绪画像 + 前后窗口的（异常）已实现波动率 + 控制变量，
-- 可直接喂给 notebook 的 event study / 回归，以及 dashboard。
--
-- 异常波动率定义：
--   abn_rv_fwd_Nd     = rv_fwd_Nd - baseline_vol           （绝对异常，单位同 RV）
--   abn_rv_fwd_Nd_pct = (rv_fwd_Nd - baseline_vol)/baseline_vol  （相对异常，便于跨期比较）
-- baseline_vol 为事件前 [t-25, t-6] 的滚动 RV 均值（见 int_xau_daily_vol）。

with news as (

    select * from {{ ref('int_news_daily') }}

),

vol as (

    select * from {{ ref('int_xau_daily_vol') }}

),

joined as (

    select
        n.event_date,

        -- 情绪画像 / 事件强度
        n.dominant_sentiment,
        n.net_sentiment,
        n.n_total,
        n.n_pos,
        n.n_neu,
        n.n_neg,

        -- t=0 当天波动率与基线
        v.realized_vol                                   as rv_t0,
        v.baseline_vol,

        -- 控制变量
        v.daily_volume,
        v.daily_log_return,
        v.bar_count,

        {% for win in var('event_windows') %}
        -- ===== {{ win }} 交易日窗口 =====
        v.rv_fwd_{{ win }}d,
        v.rv_pre_{{ win }}d,
        (v.rv_fwd_{{ win }}d - v.baseline_vol)                                   as abn_rv_fwd_{{ win }}d,
        (v.rv_fwd_{{ win }}d - v.baseline_vol) / nullif(v.baseline_vol, 0)       as abn_rv_fwd_{{ win }}d_pct{{ "," if not loop.last }}
        {% endfor %}

    from news n
    inner join vol v
        on n.event_date = v.trade_date
    -- 只保留基线可计算（即前面有足够历史）的事件日
    where v.baseline_vol is not null

)

select * from joined
