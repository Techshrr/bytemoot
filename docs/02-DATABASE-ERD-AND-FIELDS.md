# ByteMoot v1.0 · 数据库 ERD 与字段规范

**版本**：1.0.0 · **制定时间**：2026-10-15 · **状态**：待实现的规范基线（并非实际迁移结果）

## 一、全局数据库约定

- 主库 PostgreSQL 18（制定时官方当前补丁 18.6），所有应用表使用 `UTF8`、UTC、`TIMESTAMPTZ`。应用层调用时区转换，永不存无时区的本地时间。
- 主表 ID 默认 `BIGINT` 自增（Django `BigAutoField`）；事件 outbox 使用 UUID。所有记录默认禁用物理级联删除涉及用户、帖子和审核的关键数据。
- 字符串列须设置明确长度；`VARCHAR` 长度按字符而不是 Unicode 显示宽度，服务层另校验 Unicode 实际长度/空白；状态枚举由代码与 CHECK 联合验证。
- 邮箱在写入前按统一规范化策略（trim + NFC + casefold 到规范小写；域名 IDNA 处理须测试）转换，v1 不做 Gmail 点号/加号自作主张归并；数据库对 `email` 施加规范化值唯一索引。
- 用户名 v1 只允许 ASCII `[a-z0-9_]{3,24}` 并统一小写，数据库唯一；允许独立的 Unicode 显示名。
- 大多 `created_at`/`updated_at` 在 ORM 服务填充；文档 `now()` 为模型层初始默认语义，实际 migration 的 DB default 要与实现一致，不应假定 ORM 默认即数据库默认。
- 字段中 FK 代表关系逻辑；Django 数据库约束和 `on_delete=PROTECT/RESTRICT/SET_NULL` 必须按表声明落到实际迁移，且跨模块写入只能经拥有方服务。
- `NOT NULL` 的必填不等于空字符串有效；输入层校验长度和空白，避免无内容记录。
- `status` 字段、头像、附件、审核、邀请码的状态转换均只能调用其模块服务，防止非法跳转。

## 二、ERD（核心关系）

```mermaid
erDiagram
  accounts_user ||--|| accounts_profile : has
  accounts_user ||--o{ invitations_invitation : issues
  invitations_invitation ||--o{ invitations_redemption : redeemed
  accounts_user ||--o| invitations_redemption : registered_with
  accounts_user ||--o{ discussions_topic : authors
  accounts_user ||--o{ discussions_reply : writes
  nodes_group ||--o{ nodes_node : contains
  nodes_node ||--o{ discussions_topic : categorizes
  discussions_topic ||--o{ discussions_reply : receives
  discussions_reply o|--o{ discussions_reply : references
  discussions_topic ||--o{ discussions_topic_revision : revisions
  discussions_reply ||--o{ discussions_reply_revision : revisions
  accounts_user ||--o{ interactions_bookmark : saves
  discussions_topic ||--o{ interactions_bookmark : saved_by
  accounts_user ||--o{ interactions_node_follow : follows
  nodes_node ||--o{ interactions_node_follow : followed_by
  accounts_user ||--o{ interactions_topic_follow : subscribes
  discussions_topic ||--o{ interactions_topic_follow : subscribed_by
  accounts_user ||--o{ notifications_notification : receives
  media_asset ||--o| media_attachment_link : attached
  discussions_topic o|--o{ media_attachment_link : files
  discussions_reply o|--o{ media_attachment_link : files
  accounts_user ||--o{ moderation_report : reports
  accounts_user ||--o{ moderation_action : moderates
  accounts_user ||--o{ moderation_role_grant : grants
```

ERD 用于阅读核心外键；并未绘出所有辅助表、Django 内置认证组/权限 M2M 与 allauth 底层表。字段字典才是本项目 v1 设计范围的完整表清单。

## 三、第三方库拥有的数据库表

- Django 内置：`django_migrations`、`django_content_type`、`auth_group`、`auth_permission`、`django_admin_log`、`django_session`，以及自有 User 模型的 `accounts_user_groups`、`accounts_user_user_permissions` 等 M2M（是否启用视最终迁移）。
- django-allauth 自带：`account_emailaddress`、`account_emailconfirmation`（取决于版本/设置）、`socialaccount_socialaccount`、`socialaccount_socialtoken`、`socialaccount_socialapp` 等；**以已锁定 django-allauth 版本实际 migration 为唯一字段依据**，本设计不仿造或修改这些第三方表。
- Google/GitHub 的 provider stable subject 在 allauth `SocialAccount.uid` 或等价字段，必须设置/验证 `(provider, uid)` 唯一、绑定所有权和不按邮箱自动合并。邮箱认证真值由 allauth 的已验证 EmailAddress 与 ByteMoot 账户激活流程保持一致。

