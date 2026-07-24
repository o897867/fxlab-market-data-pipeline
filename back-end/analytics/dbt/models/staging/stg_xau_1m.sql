-- XAU/USD 1 分钟 K 线的 staging 层：
-- 只做类型转换与重命名，把毫秒 Unix 时间戳转成 UTC 时间与交易日。
-- 不做任何聚合，保持 1 行 = 1 根 1m K 线的粒度。

with source as (

    select * from {{ source('raw', 'xau_candles_1m') }}

),

renamed as (

    select
        open_time                              as open_time_ms,
        -- 毫秒 Unix -> UTC timestamp
        epoch_ms(open_time)                    as bar_ts,
        -- 交易日（UTC 日期），后续按此聚合到日级
        cast(epoch_ms(open_time) as date)      as trade_date,
        open                                   as open_price,
        high                                   as high_price,
        low                                    as low_price,
        close                                  as close_price,
        volume                                 as volume
    from source
    -- 防御性过滤：剔除非正价格的脏数据（不影响正常 K 线）
    where close > 0
      and open > 0

)

select * from renamed
