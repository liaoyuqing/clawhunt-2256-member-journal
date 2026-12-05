"""航海日志服务层：图片挂载（上限 9 张）与点赞（唯一有效点赞 + 取消后再赞）。

本单只做数据层，事务边界由调用方控制；服务层不 commit。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .enums import MAX_IMAGES_PER_POST, SecCheckStatus
from .errors import ImageLimitExceeded, InvalidPostData
from .models import MemberPost, MemberPostImage, MemberPostLike


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def count_active_images(session: Session, post_id: uuid.UUID) -> int:
    """统计某动态下未删除的图片数。"""
    stmt = select(func.count()).select_from(MemberPostImage).where(
        MemberPostImage.post_id == post_id,
        MemberPostImage.deleted_at.is_(None),
    )
    return int(session.execute(stmt).scalar_one())


def attach_image(
    session: Session,
    post: MemberPost,
    object_key: str,
    width: int,
    height: int,
    sort: int | None = None,
    created_by: int = 0,
) -> MemberPostImage:
    """给动态挂载一张图片。

    上限校验：同一动态最多 9 张（MAX_IMAGES_PER_POST）。
    校验分两层：
      1) 模型层 —— sort 取值域 0–8（@validates），第 10 张若 sort=9 直接被拒；
      2) 服务层 —— 挂载前统计未删除图片数，达到 9 张时抛 ImageLimitExceeded；
         并发下再由数据库兜底（见 migrations 中的触发器说明）。

    sort 省略时自动取当前图片数（保证 0–8 连续）。
    """
    if not object_key or not object_key.strip():
        raise InvalidPostData("object_key 不能为空")

    existing = count_active_images(session, post.id)
    if existing >= MAX_IMAGES_PER_POST:
        raise ImageLimitExceeded(
            f"同一动态最多 {MAX_IMAGES_PER_POST} 张图片，当前已有 {existing} 张"
        )

    if sort is None:
        sort = existing
    if sort < 0 or sort > MAX_IMAGES_PER_POST - 1:
        raise InvalidPostData(
            f"sort 取值 {sort} 越界，允许范围 0–{MAX_IMAGES_PER_POST - 1}"
        )

    image = MemberPostImage(
        org_id=post.org_id,
        site_id=post.site_id,
        post_id=post.id,
        object_key=object_key,
        width=width,
        height=height,
        sort=sort,
        sec_check_status=SecCheckStatus.PENDING,
        created_by=created_by,
    )
    session.add(image)
    session.flush()
    post.image_count = count_active_images(session, post.id)
    return image


def like_post(
    session: Session,
    post_id: uuid.UUID,
    member_id: uuid.UUID,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    created_by: int = 0,
) -> MemberPostLike:
    """点赞。

    语义：同一 (post_id, member_id) 最多 1 条有效点赞（deleted_at IS NULL）。
    已点赞再点赞 —— 幂等返回现有有效记录，不新增。
    数据库侧由部分唯一索引 uq_member_post_likes_active 兜底；
    并发撞唯一索引时回滚并复用已有记录。
    """
    existing = session.execute(
        select(MemberPostLike).where(
            MemberPostLike.post_id == post_id,
            MemberPostLike.member_id == member_id,
            MemberPostLike.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    like = MemberPostLike(
        org_id=org_id,
        site_id=site_id,
        post_id=post_id,
        member_id=member_id,
        created_by=created_by,
    )
    session.add(like)
    try:
        session.flush()
    except IntegrityError:
        # 并发下另一事务刚插入同一条有效点赞：回滚本次插入，复用对方记录
        session.rollback()
        existing = session.execute(
            select(MemberPostLike).where(
                MemberPostLike.post_id == post_id,
                MemberPostLike.member_id == member_id,
                MemberPostLike.deleted_at.is_(None),
            )
        ).scalar_one()
        return existing
    return like


def unlike_post(session: Session, like: MemberPostLike) -> MemberPostLike:
    """取消点赞：软删除（写 deleted_at），不物理删除。"""
    if like.deleted_at is None:
        like.deleted_at = _utcnow()
        session.flush()
    return like


def count_active_likes(session: Session, post_id: uuid.UUID) -> int:
    """统计某动态的有效点赞数。"""
    stmt = select(func.count()).select_from(MemberPostLike).where(
        MemberPostLike.post_id == post_id,
        MemberPostLike.deleted_at.is_(None),
    )
    return int(session.execute(stmt).scalar_one())
