"""Alembic 环境配置。

设计要点：
  1) 连接串只从环境变量读取（MEMBER_JOURNAL_DATABASE_URL，或兼容的 PG16_URL），
     仓库与配置文件里不保存任何口令；
  2) 可选环境变量 MEMBER_JOURNAL_SCHEMA 把表放进指定 schema（隔离验收 / 并行调试）；
     版本表 alembic_version 也落在同一 schema（随 search_path），清理 schema 时一并删除；
     该 schema 通过连接参数 search_path 生效，于是 SQLAlchemy 的 default_schema_name
     就是该 schema，Alembic 只反射这个 schema，不会把同库其它 schema 的表算成漂移；
  3) include_schemas 保持关闭（Alembic 一旦打开就会反射全库所有 schema，
     在共享测试库上会产生大量假漂移）。
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "src")
)

from member_journal.models import Base  # noqa: E402

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

URL_ENV_KEYS = ("MEMBER_JOURNAL_DATABASE_URL", "PG16_URL")
SCHEMA_ENV_KEY = "MEMBER_JOURNAL_SCHEMA"


def get_database_url() -> str:
    """从环境变量取数据库连接串（仓库内不落盘任何口令）。"""
    for key in URL_ENV_KEYS:
        url = os.environ.get(key)
        if url:
            return url
    raise RuntimeError(
        "未设置数据库连接串：请导出 MEMBER_JOURNAL_DATABASE_URL（可选兼容 PG16_URL）"
    )


def get_schema() -> str | None:
    """目标 schema（可选）；None 表示使用连接默认的 public。"""
    schema = os.environ.get(SCHEMA_ENV_KEY)
    return schema or None


def build_engine(url: str, schema: str | None):
    """构造引擎；指定 schema 时用连接参数设置 search_path。"""
    connect_args = {}
    if schema:
        connect_args["options"] = f"-c search_path={schema}"
    return create_engine(url, poolclass=pool.NullPool, connect_args=connect_args)


def run_migrations_offline() -> None:
    """离线模式：只输出 SQL，不连库。"""
    url = get_database_url()
    schema = get_schema()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        default_schema=schema,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：连库执行迁移。"""
    url = get_database_url()
    schema = get_schema()
    connectable = build_engine(url, schema)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
                default_schema=schema,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
