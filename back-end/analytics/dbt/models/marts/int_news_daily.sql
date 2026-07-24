-- 中间层：把黄金相关、已标注情绪的新闻聚合到日级情绪画像。
-- 粒度 = 1 行 / 有黄金相关新闻的交易日。
--
-- 指标定义：
--   n_pos/n_neu/n_neg : 当天三类情绪的新闻条数（事件强度）
--   n_total           : 当天黄金相关已标注新闻总条数
--   net_sentiment     : 净情绪得分 = (n_pos - n_neg) / n_total，取值 [-1, 1]
--   dominant_sentiment: 当天主导情绪（pos/neg/neu 中条数最多者）

with news as (

    select *
    from {{ ref('stg_news') }}
    where is_labeled = true
      and is_gold_relevant = true
      and published_date >= cast('{{ var("analysis_start_date") }}' as date)

),

agg as (

    select
        published_date                                              as event_date,
        count(*)                                                    as n_total,
        count(*) filter (where sentiment = 'positive')             as n_pos,
        count(*) filter (where sentiment = 'neutral')              as n_neu,
        count(*) filter (where sentiment = 'negative')             as n_neg
    from news
    group by published_date

),

scored as (

    select
        event_date,
        n_total,
        n_pos,
        n_neu,
        n_neg,
        -- 净情绪得分 [-1, 1]
        (n_pos - n_neg) * 1.0 / nullif(n_total, 0)                 as net_sentiment,
        -- 主导情绪
        case
            when n_neg >= n_pos and n_neg >= n_neu then 'negative'
            when n_pos >= n_neu                    then 'positive'
            else 'neutral'
        end                                                        as dominant_sentiment
    from agg
    -- 事件有效性门槛：当天黄金相关新闻条数足够
    where n_total >= {{ var('min_articles_per_day') }}

)

select * from scored