## 四、业务表字段字典

**业务表数量：24 张。** 下述索引名为建议逻辑名，开发应以 Django 自动生成/命名约束为准，并校验 PostgreSQL 真实 DDL。

### 1. `accounts_user` — 唯一站内身份；首个 Django migration 建立自有 User

**所属模块**：`accounts`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK，不变；站内公开 URL 可用此 ID |
| `email` | VARCHAR(254) | 否 | 无 | 规范化小写，UNIQUE；联系邮箱而非外部身份键 |
| `username` | VARCHAR(24) | 否 | 无 | 规范化小写 ASCII [a-z0-9_]{3,24}；UNIQUE |
| `password` | VARCHAR(128) | 否 | Django unusable password 可用 | 只存安全哈希或 unusable 值；OAuth 账号可无密码 |
| `status` | VARCHAR(24) | 否 | PENDING_VERIFICATION | PENDING_VERIFICATION / ACTIVE / SUSPENDED / CLOSED |
| `is_active` | BOOLEAN | 否 | false | 与可登录状态策略一致，激活后 true；禁用 false |
| `is_staff` | BOOLEAN | 否 | false | 仅受授权内部后台员工 |
| `is_superuser` | BOOLEAN | 否 | false | 高敏角色，必须二次验证 |
| `last_login` | TIMESTAMPTZ | 是 | NULL | Django 内置最近登录 |
| `date_joined` | TIMESTAMPTZ | 否 | now() | Django AbstractUser 兼容 |
| `created_via` | VARCHAR(16) | 否 | 无 | EMAIL / GOOGLE / GITHUB / ADMIN |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 更新由应用维护 |
| `closed_at` | TIMESTAMPTZ | 是 | NULL | 帐号关闭时间，隐私清除另行审计 |

- **主键 / 约束**：PK(id); UQ(lower(email)); UQ(username); CHECK(status IN specified enum)
- **建议索引**：idx_user_status_created(status,date_joined DESC)
- **额外规则**：继承 AbstractUser 还将包含 Django 定义的 first_name/last_name 和组/权限多对多关联；实际迁移须与 Django 匹配，禁止人工截删。邮箱验证真值由 allauth account_emailaddress 及验证流程管理。

### 2. `accounts_profile` — 非敏感公开资料；一用户一资料

**所属模块**：`accounts`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `user_id` | BIGINT FK accounts_user.id | 否 | 无 | PK; ON DELETE RESTRICT/隐私清除流程 |
| `display_name` | VARCHAR(40) | 否 | username 衍生 | 公开展示名，允许 Unicode |
| `bio` | VARCHAR(500) | 否 | 空字符串 | 公开介绍，输出安全转义 |
| `avatar_asset_id` | BIGINT FK media_asset.id | 是 | NULL | 头像受控存储；跨模块 FK，分批 migration |
| `website_url` | VARCHAR(2048) | 是 | NULL | 只允许 http/https 且安全转义 |
| `timezone` | VARCHAR(64) | 否 | UTC | 仅展示偏好，数据库总是 UTC |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 最近编辑时间 |

- **主键 / 约束**：PK(user_id); FK(avatar_asset_id)
- **建议索引**：idx_profile_display(display_name)
- **额外规则**：允许用户注销时将个人资料匿名化；不得通过 profile 暴露登录邮箱。

### 3. `accounts_security_event` — 必要身份安全审计，不长期记录原始敏感信息

**所属模块**：`accounts`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `user_id` | BIGINT FK accounts_user.id | 是 | NULL | 匿名或不存在账号事件为空；ON DELETE SET NULL |
| `kind` | VARCHAR(48) | 否 | 无 | LOGIN_FAILED / EMAIL_VERIFIED / PASSWORD_RESET 等白名单 |
| `ip_net_masked` | VARCHAR(80) | 是 | NULL | 截断或匿名化的 IP/网段，不存完整长期原始 IP |
| `ua_digest` | CHAR(64) | 是 | NULL | 经过审计策略计算的客户端 UA 摘要 |
| `metadata` | JSONB | 否 | {} | 严格白名单，禁止密钥、token、邀请码、原始邮件地址 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 记录时间 |
| `expires_at` | TIMESTAMPTZ | 否 | 策略决定 | 用于数据保留/周期清理 |

- **主键 / 约束**：PK(id); FK(user_id)
- **建议索引**：idx_security_user_time(user_id,created_at DESC); idx_security_expiry(expires_at)
- **额外规则**：安全事件默认保留建议 90 天，依据实际地区合规审查。

### 4. `invitations_invitation` — 邀请码配额及权限；数据库只保存摘要

