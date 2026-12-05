# 会员空间平台 · 航海日志数据表（member-journal）

会员动态「航海日志」的数据层实现：3 张业务表（`member_posts` / `member_post_images` /
`member_post_likes`）、SQLAlchemy 2 模型、Alembic 迁移（含 downgrade）、枚举定义与约束测试。

> 技术栈：Python 3.11+ / SQLAlchemy 2 / Alembic / PostgreSQL 16（pgvector）。
> 本单只做数据层，内容审核（`status` / `review_reason`）由工作台侧人工修改，本单不实现审核流程。

## 目录结构

```
src/member_journal/
  enums.py       枚举与取值域（PostStatus / SecCheckStatus / PostTag + 上限常量）
  models.py      3 张表的 SQLAlchemy 2 模型 + 统一 7 字段 + CHECK 约束 + 索引
  services.py    图片挂载（上限 9 张）与点赞/取消点赞的服务函数
  config.py      数据库连接（URL 只从环境变量读取）
  errors.py      自定义异常
migrations/
  env.py         Alembic 环境（连接串走环境变量；schema 隔离靠 search_path）
  versions/      迁移脚本（含 downgrade）
tests/           约束单元测试 + 4 条验收标准的测试
scripts/collect_evidence.py   采集真实 EXPLAIN / 结构 / alembic 三连证据
docs/
  db-tradeoffs.md  数据库侧取舍说明
  evidence/        实测证据输出
```

## 安装

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pip install -e .            # 让 src/member_journal 可导入
```

依赖版本（本次实测）：SQLAlchemy 2.0.36 / Alembic 1.14.0 / psycopg 3.2.3 / pytest 8.4.2 /
Python 3.11.9。

## 环境变量

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `MEMBER_JOURNAL_DATABASE_URL` | 是 | SQLAlchemy 连接串，例如 `postgresql+psycopg://<user>:<password>@<host>:<port>/<db>` |
| `PG16_URL` | 否 | 兼容别名，优先级低于上一项 |
| `MEMBER_JOURNAL_SCHEMA` | 否 | 把表放进指定 schema（隔离验收用）；不设则用连接默认 schema |
| `MEMBER_JOURNAL_TEST_SCHEMA` | 否 | pytest 用的隔离 schema 名，默认 `review_2256` |

连接串与口令只从环境变量读取，仓库内不保存任何口令。

## 跑迁移

```bash
export MEMBER_JOURNAL_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:<port>/<db>'

# 可选：隔离到独立 schema（推荐，多人/多单并行时不互相干扰）
export MEMBER_JOURNAL_SCHEMA=member_journal_demo
CREATE SCHEMA member_journal_demo;   # 需先手工建一次

alembic upgrade head      # 建表
alembic downgrade base    # 完整回滚
alembic check             # 检查模型与库结构是否漂移
```

> `alembic check` 在隔离 schema 下执行时输出 `No new upgrade operations detected.`
> 说明模型与迁移完全一致。注意不要开 `include_schemas`：Alembic 一旦打开就会反射
> 整个数据库的所有 schema，在共享测试库上会产生大量与本单无关的假漂移。
> 本单的 `migrations/env.py` 用连接参数 `search_path` 实现 schema 隔离，
> `include_schemas` 保持关闭。

## 跑测试

```bash
export MEMBER_JOURNAL_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:<port>/<db>'
pytest -q                     # 全量（需要 PostgreSQL）
pytest -q -m ac1              # 只跑某条验收标准
pytest -q tests/test_model_constraints.py   # 纯模型单元测试，不需要数据库
```

测试在独立 schema（`review_2256`）里建表、跑用例、跑完自动 `DROP SCHEMA ... CASCADE`，
不会污染共享库。AC1 另用 `review_2256_ac1` 做完整的 upgrade/downgrade/upgrade 往返。

## 采集证据

```bash
export MEMBER_JOURNAL_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:<port>/<db>'
export MEMBER_JOURNAL_SCHEMA=review_2256
python scripts/collect_evidence.py --rows 2000
```

输出到 `docs/evidence/`：

| 文件 | 内容 |
| --- | --- |
| `*-pg16-version.txt` | PostgreSQL 版本、pgvector 版本、schema 名 |
| `*-explain-feed-index.txt` | 信息流查询的真实 EXPLAIN 输出 |
| `*-schema-indexes.txt` | 3 张表上全部索引的 `CREATE INDEX` 原文 |
| `*-schema-columns.txt` | 3 张表的列、类型、可空性、默认值 |
| `*-schema-constraints.txt` | 3 张表的 CHECK / FK / UNIQUE 约束（含 `ck_member_posts_tags_preset`） |
| `*-schema-triggers.txt` | 触发器定义与 `fn_member_post_images_limit` 函数体原文 |
| `*-alembic-roundtrip.log` | upgrade→downgrade→upgrade→check 四步的真实输出与退出码 |

