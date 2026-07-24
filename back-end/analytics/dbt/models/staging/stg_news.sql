-- 金融新闻的 staging 层：
-- 类型转换 + 情绪标签规范化 + 「黄金相关」标记。
-- 粒度保持 1 行 = 1 条新闻；相关性/情绪过滤留给下游 mart，staging 只打标不丢数据。

with source as (

    select * from {{ source('raw', 'financial_news') }}

),

cleaned as (

    select
        id                                          as news_id,
        title,
        category,
        -- published_at 在 SQLite 里声明为 TIMESTAMP，DuckDB 的 sqlite_scanner
        -- 已自动把底层秒级 Unix 整数识别成 TIMESTAMP，无需再套 to_timestamp。
        published_at                                as published_ts,
        cast(published_at as date)                  as published_date,

        -- 情绪规范化：只认三类，其余（含空串）置为 null，下游用 is_labeled 过滤
        case
            when lower(trim(sentiment)) in ('positive', 'neutral', 'negative')
                then lower(trim(sentiment))
            else null
        end                                         as sentiment,

        -- 是否已标注情绪
        case
            when lower(trim(sentiment)) in ('positive', 'neutral', 'negative')
                then true
            else false
        end                                         as is_labeled,

        -- 黄金相关性标记（category + 标题关键词，纯规则、可复现）：
        --   1) 宏观/贵金属类目；2) 标题命中黄金/美元/利率/通胀/美联储等关键词
        case
            when category in (
                'precious_metals', 'monetary_policy', 'central_banks',
                'forex', 'bonds', 'market_indices'
            ) then true
            when regexp_matches(
                lower(coalesce(title, '')),
                'gold|xau|bullion|fed|fomc|inflation|cpi|ppi|dollar|treasury|yield|rate cut|rate hike|interest rate'
            ) then true
            else false
        end                                         as is_gold_relevant

    from source
    where published_at is not null

)

select * from cleaned