**所属模块**：`invitations`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `code_digest` | CHAR(64) | 否 | 无 | HMAC-SHA256 十六进制，UNIQUE，绝不保存明文邀请码 |
| `code_key_version` | SMALLINT | 否 | 1 | 支持版本化 HMAC 密钥轮换 |
| `issuer_id` | BIGINT FK accounts_user.id | 否 | 无 | 创建人；ON DELETE RESTRICT |
| `max_uses` | INTEGER | 否 | 1 | 最大使用次数，正整数 |
| `uses` | INTEGER | 否 | 0 | 已成功注册次数 |
| `bound_email_digest` | CHAR(64) | 是 | NULL | 可选绑定邮件，独立 HMAC key + normalize |
| `expires_at` | TIMESTAMPTZ | 是 | NULL | NULL 表示无固定过期（UI 应建议设置） |
| `state` | VARCHAR(16) | 否 | ACTIVE | ACTIVE / REVOKED |
| `note` | VARCHAR(160) | 否 | 空字符串 | 仅管理员可见，禁止放敏感数据 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 创建时间 |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 修改时间 |

- **主键 / 约束**：PK(id); UQ(code_digest); CHECK(max_uses > 0); CHECK(uses BETWEEN 0 AND max_uses); FK(issuer_id)
- **建议索引**：idx_invite_active(state,expires_at)
- **额外规则**：验证码/邀请码是不同对象，不可通用；真实有效性还要与当前时间、邮箱和注册模式一并判断。

### 5. `invitations_redemption` — 邀请码核销事实记录，一账号至多一次核销

**所属模块**：`invitations`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `invitation_id` | BIGINT FK invitations_invitation.id | 否 | 无 | ON DELETE RESTRICT |
| `user_id` | BIGINT FK accounts_user.id | 否 | 无 | UNIQUE；ON DELETE RESTRICT，清除需先留存必要审计 |
| `channel` | VARCHAR(16) | 否 | 无 | EMAIL / GOOGLE / GITHUB |
| `redeemed_at` | TIMESTAMPTZ | 否 | now() | 创建用户事务内填写 |

- **主键 / 约束**：PK(id); UQ(user_id); FK(invitation_id)
- **建议索引**：idx_redemption_invitation(invitation_id,redeemed_at)
- **额外规则**：invitation.uses 与 redemption 数量须恒等；更新与插入同一事务。

### 6. `siteconfig_registration_policy` — 唯一注册模式与新注册渠道开关，动态最终判定

**所属模块**：`siteconfig`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | SMALLINT | 否 | 1 | 唯一单例 PK，CHECK(id=1) |
| `mode` | VARCHAR(16) | 否 | CLOSED | OPEN / INVITE_ONLY / CLOSED；生产前须审批启用 |
| `email_signup_enabled` | BOOLEAN | 否 | true | 只限制新账号 |
| `google_signup_enabled` | BOOLEAN | 否 | false | 完成 OAuth 配置及测试后开启 |
| `github_signup_enabled` | BOOLEAN | 否 | false | 完成 OAuth 配置及测试后开启 |
| `version` | BIGINT | 否 | 1 | 每次更新递增，用于审计与一致性 |
| `updated_by_id` | BIGINT FK accounts_user.id | 是 | NULL | ON DELETE SET NULL |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 更新时刻 |

- **主键 / 约束**：PK(id); CHECK(id=1); CHECK(mode in enum)
- **建议索引**：PK singleton row lock
- **额外规则**：最终创建账户必须锁定/读取此行并在同一事务中检查邀请码；读取缓存不得用于最终授权。

### 7. `siteconfig_site_settings` — 站点公共显示配置，不包含任何凭证

**所属模块**：`siteconfig`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | SMALLINT | 否 | 1 | 唯一单例主键 CHECK(id=1) |
| `site_name` | VARCHAR(80) | 否 | ByteMoot | 页面邮件品牌名 |
| `site_description` | VARCHAR(200) | 否 | 产品描述 | 用于 metadata，输出安全转义 |
| `default_locale` | VARCHAR(16) | 否 | zh-hans | 展示语言 |
| `maintenance_mode` | BOOLEAN | 否 | false | 维护页开关，与注册关闭不同 |
| `robots_indexing_enabled` | BOOLEAN | 否 | false | 仅生产审查后可开放 |
| `updated_by_id` | BIGINT FK accounts_user.id | 是 | NULL | 修改人 |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 修改时间 |

- **主键 / 约束**：PK(id); CHECK(id=1)
- **建议索引**：singleton row
- **额外规则**：不存 SMTP/OAuth/SECRET_KEY 等密钥。

### 8. `siteconfig_change_log` — 敏感设置变更审计

