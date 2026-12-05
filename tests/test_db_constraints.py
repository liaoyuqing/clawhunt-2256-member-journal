"""数据库侧硬约束测试：标签取值域 CHECK + 图片数量触发器兜底。

对应 A.0 复核打回的两条：
  1) `tags` 取值域必须落在 6 个预设标签内 —— 由 `ck_member_posts_tags_preset` 在数据库层强制；
  2) 「同一动态最多 9 张」必须由数据库强制 —— 由 BEFORE INSERT OR UPDATE OF post_id 触发器
     `trg_member_post_images_limit` 实现，超限抛 SQLSTATE 23514（check_violation）。

全部用例都绕过服务层与模型层，直接走原生 SQL，因此只反映数据库自己的约束。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.dbconstraint

PRESET = ["新品发布", "融资动态", "招聘", "合作需求", "活动回顾", "日常"]
TAGS_CHECK = "ck_member_posts_tags_preset"
TRIGGER = "trg_member_post_images_limit"
TRIGGER_FN = "fn_member_post_images_limit"

INSERT_POST = text(
    "INSERT INTO member_posts "
    "  (id, org_id, site_id, created_at, created_by, updated_at, "
    "   author_member_id, author_company_id, content, tags, image_count, "
    "   status, like_count) "
    "VALUES "
    "  (gen_random_uuid(), CAST(:org AS uuid), CAST(:site AS uuid), now(), 1001, now(), "
    "   CAST(:author AS uuid), CAST(:company AS uuid), :content, CAST(:tags AS varchar[]), 0, "
    "   'pending_review', 0) "
    "RETURNING id"
)

INSERT_IMAGE = text(
    "INSERT INTO member_post_images "
    "  (id, org_id, site_id, created_at, created_by, updated_at, "
    "   post_id, object_key, width, height, sort, sec_check_status) "
    "VALUES "
    "  (gen_random_uuid(), CAST(:org AS uuid), CAST(:site AS uuid), now(), 1001, now(), "
    "   CAST(:post_id AS uuid), :object_key, 1080, 720, :sort, 'pending') "
    "RETURNING id"
)


def _post(session, ids, tags=None, content="虚构动态：数据库约束测试。"):
    tag_literal = "{" + ",".join(tags or ["日常"]) + "}"
    row = session.execute(
        INSERT_POST,
        {
            "org": str(ids["org_id"]),
            "site": str(ids["site_id"]),
            "author": str(ids["author_member_id"]),
            "company": str(ids["author_company_id"]),
            "content": content,
            "tags": tag_literal,
        },
    ).scalar_one()
    return row


def _image(session, ids, post_id, sort):
    """直插一行图片，返回新行 id。"""
    return session.execute(
        INSERT_IMAGE,
        {
            "org": str(ids["org_id"]),
            "site": str(ids["site_id"]),
            "post_id": str(post_id),
            "object_key": "member-journal/fake/db/" + str(sort) + ".jpg",
            "sort": sort,
        },
    ).scalar_one()


def _sqlstate(exc: IntegrityError) -> str | None:
    """从 psycopg 异常取 SQLSTATE。"""
    return getattr(exc.orig, "sqlstate", None)

# ----------------------------------------------------------------
# 1) tags 取值域：数据库 CHECK
# ----------------------------------------------------------------


def test_tags_preset_check_exists_in_catalog(pg_engine, schema_name):
    """约束确实存在于数据库目录中，且定义包含 6 个预设标签。

    pg_class / pg_constraint 是**库级共享**的：共享测试库或买方先在别的 schema 建过同名表时，
    只按 relname 过滤会命中多行（MultipleResultsFound）。这里按当前 schema 的 oid 限定，
    保证只反射本用例自己那一套表。
    """
    with pg_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c "
                "JOIN pg_class t ON t.oid = c.conrelid "
                "WHERE c.conname = :n AND t.relname = 'member_posts' "
                "  AND t.relnamespace = (:s)::regnamespace"
            ),
            {"n": TAGS_CHECK, "s": schema_name},
        ).scalar_one_or_none()
    assert row is not None, "数据库里找不到 " + TAGS_CHECK
    for tag in PRESET:
        assert tag in row, "约束定义缺少预设标签: " + tag


def test_valid_preset_tags_accepted_by_db(db_session, ids):
    """6 个预设标签任意组合都能直接写入（含空数组）。"""
    session = db_session
    for tags in (["日常"], ["新品发布", "招聘"], PRESET[:3], PRESET[2:5], []):
        assert _post(session, ids, tags=tags) is not None
    session.commit()


def test_illegal_tag_rejected_by_db_check(db_session, ids):
    """直插非预设标签被 CHECK 拒绝，SQLSTATE = 23514。"""
    session = db_session
    with pytest.raises(IntegrityError) as exc:
        _post(session, ids, tags=["乱写标签"])
    assert _sqlstate(exc.value) == "23514", "期望 check_violation，实际 " + str(_sqlstate(exc.value))
    assert TAGS_CHECK in str(exc.value), str(exc.value)[:300]
    session.rollback()


def test_mixed_legal_and_illegal_tag_rejected(db_session, ids):
    """合法 + 非法混写同样被拒（不是只看第一个元素）。"""
    session = db_session
    with pytest.raises(IntegrityError) as exc:
        _post(session, ids, tags=["日常", "乱写标签"])
    assert _sqlstate(exc.value) == "23514"
    session.rollback()


def test_tags_over_three_still_rejected(db_session, ids):
    """数量上限约束未被新约束取代：4 个合法标签仍被 ck_member_posts_tags_count 拒绝。"""
    session = db_session
    with pytest.raises(IntegrityError) as exc:
        _post(session, ids, tags=PRESET[:4])
    assert _sqlstate(exc.value) == "23514"
    assert "ck_member_posts_tags_count" in str(exc.value)
    session.rollback()


# ----------------------------------------------------------------
# 2) 图片数量上限：触发器兜底
# ----------------------------------------------------------------


def test_trigger_exists_in_catalog(pg_engine, schema_name):
    """触发器存在于图片表上，时机 BEFORE、行级，事件覆盖 INSERT 与 UPDATE。

    同样按当前 schema 限定；函数名走 pg_proc.proname 而不是 tgfoid::regproc::text ——
    后者在共享库里可能输出 schema 限定名（`别的schema.fn_...`），把断言变成假失败。
    """
    with pg_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT t.tgname, p.proname AS fn, t.tgtype "
                "FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_proc p ON p.oid = t.tgfoid "
                "WHERE t.tgname = :n AND c.relname = 'member_post_images' "
                "  AND c.relnamespace = (:s)::regnamespace"
            ),
            {"n": TRIGGER, "s": schema_name},
        ).mappings().one_or_none()

    assert row is not None, "数据库里找不到触发器 " + TRIGGER
    assert row["fn"] == TRIGGER_FN
    # tgtype 位：1=ROW, 2=BEFORE, 4=INSERT, 8=DELETE, 16=UPDATE
    tgtype = row["tgtype"]
    assert tgtype & 1, "应为 FOR EACH ROW"
    assert tgtype & 2, "应为 BEFORE 触发器"
    assert tgtype & 4, "应覆盖 INSERT"
    assert tgtype & 16, "应覆盖 UPDATE"
    assert not (tgtype & 8), "不应覆盖 DELETE"


def test_nine_images_accepted_at_db_level(db_session, ids):
    """绕过服务层直插 9 行全部成功（触发器不误伤上限内的写入）。"""
    session = db_session
    pid = _post(session, ids)
    for s in range(9):
        _image(session, ids, pid, s)
    session.commit()
    n = session.execute(
        text("SELECT count(*) FROM member_post_images WHERE post_id = CAST(:p AS uuid) AND deleted_at IS NULL"),
        {"p": str(pid)},
    ).scalar_one()
    assert n == 9


def test_tenth_image_rejected_by_trigger(db_session, ids):
    """已满 9 张后，绕过服务层直插第 10 行被触发器拒绝，SQLSTATE = 23514。"""
    session = db_session
    pid = _post(session, ids)
    for s in range(9):
        _image(session, ids, pid, s)
    session.commit()

    with pytest.raises(IntegrityError) as exc:
        _image(session, ids, pid, 0)  # sort 与首行重复，但触发器先于唯一约束拦截
    assert _sqlstate(exc.value) == "23514", "期望 check_violation(23514)，实际 " + str(_sqlstate(exc.value))
    assert "image limit exceeded" in str(exc.value).lower()
    session.rollback()

    n = session.execute(
        text("SELECT count(*) FROM member_post_images WHERE post_id = CAST(:p AS uuid)"),
        {"p": str(pid)},
    ).scalar_one()
    assert n == 9, "被拒后仍是 9 行，实际 " + str(n)


def test_trigger_allows_other_post_to_fill_up(db_session, ids):
    """上限按 post_id 隔离：另一条动态不受影响。"""
    session = db_session
    p1 = _post(session, ids)
    p2 = _post(session, ids)
    for s in range(9):
        _image(session, ids, p1, s)
    for s in range(9):
        _image(session, ids, p2, s)
    session.commit()
    with pytest.raises(IntegrityError) as exc:
        _image(session, ids, p2, 0)
    assert _sqlstate(exc.value) == "23514"
    session.rollback()
    # p1 增至 8 张后仍可继续写第 9 张（说明是按 post 计数，不是全局）
    session.execute(
        text("UPDATE member_post_images SET deleted_at = now() WHERE post_id = CAST(:p AS uuid) AND sort = 8"),
        {"p": str(p1)},
    )
    _image(session, ids, p1, 8)
    session.commit()


def test_trigger_blocks_update_of_post_id(db_session, ids):
    """把图片改挂到已满 9 张的动态上，同样被触发器拒绝。"""
    session = db_session
    full = _post(session, ids)
    other = _post(session, ids)
    for s in range(9):
        _image(session, ids, full, s)
    _image(session, ids, other, 0)
    session.commit()

    with pytest.raises(IntegrityError) as exc:
        session.execute(
            text("UPDATE member_post_images SET post_id = CAST(:p AS uuid) WHERE sort = 0 AND post_id = CAST(:o AS uuid)"),
            {"p": str(full), "o": str(other)},
        )
    assert _sqlstate(exc.value) == "23514"
    assert "image limit exceeded" in str(exc.value).lower()
    session.rollback()