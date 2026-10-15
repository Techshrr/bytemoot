# ByteMoot v1.0 · Django Models 实施蓝图

**阶段**：P1–P3 开发阶段执行；**状态**：已制定实现规范，未生成或运行 Django 模型。  
**规范来源**：`02-DATABASE-ERD-AND-FIELDS.md` 与 `schema/data_dictionary.csv`。本文件只规定如何实现，不另造一套字段真值。

## 1. 实现边界和可追溯性

- 每张自有业务表对应拥有模块中的 Django Model；每个模型的 `db_table`、字段与数据库约束都必须回指字段字典。不得为了快速联调删掉非空、唯一、外键和检查约束。
- `accounts.User` **必须出现在 accounts 的第一次迁移（`0001_initial`）**，且在任何迁移运行前配置 `AUTH_USER_MODEL = "accounts.User"`。使用 `AbstractUser` 起步，记录必要的字段覆盖；用户名、邮箱标准化在表单/服务/Manager 与数据库约束双重校验。
- 不自己复制 `django-allauth` 管理的 `account_emailaddress`、`socialaccount_socialaccount` 等第三方表；锁定版本后审查实际迁移，遵循官方模型和适配器 API。
- 每个 Model 明确 `on_delete`，关键用户、主题、邀请码关系不得发生意外级联删除。自有表用 `BigAutoField`，仅 outbox 事件另用 UUID 主键。
- 模型保存方法与信号不承载跨模块业务事务；写操作必须经模块 `services.py`。对外查询必须经 `selectors.py` 统一可见性过滤。

## 2. 按拥有方实现的模型清单

| 模块 | 模型（建议类名） | 表名 | 重点约束 |
|---|---|---|---|
| accounts | User / Profile / SecurityEvent | `accounts_user`, `accounts_profile`, `accounts_security_event` | User 自定义首迁移；用户名、邮箱唯一；Profile 一对一 |
| invitations | Invitation / Redemption | `invitations_invitation`, `invitations_redemption` | 邀请码只存 HMAC 摘要；计数区间 CHECK；user 核销唯一 |
| siteconfig | RegistrationPolicy / SiteSettings / ChangeLog | `siteconfig_registration_policy`, `siteconfig_site_settings`, `siteconfig_change_log` | 注册策略单行 `id=1`；默认 CLOSED；变更可审计 |
| nodes | Group / Node | `nodes_group`, `nodes_node` | slug 唯一；禁止业务误级联 |
| discussions | Topic / Reply / TopicRevision / ReplyRevision | `discussions_topic`, `discussions_reply`, `discussions_topic_revision`, `discussions_reply_revision` | 主题楼层计数；`(topic,floor_no)` 唯一；修订版本唯一 |
| interactions | Bookmark / NodeFollow / TopicFollow | `interactions_bookmark`, `interactions_node_follow`, `interactions_topic_follow` | 各 `(user,target)` 唯一 |
| moderation | Report / Action / RoleGrant | `moderation_report`, `moderation_action`, `moderation_role_grant` | 报告/处罚恰好关联一个目标；有作用域授权 |
| notifications | Notification / OutboxEvent | `notifications_notification`, `notifications_outbox_event` | 通知幂等键唯一；outbox 租约/状态/重试 |
| media | Asset / AttachmentLink | `media_asset`, `media_attachment_link` | storage_key 唯一；附件关联唯一且目标互斥 |
| search | 无持久业务真值模型 | — | 使用可替换的查询接口，初期无需独立搜索表 |

**说明**：这是当前字段字典的 24 张自有业务表；Django / allauth 内部表不计入。`apps.search`、`web` 不等于必须建数据库表。

## 3. 用户模型的关键决策

