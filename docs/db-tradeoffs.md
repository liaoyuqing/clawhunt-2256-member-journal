# 数据库侧取舍说明：标签取值域与「同一动态最多 9 张图片」

> 对应工单要求：「`tags`（最多 3 个，取自预设标签）」「同一动态最多 9 张」。

## 1. 为什么这两条必须落数据库

工单把标签取值域与图片数量都写成了**数据约束**，而不是「接口校验」：
「取自预设标签」「同一动态最多 9 张」是任何写入方都必须满足的不变量。
只放在应用层会留两个口子：

- 绕过 ORM 的写入（脚本、数据修复、其它服务的直连 SQL）；
- 并发竞态（两个事务各自读到「还没到 9 张」后同时写入）。

因此本单把两条都落到了 PostgreSQL 自己身上，应用层只作为**先失败、给出好错误信息**的第一道闸。

## 2. 标签取值域：CHECK 约束 `<@`

```sql
ALTER TABLE member_posts ADD CONSTRAINT ck_member_posts_tags_preset
  CHECK (tags <@ ARRAY['新品发布','融资动态','招聘','合作需求','活动回顾','日常']::varchar[]);
```

**为什么用数组包含运算符 `<@` 而不是别的写法**：

- `tags` 列本身就是 `varchar(64)[]`，`<@`（is contained by）语义正好是「左边数组的每个元素
  都出现在右边数组里」，一条表达式就覆盖任意 0–3 个标签的组合；
- 不用 `= ANY(...)` 逐元素比对，也不用触发器：数组运算符是集合语义，天然处理「空数组合法」
  （空集被任何集合包含，语义正确：不带标签的动态是允许的）；
- 不用独立枚举类型 + 关联表：那会引入一张只存 6 个固定值的表和多一次 JOIN，本单数据模型
  不需要标签可扩展，数组 + CHECK 更直接。

**与数量约束的分工**：`ck_member_posts_tags_count` 管「最多 3 个」，
`ck_member_posts_tags_preset` 管「只能是哪 6 个」，两条独立、互不重叠，报错信息也能区分。

## 3. 图片数量上限：触发器 + 三层应用侧闸门

行级 CHECK 只能看**单行**，无法约束「同一 post_id 的行数」，所以这条用触发器实现：

```sql
CREATE TRIGGER trg_member_post_images_limit
BEFORE INSERT OR UPDATE OF post_id ON member_post_images
FOR EACH ROW EXECUTE FUNCTION fn_member_post_images_limit();
```

函数体统计同 `post_id` 且 `deleted_at IS NULL` 的行数，`>= 9` 时
`RAISE EXCEPTION ... USING ERRCODE = 'check_violation'`（SQLSTATE **23514**）。

**三个关键设计决定**：

1. **计数排除软删行**（`WHERE deleted_at IS NULL`）：图片走软删除，「删掉一张再补一张」必须合法，
   否则用户永远无法替换已发布的第 9 张图。
2. **排除自身**（`AND id <> NEW.id`）：`UPDATE OF post_id` 把一行从 A 动态改挂到 B 动态时，
   统计 B 的行数不能把这行自己算进去，否则「B 刚好 8 张」时会误判成 9 张而拒绝移动。
3. **`BEFORE INSERT OR UPDATE OF post_id`**：只在可能改变归属或新增行时触发，普通字段更新
   （例如只改 `sec_check_status`、`sort`）不触发，避免无谓的 count 开销。

**为什么报错码用 23514 而不是自定义 SQLSTATE**：23514 是标准 `check_violation`，
接入方的统一错误处理已经按它归类「数据不满足约束」，无需为新增一条自定义码改客户端。

**与其余三层的关系（四层防护，各司其职）**：

| 层 | 手段 | 挡住什么 |
| --- | --- | --- |
| 1 | `MemberPostImage.sort` 的 `@validates`（取值域 0–8） | 应用层构图时就报错，错误信息友好 |
| 2 | `attach_image()` 先计数再写入 | 常规写入路径提前失败，不产生无效 SQL |
| 3 | 行级 CHECK：`sort 0..8`、`width/height > 0`、`image_count 0..9` | 单行取值越界 |
| 4 | 触发器 `trg_member_post_images_limit` | **同一 `post_id` 的有效行数超过 9**，含直接 SQL 与并发 |

