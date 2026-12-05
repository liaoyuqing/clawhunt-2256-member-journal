"""模型层约束单元测试（不依赖数据库）：内容长度、标签域与数量、图片 sort、枚举定义。

这些用例不连接 PostgreSQL，可在无数据库环境下用 pytest 直接跑。
"""

from __future__ import annotations

import pytest

from member_journal.enums import (
    MAX_CONTENT_LENGTH,
    MAX_IMAGES_PER_POST,
    MAX_TAGS,
    PRESET_TAGS,
    PostStatus,
    SecCheckStatus,
)
from member_journal.errors import InvalidPostData
from member_journal.models import MemberPost, MemberPostImage, MemberPostLike


def _post(**kwargs) -> MemberPost:
    data = dict(
        org_id="11111111-1111-4111-8111-111111111111",
        site_id="22222222-2222-4222-8222-222222222222",
        author_member_id="44444444-4444-4444-8444-444444444444",
        author_company_id="55555555-5555-4555-8555-555555555555",
        content="虚构测试内容",
        tags=[],
        created_by=1,
    )
    data.update(kwargs)
    return MemberPost(**data)


def test_content_length_limit_ok():
    content = "虚" * MAX_CONTENT_LENGTH
    assert _post(content=content).content == content


def test_content_length_exceeded_rejected():
    with pytest.raises(InvalidPostData):
        _post(content="虚" * (MAX_CONTENT_LENGTH + 1))


def test_tags_max_three_ok():
    tags = list(PRESET_TAGS[:MAX_TAGS])
    assert _post(tags=tags).tags == tags


def test_tags_more_than_three_rejected():
    with pytest.raises(InvalidPostData):
        _post(tags=list(PRESET_TAGS[:MAX_TAGS + 1]))


def test_tags_out_of_preset_rejected():
    with pytest.raises(InvalidPostData) as exc:
        _post(tags=["不存在的标签"])
    assert "预设标签" in str(exc.value)


def test_tags_duplicated_rejected():
    with pytest.raises(InvalidPostData):
        _post(tags=["日常", "日常"])


def test_preset_tags_exactly_six():
    assert len(PRESET_TAGS) == 6
    assert set(PRESET_TAGS) == {
        "新品发布",
        "融资动态",
        "招聘",
        "合作需求",
        "活动回顾",
        "日常",
    }


def test_post_status_enum_values():
    assert [s.value for s in PostStatus] == [
        "pending_review",
        "published",
        "rejected",
        "removed",
    ]


def test_sec_check_status_enum_values():
    assert [s.value for s in SecCheckStatus] == ["pending", "pass", "risky"]


def test_image_sort_range_ok():
    for sort in range(MAX_IMAGES_PER_POST):
        img = MemberPostImage(
            org_id="11111111-1111-4111-8111-111111111111",
            site_id="22222222-2222-4222-8222-222222222222",
            post_id="33333333-3333-4333-8333-333333333333",
            object_key="member-journal/fake/a/0.jpg",
            width=100,
            height=100,
            sort=sort,
            created_by=1,
        )
        assert img.sort == sort


def test_image_sort_out_of_range_rejected():
    with pytest.raises(InvalidPostData):
        MemberPostImage(
            org_id="11111111-1111-4111-8111-111111111111",
            site_id="22222222-2222-4222-8222-222222222222",
            post_id="33333333-3333-4333-8333-333333333333",
            object_key="member-journal/fake/a/9.jpg",
            width=100,
            height=100,
            sort=MAX_IMAGES_PER_POST,
            created_by=1,
        )


def test_image_size_must_be_positive():
    with pytest.raises(InvalidPostData):
        MemberPostImage(
            org_id="11111111-1111-4111-8111-111111111111",
            site_id="22222222-2222-4222-8222-222222222222",
            post_id="33333333-3333-4333-8333-333333333333",
            object_key="member-journal/fake/a/0.jpg",
            width=0,
            height=100,
            sort=0,
            created_by=1,
        )


def test_like_model_fields_present():
    like = MemberPostLike(
        org_id="11111111-1111-4111-8111-111111111111",
        site_id="22222222-2222-4222-8222-222222222222",
        post_id="33333333-3333-4333-8333-333333333333",
        member_id="44444444-4444-4444-8444-444444444444",
        created_by=1,
    )
    assert like.deleted_at is None
    assert like.member_id is not None


def test_unified_seven_columns_on_every_table():
    """3 张表都含统一的 7 个字段。"""
    unified = {
        "id",
        "org_id",
        "site_id",
        "created_at",
        "created_by",
        "updated_at",
        "deleted_at",
    }
    for model in (MemberPost, MemberPostImage, MemberPostLike):
        cols = set(model.__table__.columns.keys())
        assert unified <= cols, f"{model.__tablename__} 缺少统一字段: {unified - cols}"
        assert model.__table__.c.id.primary_key


def _index_by_name(model, name):
    """Table.indexes 是集合，按名字取出索引对象。"""
    for idx in model.__table__.indexes:
        if idx.name == name:
            return idx
    raise AssertionError(f"{model.__tablename__} 上找不到索引 {name}")


def test_feed_index_definition():
    """信息流索引定义在模型元数据里是 (site_id, status, published_at DESC, id)。"""
    from sqlalchemy import Index

    idx = _index_by_name(MemberPost, "ix_member_posts_feed")
    assert isinstance(idx, Index)
    names = [c.name for c in idx.columns]
    assert names == ["site_id", "status", "published_at", "id"]
    from sqlalchemy.sql.elements import UnaryExpression

    assert isinstance(idx.expressions[2], UnaryExpression)
    assert str(idx.expressions[2]).endswith("published_at DESC")


def test_partial_unique_index_definition():
    """点赞部分唯一索引带 postgresql_where 条件。"""
    from sqlalchemy import text

    idx = _index_by_name(MemberPostLike, "uq_member_post_likes_active")
    assert idx.unique is True
    where = idx.dialect_options["postgresql"]["where"]
    assert str(where) == "deleted_at IS NULL"


def test_status_column_uses_native_pg_enum():
    """状态列使用 PostgreSQL 原生枚举类型（create_type=False，由迁移创建）。"""
    status_type = MemberPost.__table__.c.status.type
    assert status_type.name == "member_post_status"
    assert status_type.enums == [
        "pending_review",
        "published",
        "rejected",
        "removed",
    ]
    sec_type = MemberPostImage.__table__.c.sec_check_status.type
    assert sec_type.name == "member_post_sec_check_status"
    assert sec_type.enums == ["pending", "pass", "risky"]


def test_check_constraints_declared():
    """模型元数据里声明了内容长度、标签数量、图片数量与 sort 的 CHECK 约束。"""
    post_checks = {c.name for c in MemberPost.__table__.constraints if c.__class__.__name__ == "CheckConstraint"}
    assert {
        "ck_member_posts_content_length",
        "ck_member_posts_tags_count",
        "ck_member_posts_image_count_range",
        "ck_member_posts_like_count_non_negative",
        "ck_member_posts_published_at_required",
    } <= post_checks
    img_checks = {
        c.name
        for c in MemberPostImage.__table__.constraints
        if c.__class__.__name__ == "CheckConstraint"
    }
    assert {
        "ck_member_post_images_sort_range",
        "ck_member_post_images_size_positive",
    } <= img_checks
