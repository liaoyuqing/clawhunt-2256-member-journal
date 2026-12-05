"""建立航海日志 3 张业务表与 2 个枚举类型

Revision ID: 20261205_0001
Revises:
Create Date: 2026-12-05

upgrade:
  · 创建枚举类型 member_post_status / member_post_sec_check_status
  · 创建 member_posts / member_post_images / member_post_likes 三张表
  · 创建信息流分页索引、部分唯一点赞索引与图片唯一约束
downgrade:
  · 删除三张表（索引与约束随表删除）
  · 删除两个枚举类型
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261205_0001"
down_revision = None
branch_labels = None
depends_on = None


POST_STATUS_VALUES = ("pending_review", "published", "rejected", "removed")
SEC_CHECK_STATUS_VALUES = ("pending", "pass", "risky")

POST_STATUS_ENUM = postgresql.ENUM(
    *POST_STATUS_VALUES,
    name="member_post_status",
    create_type=False,
)
SEC_CHECK_STATUS_ENUM = postgresql.ENUM(
    *SEC_CHECK_STATUS_VALUES,
    name="member_post_sec_check_status",
    create_type=False,
)


def upgrade() -> None:
    """升级：建枚举类型 + 建表 + 建索引约束。"""
    bind = op.get_bind()

    # 枚举类型独立创建（模型侧 create_type=False，避免 Alembic 重复建类型）
    postgresql.ENUM(
        *POST_STATUS_VALUES,
        name="member_post_status",
    ).create(bind, checkfirst=True)
    postgresql.ENUM(
        *SEC_CHECK_STATUS_VALUES,
        name="member_post_sec_check_status",
    ).create(bind, checkfirst=True)

    # ---------------- member_posts ----------------
    op.create_table(
        "member_posts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column("created_by", sa.BigInteger(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "deleted_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "author_member_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "author_company_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column("content", sa.String(length=1000), nullable=False),
        sa.Column(
            "tags",
            postgresql.ARRAY(sa.String(length=64)),
            nullable=False,
        ),
        sa.Column(
            "image_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "status",
            POST_STATUS_ENUM,
            server_default=sa.text("'pending_review'::member_post_status"),
            nullable=False,
        ),
        sa.Column("review_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "like_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "published_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "related_event_id", postgresql.UUID(as_uuid=True), nullable=True
        ),
        sa.PrimaryKeyConstraint("id", name="pk_member_posts"),
        sa.CheckConstraint(
            "char_length(content) <= 1000",
            name="ck_member_posts_content_length",
        ),
        sa.CheckConstraint(
            "cardinality(tags) <= 3",
            name="ck_member_posts_tags_count",
        ),
        sa.CheckConstraint(
            "image_count >= 0 AND image_count <= 9",
            name="ck_member_posts_image_count_range",
        ),
        sa.CheckConstraint(
            "like_count >= 0",
            name="ck_member_posts_like_count_non_negative",
        ),
        sa.CheckConstraint(
            "published_at IS NOT NULL OR status <> 'published'",
            name="ck_member_posts_published_at_required",
        ),
    )
    op.create_index(
        "ix_member_posts_org_id", "member_posts", ["org_id"], unique=False
    )
    op.create_index(
        "ix_member_posts_site_id", "member_posts", ["site_id"], unique=False
    )
    # 信息流分页索引：(site_id, status, published_at DESC, id)
    op.create_index(
        "ix_member_posts_feed",
        "member_posts",
        ["site_id", "status", sa.text("published_at DESC"), "id"],
        unique=False,
    )

    # ---------------- member_post_images ----------------
    op.create_table(
        "member_post_images",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column("created_by", sa.BigInteger(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "deleted_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "post_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("sort", sa.SmallInteger(), nullable=False),
        sa.Column(
            "sec_check_status",
            SEC_CHECK_STATUS_ENUM,
            server_default=sa.text("'pending'::member_post_sec_check_status"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_member_post_images"),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["member_posts.id"],
            name="fk_member_post_images_post_id_member_posts",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "post_id", "sort", name="uq_member_post_images_post_sort"
        ),
        sa.CheckConstraint(
            "sort >= 0 AND sort <= 8",
            name="ck_member_post_images_sort_range",
        ),
        sa.CheckConstraint(
            "width > 0 AND height > 0",
            name="ck_member_post_images_size_positive",
        ),
    )
    op.create_index(
        "ix_member_post_images_org_id", "member_post_images", ["org_id"], unique=False
    )
    op.create_index(
        "ix_member_post_images_site_id", "member_post_images", ["site_id"], unique=False
    )
    op.create_index(
        "ix_member_post_images_post_id",
        "member_post_images",
        ["post_id", "sort"],
        unique=False,
    )

    # ---------------- member_post_likes ----------------
    op.create_table(
        "member_post_likes",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column("created_by", sa.BigInteger(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "deleted_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "post_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "member_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_member_post_likes"),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["member_posts.id"],
            name="fk_member_post_likes_post_id_member_posts",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_member_post_likes_org_id", "member_post_likes", ["org_id"], unique=False
    )
    op.create_index(
        "ix_member_post_likes_site_id", "member_post_likes", ["site_id"], unique=False
    )
    op.create_index(
        "ix_member_post_likes_post_id", "member_post_likes", ["post_id"], unique=False
    )
    # 部分唯一索引：同一 (post_id, member_id) 只允许 1 条未删除点赞
    op.create_index(
        "uq_member_post_likes_active",
        "member_post_likes",
        ["post_id", "member_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    """降级：删表 + 删枚举类型（可完整回滚到 base）。"""
    op.drop_index(
        "uq_member_post_likes_active", table_name="member_post_likes"
    )
    op.drop_index(
        "ix_member_post_likes_post_id", table_name="member_post_likes"
    )
    op.drop_index(
        "ix_member_post_likes_site_id", table_name="member_post_likes"
    )
    op.drop_index(
        "ix_member_post_likes_org_id", table_name="member_post_likes"
    )
    op.drop_table("member_post_likes")

    op.drop_index(
        "ix_member_post_images_post_id", table_name="member_post_images"
    )
    op.drop_index(
        "ix_member_post_images_site_id", table_name="member_post_images"
    )
    op.drop_index(
        "ix_member_post_images_org_id", table_name="member_post_images"
    )
    op.drop_table("member_post_images")

    op.drop_index(
        "ix_member_posts_feed", table_name="member_posts"
    )
    op.drop_index(
        "ix_member_posts_site_id", table_name="member_posts"
    )
    op.drop_index(
        "ix_member_posts_org_id", table_name="member_posts"
    )
    op.drop_table("member_posts")

    bind = op.get_bind()
    postgresql.ENUM(name="member_post_sec_check_status").drop(bind, checkfirst=True)
    postgresql.ENUM(name="member_post_status").drop(bind, checkfirst=True)
