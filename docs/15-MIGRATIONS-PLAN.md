# ByteMoot v1.0 · 数据库迁移实施与回滚规范

**阶段**：从 P1 第一条代码开始持续执行；**状态**：执行顺序已规定，尚无实际 `migrations/*.py`、数据库或执行证据。

## 1. 为什么现在不能把最终迁移文件写死

Django 迁移是由**真实模型代码、已锁定 Django/allauth 版本和应用依赖图**产生的可执行历史。此前只有 ERD/字段字典，没有可运行项目时，提前手写最终 `0001_initial.py` 会制造模型与 migration 漂移，容易引入循环依赖或第三方表冲突。应在 P1 创建模型时同步生成、审查、执行和提交 migration。

## 2. 迁移批次与依赖计划

| 批次 | 实现内容 | 依赖 | 验收重点 |
|---|---|---|---|
| M00 | 锁定 Python、Django、allauth 和 PostgreSQL 兼容版本；建立配置与 `INSTALLED_APPS` | 无 | `AUTH_USER_MODEL` 在首迁移前定义 |
| M01 | `accounts.User` 的第一次迁移（`0001_initial`） | Django auth 相关依赖 | 空库可迁移；继承 Django AbstractUser 字段正确 |
| M02 | `siteconfig` 单例策略、`invitations` 邀请码表、`accounts.SecurityEvent` | User | policy 默认为 CLOSED；唯一键与 CHECK 生效 |
| M03 | `nodes` Group/Node；`discussions` Topic/Reply/Revision | User、Node、Topic | 外键、楼层唯一、版本约束生效 |
| M04 | `media.Asset`、`accounts.Profile`、`media.AttachmentLink` 的分批关系迁移 | User、Topic/Reply | 避免 Profile→Media→User 迁移环 |
| M05 | interactions、moderation、notifications、outbox | 既有用户/帖子/节点表 | 权限约束、幂等索引、条件唯一落库 |
| M06 | 锁定 allauth 的内部 migration 依赖，验证社交身份与邮件地址唯一/认证行为 | User、allauth 版本 | 不复制第三方表；实际 DDL 经过审查 |

**批次是依赖规划，而不是保证每个 App 恰好只有一条迁移；`00xx` 文件编号以 Django 实际生成与评审结果为准。** 第三方 allauth 的数据库迁移可在 M01 之后、需要社交账户之前按其真实依赖图执行，不强行推迟到所有业务表后。

## 3. 每个 migration PR 的必填内容

- 变更目的、相关字段字典条目、受影响表/行数、锁影响及兼容版本。
- Django 自动生成的 migration 文件及可读 SQL 审查；若含 `RunPython`，必须考虑历史模型 `apps.get_model`，数据批处理/超时以及可回退策略。
- 新列上线遵循 expand → backfill → constraint → contract；大索引避免在线阻塞，必要时 PostgreSQL `CREATE INDEX CONCURRENTLY` 使用非原子迁移并明确失败清理。
- 不在正式运行中随意修改已共享的 migration 历史，不使用 `--fake` 掩盖未知结构，不自动删除生产列、表及持久数据。
- 先备份并验证可恢复性；应用回滚与数据库回滚分开设计。不可逆数据迁移需正式变更审查，不承诺 `migrate app previous` 总能安全回退。

## 4. 必须执行的验证（开发完成后填入真实结果）

```bash
python manage.py check --deploy
python manage.py makemigrations --check --dry-run
python manage.py migrate --plan
python manage.py migrate --noinput
python manage.py showmigrations
```

除上述命令，还必须：从**全新 PostgreSQL 18 测试库**重建整套表；读取真实唯一键、外键、CHECK 与索引；测试重复字段/非法状态数据库拒绝；通过 pytest-django 的事务隔离验证原子性；在 staging 走一次版本升级和应用回滚路径。

此处命令是**待执行清单**，不代表已经运行。CI 的 `check --deploy` 必须以 production-like 安全设置运行，避免无意义的本地假阳性/假阴性。

## 5. 特别需要阻断的迁移风险

1. 自定义 User 不是第一个 accounts migration；或迁移后才改变 `AUTH_USER_MODEL`。
2. allauth 的社交账号表/邮件表被自建替代、手改或在升级时被覆盖。
3. 单例注册策略缺失，系统因此默认 OPEN；或部署初始化脚本绕过 CLOSED。
4. `invitations.uses` 更新、核销记录、User/SocialAccount 写入不在同一事务。
5. `(topic_id, floor_no)`、`(provider, uid)`、`(user_id, topic_id)` 等关键唯一性未真实落库。
6. 生产升级时把非空新列直接加到大量旧数据上，引发失败或长时间锁表。
7. 回滚只恢复 Web 容器，不处理不兼容 schema 和数据库数据回滚风险。

## 6. 迁移结果应在什么时候写

在每个实际开发 PR 完成后，生成 `artifacts/migration-evidence/<commit>/`，内容包括 Django migration 列表、对应提交、测试库执行输出、DDL 摘要和兼容/回滚说明。**这些是执行后产物，不属于当前规范阶段**。

**参考**：https://docs.djangoproject.com/en/5.2/topics/migrations/ ；https://docs.djangoproject.com/en/5.2/topics/auth/customizing/

---

## FINAL 生命周期增补

应使用 expand/backfill/switch/contract 处理生产兼容迁移，锁、索引和大表数据回填均需 staging 模拟与耗时记录。Django 5.2 → 下一受支持 Django 版本属于计划内维护，不得视为架构推翻；数据库主版本升级前后必须完成 `pg_dump`、PITR/逻辑恢复及查询计划检查。见 [23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md)。
