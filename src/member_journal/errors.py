"""本包自定义异常（供模型校验与服务层使用）。"""

from __future__ import annotations


class MemberJournalError(Exception):
    """航海日志数据层异常基类。"""


class InvalidPostData(MemberJournalError, ValueError):
    """动态字段取值不合法（内容长度、标签数量、标签取值、sort 越界等）。"""


class ImageLimitExceeded(MemberJournalError, ValueError):
    """同一动态图片数量超过上限（9 张）。"""


class LikeConflict(MemberJournalError):
    """并发点赞撞上部分唯一索引时的重试提示。"""
