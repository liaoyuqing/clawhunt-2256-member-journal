"""航海日志 3 张表的 SQLAlchemy 2 模型。

表结构约定（与工单统一技术约定一致）：
  · 每张业务表统一含 7 个字段：id(UUID) / org_id / site_id / created_at / created_by /
    updated_at / deleted_at（软删除）。
  · member_posts      会员动态主表
  · member_post_images 动态图片表（同一动态最多 9 张）
  · member_post_likes  动态点赞表（同一会员对同一动态最多 1 条有效点赞）

数据库侧约束分工：
  · 枚举（状态、标签域、图片安全检查状态）由 PostgreSQL 原生枚举 + CHECK 约束兜底；
  · 图片数量上限（9 张）与 sort 取值域（0–8）由模型层校验 + CHECK 约束双保险；
  · 点赞唯一性由部分唯一索引 (post_id, member_id) WHERE deleted_at IS NULL 保证。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates

from .enums import (
    MAX_CONTENT_LENGTH,
    MAX_IMAGES_PER_POST,
    MAX_IMAGE_SORT,
    MAX_TAGS,
    MEMBER_POST_SEC_CHECK_STATUS_ENUM,
    MEMBER_POST_STATUS_ENUM,
    MIN_IMAGE_SORT,
    PRESET_TAGS,
    PostStatus,
    SecCheckStatus,
)
from .errors import ImageLimitExceeded, InvalidPostData


def _utcnow() -> datetime:
    """带时区的当前 UTC 时间（统一时间列写入）。"""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """3 张业务表的声明式基类。"""


class MemberPost(Base):
    """会员动态「航海日志」主表。

    一条记录 = 一条会员动态。内容审核由工作台侧人工修改 status / review_reason，
    本单只建表与枚举，不含审核流程。
    """

    __tablename__ = "member_posts"

    # ---- 统一 7 字段 ----
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    created_by: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # ---- 业务字段 ----
    author_member_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    author_company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    content: Mapped[str] = mapped_column(String(MAX_CONTENT_LENGTH), nullable=False)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, default=list
    )
    image_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    status: Mapped[PostStatus] = mapped_column(
        MEMBER_POST_STATUS_ENUM,
        nullable=False,
        default=PostStatus.PENDING_REVIEW,
        server_default=PostStatus.PENDING_REVIEW.value,
    )
    review_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    like_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    related_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )

    # ---- 关系 ----
    images: Mapped[list["MemberPostImage"]] = relationship(
        back_populates="post",
        cascade="all, delete-orphan",
        order_by="MemberPostImage.sort",
    )
    likes: Mapped[list["MemberPostLike"]] = relationship(
        back_populates="post", cascade="all, delete-orphan"
    )

    # ---- 约束与索引 ----
    __table_args__ = (
        CheckConstraint(
            "char_length(content) <= 1000",
            name="ck_member_posts_content_length",
        ),
        CheckConstraint(
            "cardinality(tags) <= 3",
            name="ck_member_posts_tags_count",
        ),
        # 标签取值域：数据库层强制只能取自 6 个预设标签
        CheckConstraint(
            "tags <@ ARRAY['新品发布','融资动态','招聘','合作需求','活动回顾','日常']::varchar[]",
            name="ck_member_posts_tags_preset",
        ),
        CheckConstraint(
            "image_count >= 0 AND image_count <= 9",
            name="ck_member_posts_image_count_range",
        ),
        CheckConstraint(
            "like_count >= 0",
            name="ck_member_posts_like_count_non_negative",
        ),
        CheckConstraint(
            "published_at IS NOT NULL OR status <> 'published'",
            name="ck_member_posts_published_at_required",
        ),
    )

    # ---- 模型层校验 ----
    @validates("content")
    def _validate_content(cls, key: str, value: str) -> str:
        """内容长度不超过 1000 字。"""
        if value is None:
            raise InvalidPostData("content 不能为空")
        if len(value) > MAX_CONTENT_LENGTH:
            raise InvalidPostData(
                f"content 长度 {len(value)} 超过上限 {MAX_CONTENT_LENGTH}"
            )
        return value

    @validates("tags")
    def _validate_tags(cls, key: str, value: list[str] | None) -> list[str]:
        """标签最多 3 个，且取值必须落在 6 个预设标签内。"""
        if value is None:
            return []
        tags = list(value)
        if len(tags) > MAX_TAGS:
            raise InvalidPostData(
                f"tags 数量 {len(tags)} 超过上限 {MAX_TAGS}"
            )
        unknown = [t for t in tags if t not in PRESET_TAGS]
        if unknown:
            raise InvalidPostData(f"tags 含非预设标签: {unknown}")
        if len(set(tags)) != len(tags):
            raise InvalidPostData("tags 不允许重复")
        return tags

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return (
            f"<MemberPost id={self.id} site_id={self.site_id} "
            f"status={self.status} image_count={self.image_count}>"
        )


# 信息流分页索引：(site_id, status, published_at DESC, id)
# 说明：这里必须用列表达式 published_at.desc()，不能用 text("published_at DESC")；
# 后者会被 Alembic 视为表达式索引，反射后列名对不上，alembic check 会误报漂移。
Index(
    "ix_member_posts_feed",
    MemberPost.site_id,
    MemberPost.status,
    MemberPost.published_at.desc(),
    MemberPost.id,
)


class MemberPostImage(Base):
    """动态图片表：同一动态最多 9 张，sort 取值 0–8。"""

    __tablename__ = "member_post_images"

    # ---- 统一 7 字段 ----
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    created_by: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # ---- 业务字段 ----
    post_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("member_posts.id", ondelete="CASCADE"),
        nullable=False,
    )
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    sort: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    sec_check_status: Mapped[SecCheckStatus] = mapped_column(
        MEMBER_POST_SEC_CHECK_STATUS_ENUM,
        nullable=False,
        default=SecCheckStatus.PENDING,
        server_default=SecCheckStatus.PENDING.value,
    )

    post: Mapped[MemberPost] = relationship(back_populates="images")

    __table_args__ = (
        # 部分唯一索引：同一动态的「有效」图片不会出现重复排序位。
        # 必须带 WHERE deleted_at IS NULL —— 否则软删的行仍占用 (post_id, sort)，
        # 「删掉一张再补一张」会被唯一约束挡住，与软删除语义冲突。
        Index(
            "uq_member_post_images_post_sort",
            "post_id",
            "sort",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        CheckConstraint(
            "sort >= 0 AND sort <= 8",
            name="ck_member_post_images_sort_range",
        ),
        CheckConstraint(
            "width > 0 AND height > 0",
            name="ck_member_post_images_size_positive",
        ),
        Index("ix_member_post_images_post_id", "post_id", "sort"),
    )

    @validates("sort")
    def _validate_sort(cls, key: str, value: int) -> int:
        """sort 取值域 0–8（对应最多 9 张）。"""
        if value is None or not (MIN_IMAGE_SORT <= value <= MAX_IMAGE_SORT):
            raise InvalidPostData(
                f"sort 取值 {value} 越界，允许范围 {MIN_IMAGE_SORT}–{MAX_IMAGE_SORT}"
            )
        return value

    @validates("width")
    def _validate_width(cls, key: str, value: int) -> int:
        if value is None or value <= 0:
            raise InvalidPostData(f"width 取值 {value} 必须为正整数")
        return value

    @validates("height")
    def _validate_height(cls, key: str, value: int) -> int:
        if value is None or value <= 0:
            raise InvalidPostData(f"height 取值 {value} 必须为正整数")
        return value

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"<MemberPostImage post_id={self.post_id} sort={self.sort}>"


class MemberPostLike(Base):
    """动态点赞表：取消点赞写 deleted_at；部分唯一索引保证同一会员对同一动态最多 1 条有效点赞。"""

    __tablename__ = "member_post_likes"

    # ---- 统一 7 字段 ----
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    created_by: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # ---- 业务字段 ----
    post_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("member_posts.id", ondelete="CASCADE"),
        nullable=False,
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )

    post: Mapped[MemberPost] = relationship(back_populates="likes")

    __table_args__ = (
        # 部分唯一索引：同一 (post_id, member_id) 只允许 1 条未删除记录
        Index(
            "uq_member_post_likes_active",
            "post_id",
            "member_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_member_post_likes_post_id", "post_id"),
    )

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return (
            f"<MemberPostLike post_id={self.post_id} "
            f"member_id={self.member_id} deleted={self.deleted_at is not None}>"
        )