**所属模块**：`siteconfig`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `actor_id` | BIGINT FK accounts_user.id | 是 | NULL | ON DELETE SET NULL |
| `subject` | VARCHAR(64) | 否 | 无 | registration_policy / site_settings / role_grant 等 |
| `old_values` | JSONB | 否 | {} | 仅白名单非秘密字段 |
| `new_values` | JSONB | 否 | {} | 仅白名单非秘密字段 |
| `reason` | VARCHAR(500) | 否 | 无 | 变更理由 |
| `request_id` | UUID | 是 | NULL | 追踪请求 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 仅追加记录 |

- **主键 / 约束**：PK(id); FK(actor_id)
- **建议索引**：idx_change_actor_time(actor_id,created_at DESC); idx_change_subject_time(subject,created_at DESC)
- **额外规则**：数据库写权限与管理员 UI 约束，追加式存储；按保留政策管理。

### 9. `nodes_group` — 节点的一级主题分组

**所属模块**：`nodes`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `slug` | VARCHAR(48) | 否 | 无 | 小写 URL 友好；UNIQUE |
| `name` | VARCHAR(60) | 否 | 无 | 展示名称 |
| `sort_order` | INTEGER | 否 | 0 | 显示顺序 |
| `status` | VARCHAR(16) | 否 | ACTIVE | ACTIVE / HIDDEN |
| `created_at` | TIMESTAMPTZ | 否 | now() | 创建时间 |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 更新时间 |

- **主键 / 约束**：PK(id); UQ(slug)
- **建议索引**：idx_group_status_order(status,sort_order,id)
- **额外规则**：若节点组隐藏，不自动删除子节点和主题。

### 10. `nodes_node` — 主题所属节点；稳定 slug 与独立状态

**所属模块**：`nodes`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `group_id` | BIGINT FK nodes_group.id | 否 | 无 | ON DELETE RESTRICT |
| `slug` | VARCHAR(48) | 否 | 无 | 站点级 UNIQUE，ASCII 小写 |
| `name` | VARCHAR(80) | 否 | 无 | 节点显示标题 |
| `description` | TEXT | 否 | 空字符串 | 安全渲染内容 |
| `status` | VARCHAR(16) | 否 | ACTIVE | ACTIVE / READ_ONLY / HIDDEN |
| `sort_order` | INTEGER | 否 | 0 | 分组内排序 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 创建时间 |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 更新时间 |

- **主键 / 约束**：PK(id); UQ(slug); FK(group_id)
- **建议索引**：idx_node_group_order(group_id,status,sort_order)
- **额外规则**：节点更名维护 redirects，不直接改变主题的 topic.id。

### 11. `discussions_topic` — 主题内容与最后活跃状态

**所属模块**：`discussions`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `node_id` | BIGINT FK nodes_node.id | 否 | 无 | ON DELETE RESTRICT |
| `author_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT，账户关闭做显示匿名化 |
| `title` | VARCHAR(180) | 否 | 无 | 禁止空白、限制 Unicode 实际长度 |
| `body_md` | TEXT | 否 | 无 | 受限 Markdown 源码，绝不直接当安全 HTML |
| `status` | VARCHAR(16) | 否 | PUBLISHED | PUBLISHED / HIDDEN / DELETED |
| `is_locked` | BOOLEAN | 否 | false | 锁帖不可继续回复 |
| `is_pinned` | BOOLEAN | 否 | false | 置顶显示状态 |
| `reply_count` | INTEGER | 否 | 0 | 冗余计数，事务维护，可重算 |
| `next_floor_no` | BIGINT | 否 | 1 | 分配楼层计数器，Topic 行锁维护 |
| `last_activity_at` | TIMESTAMPTZ | 否 | now() | 排序时间 |
| `version` | INTEGER | 否 | 1 | 乐观锁版本及修订 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 首次发表 |
| `updated_at` | TIMESTAMPTZ | 否 | now() | 最近编辑（不等于最后回复） |

- **主键 / 约束**：PK(id); FK(author_id,node_id); CHECK(reply_count>=0); CHECK(next_floor_no>=1); CHECK(version>=1)
- **建议索引**：idx_topics_node_active(node_id,status,last_activity_at DESC,id DESC); idx_topics_global(status,last_activity_at DESC,id DESC); idx_topics_author(author_id,created_at DESC)
- **额外规则**：主题创建与回复计数属于 discussions 唯一写入职责；禁止删除作者时级联删帖。

### 12. `discussions_reply` — 扁平回复及引用关系

**所属模块**：`discussions`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `topic_id` | BIGINT FK discussions_topic.id | 否 | 无 | ON DELETE RESTRICT |
| `author_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT |
| `reply_to_id` | BIGINT FK discussions_reply.id | 是 | NULL | 仅引用同一 topic 的早期回复，服务层校验 |
| `floor_no` | BIGINT | 否 | 无 | 主题内严格唯一，永不重排 |
| `body_md` | TEXT | 否 | 无 | 受限 Markdown 原文 |
| `status` | VARCHAR(16) | 否 | PUBLISHED | PUBLISHED / HIDDEN / DELETED |
| `version` | INTEGER | 否 | 1 | 乐观锁版本 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 回复创建时刻 |
| `edited_at` | TIMESTAMPTZ | 是 | NULL | 编辑时间 |

