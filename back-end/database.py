#!/usr/bin/env python3
"""
数据库连接和初始化管理
"""

import sqlite3
import logging
from pathlib import Path
from config import DATABASE_PATH

logger = logging.getLogger(__name__)

def get_db_connection():
    """获取数据库连接"""
    conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row  # This makes rows behave like dictionaries
    return conn

def init_database():
    """初始化数据库表"""
    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # 杠杆交易持仓
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS leverage_positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_email TEXT NOT NULL,
                symbol TEXT NOT NULL,
                position_type TEXT NOT NULL,
                entry_price REAL NOT NULL,
                position_size REAL NOT NULL,
                leverage REAL NOT NULL,
                stop_loss REAL,
                take_profit REAL,
                current_pnl REAL DEFAULT 0,
                is_open INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                closed_at TIMESTAMP,
                exit_price REAL
            )
        """)

        # 杠杆交易历史
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS leverage_trade_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_email TEXT NOT NULL,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                price REAL NOT NULL,
                quantity REAL NOT NULL,
                leverage REAL NOT NULL,
                pnl REAL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 杠杆分析记录
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS leverage_analysis (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_email TEXT NOT NULL,
                symbol TEXT NOT NULL,
                entry_price REAL NOT NULL,
                target_price REAL NOT NULL,
                stop_loss REAL NOT NULL,
                position_size REAL NOT NULL,
                leverage REAL NOT NULL,
                max_profit REAL NOT NULL,
                max_loss REAL NOT NULL,
                risk_reward_ratio REAL NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 金融新闻表（InsightSentry 新闻推送 + ChatGPT 总结）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS financial_news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                news_id TEXT UNIQUE,
                title TEXT NOT NULL,
                content TEXT,
                summary TEXT,
                summary_cn TEXT,
                source TEXT,
                url TEXT,
                published_at TIMESTAMP,
                received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                symbols TEXT,
                sentiment TEXT,
                impact_level TEXT,
                raw_data TEXT
            )
        """)

        # 创建索引
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_leverage_positions_user ON leverage_positions (user_email)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_leverage_history_user ON leverage_trade_history (user_email)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_leverage_analysis_user ON leverage_analysis (user_email)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_financial_news_published ON financial_news (published_at DESC)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_financial_news_news_id ON financial_news (news_id)')

        conn.commit()
        logger.info("核心数据库表初始化完成")

        # 检查并添加缺失的列
        _update_schema(cursor, conn)

    except Exception as e:
        logger.error(f"数据库初始化失败: {e}")
        conn.rollback()
        raise
    finally:
        conn.close()

def _update_schema(cursor, conn):
    """更新数据库架构，添加缺失的列。

    历史上这里负责给旧的 cfd_brokers 表补列；该表已废弃删除，
    目前无需任何架构迁移，保留此钩子以便将来扩展。
    """
    return

def init_legacy_tables():
    """初始化Legacy功能表 (仅在启用Legacy功能时调用)"""
    conn = get_db_connection()
    cursor = conn.cursor()

    try:
        # ShopBack相关表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS stores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                url TEXT NOT NULL,
                category TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ETH相关表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS eth_candles_3m (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,
                open_price REAL NOT NULL,
                high_price REAL NOT NULL,
                low_price REAL NOT NULL,
                close_price REAL NOT NULL,
                volume REAL NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS eth_predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,
                current_price REAL NOT NULL,
                predicted_price_1h REAL NOT NULL,
                predicted_price_4h REAL NOT NULL,
                predicted_price_24h REAL NOT NULL,
                confidence_score REAL NOT NULL,
                model_version TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # XAU (Gold) 相关表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS xau_candles_1m (
                open_time INTEGER PRIMARY KEY,
                open REAL,
                high REAL,
                low REAL,
                close REAL,
                volume REAL
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_xau_candles_open_time
            ON xau_candles_1m(open_time DESC)
        """)

        conn.commit()
        logger.info("Legacy数据库表初始化完成")

    except Exception as e:
        logger.error(f"Legacy数据库初始化失败: {e}")
        conn.rollback()
        raise
    finally:
        conn.close()

def check_database_health():
    """检查数据库健康状态"""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # 轻量探针：确认核心新闻表可读（cfd_brokers 已废弃，不再作为健康指标）
        cursor.execute("SELECT COUNT(*) FROM financial_news")
        news_count = cursor.fetchone()[0]

        try:
            cursor.execute("SELECT COUNT(*) FROM leverage_positions WHERE is_open = 1")
            active_positions = cursor.fetchone()[0]
        except sqlite3.OperationalError:
            # 如果leverage_positions表不存在或列不存在，返回0
            active_positions = 0

        conn.close()

        return {
            "status": "healthy",
            "news_count": news_count,
            "active_positions": active_positions
        }

    except Exception as e:
        logger.error(f"数据库健康检查失败: {e}")
        return {
            "status": "error",
            "error": str(e)
        }