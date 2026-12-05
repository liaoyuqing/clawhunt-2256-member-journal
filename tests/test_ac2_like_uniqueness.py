"""AC2：同一会员对同一动态只能有 1 条有效点赞，取消后再次点赞成功。

三层验证：
  1) 服务层：重复点赞返回同一条有效记录（不新增行）；
  2) 数据库层：绕过服务层直接 INSERT 第 2 条有效点赞被部分唯一索引拒绝；
  3) 取消点赞写 deleted_at 后，第 2 条有效点赞可以重新插入并成功。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from member_journal.models import MemberPost, MemberPostLike
from member_journal.services import count_active_likes, like_post, unlike_post

pytestmark = pytest.mark.ac2


def _make_post(session, ids, **kwargs) -> MemberPost:
    post = MemberPost(
        org_id=ids["org_id"],
        site_id=ids["site_id"],
        author_member_id=ids["author_member_id"],
        author_company_id=ids["author_company_id"],
        content="虚构测试动态：本单用于验证点赞唯一性约束。",
        tags=["日常"],
        created_by=1001,
        **kwargs,
    )
    session.add(post)
    session.flush()
    return post


def test_repeat_like_keeps_single_active_row(db_session, ids):
    """同一会员重复点赞只保留 1 条有效点赞。"""
    session = db_session
    post = _make_post(session, ids)

    like1 = like_post(
        session, post.id, ids["member_id"], ids["org_id"], ids["site_id"]
    )
    session.commit()
    like1_id = like1.id

    like2 = like_post(
        session, post.id, ids["member_id"], ids["org_id"], ids["site_id"]
    )
    session.commit()

    assert like2.id == like1_id, "重复点赞应复用同一条有效记录"
    total = session.execute(
        select(func.count()).select_from(MemberPostLike).where(
            MemberPostLike.post_id == post.id,
            MemberPostLike.member_id == ids["member_id"],
        )
    ).scalar_one()
    assert total == 1, f"同一 (post_id, member_id) 应只有 1 条点赞记录，实际 {total}"
    assert count_active_likes(session, post.id) == 1


def test_duplicate_active_insert_rejected_by_partial_unique_index(db_session, ids):
    """绕过服务层直接插入第 2 条有效点赞，被部分唯一索引拒绝。"""
    session = db_session
    post = _make_post(session, ids)

    like1 = like_post(
        session, post.id, ids["member_id"], ids["org_id"], ids["site_id"]
    )
    session.commit()

    session.add(
        MemberPostLike(
            org_id=ids["org_id"],
            site_id=ids["site_id"],
            post_id=post.id,
            member_id=ids["member_id"],
            created_by=1001,
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()

    active = count_active_likes(session, post.id)
    assert active == 1
    assert like1.deleted_at is None


def test_unlike_then_like_again_succeeds(db_session, ids):
    """取消点赞（软删除）后再次点赞成功。"""
    session = db_session
    post = _make_post(session, ids)

    like1 = like_post(
        session, post.id, ids["member_id"], ids["org_id"], ids["site_id"]
    )
    session.commit()
    first_id = like1.id

    unlike_post(session, like1)
    session.commit()
    assert like1.deleted_at is not None
    assert count_active_likes(session, post.id) == 0

    like2 = like_post(
        session, post.id, ids["member_id"], ids["org_id"], ids["site_id"]
    )
    session.commit()

    assert like2.deleted_at is None
    assert like2.id != first_id, "取消后重新点赞应新建一条记录"
    assert count_active_likes(session, post.id) == 1

    rows = session.execute(
        select(MemberPostLike).where(
            MemberPostLike.post_id == post.id,
            MemberPostLike.member_id == ids["member_id"],
        )
    ).scalars().all()
    assert len(rows) == 2, "软删除记录保留，重新点赞后共 2 条历史记录、1 条有效"
    assert sum(1 for r in rows if r.deleted_at is None) == 1


def test_different_member_can_like_same_post(db_session, ids):
    """不同会员点赞同一动态互不影响。"""
    session = db_session
    post = _make_post(session, ids)

    like_post(session, post.id, ids["member_id"], ids["org_id"], ids["site_id"])
    like_post(
        session, post.id, ids["member_id_2"], ids["org_id"], ids["site_id"]
    )
    session.commit()
    assert count_active_likes(session, post.id) == 2
