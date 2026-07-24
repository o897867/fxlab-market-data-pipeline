-- 中间层：把 1 分钟 K 线聚合到「每日已实现波动率」，并预计算事件研究所需的
-- 前/后观测窗口波动率与滚动基线。粒度 = 1 行 / 交易日。
--
-- 关键指标定义（详见 _marts__models.yml 文档）：
--   realized_vol  : 日内已实现波动率 = sqrt( Σ r_i^2 )，r_i 为相邻 1m 对数收益。
--                   这是事件研究里 t=0 当天的波动率水平。
--   baseline_vol  : 「预期波动率」基线 = 估计窗口 [t-25, t-6] 的 realized_vol 均值，
--                   留 5 个交易日 gap 避免事件本身污染基线。
--   rv_fwd_Nd     : 事件后 N 个交易日（含/不含当天见下）的 realized_vol 均值。
--   rv_pre_Nd     : 事件前 N 个交易日的 realized_vol 均值。
-- 窗口一律按「交易日序号」而非自然日计算，自动跳过周末/休市缺口。

with bars as (

    select * from {{ ref('stg_xau_1m') }}

),

-- 1) 计算每根 1m K 线相对前一根的对数收益（按交易日内排序）
intraday_returns as (

    select
        trade_date,
        bar_ts,
        close_price,
        volume,
        ln(
            close_price
            / nullif(lag(close_price) over (
                partition by trade_date order by bar_ts
              ), 0)
        ) as log_return
    from bars

),

-- 2) 聚合到交易日：已实现波动率、日收益、成交量、K 线根数
daily as (

    select
        trade_date,
        sqrt(sum(power(log_return, 2)))                          as realized_vol,
        ln(
            max(close_price) filter (where rn_desc = 1)
            / nullif(max(close_price) filter (where rn_asc = 1), 0)
        )                                                        as daily_log_return,
        sum(volume)                                              as daily_volume,
        count(*)                                                 as bar_count
    from (
        select
            *,
            row_number() over (partition by trade_date order by bar_ts asc)  as rn_asc,
            row_number() over (partition by trade_date order by bar_ts desc) as rn_desc
        from intraday_returns
    ) t
    group by trade_date
    -- 过滤数据不足的交易日（半日市 / 缺口）
    having count(*) >= {{ var('min_bars_per_day') }}

),

-- 3) 给每个交易日排一个连续序号，窗口计算基于序号偏移（跳过休市日）
indexed as (

    select
        *,
        row_number() over (order by trade_date) as day_idx
    from daily

),

-- 4) 预计算前后窗口波动率与滚动基线
windowed as (

    select
        trade_date,
        day_idx,
        realized_vol,
        daily_log_return,
        daily_volume,
        bar_count,

        -- 滚动基线：估计窗口 [t-25, t-6] 的 realized_vol 均值
        avg(realized_vol) over (
            order by day_idx
            rows between {{ var('baseline_window_long') }} preceding
                     and {{ var('baseline_window_gap') }} preceding
        ) as baseline_vol,

        {% for n in var('event_windows') %}
        -- 事件后 {{ n }} 个交易日 realized_vol 均值
        avg(realized_vol) over (
            order by day_idx
            rows between 1 following and {{ n }} following
        ) as rv_fwd_{{ n }}d,
        -- 事件前 {{ n }} 个交易日 realized_vol 均值
        avg(realized_vol) over (
            order by day_idx
            rows between {{ n }} preceding and 1 preceding
        ) as rv_pre_{{ n }}d{{ "," if not loop.last }}
        {% endfor %}

    from indexed

)

select * from windowed