- **主键 / 约束**：PK(id); UQ(topic_id,floor_no); FK(topic_id,author_id,reply_to_id); CHECK(floor_no>0)
- **建议索引**：idx_reply_topic_floor(topic_id,floor_no); idx_reply_author(author_id,created_at DESC)
- **额外规则**：跨主题引用必须拒绝。删除不回收 floor_no。

### 13. `discussions_topic_revision` — 主题版本快照，受隐私清除/审核范围限制

**所属模块**：`discussions`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `topic_id` | BIGINT FK discussions_topic.id | 否 | 无 | ON DELETE RESTRICT |
| `editor_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT |
| `version` | INTEGER | 否 | 无 | 对应 topic.version 的唯一版本 |
| `title` | VARCHAR(180) | 否 | 无 | 变更后标题快照 |
| `body_md` | TEXT | 否 | 无 | 对应版本 Markdown 快照 |
| `reason` | VARCHAR(300) | 否 | 空字符串 | 编辑原因 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 变更时间 |

- **主键 / 约束**：PK(id); UQ(topic_id,version)
- **建议索引**：idx_topic_revision(topic_id,version DESC)
- **额外规则**：首次内容也建立版本 1 快照或有严格单一策略，实际实现统一。

### 14. `discussions_reply_revision` — 回复版本快照

**所属模块**：`discussions`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `reply_id` | BIGINT FK discussions_reply.id | 否 | 无 | ON DELETE RESTRICT |
| `editor_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT |
| `version` | INTEGER | 否 | 无 | 对应 reply.version |
| `body_md` | TEXT | 否 | 无 | 变更后 Markdown 快照 |
| `reason` | VARCHAR(300) | 否 | 空字符串 | 编辑说明 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 变更时间 |

- **主键 / 约束**：PK(id); UQ(reply_id,version)
- **建议索引**：idx_reply_revision(reply_id,version DESC)
- **额外规则**：被审核删除的敏感版本不可公开访问。

### 15. `interactions_bookmark` — 用户收藏的主题

**所属模块**：`interactions`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `user_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT |
| `topic_id` | BIGINT FK discussions_topic.id | 否 | 无 | ON DELETE RESTRICT |
| `created_at` | TIMESTAMPTZ | 否 | now() | 收藏时间 |

- **主键 / 约束**：PK(id); UQ(user_id,topic_id)
- **建议索引**：idx_bookmark_user_time(user_id,created_at DESC)
- **额外规则**：重复收藏幂等；本人列表不能泄漏隐藏主题正文。

### 16. `interactions_node_follow` — 用户关注节点

**所属模块**：`interactions`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `user_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT |
| `node_id` | BIGINT FK nodes_node.id | 否 | 无 | ON DELETE RESTRICT |
| `created_at` | TIMESTAMPTZ | 否 | now() | 关注时间 |

- **主键 / 约束**：PK(id); UQ(user_id,node_id)
- **建议索引**：idx_node_follow_user(user_id,created_at DESC)
- **额外规则**：关注权限与可见性由服务核验。

### 17. `interactions_topic_follow` — 用户订阅主题回复

