"""AC4：同一动态写入第 10 张图片时被拒绝（模型校验测试）。

三层验证：
  1) 模型层：sort=9 直接被 @validates 拒绝（InvalidPostData）；
  2) 服务层：已有 9 张时再挂第 10 张抛 ImageLimitExceeded；
  3) 数据库层：member_posts.image_count CHECK (0..9) 与图片表 sort CHECK (0..8) 兜底。

全部使用虚构 object_key，不含任何真实个人信息。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from member_journal.enums import MAX_IMAGES_PER_POST
from member_journal.errors import ImageLimitExceeded, InvalidPostData
from member_journal.models import MemberPost, MemberPostImage
from member_journal.services import attach_image, count_active_images

pytestmark = pytest.mark.ac4


def _make_post(session, ids) -> MemberPost:
    post = MemberPost(
        org_id=ids["org_id"],
        site_id=ids["site_id"],
        author_member_id=ids["author_member_id"],
        author_company_id=ids["author_company_id"],
        content="虚构测试动态：用于验证单动态图片上限为 9 张。",
        tags=["新品发布"],
        created_by=1001,
    )
    session.add(post)
    session.flush()
    return post


def _fill_images(session, post, ids, n: int) -> None:
    """挂载 n 张图片（sort 依次 0..n-1）。"""
    for i in range(n):
        attach_image(
            session,
            post,
            f"member-journal/fake/{post.id}/{i}.jpg",
            1080,
            720,
            sort=i,
            created_by=1001,
        )
    session.commit()


def test_model_rejects_sort_9(db_session, ids):
    """模型校验：sort=9（对应第 10 张）直接被拒。"""
    with pytest.raises(InvalidPostData) as exc:
        MemberPostImage(
            org_id=ids["org_id"],
            site_id=ids["site_id"],
            post_id=ids["site_id"],  # 仅用于构造对象，不落库
            object_key="member-journal/fake/x/9.jpg",
            width=1080,
            height=720,
            sort=9,
            created_by=1001,
        )
    assert "越界" in str(exc.value)


def test_tenth_image_rejected_by_service(db_session, ids):
    """服务层：同一动态已有 9 张时，第 10 张被拒绝。"""
    session = db_session
    post = _make_post(session, ids)
    _fill_images(session, post, ids, MAX_IMAGES_PER_POST)
    assert count_active_images(session, post.id) == 9
    assert post.image_count == 9

    with pytest.raises(ImageLimitExceeded) as exc:
        attach_image(
            session,
            post,
            f"member-journal/fake/{post.id}/9.jpg",
            1080,
            720,
            sort=9,
            created_by=1001,
        )
    assert str(MAX_IMAGES_PER_POST) in str(exc.value)
    session.rollback()
    assert count_active_images(session, post.id) == 9


def test_db_check_constraint_rejects_sort_out_of_range(db_session, ids):
    """数据库层：sort CHECK (0..8) 兜底，直接 SQL 插入 sort=9 被拒。"""
    session = db_session
    post = _make_post(session, ids)
    session.commit()

    from sqlalchemy import bindparam

    stmt = text(
        "INSERT INTO member_post_images "
        "  (id, org_id, site_id, created_at, created_by, updated_at, "
        "   post_id, object_key, width, height, sort, sec_check_status) "
        "VALUES "
        "  (gen_random_uuid(), :org_id, :site_id, now(), 1001, now(), "
        "   :post_id, :object_key, 1080, 720, 9, 'pending') "
    ).bindparams(bindparam("org_id"), bindparam("site_id"), bindparam("post_id"), bindparam("object_key"))
    with pytest.raises(IntegrityError):
        session.execute(
            stmt,
            {
                "org_id": ids["org_id"],
                "site_id": ids["site_id"],
                "post_id": post.id,
                "object_key": "member-journal/fake/sql/9.jpg",
            },
        )
    session.rollback()


def test_db_check_constraint_rejects_image_count_over_9(db_session, ids):
    """数据库层：member_posts.image_count CHECK (0..9) 兜底。"""
    session = db_session
    post = _make_post(session, ids)
    session.commit()
    with pytest.raises(IntegrityError):
        session.execute(
            text("UPDATE member_posts SET image_count = 10 WHERE id = :pid"),
            {"pid": post.id},
        )
    session.rollback()


def test_nine_images_allowed(db_session, ids):
    """正向对照：9 张合法图片全部写入成功。"""
    session = db_session
    post = _make_post(session, ids)
    _fill_images(session, post, ids, MAX_IMAGES_PER_POST)
    assert count_active_images(session, post.id) == MAX_IMAGES_PER_POST
    assert post.image_count == MAX_IMAGES_PER_POST
