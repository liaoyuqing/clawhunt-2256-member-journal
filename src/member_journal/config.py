"""数据库连接配置：URL 只从环境变量读取，绝不写死在代码或配置文件里。"""

from __future__ import annotations

import os

from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import NullPool

DEFAULT_ENV_KEY = "MEMBER_JOURNAL_DATABASE_URL"


def get_database_url(env_key: str = DEFAULT_ENV_KEY) -> str:
    """从环境变量取 SQLAlchemy URL；缺失时抛出明确错误。"""
    url = os.environ.get(env_key)
    if not url:
        raise RuntimeError(
            f"未设置环境变量 {env_key}，请先导出数据库连接串再运行"
        )
    return url


def create_db_engine(
    url: str | None = None,
    env_key: str = DEFAULT_ENV_KEY,
) -> Engine:
    """创建引擎；测试场景用 NullPool，避免连接池残留影响 DROP SCHEMA。"""
    return create_engine(
        url or get_database_url(env_key),
        poolclass=NullPool,
        future=True,
    )