**所属模块**：`interactions`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `user_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT |
| `topic_id` | BIGINT FK discussions_topic.id | 否 | 无 | ON DELETE RESTRICT |
| `created_at` | TIMESTAMPTZ | 否 | now() | 订阅时间 |

- **主键 / 约束**：PK(id); UQ(user_id,topic_id)
- **建议索引**：idx_topic_follow_user(user_id,created_at DESC)
- **额外规则**：订阅通知通过 outbox，关注行为不在 HTTP 请求里发送邮件。

### 18. `moderation_report` — 用户内容举报；三个可选目标必须恰有一个

**所属模块**：`moderation`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `reporter_id` | BIGINT FK accounts_user.id | 否 | 无 | ON DELETE RESTRICT |
| `topic_id` | BIGINT FK discussions_topic.id | 是 | NULL | 三个目标 FK 选一个 |
| `reply_id` | BIGINT FK discussions_reply.id | 是 | NULL | 三个目标 FK 选一个 |
| `user_id` | BIGINT FK accounts_user.id | 是 | NULL | 三个目标 FK 选一个 |
| `category` | VARCHAR(32) | 否 | OTHER | SPAM / ABUSE / ILLEGAL / OTHER |
| `reason` | VARCHAR(2000) | 否 | 无 | 举报说明，限制长度 |
| `status` | VARCHAR(16) | 否 | OPEN | OPEN / TRIAGED / RESOLVED / REJECTED |
| `created_at` | TIMESTAMPTZ | 否 | now() | 创建时间 |
| `resolved_at` | TIMESTAMPTZ | 是 | NULL | 结案时间 |

- **主键 / 约束**：PK(id); CHECK(one of topic_id/reply_id/user_id non-null); FK(all *_id)
- **建议索引**：idx_report_status_created(status,created_at); idx_report_reporter(reporter_id,created_at DESC)
- **额外规则**：拒绝任意 target_type + target_id 无 FK 的多态关系。

### 19. `moderation_action` — 所有人工审核处罚行为事实记录

**所属模块**：`moderation`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `actor_id` | BIGINT FK accounts_user.id | 否 | 无 | 操作者，不允许自行赋权 |
| `affected_user_id` | BIGINT FK accounts_user.id | 是 | NULL | 恰一个目标 |
| `topic_id` | BIGINT FK discussions_topic.id | 是 | NULL | 恰一个目标 |
| `reply_id` | BIGINT FK discussions_reply.id | 是 | NULL | 恰一个目标 |
| `report_id` | BIGINT FK moderation_report.id | 是 | NULL | 来源举报，可缺省 |
| `action` | VARCHAR(32) | 否 | 无 | HIDE_TOPIC / HIDE_REPLY / SUSPEND_USER / RESTORE 等 |
| `reason` | VARCHAR(1000) | 否 | 无 | 内部审核说明 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 审核时间 |
| `expires_at` | TIMESTAMPTZ | 是 | NULL | 可过期处罚 |

- **主键 / 约束**：PK(id); CHECK(exactly 1 of affected_user_id/topic_id/reply_id); FK(all *_id)
- **建议索引**：idx_moderation_actor(actor_id,created_at DESC); idx_moderation_report(report_id)
- **额外规则**：处罚要调用被影响模块 service，同时写审核记录和事件。

### 20. `moderation_role_grant` — 有作用域的版主/管理员授权

**所属模块**：`moderation`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `user_id` | BIGINT FK accounts_user.id | 否 | 无 | 被授权者 |
| `role` | VARCHAR(24) | 否 | MODERATOR | MODERATOR / ADMIN |
| `scope_type` | VARCHAR(8) | 否 | SITE | SITE / NODE；与 node_id 共同决定作用域 |
| `node_id` | BIGINT FK nodes_node.id | 是 | NULL | SITE 时 NULL、NODE 时非 NULL；真实外键 |
| `granted_by_id` | BIGINT FK accounts_user.id | 否 | 无 | 授予者 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 授予时间 |
| `revoked_at` | TIMESTAMPTZ | 是 | NULL | NULL 为有效授权 |

- **主键 / 约束**：PK(id); CHECK((scope_type=SITE AND node_id IS NULL) OR (scope_type=NODE AND node_id IS NOT NULL)); UQ(user_id,role,scope_type,node_id) WHERE revoked_at IS NULL WITH NULLS NOT DISTINCT
- **建议索引**：idx_role_user_active(user_id,revoked_at)
- **额外规则**：使用 PostgreSQL 15+ 的 NULLS NOT DISTINCT 支持全站 scope NULL 唯一；业务服务额外检查节点已存在且授权者有资格授予。

### 21. `notifications_notification` — 用户私有站内通知

**所属模块**：`notifications`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `recipient_id` | BIGINT FK accounts_user.id | 否 | 无 | 仅收件人及授权管理员可读 |
| `actor_id` | BIGINT FK accounts_user.id | 是 | NULL | 触发者，允许匿名系统事件 |
| `kind` | VARCHAR(48) | 否 | 无 | REPLY / MENTION / MODERATION 等 |
| `topic_id` | BIGINT FK discussions_topic.id | 是 | NULL | 关联主题 |
| `reply_id` | BIGINT FK discussions_reply.id | 是 | NULL | 关联回复 |
| `payload` | JSONB | 否 | {} | 严格字段白名单，不放邮箱/token |
| `idempotency_key` | VARCHAR(120) | 否 | 无 | UNIQUE，防重投产生重复通知 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 创建时间 |
| `read_at` | TIMESTAMPTZ | 是 | NULL | 已读时间 |

- **主键 / 约束**：PK(id); UQ(idempotency_key); FK(all *_id)
- **建议索引**：idx_notifications_unread(recipient_id,read_at,created_at DESC)
- **额外规则**：接收者私有，任何共享缓存不能跨用户复用。

### 22. `notifications_outbox_event` — 与业务变更同事务写入的事件，供重试处理

**所属模块**：`notifications`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | UUID | 否 | 随机 UUID | PK |
| `event_type` | VARCHAR(96) | 否 | 无 | 带版本事件名，例 discussion.reply_created.v1 |
| `aggregate_type` | VARCHAR(32) | 否 | 无 | topic / reply / user |
| `aggregate_id` | BIGINT | 否 | 无 | 原始业务对象 ID，不直接作为 FK |
| `payload` | JSONB | 否 | {} | 可公开内部消费的最小数据 |
| `idempotency_key` | VARCHAR(120) | 否 | 无 | UNIQUE |
| `status` | VARCHAR(16) | 否 | PENDING | PENDING / PROCESSING / DONE / FAILED |
| `locked_by` | VARCHAR(96) | 是 | NULL | 领取任务的 Worker 标识 |
| `lease_expires_at` | TIMESTAMPTZ | 是 | NULL | 处理租约；超时后可被重新领取 |
| `attempts` | INTEGER | 否 | 0 | 重试次数非负 |
| `next_attempt_at` | TIMESTAMPTZ | 否 | now() | 再次执行窗口 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 事件提交时间 |
| `processed_at` | TIMESTAMPTZ | 是 | NULL | 处理完成时间 |

- **主键 / 约束**：PK(id); UQ(idempotency_key); CHECK(attempts>=0)
- **建议索引**：idx_outbox_poll(status,next_attempt_at,created_at)
- **额外规则**：跨模块业务事件在对应业务事务内写；worker 使用 PG `FOR UPDATE SKIP LOCKED` 并设置处理租约；到期重试，消费者幂等。

### 23. `media_asset` — 私有文件对象的元数据，不保存二进制内容

**所属模块**：`media`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `owner_id` | BIGINT FK accounts_user.id | 否 | 无 | 上传者 |
| `purpose` | VARCHAR(24) | 否 | ATTACHMENT | AVATAR / ATTACHMENT |
| `storage_key` | VARCHAR(512) | 否 | 无 | UNIQUE，随机键，不可由用户提供路径 |
| `mime_type` | VARCHAR(128) | 否 | 无 | 检测后的 MIME，而非仅客户端头 |
| `size_bytes` | BIGINT | 否 | 无 | 正数、容量限额 |
| `sha256` | CHAR(64) | 否 | 无 | 内容摘要 |
| `width` | INTEGER | 是 | NULL | 图像宽，需上限与检查 |
| `height` | INTEGER | 是 | NULL | 图像高，需上限与检查 |
| `status` | VARCHAR(16) | 否 | PENDING | PENDING / ACTIVE / REJECTED / DELETED |
| `created_at` | TIMESTAMPTZ | 否 | now() | 创建时间 |
| `deleted_at` | TIMESTAMPTZ | 是 | NULL | 逻辑删除时间 |

- **主键 / 约束**：PK(id); UQ(storage_key); CHECK(size_bytes>0)
- **建议索引**：idx_media_owner_created(owner_id,created_at DESC)
- **额外规则**：必须扫描/安全验证后才变 ACTIVE，禁止文件类型伪装和脚本执行。

### 24. `media_attachment_link` — 文件与主题或回复的引用关联

**所属模块**：`media`

| 字段 | PostgreSQL 逻辑类型/关联 | NULL | 默认值 | 语义与约束 |
|---|---|---|---|---|
| `id` | BIGINT IDENTITY | 否 | 自动生成 | PK |
| `asset_id` | BIGINT FK media_asset.id | 否 | 无 | 附件实体；ON DELETE RESTRICT |
| `topic_id` | BIGINT FK discussions_topic.id | 是 | NULL | 主题附件 |
| `reply_id` | BIGINT FK discussions_reply.id | 是 | NULL | 回复附件 |
| `created_at` | TIMESTAMPTZ | 否 | now() | 关联时间 |

- **主键 / 约束**：PK(id); CHECK(exactly 1 of topic_id/reply_id); UQ(asset_id); FK(asset_id,topic_id,reply_id)
- **建议索引**：idx_asset_target_topic(topic_id); idx_asset_target_reply(reply_id)
- **额外规则**：同一 asset 仅可关联一目标的 v1 策略由服务校验 + unique(asset_id) 强制（头像不使用本表）。

## 五、跨表不变量与强制索引

1. **注册账号原子性**：当 `registration_policy.mode=INVITE_ONLY`，`accounts_user` 新建、allauth email/social 表、`invitations_redemption` 和 `invitations_invitation.uses` 修改必须单事务提交。合法后台手工创建超管必须单独审计，禁止走公开注册入口绕过。
2. **注册模式时序**：账号提交必须锁定站点唯一 policy 行读取最新模式；对该行的管理更改同样加锁，从而定义数据库层可串行化的顺序。
3. **邀请额度**：`0 <= uses <= max_uses` 且 `uses = COUNT(invitations_redemption WHERE invitation_id=...)`。两者必须由同一个服务/事务维护并定期一致性审计。
4. **社交主体唯一**：`(provider,uid)` 跨本地用户唯一；同邮箱并不自动匹配外部身份；`accounts_user.email` 唯一不允许撞邮箱创建第二账号。
5. **楼层**：`(topic_id,floor_no)` 唯一；锁定 topic 行读取并递增 `next_floor_no`；只允许正数、不回收号码；`reply_to_id` 引用需同 topic，默认只可引用更早回复。
6. **计数**：`reply_count` 是可重算冗余派生数据；必须在回帖/审核可见性变化时按照明确定义维护，恢复工具能够由事实表重建。v1 建议计数指已发布、未删除的回复；隐藏回复的计数是否显示应统一确定。
7. **账户删除**：用户注销不触发对公开内容的数据库级 cascade；应处理用户名匿名化、联系邮箱删除和依法保留的审核信息。
8. **对象关联**：举报/审核动作三个目标 FK 必须恰有一个非空；文件关联同理。使用真实外键与 CHECK，避免没有参照完整性的字符串指针。
9. **通知与事件**：业务提交与 outbox 写入同事务，事件重复投递不可重复插入通知。
10. **并发加锁顺序**：建议 policy → invitation → user/identity →业务对象 → outbox，只有涉及表才加锁；必须定义死锁重试、有限次数及可观测错误。

## 六、状态机

| 实体 | 允许状态及典型变化 |
|---|---|
| User | PENDING_VERIFICATION → ACTIVE → SUSPENDED → ACTIVE；ACTIVE → CLOSED（账户关闭后不可直接复活，需审批） |
| Invitation | ACTIVE → REVOKED；到期/用尽是计算的不可用状态，不需要异步进程改变原始 state |
| Node | ACTIVE ↔ READ_ONLY；ACTIVE/READ_ONLY → HIDDEN；恢复需权限 |
| Topic/Reply | PUBLISHED ↔ HIDDEN；PUBLISHED/HIDDEN → DELETED；对 DELETED 的恢复须管理审批 |
| Media | PENDING → ACTIVE/REJECTED；ACTIVE → DELETED；恶意文件不进入 ACTIVE |
| Report | OPEN → TRIAGED → RESOLVED/REJECTED |
| Outbox | PENDING → PROCESSING → DONE；失败后退避重试 → PENDING / FAILED，支持安全重放 |

## 七、迁移/性能/恢复验收

- 首次迁移必须先创建 `accounts.User`，保证 Django `AUTH_USER_MODEL` 配置正确；关系循环（profile.avatar → media_asset.owner → user）分批迁移。
- 业务表外键约束、唯一约束和 CHECK 必须通过 `pg_catalog` / Django 迁移检查核实，不能只照抄本文件。
- 演练 100 并发注册一码、100 并发回复、重复收藏；出现 IntegrityError 时事务必须回滚并返回可解释结果。
- 主题列表必须有 keyset 或经验证的稳定分页策略；大页 OFFSET 性能不满足时优化，不能让排序不确定造成重复或漏页。
- 使用 `EXPLAIN (ANALYZE, BUFFERS)` 在测试数据量上检查索引命中、慢查询；不在生产未经批准执行破坏性/重负载测试。
- `search` 模块 v1 不持有业务真值表，通过单独查询服务支持 PostgreSQL 简单检索；中文 2 字短查询、混合中英文和相关性必须实测，不足时用新 ADR 替换检索后端。
- `schema/data_dictionary.csv` 与此文档来自同一结构化定义；实际编码时把该字典纳入 PR 审查。


---

## FINAL 2026-10-16 兼容性附注

本次 v1.0.1 FINAL 保留 **24 张自有业务表、204 条字段定义**，没有声称这些是已经执行的真实 PostgreSQL DDL。搜索引擎索引、R2 对象位置、异常恢复与版本维护不新增业务源表。实际迁移必须以 Django 模型生成/审核后的迁移文件为准，并证明唯一、外键、CHECK、模块权限等契约。详情见 [19](19-RELIABLE-JOBS-AND-OUTBOX.md)、[20](20-MULTILINGUAL-SEARCH-CONTRACT.md)、[21](21-OBJECT-STORAGE-AND-UPLOADS.md)、[25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。