## 数据表设计

三张表统一含 7 个字段：`id`(UUID 主键) / `org_id` / `site_id` / `created_at` /
`created_by` / `updated_at` / `deleted_at`（软删除）。

### member_posts（会员动态主表）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| author_member_id | UUID | NOT NULL | 作者会员 ID |
| author_company_id | UUID | NOT NULL | 作者所属企业 ID |
| content | VARCHAR(1000) | NOT NULL, `char_length <= 1000` | 正文，≤1000 字 |
| tags | VARCHAR(64)[] | NOT NULL, `cardinality <= 3` + `tags <@ ARRAY[6 个预设标签]` | 最多 3 个，且取值必须在 6 个预设标签内（数据库 CHECK `ck_member_posts_tags_preset`） |
| image_count | INTEGER | NOT NULL, `0..9` | 冗余图片计数 |
| status | member_post_status | NOT NULL, 默认 `pending_review` | 审核状态枚举 |
| review_reason | VARCHAR(500) | NULL | 审核驳回原因 |
| like_count | INTEGER | NOT NULL, `>= 0` | 冗余点赞计数 |
| published_at | TIMESTAMPTZ | NULL | 发布时间；`status=published` 时必填 |
| related_event_id | UUID | NULL | 关联活动 ID |

信息流分页索引：`ix_member_posts_feed (site_id, status, published_at DESC, id)`。

### member_post_images（动态图片）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| post_id | UUID | NOT NULL, FK→member_posts.id ON DELETE CASCADE | 所属动态 |
| object_key | VARCHAR(512) | NOT NULL | 对象存储键 |
| width | INTEGER | NOT NULL, `> 0` | 宽 |
| height | INTEGER | NOT NULL, `> 0` | 高 |
| sort | SMALLINT | NOT NULL, `0..8` | 排序位，对应最多 9 张 |
| sec_check_status | member_post_sec_check_status | NOT NULL, 默认 `pending` | 图片安全检查状态 |

另有部分唯一索引 `uq_member_post_images_post_sort UNIQUE (post_id, sort) WHERE deleted_at IS NULL`：
同一动态的**有效**图片不会出现重复排序位，且软删行不占用排序位（否则「删一张补一张」会被挡住）。

同一动态最多 9 张由**四层**共同保证：模型层 `@validates`（sort 0–8）→ 服务层 `attach_image()` 计数 →
行级 CHECK（`sort 0..8`、`image_count 0..9`）→ **数据库触发器 `trg_member_post_images_limit`**
（`BEFORE INSERT OR UPDATE OF post_id`，超限抛 SQLSTATE 23514）。
绕过服务层直连 SQL 也写不进第 10 行。取舍与并发分析见 [`docs/db-tradeoffs.md`](docs/db-tradeoffs.md)。

### member_post_likes（动态点赞）

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| post_id | UUID | NOT NULL, FK→member_posts.id ON DELETE CASCADE | 被点赞动态 |
| member_id | UUID | NOT NULL | 点赞会员 |

部分唯一索引 `uq_member_post_likes_active UNIQUE (post_id, member_id) WHERE deleted_at IS NULL`：
同一会员对同一动态最多 1 条有效点赞；取消点赞写 `deleted_at` 后可再次点赞。

### 枚举

| 枚举类型 | 取值 |
| --- | --- |
| `member_post_status` | `pending_review` / `published` / `rejected` / `removed` |
| `member_post_sec_check_status` | `pending` / `pass` / `risky` |

预设标签（最多 3 个，取自固定 6 个）：`新品发布` / `融资动态` / `招聘` / `合作需求` /
`活动回顾` / `日常`。

两个枚举类型由迁移显式创建与删除；模型侧 `create_type=False`，避免 Alembic 重复建类型。

## 验收标准对照

