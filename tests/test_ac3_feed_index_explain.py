"""AC3：按 site 查询已发布动态并按 published_at 倒序时，EXPLAIN 显示使用 ix_member_posts_feed 索引。

判定：
  · 在 PostgreSQL 16 上对信息流 SQL 执行 EXPLAIN，输出节点里出现 ix_member_posts_feed；
  · 校验索引列顺序与工单一致：(site_id, status, published_at DESC, id)；
  · 真实 EXPLAIN 输出由 scripts/collect_explain.py 采集并落在 docs/ 证据文件里。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from member_journal.models import MemberPost
from member_journal.enums import PostStatus

pytestmark = pytest.mark.ac3

FEED_INDEX = "ix_member_posts_feed"

FEED_SQL = text(
    "SELECT id, content, published_at "
    "FROM member_posts "
    "WHERE site_id = :site_id AND status = :status "
    "ORDER BY published_at DESC, id "
    "LIMIT 20"
)

# 说明：pg_class 是库级共享的，别的 schema 可能有同名索引，必须按当前 schema 限定，
# 否则在共享测试库上会串到别人的索引。
INDEX_COLS_SQL = text(
    "SELECT a.attname, "
    "  CASE WHEN (i.indoption[k] & 1) = 1 THEN 'DESC' ELSE 'ASC' END AS dir "
    "FROM pg_index i "
    "JOIN pg_class c ON c.oid = i.indexrelid "
    "CROSS JOIN LATERAL generate_subscripts(i.indkey, 1) AS k "
    "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[k] "
    "WHERE c.relname = :idx "
    "  AND c.relnamespace = current_schema()::regnamespace "
    "ORDER BY k"
)


def _seed(session, ids, count: int = 400) -> None:
    """灌入足量虚构已发布动态（400 行），让规划器倾向走索引。"""
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(count):
        published_at = base + timedelta(minutes=i)
        session.add(
            MemberPost(
                org_id=ids["org_id"],
                site_id=ids["site_id"],
                author_member_id=ids["author_member_id"],
                author_company_id=ids["author_company_id"],
                content=f"虚构动态 #{i}：用于验证信息流索引命中。",
                tags=["活动回顾"],
                status=PostStatus.PUBLISHED,
                published_at=published_at,
                created_by=1001,
            )
        )
    session.commit()


def _explain(session, sql, params) -> str:
    """执行 EXPLAIN 并把各行计划文本拼起来。"""
    rows = session.execute(text("EXPLAIN " + str(sql)), params).fetchall()
    return "\n".join(str(r[0]) for r in rows)


def test_explain_uses_feed_index(db_session, ids):
    """EXPLAIN 输出中包含 ix_member_posts_feed。"""
    session = db_session
    _seed(session, ids)
    session.execute(text("ANALYZE member_posts"))

    plan = _explain(
        session,
        FEED_SQL,
        {"site_id": ids["site_id"], "status": "published"},
    )
    assert FEED_INDEX in plan, f"EXPLAIN 未使用 {FEED_INDEX}，实际计划:\n{plan}"
    assert "Index Scan" in plan or "Index Only Scan" in plan


def test_index_columns_match_requirement(pg_engine, schema_name):
    """索引列顺序与工单要求一致：(site_id, status, published_at DESC, id)。"""
    with pg_engine.connect() as conn:
        rows = conn.execute(INDEX_COLS_SQL, {"idx": FEED_INDEX}).fetchall()
    cols = [(r[0], r[1]) for r in rows]
    assert cols == [
        ("site_id", "ASC"),
        ("status", "ASC"),
        ("published_at", "DESC"),
        ("id", "ASC"),
    ], f"索引列不符：{cols}"