## 4. 软删除与唯一索引：为什么图片排序位也要「部分唯一」

图片的排序位唯一性用**部分唯一索引**而不是普通唯一约束：

```sql
CREATE UNIQUE INDEX uq_member_post_images_post_sort
  ON member_post_images (post_id, sort) WHERE (deleted_at IS NULL);
```

如果写成普通 `UNIQUE (post_id, sort)`，软删的行仍占着 `(post_id, sort)` 这个位置：
用户删掉第 9 张（sort=8）再上传一张新图时，写入会撞唯一约束失败 ——
这与软删除语义直接冲突，「删一张补一张」这条最基本的编辑动作会不可用。
加上 `WHERE deleted_at IS NULL` 后，只有**有效**图片之间互斥，软删行不再占用排序位。
点赞表的部分唯一索引出于同一理由。

## 5. 并发下的行为

触发器在行级 `BEFORE` 阶段执行 `count(*)`。两个并发事务同时插入第 10、11 张时：

- 在 READ COMMITTED 下，每个事务只看到已提交的行，理论上仍可能双双通过；
- 但同一 `post_id` 的有效图片受部分唯一索引保护（(post_id, sort) 有效行互斥），
  而 sort 只有 0–8 共 9 个取值，**第 10 张必然与某个已存在的有效 sort 冲突**，由唯一索引拦下；
- 若将来放宽 sort 取值域（例如允许多种尺寸序），则需要在写路径显式加 `SELECT ... FOR UPDATE`
  锁住父行，把同一动态的并发写入串行化 —— 这是放宽取值域时必须一起做的改动，
  触发器本身不提供跨行锁。

## 6. 已知边界（明确告知验收方）

1. 触发器只覆盖 `INSERT` 与 `UPDATE OF post_id`。若有人用 `UPDATE` 把软删行**复活**
   （清空 `deleted_at`），该动作不在触发事件内，理论上可让有效行数超过 9；
   本单不提供「复活」接口，写路径也不这么用。若后续需要，把触发事件扩成
   `BEFORE INSERT OR UPDATE ON member_post_images` 即可（代价是每次字段更新都计一次数）。
2. `like_count` / `image_count` 是冗余计数，与明细行可能短暂不一致；`attach_image()` 会同步
   `image_count`，直接写表时需接入方自行维护。
3. 触发器是库内逻辑，随迁移一起版本化；如果某个部署环境禁止 `plpgsql`，需要改用
   应用层 + 父行锁的方案，本单按工单要求的 PostgreSQL 16 标准能力实现。

## 7. 验证方式

两条约束都不是「写了就算」，都有直接绕过应用层的用例：

| 约束 | 用例 | 断言 |
| --- | --- | --- |
| tags 取值域 | `tests/test_db_constraints.py::test_illegal_tag_rejected_by_db_check` | 直插 `乱写标签` → `IntegrityError`，SQLSTATE **23514**，约束名 `ck_member_posts_tags_preset` |
| tags 取值域 | `tests/test_db_constraints.py::test_tags_preset_check_exists_in_catalog` | `pg_get_constraintdef` 里包含全部 6 个预设标签 |
| 图片上限 | `tests/test_db_constraints.py::test_tenth_image_rejected_by_trigger` | 已有 9 行时直插第 10 行 → SQLSTATE **23514**，message 含 `image limit exceeded` |
| 图片上限 | `tests/test_db_constraints.py::test_trigger_blocks_update_of_post_id` | 把图片改挂到已满的动态 → 同样 23514 |
| 图片上限 | `tests/test_db_constraints.py::test_trigger_exists_in_catalog` | 触发器时机 BEFORE、行级、覆盖 INSERT 与 UPDATE、不覆盖 DELETE |
| 不误伤 | `tests/test_db_constraints.py::test_nine_images_accepted_at_db_level` | 直插 9 行全部成功 |

真实原文见 `docs/evidence/` 下的 `*-schema-constraints.txt`（CHECK 定义）与
`*-schema-triggers.txt`（触发器与函数体）。