| 验收标准 | 对应测试 | 判定方式 |
| --- | --- | --- |
| AC1 迁移可升可降，alembic check 无漂移 | `tests/test_ac1_migration_roundtrip.py` | upgrade→downgrade→upgrade 后 `alembic check` 报 `No new upgrade operations detected.` |
| AC2 同会员同动态只有 1 条有效点赞，取消后可再赞 | `tests/test_ac2_like_uniqueness.py` | 服务层幂等 + 数据库部分唯一索引拒绝 + 软删后重赞 |
| AC3 按 site 查 published 并按 published_at 倒序命中索引 | `tests/test_ac3_feed_index_explain.py` | 真实 EXPLAIN 出现 `Index Scan using ix_member_posts_feed` |
| AC4 第 10 张图片被拒绝 | `tests/test_ac4_image_limit.py`；`tests/test_db_constraints.py` | 模型层 sort 越界 + 服务层超限 + 数据库 CHECK + **触发器拒绝第 10 行（23514）** |

另有：

- `tests/test_model_constraints.py`：内容长度、标签域与数量、sort 取值域、枚举定义、统一 7 字段、
  索引与约束声明等纯模型约束（不连数据库也能跑，18 条）。
- `tests/test_db_constraints.py`：**数据库侧硬约束**，全部绕过服务层与模型层直接走原生 SQL ——
  非法标签被 CHECK 拒（SQLSTATE 23514）、第 10 张图片被触发器拒（23514）、把图片改挂到已满动态被拒、
  9 张合法图片全部成功、触发器与约束在目录中的定义核对（10 条）。

合计 **41 条用例**，全部需要 PostgreSQL 16（纯模型那 18 条除外）。

### 共享库下的健壮性

`pg_class` / `pg_constraint` / `pg_trigger` / `pg_proc` 都是**库级**目录，不按 schema 隔离，
而测试库往往由多人共用。因此所有目录类断言都按当前 schema 的 oid 限定：

```sql
AND t.relnamespace = current_schema()::regnamespace   -- 表/约束
AND c.relnamespace = (:s)::regnamespace               -- 触发器
AND p.pronamespace = current_schema()::regnamespace   -- 函数
```

触发器函数名从 `pg_proc.proname` 取，而不是 `tgfoid::regproc::text`（后者在别的 schema
也有同名函数时会输出带 schema 前缀的名字，把断言变成假失败）。
若买方已在默认 schema 或别的 schema 迁移过同名表，本套用例照样通过；
`scripts/collect_evidence.py` 的采集查询同样全部带 schema 限定。

## 对接点（依赖其它工单的部分）

本单无强依赖，可独立集成。以下为**预留对接点**，接入方按下述约定即可，无需改本单代码：

- **会员/企业主数据**：`member_posts.author_member_id`、`author_company_id`、
  `member_post_likes.member_id` 均为 UUID 外键值，本单不建会员表，由会员域工单提供。
- **站点/租户主数据**：`org_id`、`site_id` 统一为 UUID，本单不建站点表。
- **活动数据**：`related_event_id` 为可选 UUID，指向活动域工单的表，本单不建外键。
- **对象存储**：`member_post_images.object_key` 是对象存储键（业务键前缀 + 文件名），
  本单只存元数据，不做上传。
- **内容审核**：`status` / `review_reason` 由工作台侧人工修改；本单只提供枚举与字段。

## 已知边界

1. 「同一动态最多 9 张」由模型层 + 服务层 + 行级 CHECK + **数据库触发器**四层保证，
   绕过应用层直连 SQL 也写不进第 10 行（实测 SQLSTATE 23514）。触发器的覆盖范围限于
   `INSERT` 与 `UPDATE OF post_id`；若有人 `UPDATE` 把软删行复活（清空 `deleted_at`），
   该动作不在触发事件内。本单不提供复活接口，需要时把事件扩成 `UPDATE` 全字段即可，
   见 `docs/db-tradeoffs.md` 第 6 节。
2. `like_count` 与 `image_count` 是冗余计数，与明细行可能短暂不一致，需要接入方在
   批量增删时自行同步。
3. `tags` 用 `VARCHAR(64)[]` 存数组，**数量**（`cardinality <= 3`）与**取值域**
   （`tags <@ ARRAY[6 个预设标签]`）都有数据库 CHECK，模型层 `@validates` 只是先一步给出
   友好错误。若将来标签需要可扩展（新增标签不免改迁移），再改成独立的标签表 + 关联表。
4. 本单不实现审核流程、不实现计数器的定时对账任务、不提供 FastAPI 接口。

## 数据与保密

仓库内所有示例数据均为虚构：UUID 取值固定为可识别的人工构造序列（非真实业务 ID），
`object_key` 一律形如 `member-journal/fake/...`，正文文案为说明性文字。
仓库不含任何真实个人信息、企业信息或客户名称；数据库连接口令只从环境变量读取。