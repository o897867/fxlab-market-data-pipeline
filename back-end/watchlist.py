"""
集中式监控清单 · watchlist.py

加/删票**只改这里**,全流水线(collect_price / anomaly 检测 / attribution /
conflict_detector / investigate / calibrate / backtest / daily_brief)import 它。

加票三步:①这里 _STOCKS 加一行(带前缀代码, 裸代码)
        ②`python collect_price.py backfill --symbols EXCHANGE:CODE`(回填90天价格)
        ③news_filters.json 的 symbol_filters 加裸代码(否则归因抓不到该票新闻)
价格侧回填后秒生效;新闻侧只对往后的新闻生效(历史新闻没抓过→回填异动会 insufficient_info)。
"""

# (带交易所前缀的代码, 裸代码)。裸代码 = 剥前缀大写,也是 price_bars 入库后的 symbol。
_STOCKS = [
    ("NASDAQ:MU", "MU"),
    ("NYSE:ORCL", "ORCL"),
    ("NASDAQ:SMCI", "SMCI"),
    ("NASDAQ:GOOGL", "GOOGL"),
    ("NASDAQ:META", "META"),
    ("NASDAQ:AMD", "AMD"),
    ("NASDAQ:NVDA", "NVDA"),
    ("NYSE:V", "V"),            # Visa
    ("NASDAQ:MDB", "MDB"),      # MongoDB
    ("NASDAQ:SPCX", "SPCX"),    # SpaceX(可交易凭证)
]

# 大盘基准(不作个股归因,只当上下文 / 剥 beta)
_BENCH = [
    ("CME_MINI:NQ1!", "NQ1!"),   # 纳指 100 期货(主基准)
    ("CME_MINI:ES1!", "ES1!"),   # 标普 500 期货
]

STOCK_CODES = [c for c, _ in _STOCKS]              # 带前缀,采集用
STOCKS = [b for _, b in _STOCKS]                   # 裸代码(个股)
BENCH = [b for _, b in _BENCH]                     # ["NQ1!", "ES1!"]
COLLECT = STOCK_CODES + [c for c, _ in _BENCH]     # collect_price 全量(带前缀)
WATCHLIST = STOCKS + BENCH                         # 检测/归因(裸,含基准)