1. `User` 仅保存身份、认证必要状态和审计关联；昵称、头像、签名放在 `Profile`。不要把 Google/GitHub 的用户昵称当作稳定主键。
2. `status` 与 `is_active` 必须有**一个明确的同步规则**。PENDING_VERIFICATION 不应能发表内容；验证码确认端点应经专用受限服务处理，而不是依赖普通登录即可激活。
3. Google/GitHub 首次注册创建的用户、allauth SocialAccount、必要 EmailAddress、邀请码核销应由同一注册编排服务在同一个数据库事务内完成。必须先用真实锁定版本的 allauth 集成测试证明能满足这一约束，不能假设 `save_user` hook 自动满足。
4. 用户名采用规范化后小写 ASCII；公开 `display_name` 可支持 Unicode。邮箱归一化算法在服务端、Manager、数据库约束中应一致，不能凭空合并 Gmail 点号或加号。
5. 与外部身份的稳定映射是 `(provider, uid)`；已登录用户主动绑定必须验证当前身份、确保该外部 subject 未被占用；不按同邮箱自动合并。

## 4. 跨模块关系及迁移环

- `accounts.Profile.avatar_asset` → `media.Asset`，而 `media.Asset.owner` → `accounts.User`：先创建 `User`，之后创建媒体和资料，再单独补头像外键，避免初始迁移形成循环依赖。
- `discussions.Topic` → `nodes.Node` 与 `accounts.User`；`Reply` → `Topic` 与 `User`。先创建 Node 和 Topic，再创建 Reply/Revision。
- 审核和通知模块持有到 Topic/Reply 的数据库外键；只读跨模块访问可以 ORM join，但写入他模块必须通过拥有方服务。
- `Reply.reply_to` 必须检查同一 Topic、仅引用允许范围的回复；单列数据库外键不能自动表达“属于同一主题”，必须增加服务层验证及防绕过测试，必要时设计数据库触发器需单独 ADR。
- `RoleGrant` 中带 NULL 的活动唯一约束应在 PostgreSQL 18 真正生成并检查，不能只依赖 Django 表单。所有条件唯一、函数索引及 `CHECK` 都须对照实际 DDL 审查。

## 5. 模型与服务边界的标准产物

每个实装模块必须提交：

- `models.py` 或 `models/`；`services.py`；`selectors.py`；`permissions.py`（有对象权限的模块）；`admin.py`；迁移文件；模块测试。
- 枚举和状态转换表；输入/输出协议；数据库唯一约束和查询索引；字段字典变更；对应 ADR（若修改既定基线）。
- 重要数据不可变式的正反例测试：用户名/邮箱重复、邀请码超卖、非法编辑、越权访问、回复楼层并发、同主体外部身份重复绑定。
- Django `makemigrations --check --dry-run` 不应出现意外变更；`sqlmigrate` 和 PostgreSQL catalog 的检查结果存入**开发后生成的验收记录**，不能现在伪造。

## 6. 未实施的事项

本文件不是 `models.py`，不包含可直接执行的迁移。正式开始开发时，按本蓝图在真实 Django 项目中实现，并先通过 `accounts.User` 的空库迁移。模型字段发生经批准的变化时，同步更新字段字典、ERD、测试和迁移，不允许出现三套互相矛盾的定义。

**参考**：https://docs.djangoproject.com/en/5.2/topics/auth/customizing/ ；https://docs.djangoproject.com/en/5.2/ref/models/constraints/

---

## FINAL 模型实现审查增补

**不新增表**：本次定稿维持 24 张业务表及 204 条逻辑字段定义。代码开发允许按照明确 ADR 修正真实框架字段，必须同步 csv/生成器、迁移和测试。`notifications_outbox_event` 仍按现有状态机 `PENDING/PROCESSING/DONE/FAILED`，不添加未经审查的 Worker 状态列。ORM 关系需用真实数据库约束保证唯一性和安全边界。参考 [19](19-RELIABLE-JOBS-AND-OUTBOX.md)、[27](27-CHANGE-CONTROL-AND-ADR-REVIEW.md)。
