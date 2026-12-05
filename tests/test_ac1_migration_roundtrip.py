"""AC1：迁移可升可降，alembic check 无漂移。

判定路径：
  1) alembic upgrade head  -> 建出 3 张表 + 2 个枚举类型
  2) alembic downgrade base -> 表与枚举类型全部消失
  3) alembic upgrade head  -> 再次建出同样的结构
  4) alembic check         -> 报告 No new upgrade operations detected（无漂移）

全程在独立 schema 内执行，跑完自动清理，不影响其它工单的库内容。
"""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.pool import NullPool

from conftest import _alembic_config, _drop_schema, _schema_engine

pytestmark = pytest.mark.ac1

AC1_SCHEMA = "review_2256_ac1"


@pytest.fixture(scope="module")
def ac1_schema(pg_url):
    """独立 schema：供本模块自由 upgrade/downgrade，不影响其它用例。"""
    _drop_schema(pg_url, AC1_SCHEMA)
    os.environ["MEMBER_JOURNAL_SCHEMA"] = AC1_SCHEMA
    yield AC1_SCHEMA
    os.environ.pop("MEMBER_JOURNAL_SCHEMA", None)
    _drop_schema(pg_url, AC1_SCHEMA)


def _table_names(conn, schema: str) -> set[str]:
    rows = conn.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = :s"),
        {"s": schema},
    ).fetchall()
    return {r[0] for r in rows}


def _enum_names(conn, schema: str) -> set[str]:
    """列出指定 schema 下的枚举类型（必须按 schema 限定，共享库里有其它单子的同名类型）。"""
    rows = conn.execute(
        text(
            "SELECT t.typname FROM pg_type t "
            "JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE t.typtype = 'e' AND n.nspname = :s"
        ),
        {"s": schema},
    ).fetchall()
    return {r[0] for r in rows}


def _run(cmd: str, cfg: Config) -> str:
    """在当前 schema 下执行 alembic 命令并返回其标准输出。"""
    from io import StringIO

    buf = StringIO()
    old = cfg.stdout
    cfg.stdout = buf
    try:
        if cmd == "upgrade":
            command.upgrade(cfg, "head")
        elif cmd == "downgrade":
            command.downgrade(cfg, "base")
        elif cmd == "check":
            command.check(cfg)
        else:  # pragma: no cover
            raise ValueError(cmd)
    finally:
        cfg.stdout = old
    return buf.getvalue()


def test_upgrade_downgrade_upgrade_and_alembic_check(ac1_schema, pg_url):
    """完整跑一遍：升级 → 降级 → 再升级 → alembic check 无漂移。"""
    schema = ac1_schema
    cfg = _alembic_config()
    engine = _schema_engine(pg_url, schema)
    try:
        # --- 1) upgrade head ---
        _run("upgrade", cfg)
        with engine.connect() as conn:
            tables = _table_names(conn, schema)
            assert {"member_posts", "member_post_images", "member_post_likes"} <= tables
            enums = _enum_names(conn, schema)
            assert "member_post_status" in enums
            assert "member_post_sec_check_status" in enums

        # --- 2) downgrade base ---
        _run("downgrade", cfg)
        with engine.connect() as conn:
            tables = _table_names(conn, schema)
            assert "member_posts" not in tables
            assert "member_post_images" not in tables
            assert "member_post_likes" not in tables
            enums = _enum_names(conn, schema)
            assert "member_post_status" not in enums
            assert "member_post_sec_check_status" not in enums

        # --- 3) upgrade head again ---
        _run("upgrade", cfg)
        with engine.connect() as conn:
            tables = _table_names(conn, schema)
            assert {"member_posts", "member_post_images", "member_post_likes"} <= tables

        # --- 4) alembic check：无漂移 ---
        out = _run("check", cfg)
        assert "No new upgrade operations detected" in out, out
    finally:
        engine.dispose()


def test_alembic_check_clean_on_session_schema(pg_engine, schema_name, pg_url):
    """会话级 schema（已 upgrade head）上 alembic check 同样无漂移。"""
    os.environ["MEMBER_JOURNAL_SCHEMA"] = schema_name
    cfg = _alembic_config()
    engine = _schema_engine(pg_url, schema_name)
    try:
        out = _run("check", cfg)
        assert "No new upgrade operations detected" in out, out
    finally:
        engine.dispose()
