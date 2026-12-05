"""枚举与取值域定义（独立于模型，便于工作台侧与小程序侧复用）。

PostStatus      动态审核状态：审核中 / 已发布 / 未通过 / 已下架
SecCheckStatus  图片安全检查状态：待检 / 通过 / 风险
PostTag         预设标签：最多 3 个，取自固定的 6 个预设值

数据库侧使用原生 PostgreSQL 枚举类型（member_post_status / member_post_sec_check_status），
由迁移脚本显式创建与删除；模型侧 create_type=False，避免 Alembic 重复建类型。
"""

from __future__ import annotations

import enum

from sqlalchemy.dialects.postgresql import ENUM as PGEnum


class PostStatus(str, enum.Enum):
    """动态审核状态。"""

    PENDING_REVIEW = "pending_review"
    PUBLISHED = "published"
    REJECTED = "rejected"
    REMOVED = "removed"


class SecCheckStatus(str, enum.Enum):
    """图片安全检查状态。"""

    PENDING = "pending"
    PASS = "pass"
    RISKY = "risky"


class PostTag(str, enum.Enum):
    """预设动态标签（6 个固定取值）。"""

    NEW_PRODUCT = "新品发布"
    FUNDING = "融资动态"
    RECRUITMENT = "招聘"
    COOPERATION = "合作需求"
    EVENT_REVIEW = "活动回顾"
    DAILY = "日常"


POST_STATUS_VALUES: tuple[str, ...] = tuple(s.value for s in PostStatus)
SEC_CHECK_STATUS_VALUES: tuple[str, ...] = tuple(s.value for s in SecCheckStatus)
PRESET_TAGS: tuple[str, ...] = tuple(t.value for t in PostTag)

MAX_TAGS = 3
MAX_CONTENT_LENGTH = 1000
MAX_IMAGES_PER_POST = 9
MIN_IMAGE_SORT = 0
MAX_IMAGE_SORT = 8

MEMBER_POST_STATUS_ENUM_NAME = "member_post_status"
MEMBER_POST_SEC_CHECK_STATUS_ENUM_NAME = "member_post_sec_check_status"

MEMBER_POST_STATUS_ENUM = PGEnum(
    *POST_STATUS_VALUES,
    name=MEMBER_POST_STATUS_ENUM_NAME,
    create_type=False,
    validate_strings=True,
)

MEMBER_POST_SEC_CHECK_STATUS_ENUM = PGEnum(
    *SEC_CHECK_STATUS_VALUES,
    name=MEMBER_POST_SEC_CHECK_STATUS_ENUM_NAME,
    create_type=False,
    validate_strings=True,
)
