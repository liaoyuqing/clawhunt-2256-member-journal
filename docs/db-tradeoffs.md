# 数据库侧取舍说明：同一动态最多 9 张图片

> 对应工单要求：「同一动态最多 9 张」；「本单只建表与枚举」。

## 1. 需求里三种可能的落点

「最多 9 张」可以落在三个不同层次，各有取舍：

| 层次 | 手段 | 能挡住什么 | 挡不住什么 |
| --- | --- | --- | --- |
| 应用/模型层 | `@validates` 校验 + 服务层计数 | 绝大多数业务写入路径 | 直连 SQL、并发竞态、其它服务绕过 ORM |
| 数据库行级约束 | `CHECK (image_count BETWEEN 0 AND 9)` | 计数列被写越界 | 真实图片行数超限（计数列可与实际行数不一致） |
| 数据库对象级约束 | 触发器 / 物化视图 / 分区 | 真实图片行数超限 | 触发器带来写入开销与维护成本 |

## 2. 本单的选择（三层防护，不做触发器）

本单采用「模型层 + 数据库行级约束 + 表结构约束」三层，**不建触发器**：

1. **模型层（主路径）**
   - `MemberPostImage.sort` 上的 `@validates` 限定取值域 `0–8`（对应最多 9 张）。
   - 服务层 `attach_image()` 在写入前统计该动态当前未删除图片数，达到 9 张即抛
     `ImageLimitExceeded`（`src/member_journal/services.py`）。
2. **数据库行级约束（兜底）**
   - `member_post_images.sort` 上 `CHECK (sort >= 0 AND sort <= 8)`
     （`ck_member_post_images_sort_range`）；
   - `member_post_images` 上 `UNIQUE (post_id, sort)`
     （`uq_member_post_images_post_sort`），保证同一动态不会出现两个相同的排序位；
   - `member_posts.image_count` 上 `CHECK (image_count >= 0 AND image_count <= 9)`
     （`ck_member_posts_image_count_range`）。
3. **软删除语义**
   - 图片与动态统一走 `deleted_at` 软删除；计数与上限判断都只统计 `deleted_at IS NULL` 的行，
     所以「删掉一张再补一张」始终合法，删除不会突破上限。

## 3. 为什么不在数据库建触发器

**理由**：

- 工单明确写「本单只建表与枚举」，内容审核与图片生命周期由工作台侧负责。触发器属于
  额外的服务端逻辑，会被后续工单的工作台/小程序接口反复绕过或重复实现，容易出现
  「触发器与业务规则不一致」的历史包袱。
- 触发器在并发下的正确性依赖锁语义：两个并发事务同时插入第 10 张图片时，
  计数型触发器需要在 `member_posts` 行上加锁（`SELECT ... FOR UPDATE`）才能保证不超限，
  这会把同一动态的并发写入串行化，热点动态下写吞吐会明显下降。
- 行级 CHECK 约束零额外开销、由 PostgreSQL 内核保证，属于「便宜且可靠」的那一类兜底。

**代价与已知边界（明确告知验收方）**：

- 绕过服务层直接写 `member_post_images` 时，数据库只能保证「单个 sort 值在 0–8 之间」
  与「(post_id, sort) 不重复」，**不能保证某个 post_id 的图片行数不超过 9**。
  例：有人用 sort=0..8 之外的 9 个不同取值重复插入同一 post_id，CHECK 挡不住。
  因此**写路径必须走 `attach_image()`**（小程序端与工作台端都要走同一服务函数）。
- `member_posts.image_count` 是冗余计数，与实际图片行数可能短暂不一致（例如图片写入后事务
  未提交、或批量软删除未同步计数）。计数由服务层在 `attach_image()` 内同步维护；
  接入方若直接增删图片行，必须自行同步 `image_count`。

## 4. 如果将来要求「数据库强制不超过 9 张」

推荐的升级路径（按侵入性从低到高）：

1. **先加 CHECK，再加触发器**：`ALTER TABLE member_post_images ADD CONSTRAINT
   ck_member_post_images_sort_range CHECK (sort >= 0 AND sort <= 8)` 已在本单落地；
   触发器版本建议写成 `BEFORE INSERT` + `SELECT count(*) FROM member_post_images
   WHERE post_id = NEW.post_id AND deleted_at IS NULL` 并对父表行加锁。
2. **按 post_id 分区/分桶**（数据量级很大时）：把每个动态的图片行物理限制在一个分区内，
   由分区数量约束上限；代价是分区管理复杂度上升，本单数据量级不需要。
3. **对象存储侧兜底**：上传流程在对象存储（OSS/COS）侧限制单个业务键下的对象数量，
   数据库只保存元数据。本单 `object_key` 已预留为业务键前缀，便于对接。

## 5. 点赞唯一性为什么用部分唯一索引而不是触发器

- 需求本身就是「同一 (post_id, member_id) 最多 1 条有效点赞（deleted_at IS NULL）」，
  PostgreSQL 的部分唯一索引 `UNIQUE (post_id, member_id) WHERE deleted_at IS NULL`
  正好表达这条语义，且取消点赞（写 `deleted_at`）后可以重新点赞；
- 触发器实现需要额外的并发锁与去重表，复杂度高、收益为零；
- 部分唯一索引会被 Alembic 正确反射（`postgresql_where` 会被反射成 dialect option），
  因此 `alembic check` 无漂移，见 `docs/evidence/` 下的实测输出。

## 6. 索引用列表达式而非 text() 的原因

信息流索引 `ix_member_posts_feed` 在模型里写作：

```python
Index(
    "ix_member_posts_feed",
    MemberPost.site_id,
    MemberPost.status,
    MemberPost.published_at.desc(),
    MemberPost.id,
)
```

如果写成 `text("published_at DESC")`，PostgreSQL 会把它当成**表达式索引**；
反射回来时该列的 `column_names` 变成 `None`，与模型元数据对不上，
`alembic check` 会误报「remove_index + add_index」的漂移。用列表达式
`published_at.desc()` 则反射后仍是普通列，签名一致，漂移为零。
这一取舍是实测出来的：同一张表上三种写法各跑一次 `alembic check`，只有列表达式版本
报告 `No new upgrade operations detected.`。
