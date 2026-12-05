"""pytest 全局夹具：在隔离 schema 中准备 PostgreSQL 16 数据库。

要点：
  · 连接串只从环境变量 MEMBER_JOURNAL_DATABASE_URL 读取，仓库里不存口令；
  · 每个测试会话使用独立 schema（默认 review_2256），跑完自动 DROP 清理；
  · 迁移由 Alembic 程序化调用（upgrade / downgrade / check），与命令行等价；
  · schema 通过连接参数 search_path 生效，Alembic 只反射该 schema。
"""

from __future__ import annotations

import os
import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_SCHEMA = os.environ.get("MEMBER_JOURNAL_TEST_SCHEMA", "review_2256")


def _database_url() -> str:
    url = os.environ.get("MEMBER_JOURNAL_DATABASE_URL") or os.environ.get(
        "PG16_URL"
    )
    if not url:
        pytest.skip(
            "未设置 MEMBER_JOURNAL_DATABASE_URL，跳过需要 PostgreSQL 的用例"
        )
    return url


def _alembic_config() -> Config:
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(REPO_ROOT, "migrations"))
    return cfg


def _drop_schema(url: str, schema: str) -> None:
    """删除并重建隔离 schema。"""
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS " + schema + " CASCADE"))
            conn.execute(text("CREATE SCHEMA " + schema))
            conn.commit()
    finally:
        engine.dispose()


def _schema_engine(url: str, schema: str):
    """构造绑定到指定 schema 的引擎（search_path 生效）。"""
    return create_engine(
        url,
        poolclass=NullPool,
        connect_args={"options": f"-c search_path={schema}"},
    )


@pytest.fixture(scope="session")
def pg_url() -> str:
    return _database_url()


@pytest.fixture(scope="session")
def pg_engine(pg_url: str):
    """在隔离 schema 中 upgrade head，返回绑定该 schema 的 Engine。"""
    _drop_schema(pg_url, TEST_SCHEMA)
    os.environ["MEMBER_JOURNAL_SCHEMA"] = TEST_SCHEMA

    command.upgrade(_alembic_config(), "head")

    engine = _schema_engine(pg_url, TEST_SCHEMA)
    try:
        yield engine
    finally:
        engine.dispose()
        _drop_schema(pg_url, TEST_SCHEMA)
        os.environ.pop("MEMBER_JOURNAL_SCHEMA", None)


@pytest.fixture(scope="session")
def schema_name() -> str:
    return TEST_SCHEMA


@pytest.fixture()
def db_session(pg_engine):
    """每个用例一个独立 Session（用例结束回滚）。"""
    connection = pg_engine.connect()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        connection.close()


@pytest.fixture()
def ids() -> dict:
    """一组固定的虚构 ID（全部为随机 UUID，不含任何真实个人信息）。"""
    return {
        "org_id": uuid.UUID("11111111-1111-4111-8111-111111111111"),
        "site_id": uuid.UUID("22222222-2222-4222-8222-222222222222"),
        "site_id_other": uuid.UUID("33333333-3333-4333-8333-333333333333"),
        "author_member_id": uuid.UUID("44444444-4444-4444-8444-444444444444"),
        "author_company_id": uuid.UUID("55555555-5555-4555-8555-555555555555"),
        "member_id": uuid.UUID("66666666-6666-4666-8666-666666666666"),
        "member_id_2": uuid.UUID("77777777-7777-4777-8777-777777777777"),
        "related_event_id": uuid.UUID("88888888-8888-4888-8888-888888888888"),
    }
