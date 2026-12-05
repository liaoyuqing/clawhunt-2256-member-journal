"""采集真实证据：
  · PostgreSQL 版本与 pgvector 版本；
  · 3 张表的结构（列、类型、约束、索引）；
  · 信息流查询的 EXPLAIN 输出（含索引命中证明）；
  · alembic upgrade / downgrade / check 的真实输出。

用法：
    export MEMBER_JOURNAL_DATABASE_URL=<连接串>
    export MEMBER_JOURNAL_SCHEMA=<隔离 schema>
    python scripts/collect_evidence.py [--out docs/evidence]

输出写入 docs/evidence/ 目录，文件名前缀带 UTC 时间戳，便于归档。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

import sqlalchemy as sa  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

FEED_SQL = (
    "SELECT id, content, published_at "
    "FROM member_posts "
    "WHERE site_id = :site_id AND status = :status "
    "ORDER BY published_at DESC, id "
    "LIMIT 20"
)


def _engine(url: str, schema: str | None):
    """构造引擎；指定 schema 时用连接参数设置 search_path。"""
    connect_args = {}
    if schema:
        connect_args["options"] = "-c search_path=" + schema
    return sa.create_engine(url, poolclass=NullPool, connect_args=connect_args)


def _run_alembic(args, schema: str | None):
    """执行 alembic 命令，返回 (退出码, 合并输出)。"""
    env = dict(os.environ)
    if schema:
        env["MEMBER_JOURNAL_SCHEMA"] = schema
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _write(out_dir: Path, stamp: str, name: str, content: str) -> None:
    path = out_dir / (stamp + "-" + name)
    path.write_text(content, encoding="utf-8")
    print("  -> " + str(path.relative_to(REPO_ROOT)))
def main() -> int:
    parser = argparse.ArgumentParser(description="采集航海日志交付证据")
    parser.add_argument("--out", default="docs/evidence", help="输出目录")
    parser.add_argument("--rows", type=int, default=2000, help="信息流造数行数")
    args = parser.parse_args()

    url = os.environ.get("MEMBER_JOURNAL_DATABASE_URL") or os.environ.get("PG16_URL")
    if not url:
        print("未设置 MEMBER_JOURNAL_DATABASE_URL")
        return 2
    schema = os.environ.get("MEMBER_JOURNAL_SCHEMA") or None

    out_dir = REPO_ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    engine = _engine(url, schema)
    version = ""
    ext_rows = []
    plan_rows = []
    idx_rows = []
    cols_rows = []
    constraint_rows = []
    trigger_rows = []
    function_rows = []
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SELECT version()")).scalar_one()
            ext_rows = conn.execute(
                text("SELECT extname, extversion FROM pg_extension WHERE extname = 'vector'")
            ).fetchall()
            conn.commit()

            # ---- 造数（全部虚构）----
            org_id = "11111111-1111-4111-8111-111111111111"
            site_id = "22222222-2222-4222-8222-222222222222"
            author_id = "44444444-4444-4444-8444-444444444444"
            company_id = "55555555-5555-4555-8555-555555555555"
            seed_sql = text(
                "INSERT INTO member_posts "
                "  (id, org_id, site_id, created_at, created_by, updated_at, "
                "   author_member_id, author_company_id, content, tags, image_count, "
                "   status, like_count, published_at) "
                "VALUES "
                "  (gen_random_uuid(), CAST(:org AS uuid), CAST(:site AS uuid), now(), 1001, now(), "
                "   CAST(:author AS uuid), CAST(:company AS uuid), :content, ARRAY['活动回顾'], 0, "
                "   'published', 0, :published_at) "
            )
            base = datetime(2026, 1, 1, tzinfo=timezone.utc)
            for i in range(args.rows):
                conn.execute(
                    seed_sql,
                    {
                        "org": org_id,
                        "site": site_id,
                        "author": author_id,
                        "company": company_id,
                        "content": "虚构动态 #" + str(i) + "：用于验证信息流索引命中。",
                        "published_at": base + timedelta(minutes=i),
                    },
                )
            conn.commit()
            conn.execute(text("ANALYZE member_posts"))
            conn.commit()

            # ---- 信息流 EXPLAIN ----
            plan_rows = conn.execute(
                text("EXPLAIN " + FEED_SQL),
                {"site_id": site_id, "status": "published"},
            ).fetchall()

            # ---- 索引定义 ----
            idx_rows = conn.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE schemaname = current_schema() "
                    "  AND tablename IN ('member_posts', 'member_post_images', 'member_post_likes') "
                    "ORDER BY tablename, indexname"
                )
            ).fetchall()

            # ---- 列结构 ----
            cols_rows = conn.execute(
                text(
                    "SELECT table_name, ordinal_position, column_name, data_type, "
                    "       is_nullable, column_default "
                    "FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "  AND table_name IN ('member_posts', 'member_post_images', 'member_post_likes') "
                    "ORDER BY table_name, ordinal_position"
                )
            ).fetchall()

            # ---- 触发器与函数（图片数量上限兜底）----
            trigger_rows = conn.execute(
                text(
                    "SELECT t.tgname, c.relname, t.tgfoid::regproc::text, "
                    "       pg_get_triggerdef(t.oid) "
                    "FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                    "WHERE NOT t.tgisinternal "
                    "  AND c.relnamespace = current_schema()::regnamespace "
                    "ORDER BY t.tgname"
                )
            ).fetchall()

            function_rows = conn.execute(
                text(
                    "SELECT p.proname, pg_get_functiondef(p.oid) "
                    "FROM pg_proc p "
                    "WHERE p.pronamespace = current_schema()::regnamespace "
                    "  AND p.proname = 'fn_member_post_images_limit'"
                )
            ).fetchall()

            # ---- 约束 ----
            constraint_rows = conn.execute(
                text(
                    "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
                    "FROM pg_constraint "
                    "WHERE connamespace = current_schema()::regnamespace "
                    "  AND contype IN ('c', 'f', 'u') "
                    "ORDER BY 1, 2"
                )
            ).fetchall()
    finally:
        engine.dispose()

    # ---- 写证据文件 ----
    _write(
        out_dir,
        stamp,
        "pg16-version.txt",
        "server_version: " + version + "\n"
        + "extensions: " + repr(ext_rows) + "\n"
        + "schema: " + str(schema) + "\n"
        + "captured_at_utc: " + stamp + "\n"
    )

    _write(
        out_dir,
        stamp,
        "explain-feed-index.txt",
        "-- 信息流查询 EXPLAIN（PostgreSQL 16 实测输出）--\n"
        "-- SQL: SELECT id, content, published_at FROM member_posts\n"
        "--      WHERE site_id = :site_id AND status = :status\n"
        "--      ORDER BY published_at DESC, id LIMIT 20\n"
        "rows_seeded: " + str(args.rows) + "\n"
        "\n" + "\n".join(str(r[0]) for r in plan_rows) + "\n"
    )

    _write(
        out_dir,
        stamp,
        "schema-indexes.txt",
        "\n".join(str(r[0]) + ": " + str(r[1]) for r in idx_rows) + "\n"
    )

    _write(
        out_dir,
        stamp,
        "schema-columns.txt",
        "\n".join(
            "| ".join(str(x) for x in r)
            for r in cols_rows
        ) + "\n"
    )

    _write(
        out_dir,
        stamp,
        "schema-triggers.txt",
        "\n\n".join(
            "trigger: " + str(r[0]) + " on " + str(r[1]) + " -> " + str(r[2]) + "\n" + str(r[3])
            for r in trigger_rows
        ) + "\n\n---- functions ----\n\n"
        + "\n".join(str(r[1]) for r in function_rows) + "\n"
    )

    _write(
        out_dir,
        stamp,
        "schema-constraints.txt",
        "\n".join(
            "| ".join(str(x) for x in r)
            for r in constraint_rows
        ) + "\n"
    )

    # ---- alembic 三连（独立 schema，不污染主 schema）----
    ac1_schema = (schema or "public") + "_ev"
    admin = _engine(url, None)
    with admin.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS " + ac1_schema + " CASCADE"))
        conn.execute(text("CREATE SCHEMA " + ac1_schema))
        conn.commit()
    admin.dispose()
    code1, out1 = _run_alembic(["upgrade", "head"], ac1_schema)
    code2, out2 = _run_alembic(["downgrade", "base"], ac1_schema)
    code3, out3 = _run_alembic(["upgrade", "head"], ac1_schema)
    code4, out4 = _run_alembic(["check"], ac1_schema)
    _write(
        out_dir,
        stamp,
        "alembic-roundtrip.log",
        "### alembic upgrade head       -> exit=" + str(code1) + "\n" + out1 + "\n"
        + "### alembic downgrade base     -> exit=" + str(code2) + "\n" + out2 + "\n"
        + "### alembic upgrade head (2nd) -> exit=" + str(code3) + "\n" + out3 + "\n"
        + "### alembic check              -> exit=" + str(code4) + "\n" + out4 + "\n"
    )

    admin2 = _engine(url, None)
    with admin2.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS " + ac1_schema + " CASCADE"))
        conn.commit()
    admin2.dispose()

    print("证据已写入 " + str(out_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())