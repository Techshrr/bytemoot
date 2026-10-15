# ByteMoot · 完整技术规范与开发实施蓝图 v1.0.1 FINAL

> 定稿日期 2026-10-16；本文件为设计与实施蓝图，不含已执行代码或测试结果。

---


<!-- SOURCE: docs/01-TECHNICAL-ARCHITECTURE.md -->

# ByteMoot v1.0 · 技术架构与开发规范

**性质**：规范性设计文件 · **状态**：待实施验证 · **日期**：2026-10-15

## 1. 目标、边界与非目标

### 1.1 目标
- 可自主迁移、长期维护的中文/国际技术讨论社区；主题/节点/回复为核心，SEO 友好、可访问、响应式。
- 独立控制业务代码、品牌视觉、源数据库、附件与域名；第三方登录仅是可选择的身份提供商。
- 以最少生产组件承载 v1，不引入无收益的微服务、Kubernetes、事件总线或客户端 SPA。

### 1.2 v1 非目标
聊天、即时推送、积分商城、复杂徽章系统、付费订阅、全文分布式搜索、推荐算法、开放写入 API、联邦社区协议。以后可作为 ADR 单独审批。

## 2. 技术基线

| 层次 | 初定 | 工程要求 |
|---|---|---|
| 语言 | Python 3.13 维护补丁 | lock 文件和镜像 digest 固定，更新应经过 CI |
| 应用 | Django 5.2 LTS；基线 5.2.18 | 首次迁移前建立自有用户模型；按安全公告升级 |
| 登录 | django-allauth 兼容版本 | 邮箱 + Google OIDC + GitHub OAuth；统一注册门禁；锁定经审计的版本 |
| 主要数据库 | PostgreSQL 18；基线 18.6 | UTF-8、UTC、约束优先、按迁移版本滚动维护 |
| 页面 | Django Templates、HTML/CSS、渐进增强 JS | 服务端渲染；无必要不引入重型框架 |
| Web | Nginx + Gunicorn/WSGI | 可信反代、HTTPS、按需异步任务独立进程 |
| 缓存 | Redis | 非事实来源；故障时可降级；不得缓存敏感跨用户页面 |
| 邮件 | SMTP/可替换事务邮件适配器 | SPF/DKIM/DMARC、投递追踪、退信处理 |
| 文件 | 存储抽象适配器（本地私有卷 → S3 协议可换） | 统一键/权限/校验；用户上传禁止直接执行 |
| 部署 | Docker Compose + Linux VPS | dev/staging/prod 配置分离，镜像不可变，最小权限 |
| 观测 | JSON 结构日志 + 指标 + 告警 | 禁止日志泄漏 OAuth 授权码、token、邀请码、邮件密钥 |

版本是**开发基线而不是永久固定补丁**。部署时以安全公告和兼容性测试确认精确补丁版本；Django 5.2 LTS 并非永久支持，需要升级路线。

## 3. 模块化单体

```text
bytemoot/
  config/                    # settings/{base,development,staging,production}.py, urls.py, wsgi.py
  apps/
    accounts/                # User, Profile, auth adapter, credentials
    invitations/             # 邀请资格、核销、记录
    siteconfig/              # 注册政策、公开站点设置、审计
    nodes/                   # 分组和节点
    discussions/             # 主题、回复、修订版
    interactions/            # 收藏、节点/主题关注
    moderation/              # 举报、处理记录、授权
    notifications/           # 站内通知、outbox
    media/                   # 文件元数据、引用关系
    search/                  # 查询接口及可替换的搜索后端
  web/                       # Views、模板、静态资源、UI 组件
  common/                    # 基础能力：时钟、分页、审计辅助、错误码
  tests/                     # 集成、授权、端到端、负载测试
  docs/  scripts/  pyproject.toml  uv.lock(or equivalent)
```

### 3.1 依赖方向与边界
- `web` 调用各模块的公开服务/查询 API，不在视图内写复杂业务规则。
- `accounts` 不依赖 `discussions`；`invitations` 可读取 `accounts` 身份、由注册编排调用；`siteconfig` 输出不可变的注册策略快照。
- `discussions` 可持有 `accounts.User` 和 `nodes.Node` 外键，但**不得直接写入**账户/节点表；`moderation` 通过目标模块服务改变状态。
- `interactions`、`notifications` 订阅明确的领域事件；跨模块读取优先经 selectors，避免循环 import。
- 事务和锁归拥有写入操作的业务服务负责；禁止跨模块 `post_save` 信号偷偷写业务核心状态。
- 同库跨模块外键允许，禁止凭空引入独立数据库或 HTTP 内网调用；新增模块必须证明独立生命周期与职责。

### 3.2 业务服务约定
- 写命令：`create_topic`, `create_reply`, `redeem_invitation_and_create_user`, `apply_moderation_action`。
- 读接口：`get_visible_topics`, `get_user_public_profile`。强制执行可见性，不能只在模板中过滤。
- 一致性：`transaction.atomic()` + `SELECT ... FOR UPDATE` 锁定必要记录，索引/唯一约束作为最后一道防线。
- 事件：数据库 outbox 与核心业务同事务提交；worker 至少一次投递，消费者以幂等键去重。
- 大型后台任务、邮件发送、搜索重建、文件扫描不能阻塞发布主题的 HTTP 主路径。

## 4. 内容边界
- v1 正文为受限 Markdown 原文；渲染统一使用经过审查的 Markdown 渲染器及 HTML 清洗白名单，严格拒绝脚本、危险协议、未审核内嵌 HTML。
- 不允许用户自定义 HTML/JavaScript/CSS；外链使用合理 `rel` 和安全的 URL scheme。
- 回复采用**扁平楼层**；`reply_to_id` 只用于引用标识，不递归嵌套成无穷树。
- 删除为权限与状态变化，涉及法律/隐私的真正删除由受审计的清除流程完成。

## 5. 角色模型
- 未登录访客：仅公开内容读取；无法访问账户、私有通知、隐藏内容。
- 普通用户：本人账户和内容在业务规则内可操作；不得越权读写他人私有记录。
- 节点版主：仅授权节点内审核；不能授予自己权限、导出用户邮箱、访问系统密钥。
- 站点管理员：审核跨节点、管理用户与受限设置；敏感动作二次确认、审计。
- 超级管理员：配置与角色授予；强制高强度认证，日常不以此身份运营。

## 6. 扩容路线
1. 单机 Compose（Django/Nginx/PG/Redis/worker）；
2. 监控驱动调整索引、缓存、Gunicorn workers，图片/附件移到可替换存储；
3. 应用无状态多副本 + 独立数据库服务器；
4. 只有真正遇到独立扩容瓶颈，才研究拆分服务。

**禁止**用假设中的“百万并发”作为第一版复杂化理由。

---

## 7. FINAL 定稿补充（2026-10-16）

- **服务端渲染不变**，HTMX 作为条件引入的渐进增强，核心安全逻辑永远在 Django；参见 [18](18-SSR-HTMX-AND-DESIGN-SYSTEM.md)。
- 生产优先使用可替换 StoragePort 连接 R2 Standard，开发可使用私有本地存储；参见 [21](21-OBJECT-STORAGE-AND-UPLOADS.md)。
- 后台任务沿用事务 Outbox + Worker，Django 异步视图不作为队列替代；参见 [19](19-RELIABLE-JOBS-AND-OUTBOX.md)。
- 架构长期稳定与软件依赖滚动升级并行；参见 [23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md) 和 [27](27-CHANGE-CONTROL-AND-ADR-REVIEW.md)。

---


<!-- SOURCE: docs/02-DATABASE-ERD-AND-FIELDS.md -->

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

---


<!-- SOURCE: docs/03-AUTHENTICATION-AND-INVITES.md -->

# ByteMoot v1.0 · 邮箱、Google/GitHub 与邀请码规范

**状态**：S0 强制约束。该文件在认证实现中优先级高于 UI 设计和第三方库默认行为。

## 1. 统一注册策略

`siteconfig_registration_policy` 中 `mode ∈ {OPEN, INVITE_ONLY, CLOSED}`：

| 操作/用户 | OPEN | INVITE_ONLY | CLOSED |
|---|---|---|---|
| 新用户：邮箱注册 | 允许（若渠道开启） | **必须有效邀请码** | 禁止 |
| 新用户：Google 首次登录 / 创建站内账号 | 允许（若渠道开启） | **必须有效邀请码** | 禁止 |
| 新用户：GitHub 首次登录 / 创建站内账号 | 允许（若渠道开启） | **必须有效邀请码** | 禁止 |
| 已有账号：邮箱密码登录 | 允许 | 允许 | 允许 |
| 已绑定 Google/GitHub：登录既有账号 | 允许 | 允许 | 允许 |
| 已登录账号：主动绑定新的 Google/GitHub 身份 | 允许（需重新认证） | 允许（无需邀请码） | 允许（无需邀请码） |
| 密码重置 / 邮箱重新验证 | 允许 | 允许 | 允许 |
| 受停用/封禁账号登录 | 按账户状态限制 | 按账户状态限制 | 按账户状态限制 |

新部署的默认模式为 `CLOSED`，经管理员完成邮件/OAuth 配置和验收后方可切换。`CLOSED` 表示禁止**新用户注册**，不是全站维护模式，不应让老用户突然无法登录。后续新增 Apple、Passkey 等注册入口默认拒绝，直到显式接入统一策略。

额外的 `email_signup_enabled/google_signup_enabled/github_signup_enabled` 只控制相应**新注册**是否开放；不能无提示使已绑定该方式的老用户无法登录。若确须关闭登录提供商，需先提示、迁移替代登录方式、审批后变更。

### 严格判断函数

```text
can_create_account(channel, verified_identity, invitation, current_policy):
  IF current_policy.mode == CLOSED: DENY
  IF channel.signup_enabled == false: DENY
  IF verified_identity not acceptable: DENY
  IF existing linked account: NOT_SIGNUP (use login)
  IF email conflicts with existing account: NOT_SIGNUP (prove ownership, then link)
  IF current_policy.mode == INVITE_ONLY AND not valid_invite_for_email(invitation): DENY
  ALLOW_NEW_ACCOUNT
```

**同一判定同时用于**邮箱最终注册写入、OAuth 回调/资料完善后的最终写入、管理员审批的公开导入通道、未来 JSON API。页面是否显示“注册”按钮不能取代服务器判定。

## 2. 邮箱注册与登录

- 邮箱 + 密码自主注册；邮箱唯一（规范化后）、展示用户名唯一；邮箱核验为强制；未验证账户不得发帖/互动。
- 邮箱密码采用 Django 内置安全哈希器及密码校验，优先经过支持的 Argon2 后端；禁止自行编写散列算法、明文密码或可逆加密。
- SMTP 服务端投递验证码/确认链接，验证 token 一次性、有限时效、速率限制、异常返回不泄露账号存在与否。
- 密码找回和邮箱修改是既有身份恢复/敏感操作，不受邀请模式约束，但需要安全校验、重新验证与审计。
- 若邮箱注册需要验证码，**邀请码先做格式和资格预校验，最终原子核销仍在创建用户记录时发生**；仅收邮件验证请求绝不占用邀请码。
- 邮箱注册成功创建 `PENDING_VERIFICATION` 用户并核销邀请码（若为邀请制）；邮件验证后改为 `ACTIVE`。待验证超时账户不自动重放邀请码：清理和补发由可审计策略操作处理。

## 3. Google OIDC 与 GitHub OAuth

### 3.1 身份与邮箱校验
- Google：仅申请 `openid email profile` 必要 scope，验证标准 OIDC ID token 签名、`iss`、`aud`、`exp`、`nonce`（适用时），稳定身份使用 Google `sub`；要求 `email_verified=true` 才可把邮件视为已验证。
- GitHub：用 OAuth state 防 CSRF、采用应用/库支持的 PKCE（如提供）；身份使用 GitHub API 用户不可变 numeric ID，非可改的 `login` 或邮箱。GitHub OAuth App 需 `user:email` scope 访问 `/user/emails`，选择 `primary && verified`，无可接受验证邮箱则拒绝注册并提供邮箱验证回退方案。
- 授权码只向服务端回调提交，不出现在站内日志；**不持久化第三方 access/refresh token**，除非后续有经单独审批的业务用途。
- 客户端 OAuth `client_id`/`client_secret` 分环境注册，回调 URL 精确白名单，凭证通过 secret 管理，不放入站点设置数据库或仓库。

### 3.2 既有账号与自动绑定
- 一旦 `(provider, provider_subject)` 存在且关联有效站内用户：视为**登录**，不检验邀请码；再检查封禁/会话条件。
- 新外部身份若其已验证邮箱与某个本地账号相同：**不得仅凭同邮箱自动登录或自动绑定**。提示用户先用原有方式登录，再经重新认证主动绑定提供商。
- 一个站内账号可以绑定 Google 和 GitHub；同一个外部主体在系统中只能绑定一个站内账号；解绑最后一种可用登录方式必须先新增并验证其他方式。
- 第三方认证成功并不等于本地账号已创建；首次使用属于**注册流程**，必须经过模式与邀请码门禁。

### 3.3 邀请制下的完整 OAuth 时序

```mermaid
sequenceDiagram
  participant U as 用户
  participant W as ByteMoot
  participant P as Google/GitHub
  participant DB as PostgreSQL
  U->>W: 选择 Google/GitHub 登录
  W->>P: 服务端发起 OAuth (state; PKCE 如支持)
  P-->>W: 回调授权码
  W->>P: 验证令牌并读取已验证邮箱/稳定 subject
  P-->>W: provider subject + verified email
  W->>DB: 查询已有 provider 身份
  alt 已绑定站内账户
    W-->>U: 账户状态检查后登录（不需邀请码）
  else 未绑定且邮箱匹配既有站内账户
    W-->>U: 提示登录原账户后主动绑定（不新建账号）
  else 新账号
    W->>DB: 读取注册模式 + 注册渠道开关
    alt OPEN
      W-->>U: 资料确认/自动注册（按站点政策）
    else INVITE_ONLY
      W-->>U: 需要邀请码，收集并服务端验证
    else CLOSED
      W-->>U: 拒绝创建站内账号
    end
    W->>DB: 最终写入前重新校验政策 + 邀请额度
    W->>DB: 同事务创建 User、SocialAccount、核销记录
    DB-->>W: 全成功 / 全回滚
    W-->>U: 成功登录 / 统一错误提示
  end
```

`django-allauth` 的社交自动注册默认配置可能尝试跳过注册表单，因此必须用自定义 `AccountAdapter` + `SocialAccountAdapter` 和**统一的注册编排服务**接管最终新账号写入。`is_open_for_signup` 用于早期拦截，`pre_social_login` 用于区分已有身份，`save_user` / 实际持久化路径必须被最终事务门禁保护；不得只用信号、模板字段或单一 hook 充当安全边界。集成测试必须证明每条路径无绕过。

建议审查并锁定如下意图配置（键名以安装版本确认）：

```python
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_SIGNUP_FIELDS = ["username*", "email*", "password1*", "password2*"]
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_PREVENT_ENUMERATION = True
SOCIALACCOUNT_EMAIL_REQUIRED = True
ACCOUNT_LOGIN_METHODS = {"email"}
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False  # 禁止同邮箱自动登录本地用户
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = False
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_LOGIN_ON_GET = False  # OAuth 发起操作采用 POST + CSRF
SOCIALACCOUNT_AUTO_SIGNUP = True    # 仅允许通过定制最终注册服务完成；无邀请码不自动落库
ACCOUNT_ADAPTER = "apps.accounts.adapters.ByteMootAccountAdapter"
SOCIALACCOUNT_ADAPTER = "apps.accounts.adapters.ByteMootSocialAdapter"
```

**邀请码用户体验建议**：处于 `INVITE_ONLY` 时，用户点击 Google/GitHub 前先要求输入邀请码并存入短期服务端会话；OAuth 回调重新验证且最终事务核销。直接访问 OAuth 回调或途中丢失会话时，应拒绝创建并回到邀请码输入页重新发起，不允许为保持“无缝体验”放行。

**注意**：`SOCIALACCOUNT_AUTO_SIGNUP=True` 不是放行许可，它只是开放模式下的简化体验。若无法保证新版 allauth 的每条自动注册路径都经过最后事务门禁，应设为 `False` 并统一进入资料完善表单，安全优先于一步注册体验。

## 4. 邀请码生命周期

- 原始邀请码由 CSPRNG 生成，至少 128 bit 熵；只在创建时显示一次；数据库仅保存 `HMAC-SHA256(invite_key, code)` 与 key version；拒绝可猜的连续数字邀请码。
- `max_uses` 默认为 1，可审批配置大于 1；`uses` 从 0 起，必须满足 `0 <= uses <= max_uses`。
- 支持失效时间、人工撤销、可选绑定邮箱（绑定采用独立 key HMAC 标识，不把真实邮箱放邀请码 URL）、创建者、备注和审计记录。
- 会话中只保存短期的邀请凭据引用/加密服务器侧状态。不得把邀请码加入 Google/GitHub OAuth `state` 明文、回调 query、日志、分析埋点、邮件模板公开列表或 Referer。
- 邀请码预校验**不占用额度**；只有创建新站内账号成功时核销一次。
- 数据库事务中用 `SELECT FOR UPDATE` 锁定策略行和邀请码行；重新读取模式、渠道、邀请码状态/过期/绑定邮箱/剩余名额。创建用户 + 社交身份（如适用）+ 核销记录 + `uses+1` 全部在同一事务；冲突回滚。
- 核销表 `invites_redemption.user_id UNIQUE` 防止同一用户重复占码，邀请码表 `uses <= max_uses` CHECK，重试请求应幂等；数据库唯一约束处理竞态。
- 并发测试：单次邀请码被 100 个客户端同时提交，最多 1 次成功；管理员同时切换 OPEN→INVITE_ONLY 时，任何在新策略生效后**提交账号创建事务**的注册都不可绕过新策略。
- 邀请被撤销、已耗尽、过期、绑定邮箱不一致均拒绝注册；给用户提供中性提示，避免泄漏邀请码关联邮箱或使用者身份。

### 4.1 原子操作契约（伪代码，不是可直接执行的 Django 实现）

```python
@transaction.atomic

def create_account_with_gate(signup):
    policy = lock_singleton_registration_policy()
    assert_channel_enabled_or_raise(policy, signup.channel)
    if policy.mode == "CLOSED":
        raise SignupClosed()
    identity = validate_verified_identity(signup)
    ensure_no_conflicting_identity(identity)  # 依赖 DB 唯一索引最终保障
    invite = None
    if policy.mode == "INVITE_ONLY":
        invite = lock_and_validate_invitation(signup.invite_code, identity.email)
    user = create_local_user(signup)
    if signup.channel in ("google", "github"):
        create_social_binding(user, identity.provider, identity.subject)
    if invite is not None:
        record_unique_redemption_and_increment_count(invite, user, signup.channel)
    emit_user_registered_outbox_event(user)
    return user
```

### 4.2 注册模式切换时序
- 每次切换递增 `policy.version` 并记录管理员、旧值、新值、理由；变更必须立即作用于服务器端新账号最终提交。
- OPEN → INVITE_ONLY：已打开的邮箱页、正在跳往 OAuth 提供商的注册请求在**完成落库前**必须补交邀请码。
- INVITE_ONLY → OPEN：不再核销邀请码，既有邀请码仍保留；不得误把旧的邀请码当作账户授权令牌。
- 任何模式下已存在的有效账户可正常登录；密码重置与用户验证不属于注册。

## 5. OAuth 错误与恢复
- 授权拒绝、超时、state 不符、令牌校验失败、邮箱未验证、GitHub 隐藏邮箱、邀请过期、用户被封禁、重复外部主体等，应返回明确但不泄密的用户提示与可操作的恢复路径。
- 不记录请求原始 OAuth token、邮箱验证码或邀请码；记录结构化事件 ID 便于排错。
- OAuth 回调必须限制可跳转目标为站内相对路径或明确白名单，防止 open redirect。
- 频率限制以账户、IP/网段、邀请码摘要关联，多维校验；NAT 共享 IP 不应导致长期无差别封锁。

## 6. 不可跳过的回归门禁
所有场景见 `09-ACCEPTANCE-AND-TEST-MATRIX.md`，其中**社交账户首次注册要求邀请码**、既有账号无需邀请码登录、同邮箱禁止自动绑定、邀请码并发原子性、注册模式并发变更是部署阻断级测试。

## 官方依据
- allauth social configuration：https://docs.allauth.org/en/latest/socialaccount/configuration.html
- allauth adapter hooks：https://docs.allauth.org/en/latest/socialaccount/advanced.html
- Google OIDC subject/email：https://developers.google.com/identity/openid-connect/reference
- GitHub verified emails：https://docs.github.com/en/rest/users/emails

---

## 7. FINAL 定稿安全补充

- 邀请码是**新建站内账号**的资格，关闭注册不能误伤已有合法登录；第三方账户的主动绑定必须先以站内账号登录并近期重认证。
- 对任何 django-allauth 更新必须完整重新运行 AUTH-001..033，含真正的 SocialAccount/User/EmailAddress 持久化路径验证。参考 [22](22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md)、[25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。
- **最关键的实现前门禁**：确认锁定 allauth 版本的自动注册路径可安全纳入最终事务；如果不能证明，关闭 auto-signup 并使用自有注册编排。仅靠 adapter 早期拒绝并不能证明数据库层无竞态。

---


<!-- SOURCE: docs/04-SITE-SETTINGS-AND-ADMIN.md -->

# ByteMoot v1.0 · 站点设置与后台管理

## 1. 后台范围与底线
Django Admin 用于受信任的内部数据维护；运营审核队列和站点设置采用独立、自有视图，不暴露原始配置密钥或任意模型编辑能力。所有敏感操作服务端检查权限、重复提交、防 CSRF、审计，不依赖仅隐藏按钮。

## 2. 站点设置规范

| 设置键 / 存放处 | 初始值 | 允许修改者 | 生效语义 |
|---|---|---|---|
| `registration_policy.mode` | `CLOSED`（默认拒绝新注册；配置完成后选择 OPEN 或 INVITE_ONLY） | Superadmin | OPEN / INVITE_ONLY / CLOSED；影响所有新账号 |
| `registration_policy.email_signup_enabled` | `true` | Superadmin | 只影响新邮箱注册 |
| `registration_policy.google_signup_enabled` | `false`（配置及 OAuth 真回调验证后开启） | Superadmin | 只影响新 Google 注册 |
| `registration_policy.github_signup_enabled` | `false`（配置及 OAuth 真回调验证后开启） | Superadmin | 只影响新 GitHub 注册 |
| `site_settings.site_name` | `ByteMoot` | Admin | 页面、SEO、邮件展示名 |
| `site_settings.site_description` | `A community for builders and tech enthusiasts.` | Admin | 首页说明，可本地化 |
| `site_settings.default_locale` | `zh-hans` | Admin | 默认语言，不限制以后多语言 |
| `site_settings.maintenance_mode` | `false` | Superadmin | 对访问实施维护提示；与 CLOSED 不同 |
| `site_settings.robots_indexing_enabled` | `false`（测试环境固定 false） | Admin（生产环境） | 生产开放前经 SEO 检查开启 |

**禁止把 OAuth Client Secret、SMTP 密码、Django SECRET_KEY 或数据库密码放可编辑的站点设置表。** 密钥只能走部署环境的 Secret 配置。生产环境与 staging 不能共用 Google/GitHub OAuth 应用或回调 URI。

## 3. 邀请管理面板
- 管理员可创建随机邀请码、指定总使用次数（默认 1）、失效时间、可选绑定邮箱、内部备注。
- 原始邀请码只在创建成功时显示一次；重新访问仅可看到掩码/尾号、使用次数、状态、创建者和核销记录。
- 可撤销未用完邀请码，但撤销**不反向撤销已经成功注册的账户**；处罚账户应使用单独的审核流程。
- 支持按邀请码状态、创建人和日期过滤；只有管理员能访问使用记录；不得公开用户注册邮箱。
- 邀请码绑定邮箱的比较采用规范化和 HMAC；审计显示被核销用户 ID 而非明文 token。
- 批量生成应具备数量上限、二次确认、权限审查、审计与节流。

## 4. 角色权限矩阵

| 操作 | 访客 | 用户 | 节点版主 | Admin | Superadmin |
|---|---|---|---|---|---|
| 查看公开主题 | ✓ | ✓ | ✓ | ✓ | ✓ |
| 发表主题/回复 | × | 合规时✓ | 合规时✓ | ✓ | ✓ |
| 编辑/删除自身内容 | × | 按窗口规则✓ | 按窗口规则✓ | 按窗口规则✓ | 按窗口规则✓ |
| 节点内容审核 | × | × | 授权范围✓ | ✓ | ✓ |
| 全站封禁用户 | × | × | × | 审批后✓ | ✓ |
| 生成/撤销邀请码 | × | × | × | 授权后✓ | ✓ |
| 调整注册模式 | × | × | × | × | ✓ |
| 变更 OAuth/SMTP 凭证 | × | × | × | × | 部署流程专属 |
| 导出个人数据 | 自身无账户 | 自身✓ | 本人数据✓ | 需审批的受限导出 | 需审批的受限导出 |
| 修改/授予系统管理员 | × | × | × | × | ✓ + 二次确认 |

注：用户拥有内容不等于永远可编辑/删除（例如已锁定、审核中、依法保留）；真正的数据主体访问/删除权利通过单独的隐私流程实现。

## 5. 操作审计
`siteconfig_change_log` 必须记录：操作者、动作、旧值摘要、新值摘要、原因、时间、请求关联 ID。记录敏感变更如注册模式、注册渠道开关、权限赋予/回收、邀请撤销及账号封禁。审计日志只允许追加，删除需受控留存策略。

## 6. 禁止的默认行为
- 通过 Django Admin 直接任意改写 `invitation.uses`、验证码有效性或社交身份关系。
- 为“方便注册”临时绕过服务端统一策略。
- 禁用某登录渠道而不考虑只绑定该渠道的现有用户。
- 任意持久保存 OAuth token、第三方完整用户 JSON、真实原始 IP 或多余的个人信息。

---

## 7. FINAL 管理员设置补充

增加可配置的风险政策**声明型配置**而不是可执行任意脚本：匿名读缓存时长、敏感操作频率预算、上传尺寸/类型、搜索开关、站点通知等，经角色审批、限值检查和审计后才能修改。生产密钥不在此类设置中；风险阈值变更须有回滚值和影响范围。参见 [22](22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md)、[24](24-OBSERVABILITY-SLO-AND-RUNBOOKS.md)。

---


<!-- SOURCE: docs/05-SECURITY-AND-PRIVACY.md -->

# ByteMoot v1.0 · 安全、隐私与威胁模型

## 1. 威胁模型（v1）
主要对手包括垃圾注册/撞库、盗号、恶意上传、XSS/CSRF/SQL 注入、滥用 OAuth 回调、邀请码穷举、假冒代理 IP、越权读取私有通知、并发双重核销、供应链问题和服务器失陷。安全控制按**身份—授权—输入—运行—恢复**分层。

## 2. 强制安全控制

| 控制点 | S0 基线 | 验证方式 |
|---|---|---|
| 认证 | 邮件核验；Google OIDC issuer/audience/subject；GitHub ID 与 verified email；不自动按 email 绑定 | 集成测试与模拟异常 provider |
| 邀请 | 全部新账户走统一门禁，DB 事务核销+唯一约束 | 100 并发抢单一码测试 |
| 会话 | Secure+HttpOnly Cookie；CSRF token；SameSite=Lax（按回调实测）；登录/提权轮换会话 | 浏览器实测 Cookie/重放 |
| 密码 | Django 支持的成熟哈希（推荐 Argon2）、强密码策略、限速、重置一次性 token | 安全测试 |
| 授权 | 对象级访问控制；后台操作 RBAC + scope；隐藏内容直接 URL 不泄漏 | 权限矩阵测试 |
| 输入 | ORM 参数化；Markdown 严格清洗；URL scheme 白名单；限制字段大小 | XSS/注入测试 |
| 上传 | MIME+文件签名检测、尺寸/像素/容量上限、恶意内容扫描、隔离存储、安全 Content-Disposition | 恶意样本和边界测试 |
| 网络 | 仅 HTTPS；可信代理覆盖 X-Forwarded-*，源站限制；内部数据库/Redis 端口不公开 | 网络端口扫描/伪造头测试 |
| 反滥用 | 分层速率限制、邮箱/邀请码/IP 多维信号、错误提示防枚举 | 限流、NAT 误伤测试 |
| Secrets | 每环境独立、按权限注入、定期轮换；禁止 git/log/前端泄露 | secret 扫描 |
| 日志 | 请求 ID、必要操作日志；token/邀请码/密码掩码 | 日志审查 |
| 依赖 | 锁定版本、SCA 漏洞扫描、许可证审查、SBOM | CI 报告 |
| 应急 | 备份恢复演练、权限最小化、可撤销会话、故障响应预案 | 灾备演练 |

## 3. 隐私与保留
- 公共用户 ID、公开用户名、显示名与公开主题可被索引；邮箱、OAuth provider subject、邀请领取情况、通知、审核细节默认不公开。
- 安全事件原始 IP 不作长期默认保存：优先短期保留截断 IP/哈希并确定合理期限。建议安全审计初始保留 90 天，运营可依适用法律与调查需求审查调整；不能把建议当法律结论。
- 被删除的公开内容先停止公开展示，后续保留/清除依据内容争议、法定义务和隐私政策；修订历史中可能含隐私信息，需要一并处理。
- 提供账户数据导出、关闭账户、删除个人信息的受控流程；备份中残留信息按滚动保留和重建策略处理，不能承诺“立即从所有备份彻底消失”。
- 服务器/存储/邮件服务商应纳入数据处理者清单，海外传输和隐私政策在真实经营地法规下由合格人员复核。

## 4. 前端安全
- 模板默认转义；CSP 分阶段从 Report-Only 走向强制；原则上不允许 inline JS。
- 公开链接统一 URL 规范化、拒绝 `javascript:`、`data:` 等非必要协议。
- 任何管理员页面的用户输入都按不可信数据处理。
- 用户上传文件应通过独立下载域或受控代理，避免与主站脚本执行上下文混淆。

## 5. 代理与部署边界
- 只有明确可信的入口代理可以写 `X-Forwarded-Proto` / `X-Forwarded-For`；入口必须**先剥离外部提交的同名头，再重建**。Django `SECURE_PROXY_SSL_HEADER` 仅在验证该条件后设置。
- Cloudflare 可以替换，不能成为应用唯一安全校验源；绕过 Cloudflare 的直连路径也必须被网络访问控制阻止或受严格限制。
- Redis 和 PostgreSQL 仅绑定私有网络，不开放公网端口。

## 6. 最小安全发布门槛
`python manage.py check --deploy`、权限矩阵、依赖漏洞审查、完整 OAuth state/回调测试、邀请码并发测试、邮件投递验证、上传安全、备份恢复、配置安全、回滚演练，任一关键项失败不得上线。

## 7. 事故处置
发现问题时：保全必要日志 → 评估波及范围 → 阻断攻击路径/撤销凭据 → 在 staging 重现与修复 → 运行回归 → 分阶段部署 → 按适用义务通知。禁止通过改数据库直接“修正”异常的邀请码核销数而不追踪根因。

参考：https://docs.djangoproject.com/en/5.2/topics/security/ ；https://docs.djangoproject.com/en/5.2/ref/settings/#secure-proxy-ssl-header

---

## 8. FINAL 前端/存储与反滥用增强

HTMX POST 与普通表单同样强制 CSRF 和对象级授权；谨慎使用其内联求值能力，CSP 应在 staging 实测。Cloudflare 是边缘防护，不代表源站默认隐藏。对象上传采取隔离存储、MIME/图像解码验证和发布前审核；账号安全需考虑 Redis 故障下的高风险操作保守降级。参见 [18](18-SSR-HTMX-AND-DESIGN-SYSTEM.md)、[21](21-OBJECT-STORAGE-AND-UPLOADS.md)、[22](22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md)。

---


<!-- SOURCE: docs/06-DEPLOYMENT-AND-OPERATIONS.md -->

# ByteMoot v1.0 · 部署、监控、备份及灾难恢复

## 1. 部署拓扑（第一阶段）

```mermaid
flowchart TD
    U[浏览器] --> CF[可替换 CDN/WAF: Cloudflare]
    CF --> N[Nginx HTTPS 网关]
    N --> A[Gunicorn + Django Web]
    A --> PG[(PostgreSQL 18)]
    A --> R[(Redis Cache)]
    A --> FS[(私有文件存储)]
    A --> O[(Transactional Outbox)]
    W[Worker] --> O
    W --> SMTP[SMTP 事务邮件服务]
    BK[加密备份任务] --> PG
    BK --> FS
    BK --> OFF[异地存储 + 恢复校验]
```

初期推荐独立 VPS，Linux LTS，Docker Compose 管理 `nginx`、`web`、`worker`、`postgres`、`redis`、`backup`（按职责可不常驻）。Nginx 和 app 仅经受控网络互访；DB/Redis 不发布宿主机公网端口；容器以非 root 运行，文件系统尽量只读。

## 2. 环境与隔离
- `development` 本机或开发 VPS；`staging` 独立数据库、OAuth 应用、SMTP 测试邮箱及域名；`production` 独立密钥、数据库卷、恢复密钥。
- 各环境有固定显式 `DJANGO_SETTINGS_MODULE`；`DEBUG=False`，`ALLOWED_HOSTS` 最小化；CSRF Trusted Origins 使用可信绝对 origin；HTTPS 证书自动续签和告警。
- OAuth callback 由 Google/GitHub 开发者平台显式注册，dev/staging/prod 不能借用回调 URI。
- 数据初始化使用 Django migrations；**禁止开发测试数据导入生产**；如需要生产数据到 staging，先匿名化。
- 容器使用带 digest 的镜像，Python 包锁文件，配置变更有审计，不在 Dockerfile 中烘焙秘密。

## 3. 生产组件设置策略
- `web`: WSGI Gunicorn，多 worker 数量须按 CPU/内存与负载测试测定，禁止固定“万能 worker 数”。
- `worker`: v1 使用 Django 管理命令 + PostgreSQL outbox 的 `SELECT ... FOR UPDATE SKIP LOCKED` 领取事件；记录处理租约、指数退避/抖动、重试上限和可重放失败任务。无需引入额外任务队列服务。Redis 可当缓存，不以易丢失消息作关键唯一事实来源。
- `postgres`: PG18 当前安全补丁，独立数据卷，定期 vacuum/analyze、连接上限监测与慢查询分析。
- `redis`: 默认持久化不是依赖条件，缓存失效不影响数据正确性；不可用于唯一保存核销凭证或社交身份绑定。
- `storage`: 存储服务可通过抽象替换本地私有卷与 S3 兼容对象存储；对象键不由前端直接控制，下载鉴权由应用处理。
- `smtp`: 单独配置连接超时、退信/重试、投递率报警；系统必须能够更换发信商。

## 4. 备份政策

| 机制 | 初期建议 | 注意 |
|---|---|---|
| 逻辑备份 | 每日 `pg_dump`，校验可读取性 | 用于版本迁移/部分恢复，不能替代 PITR |
| PITR | 物理基础备份 + 连续 WAL 归档 | 必须对归档落地、滞后、恢复流程做演练 |
| 附件 | 每日增量、定期校验 | 保持对象引用与数据库快照一致 |
| 异地副本 | 至少一个独立故障域；传输与静态加密 | 不与生产根账号共用单点权限 |
| 保留 | 示例：日备份 14 天、周备份 8 周、月备份 3 个月 | 隐私、法律、成本和业务恢复目标共同决定 |
| 恢复目标 | 初始设计目标 RPO ≤1h，RTO ≤4h | 未验证前不能承诺已达到 |

必做演练：新空服务器恢复数据库、WAL 到指定时间点、恢复附件、重建应用、校验用户/主题/邀请码一致性。随机抽取一次恢复验证及记录耗时；备份存在不等于可恢复。

## 5. 发布与回滚
1. PR 审查与全部 CI 通过；依赖和镜像扫描；生成不可变构建产物。
2. staging 执行 DB migration、烟测、OAuth 模拟或沙箱测试、数据库恢复演练（首次和重大迁移）。
3. 生成部署检查点、备份/还原证据和升级说明，评估不可逆 migration 风险。
4. 正式批准后生产部署；先迁移兼容性变更，滚动启动应用，执行只读与写入烟测。
5. 出现失败优先回滚应用，数据库迁移采取 expand/contract；涉及数据重写必须提供经演练的专属恢复方案。
6. 发布后跟踪错误率、延迟、邮件队列、outbox 积压、数据库锁和登录成功率。

**禁止未经明确授权部署生产环境**；脚本文档不是生产执行授权。

## 6. 告警和监控
- HTTP 5xx 比率、p95 请求时延、DB 连接/锁等待、磁盘空间/WAL 归档延迟、备份任务失败。
- SMTP 验证邮件失败、OAuth 回调异常率、邀请验证拒绝激增、同 IP 注册异常、worker 重试堆积。
- 安全告警：管理员权限变更、注册模式频繁切换、批量生成邀请、异常登录。
- 指标聚合避免记录完整邮箱/邀请码/Token；对监控服务采用访问最小权限。

## 7. 容量起点
2–4 vCPU、4–8 GiB 内存、80 GiB+ SSD 只是单机初期预算参考，**不是承载量承诺**。必须以主题列表、帖子详情、分页、注册回调、回复写入为负载模型测试，并按 p95、资源余量、数据库锁情况定容。

---

## 8. FINAL 部署与长期维护补充

生产媒体优先 Cloudflare R2 Standard（通过 S3 兼容 StoragePort，可替换）；对象存储与 PG 快照跨事务需备份对账。Worker 使用字典中真实 `PENDING / PROCESSING / DONE / FAILED` 状态，任务重试及租约必须实测。生产保留 WSGI + Gunicorn；仅在真实长连接业务出现时复议 ASGI。依赖升级与恢复演练日程见 [19](19-RELIABLE-JOBS-AND-OUTBOX.md)、[21](21-OBJECT-STORAGE-AND-UPLOADS.md)、[23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md)、[24](24-OBSERVABILITY-SLO-AND-RUNBOOKS.md)。

---


<!-- SOURCE: docs/07-ENGINEERING-STANDARDS.md -->

# ByteMoot v1.0 · 开发工程与交付规范

## 1. 原则
小步可审查、低耦合、可回滚、不修改生产试错。优先保持既有代码/设计/功能；无必要不得添加框架和依赖；关键代码必须由测试证明行为。

## 2. Python/Django
- Python 类型注解覆盖公共服务及边界；使用 `ruff`（格式/静态检查）、`mypy` 或兼容方案（在试点中选择并锁定）、`pytest` + pytest-django。
- 公共接口为 `services.py`, `selectors.py`，异常使用模块自有明确类型；视图薄，模型负责自身不变量，复杂业务进入服务层。
- 业务写入事务由用例服务掌管；并发约束由 DB 唯一索引、行锁和测试共同保证。
- 允许 Django ORM 外键跨模块；未经 ADR 不使用通用 EAV 数据模型或 `GenericForeignKey` 储存关键业务关系。
- `settings.AUTH_USER_MODEL='accounts.User'` 必须在首个 migration 之前设置；所有外键使用 `settings.AUTH_USER_MODEL`。
- 配置分环境、安全默认值；不可在模板中实现鉴权；路由和 View 都须有明确对象权限检查。

## 3. 模型与迁移
- 数据字段改动要同时更新 `02-DATABASE-ERD-AND-FIELDS.md`、机器字段字典、测试与 migration。
- 字段命名 `snake_case`；外键 `_id`；时间 `*_at`；枚举短小明确；存储 UTC；默认值使用数据库/ORM 明确声明。
- 新增非空列遵循 expand/contract：先兼容空值/回填再加非空约束；大量数据的索引变更规划非阻塞方案。
- 涉及删除/主键替换、缩窄字段、修改 email/OAuth/邀请码约束属于**高风险迁移**，必须审查预估影响与恢复步骤。
- 数据库约束是最终完整性防线，服务层先报可理解的错误，但不得仅靠 UI 校验。

## 4. 前端、可访问性与设计系统
- 极简、内容优先；参考 V2EX 的节点与主题密度、NodeSeek 的移动端交互，但 ByteMoot 采用独立品牌排版。
- 先建立 tokens（字体、间距、边框、阴影、颜色、动效）、基本组件（Header、TopicRow、NodeNav、Pagination、Form、Toast）。
- 支持 320px 至桌面宽度；正文/标题重排正确，键盘可导航、焦点可见、对比度达标、表单错误关联输入。
- 不为装饰添加 JS 动效；尊重 prefers-reduced-motion；图片限尺寸、懒加载；服务端渲染基本内容以利 SEO。
- 不允许纯客户端鉴权/隐藏按钮替代后端权限；公开缓存和登录态缓存必须隔离。

## 5. CI 门禁
**所有 PR**：格式/类型/静态分析 → migration check → 单测/集成 → 身份与邀请安全回归 → 依赖/secret 扫描 → 文档检查。发布分支再执行浏览器 E2E、性能、备份/恢复及 staging 演练。

建议检查命令（项目建立后才可运行）：

```bash
python manage.py check --deploy
python manage.py makemigrations --check --dry-run
python manage.py migrate --plan
pytest -q
ruff check .
```

这些只是预期命令，**本规范包未创建可执行 Django 项目，也未实际运行这些检查**。

## 6. 测试、审查与变更管理
- 每个 bug 先建立可复现测试，再修复；涉及安全问题优先补负向测试。
- PR 必须说明变更范围、风险、测试证据、数据库影响和回滚思路；拒绝“没有测试但声称已验证”。
- 模块公共 API 或架构变更应更新 ADR；确保相邻模块不回归。
- 禁止在生产临时 `DEBUG=True`、手工修改用户/邀请码计数、直接连接生产跑探索性脚本。
- 所有第三方包审核来源、许可证、维护频率、漏洞历史，并锁定直接和传递依赖版本。

## 7. 文件结构与命名
- Django App 只创建实需目录：`models/`, `services.py`, `selectors.py`, `permissions.py`, `admin.py`, `migrations/`, `tests/`。
- API 错误码稳定且机器可识别；不暴露内部栈、SQL、OAuth 令牌。
- `README` 解释启动与依赖，但所有凭证示例只使用占位符。

## 8. 规范与实施的分离

- `14`–`17` 是开发阶段的实施说明，不能替代真实的 Django Models、migrations、认证适配器和 Docker 配置。
- 功能代码、迁移文件、测试必须**同一开发 PR**提交；不是等所有网站功能写完才补迁移、权限或运行环境。
- 每个阶段的测试证据必须标记 `NOT_RUN`、`PASS`、`FAIL` 或 `BLOCKED`，未真实执行不得填写 PASS。

---

## FINAL 工程约束增补

每个涉及数据库、外部认证、对象存储的 PR 需要交付**真实测试证据**，不能把模型概念稿或伪代码当作实现。新增的 HTMX 脚本应自托管/锁定版本并审查 CSP，避免 npm 构建链污染极简 SSR。维护升级按 [23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md) 周期执行，重大改动走 [27](27-CHANGE-CONTROL-AND-ADR-REVIEW.md) ADR；质量门禁见 [25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。

---


<!-- SOURCE: docs/08-ROUTES-SEO-UX.md -->

# ByteMoot v1.0 · URL、SEO 与用户体验规范

## 1. 页面与 URL 规则

| 页面 | URL（示例） | 可索引 | 附注 |
|---|---|---|---|
| 首页话题流 | `/` | 是 | 内容摘要、主题列表、基础导航 |
| 全部节点 | `/nodes` | 是 | 节点分类和说明 |
| 节点 | `/go/vps` | 是 | slug 一经公开尽量稳定，修改建立 301 跳转 |
| 主题 | `/t/123456` | 是（公开内容） | 固定 ID，不因标题变化而改变 |
| 主题回复锚点 | `/t/123456#reply-789` | 是（随主题） | 回复 ID 锚点稳定；楼层不重排 |
| 用户公开资料 | `/u/1234` | 视隐私策略 | 不暴露邮箱与外部账号 subject |
| 注册 | `/accounts/signup/` | 否 | 公开登录注册入口但不索引 |
| 登录 | `/accounts/login/` | 否 | 全部登录方式同一入口 |
| OAuth 回调 | allauth 固定 callback | 否 | 不缓存、不索引、精确回调允许名单 |
| 邀请码输入 | `/accounts/invite/` | 否 | POST 提交，HTTPS、CSRF；不在 query 传邀请码 |
| 个人设置 | `/settings/` | 否 | 本人可访问，永不公开缓存 |
| 通知 | `/notifications/` | 否 | 仅本人可访问 |
| 版主审核 | `/moderation/` | 否 | 权限作用域校验 |
| 管理后台 | 私有路径 | 否 | 仅授权访问，额外强化登录保护 |
| 站点地图 | `/sitemap.xml` | 否（XML 索引入口） | 仅输出公开可索引内容 |

路由命名不因前端换主题而改变；旧 URL 保留 301/308 兼容，避免永久失效。公开查询分页推荐 `?page=N`，按可见内容与稳定排序计算；不允许通过分页参数绕过审核状态。

## 2. V2EX 优先的 UI 原则
- 页面内容密度中等偏高，但以字重、行高和间距建立层级；不引入大量卡片、浮夸阴影、动态背景和臃肿勋章。
- 桌面采用清晰的头部、主题主栏、轻量节点导航与可选辅助信息栏；移动端单栏优先，导航可收起。
- 首页主题行强调标题、所属节点、发布时间、最后回复和计数；弱化次要装饰。
- 主题详情清楚区分作者正文与回复；代码块横向可滚动；长链接/图片不溢出屏幕。
- 系统设置、登录/邀请错误提示应准确说明下一步；不要仅显示 `403` 或回到首页。

## 3. SEO 与可发现性
- SSR 输出完整标题、文本与稳定 canonical URL；公开主题拥有独立 title/description。
- `noindex`：账号、认证回调、私人设置、私信（若以后加入）、审核面板、隐藏/删除内容。
- sitemap 仅含公开且允许索引的节点和主题；删除/隐藏即时移除；分页输出合理链接。
- 防止重复内容：主题 ID 主路径 canonical，追踪参数不进入 canonical。
- 不允许把未登录不可见正文暴露在 JSON-LD、OpenGraph 描述或缓存中。

## 4. 多语言与无障碍
- v1 默认简体中文，可逐步添加英文文案；内容不强制自动翻译。
- 语义 HTML、键盘操作、焦点状态、表单 `label`/错误关联、适当 `aria`。
- 支持系统暗色模式的演进设计，但第一版不为主题切换牺牲交付质量。

## 5. 主题编辑器
- 使用受限 Markdown；自动保存草稿可在后续版本。首版预览必须调用与最终渲染相同的清洗逻辑。
- 草稿不会因 OAuth 登录回跳意外丢失；但敏感内容不记录到第三方埋点或公开缓存。
- 主题/回复编辑历史可供本人及审核授权范围查询，不能公开原始被删除的敏感内容。

---

## FINAL 体验与 SEO 约束增补

ByteMoot 视觉排序 V2EX 第一、NodeSeek 第二，围绕紧凑主题流、节点导航与内容优先建立自有 token/组件系统。HTMX 只局部更新，不牺牲真实 URL、浏览器导航、无 JS 使用和可访问性；页面内所有私有数据必须 `private/no-store`。参见 [18](18-SSR-HTMX-AND-DESIGN-SYSTEM.md)、[20](20-MULTILINGUAL-SEARCH-CONTRACT.md)。

---


<!-- SOURCE: docs/09-ACCEPTANCE-AND-TEST-MATRIX.md -->

# ByteMoot v1.0 · 验收与测试矩阵

**状态**：测试计划（全部未执行）。关键优先级：P0 阻断生产发布；P1 首发前必须通过；P2 可随受控迭代。

## 1. 注册邀请策略（P0）

| ID | 前置条件及动作 | 预期 |
|---|---|---|
| AUTH-001 | OPEN，邮箱首次注册，验证码与资料有效 | 产生唯一待验证用户；邮箱验证后激活；无邀请码消耗 |
| AUTH-002 | INVITE_ONLY，邮箱注册无邀请码 | 不创建 User/EmailAddress，不发激活注册成功通知 |
| AUTH-003 | INVITE_ONLY，邮箱注册有效邀请码 | 新账号与核销记录事务一致；`uses+1` 恰一次 |
| AUTH-004 | INVITE_ONLY，Google 首次登录无邀请码 | OAuth 成功不等于站内注册；不得创建 User/SocialAccount |
| AUTH-005 | INVITE_ONLY，Google 首次登录有效邀请码 | 创建用户、Google 绑定、核销同事务成功 |
| AUTH-006 | INVITE_ONLY，GitHub 首次登录无邀请码 | 不创建 User/SocialAccount；提示输入邀请码 |
| AUTH-007 | INVITE_ONLY，GitHub 首次登录有效邀请码 | 创建用户、GitHub 绑定、核销同事务成功 |
| AUTH-008 | CLOSED，三种方式尝试新建账号 | 一律拒绝新账户写入 |
| AUTH-009 | INVITE_ONLY，既有账号邮箱密码登录 | 不要求邀请码、不消耗配额 |
| AUTH-010 | INVITE_ONLY，已绑定 Google/GitHub 登录 | 不要求邀请码、不消耗配额 |
| AUTH-011 | INVITE_ONLY，既有账号重新认证并绑定 GitHub | 不要求邀请码、不创建新本地用户 |
| AUTH-012 | OPEN 切换 INVITE_ONLY，OAuth 在切换前发起、切换后回调 | 最终创建时必须补邀请码，不可通过旧页面绕过 |
| AUTH-013 | 单次邀请码 100 并发报名 | 恰至多 1 成功；计数与核销记录一致；不超卖 |
| AUTH-014 | 受限邀请码过期/撤销/用尽/邮箱不符 | 均拒绝且不改变业务数据 |
| AUTH-015 | OAuth 成功但后续 DB 写入失败 | 用户、social、invite redemption 均回滚；不损失配额 |
| AUTH-016 | 浏览器双击提交/回调重试/网络断线重试 | 幂等或仅一次创建与核销，不出现幽灵账户 |
| AUTH-017 | 同邮箱但未绑定 Google 或 GitHub | 不自动登录/合并；要求先验证已有站内身份 |
| AUTH-018 | Google ID token `aud/iss/exp/nonce` 不合法 | 拒绝认证，不创建账户 |
| AUTH-019 | GitHub 返回未验证或无邮箱 | 不把该邮箱当作可信身份注册 |
| AUTH-020 | 禁用某渠道新注册但用户已通过该渠道绑定 | 既有账户仍可用该方式登录，除非单独制定迁移政策 |
| AUTH-021 | 重复 Google subject/GitHub ID 绑定 | DB 唯一约束拒绝跨账户共享身份 |
| AUTH-022 | CSRF/state 不符或尝试恶意 redirect | 不登录、不创建用户，回跳限制站内白名单 |
| AUTH-023 | 新增 headless/API/后台导入入口或公开视图直接调用 create_user | 公开新建账号统一受注册策略约束；管理员特批导入有授权和审计，不得默默绕过 |
| AUTH-024 | 锁定版本的 allauth 升级或更改社交自动注册设置 | 所有首次社交注册路径再次通过 INVITE_ONLY/CLOSED 负向测试，不出现绕过/孤儿记录 |

## 2. 账户与权限（P0）

| ID | 操作 | 预期 |
|---|---|---|
| SEC-001 | 用户 A 访问 B 的通知、私有资料和邮件 | 拒绝，不通过页面/JSON/缓存泄漏 |
| SEC-002 | 访客请求已隐藏/删除主题的正文、附件和历史 | 不返回敏感数据，搜索与 sitemap 同步过滤 |
| SEC-003 | 普通用户访问后台注册策略配置 | 拒绝并有审计，无效果 |
| SEC-004 | 节点版主编辑其他节点的审核状态 | 拒绝，核验 scope |
| SEC-005 | 尝试 Markdown XSS/SQL 注入/危险 URL | 被安全转义、清洗或拒绝 |
| SEC-006 | 未经信任的 X-Forwarded-For/Proto 头 | 不改变认证、安全方案或限流的真实来源 |
| SEC-007 | OAuth 解绑最后一种登录方式且无密码 | 阻止，提示增加可用认证方式 |
| SEC-008 | 禁用/封禁用户已有会话与 OAuth 登录 | 按政策阻断受限制操作/会话 |
| SEC-009 | 上传伪造 MIME、超大文件、SVG 脚本 | 依上传白名单/扫描拒绝或安全隔离 |
| SEC-010 | 密码重置/邮箱验证的用户枚举尝试 | 不向未授权方泄露目标账号存在与否 |

## 3. 数据一致性（P0/P1）

| ID | 操作 | 预期 |
|---|---|---|
| DB-001 | 并发在同主题发 100 条回复 | `(topic_id,floor_no)` 无重复，楼层单调分配 |
| DB-002 | 回滚回复新增 | 不出现 `reply_count` 悬空、通知提前发出 |
| DB-003 | 同用户重复收藏同主题 | 唯一关系，无双重收藏 |
| DB-004 | 主题作者被关闭账号 | 内容展示遵循隐私与保留政策，外键不意外级联消失 |
| DB-005 | 修改节点 slug | 原链接保持有效转向/重定向，不造成两节点混淆 |
| DB-006 | 在空库安装全部 migrations + 正逆迁移计划 | 顺序正确；不会强制修改第三方 allauth 表 |
| DB-007 | outbox 任务多次投递 | 相同事件仅形成一次通知或可接受的幂等结果 |

## 4. 部署、浏览器、性能与恢复（P1）

| ID | 操作 | 预期 |
|---|---|---|
| OPS-001 | Staging HTTPS / cookie / CSRF / OAuth 回调 | 桌面与移动端全流程完成 |
| OPS-002 | DB/Redis 私有访问与反代测试 | 无公网端口暴露，代理头可信 |
| OPS-003 | 停止 Redis | 允许功能降级、不出现用户数据损坏 |
| OPS-004 | SMTP 临时不可用 | 邮件任务重试并可观测，注册状态不混乱 |
| OPS-005 | 从异地备份+WAL 恢复到指定时间 | 账户、主题、核销等一致；记录实际 RPO/RTO |
| OPS-006 | 回滚一版应用 | 不因迁移导致数据破坏；回滚程序有审查证据 |
| OPS-007 | 主题列表和详情页压力测试 | 报告 p50/p95/p99、吞吐、DB 查询、内存、错误率 |
| OPS-008 | 320px 移动端/桌面键盘导航和无障碍 | 无溢出、关键交互可达、焦点清晰 |
| OPS-009 | SEO/canonical/robots/sitemap 检查 | 只公开应公开的页面，不泄漏隐藏内容 |
| OPS-010 | 新增模块与第三方依赖安全扫描 | 没有未审批的高风险漏洞或 secrets |

## 5. 交付证据模板
每个测试记录：测试 ID / 构建 commit / 测试环境 / 数据集 / 命令或浏览器步骤 / 预期 / 实测 / 结果 PASS-FAIL-BLOCKED / 截图或日志路径 / 负责人 / 时间。**本版本只有测试设计，没有实际执行结果，不得标为 PASS。**

---

## 6. FINAL 增补测试矩阵

新增 `AUTH-025..033`、`UI-011..013`、`SRCH-001..002`、`JOB-001..003`、`STORE-001..003`、`OPS-011..014`、`PRIV-001` 共 **25** 个测试条目，详见 [25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。旧条目照常执行，新增条目状态全部为 **NOT_RUN**；同一项若在旧/新矩阵重复叙述，以较严格的预期为准。所有安全失败为上线阻断。

---


<!-- SOURCE: docs/10-ARCHITECTURE-DECISIONS.md -->

# ByteMoot v1.0 · ADR 架构决策记录

以下记录为团队采纳前的建议基线。`Accepted for prototype` 表示用于开发验证，不代表实际部署测试已通过。

| ADR | 决定 | 状态 | 理由 | 重新评估触发条件 |
|---|---|---|---|---|
| ADR-001 | Django 5.2 LTS + Python 3.13 | Accepted for prototype | 安全生态成熟、后台与权限能力、长期支持 | 支持期临近、兼容或安全问题 |
| ADR-002 | PostgreSQL 18（撰写时 18.6） | Accepted for prototype | 完整性约束、复杂查询、Django 生态支持 | 性能/高可用需求或官方生命周期 |
| ADR-003 | 模块化单体而非微服务 | Accepted | 明确业务边界、降低运维和跨进程一致性成本 | 独立团队/负载和实际拆分收益明确 |
| ADR-004 | Django Templates + 渐进增强 JS | Accepted | SSR/SEO/简洁、控制依赖 | 真实交互需求超出模板适配 |
| ADR-005 | django-allauth 作为可替换认证集成 | Accepted for prototype | 避免自造 OAuth 轮子，统一登录渠道 | 官方 API 变更、安全漏洞、邀请码门禁难以证明完整 |
| ADR-006 | 统一注册门禁 + 原子邀请码核销 | Security invariant | 任何新账号入口均不得绕过邀请制 | 不得松动；仅可加强控制 |
| ADR-007 | 同邮箱不自动关联 OAuth 身份 | Security invariant | 减少账号接管风险，provider subject 才是稳定身份 | 不得自动放行；需要严格独立安全审查 |
| ADR-008 | 公开社区用户 ID BIGINT | Accepted | 本地关系一致、易索引、可导出迁移 | 不建议推翻；外部系统可另加 UUID |
| ADR-009 | 话题 `/t/{id}`、回复扁平楼层 | Accepted | URL 稳定、契合 V2EX 风格、查询简单 | 真实用户反馈且评估迁移成本 |
| ADR-010 | Compose 单机起步、可拆分组件 | Accepted for prototype | 成本/复杂度匹配初期规模 | 可观测指标证明存在瓶颈 |
| ADR-011 | PostgreSQL 简单检索起步，`SearchProvider` 抽象 | Conditional | 降低首版服务数量 | 中文混合检索相关性/吞吐未达验收目标 |
| ADR-012 | 站点设置不存 OAuth/SMTP/应用密钥 | Security invariant | 密钥泄漏面最小化 | 不得松动 |
| ADR-013 | 数据变更与通知使用事务 Outbox | Accepted for prototype | 避免 DB 成功但通知任务丢失 | 监控确认复杂度过高才可审查调整 |
| ADR-014 | 自有品牌 UI，参考非复刻 V2EX/NodeSeek | Accepted | 品牌归属和差异化 | UI 测试与真实使用反馈 |

## 重大风险清单
1. **allauth 升级绕过门禁**：解决：统一注册服务+两层 adapter+阻断级端到端自动化测试。
2. **邮箱地址作为主身份**：解决：内部 `user.id` + 外部 `(provider,subject)` 唯一，email 只作为联系和验证属性。
3. **高并发邀请码超卖**：解决：数据库行锁/事务/唯一约束，竞态测试。
4. **回复楼层并发重复**：解决：锁定 Topic 记录按顺序分配，DB 唯一 `(topic_id,floor_no)`。
5. **存储和搜索锁定**：解决：抽象适配器和导出契约；不要在领域模型里写外部供应商 ID 为唯一来源。
6. **认证生产配置缺陷**：解决：staging OAuth 真回调验证、严格代理头配置、密钥隔离。

## 后续须另立 ADR
是否开放纯邮件免密码登录、是否引入 MFA/Passkey、账号合并策略、中文检索引擎选型、分布式存储、审核自动化和评分推荐。未获批准的功能不纳入 v1。

---

## FINAL 架构补充 ADR

| ADR | 决策 | 状态 | 重审触发条件 |
|---|---|---|---|
| ADR-015 | SSR + 条件使用 HTMX；不默认 Alpine.js | Accepted for prototype | 真实交互复杂度与缺陷指标 |
| ADR-016 | 继续 PostgreSQL Outbox + Worker；不默认 Celery | Accepted for prototype | 队列复杂度、积压和成本实测 |
| ADR-017 | 生产优先 R2 Standard，但经 StoragePort 可迁移 | Accepted for prototype | 存储成本/故障/合规 |
| ADR-018 | 中文/英文混合搜索必须通过测试语料，不以帖子数决定换引擎 | Security + quality gate | 相关性/性能低于基准 |
| ADR-019 | Django 5.2 LTS + PostgreSQL 18 属于随维护周期滚动升级的长期架构 | Accepted | 生命周期与高危漏洞 |
| ADR-020 | WSGI/Gunicorn 继续作为 v1 默认，ASGI 条件引入 | Accepted for prototype | WebSocket/长连接与实测收益 |
| ADR-021 | 架构重大变更必须有 ADR、备份/迁移/回滚、所有者审批 | Accepted | 不可豁免 |

细节见 [18](18-SSR-HTMX-AND-DESIGN-SYSTEM.md)–[28](28-FINAL-REVIEW-AND-GAP-REGISTER.md)。

---


<!-- SOURCE: docs/11-IMPLEMENTATION-ROADMAP.md -->

# ByteMoot v1.0 · 里程碑、依赖关系和发布门禁

## P0 规范与威胁模型
**产物**：文档评审通过、ERD/字典、邀请码矩阵、权限矩阵、风险台账。  
**退出条件**：业务边界无循环；注册所有入口都有唯一创建服务；字段/键定义无歧义。  
**不可跳过**：安全邀请不变量审查。

## P1 最小骨架与迁移
**产物**：按 `14-DJANGO-MODELS-IMPLEMENTATION.md` 与 `15-MIGRATIONS-PLAN.md` 建立真实 Django 项目、配置隔离、`accounts.User` 首迁移、PostgreSQL、Redis、Compose、CI。  
**退出条件**：干净数据库全量迁移、lint、单测、secret 扫描、健康检查通过；不需要 OAuth 真密钥。

## P2 认证与邀请码（最高优先级）
**产物**：按 `16-AUTH-INTEGRATION-IMPLEMENTATION.md` 实现邮箱注册验证、Google/GitHub OAuth 集成、绑定/解绑、邀请生成/核销、动态三态注册设置、审计与速率限制。  
**退出条件**：AUTH-001..024、SEC-007 全通过；100 并发一码未超卖；两种 OAuth 回调在 staging 真实验证。

## P3 社区核心
**产物**：节点、主题、回复、编辑修订、收藏、基本个人资料、管理员审核。  
**退出条件**：数据完整性测试、可见性权限和基础 SEO 测试通过；没有敏感内容绕过。

## P4 生产可运行基线
**产物**：按 `17-ENVIRONMENT-IMPLEMENTATION.md` 完成出站邮件、outbox worker、上传隔离、日志/指标/告警、备份/恢复、部署与回滚流程。  
**退出条件**：在隔离环境真实恢复且记录 RPO/RTO；生产密钥与测试环境完全隔离。

## P5 ByteMoot UI 与浏览器验收
**产物**：V2EX 优先的品牌化视觉系统、响应式首页/节点/主题/账户/管理页面、键盘与移动端流程。  
**退出条件**：桌面和移动端截图、可访问性回归、SEO、主题性能预算通过。

## P6 受控发布
上线审查会检查：P0 安全问题 = 0、P1 失败 = 0、生产备份恢复可行、OAuth 回调/域名/邮件认证验证、管理员权限和审计配置完好。**未经所有者明确授权不得生产部署**。

## 首版不做
积分商城、徽章排行榜、实时私信、推荐算法、外部统一写 API、跨站单点登录、多活数据库、Kubernetes、自研加密、无限嵌套回复、全站复杂动效。

## 推荐研发切片
先单独完成“邮箱注册 + 邀请制 → Google/GitHub 首登强制邀请码 → 登录/绑定不需邀请码”的切片，不直接把 UI 和帖子堆满后再补认证。然后完成“节点 → 发主题 → 回复 → 版主隐藏”的完整业务链；每一步先立验收测试再扩展。

## 工程阶段交付时间点（文档 1.0.1 增补）

- **P1 同步生成而非提前编造**：真实 `models.py`、`accounts/0001_initial.py`、其余经批准的 migrations、锁文件、Dockerfile 与 dev Compose，在创建项目并通过测试时提交。
- **P2 同步生成而非事后补写**：Google/GitHub OAuth 适配器、注册事务门禁、邀请核销、邮箱验证代码与测试，随每个功能 PR 提交；必须在真实 staging 联调后写回调验证记录。
- **P4 同步生成**：生产配置基线、备份与恢复脚本、监控、回滚手册；实际 RPO/RTO、运行日志与演练结果只能在执行后记录。
- **项目完全开发后才汇总**：正式版本清单、最终数据库 DDL、验收报告、部署资产台账、手册实测截图；所有 PASS 必须指向可复核证据。
- 不允许把规范包误标为可执行源码，也不允许为省时间跳过邀请码注册策略的任何第三方入口。

---

## FINAL 阶段成果的补充退出条件

- P1 必须制定版本锁和维护日历，预留 Django 6.2 LTS 的升级验证路径；模型仍以前 24 张/204 字段设计基线为准。
- P2 除 AUTH-001..024 外，AUTH-025..033 为阻断用例；第三方真实联调必须在 staging，绝不使用生产凭证。
- P3 实际功能实现 SSR/HTMX 渐进增强，并对中英文混合搜索建立标准语料及性能基线。
- P4 完成 R2 可替换接入、对象一致性恢复、Worker 幂等及 Redis 失效测试。
- P5 交付浏览器/无障碍/性能证据和运维运行手册；P6 仍须所有者明确生产上线授权。

未来 3–5 年保持**产品核心架构和数据契约稳定**；安全更新/已支持版本迁移是长期运营常规工作，不能视为需要重写项目。参考 [23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md)、[25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。

---


<!-- SOURCE: docs/12-INTERFACES-AND-EVENTS.md -->

# ByteMoot v1.0 · 业务接口、事件与幂等契约

## 1. 设计原则
第一版不提供公开写入 API。HTTP 路由主要提供 HTML 页面；交互用受 CSRF 保护的同源 POST。领域服务的稳定契约不依赖某个 JavaScript 框架，未来开放 API 才考虑版本化公开 JSON。

## 2. 关键业务服务（概念契约）

| Service | 输入 | 输出 | 核心约束 |
|---|---|---|---|
| `AccountRegistration.register_email` | email, username, password, invite, request context | `PendingUserId` | 统一策略、DB 事务邀请码核销、邮箱后续验证 |
| `AccountRegistration.register_social` | verified provider identity, username, invite, request context | `UserId` | 必须同一门禁、原子保存社交绑定 |
| `IdentityBinding.link_provider` | authenticated user, verified provider identity, recent auth proof | `SocialBindingId` | 不新建用户；不消费邀请码；唯一外部主体 |
| `InvitationService.issue` | issuer, uses, expiry, optional bound_email | raw_code (display once) | CSPRNG、hash at rest、审计 |
| `InvitationService.redeem` | locked invitation, new user | redemption | 只供注册事务内部调用、不得暴露公共 HTTP |
| `DiscussionService.create_topic` | author, node, title, body | TopicId | 授权、频率、事务、outbox |
| `DiscussionService.create_reply` | author, topic, body, optional reply_to | ReplyId, floor_no | topic 行锁、唯一楼层、计数原子更新 |
| `ModerationService.act` | actor, scoped target, action, reason | ActionId | RBAC、目标模块调用、审计 |
| `NotificationProjector.process` | outbox event | acknowledged event | 至少一次处理、幂等去重 |

每个命令显式返回领域错误，如 `REGISTRATION_CLOSED`, `INVITE_REQUIRED`, `INVITE_EXPIRED`, `INVITE_EXHAUSTED`, `PROVIDER_EMAIL_UNVERIFIED`, `IDENTITY_ALREADY_LINKED`, `TOPIC_LOCKED`；HTTP 层映射为恰当状态与不泄密的用户提示。

## 3. Web 路由与方法（建议）

| URL | 方法 | 服务端安全条件 |
|---|---|---|
| `/accounts/signup/` | GET/POST | POST 统一注册门禁+CSRF；GET 仅 UI |
| `/accounts/login/` | GET/POST | 限速、认证检查、session rotate |
| `/accounts/invite/` | GET/POST | session 绑定短期邀请码状态，不把码加到 URL |
| allauth Google/GitHub login | POST | state/CSRF/回调精确校验，最终注册统一服务 |
| `/accounts/connections/` | GET/POST | 已登录、敏感操作重认证、双重绑定校验 |
| `/t/new` | GET/POST | 已激活且有发帖权限 |
| `/t/{id}` | GET | 公开可见性和缓存隔离 |
| `/t/{id}/reply` | POST | 主题可回复、限速、CSRF、原子楼层 |
| `/t/{id}/bookmark` | POST | 账户权限、幂等 |
| `/moderation/` | GET/POST | 版主/管理员 scope RBAC、审计 |
| `/settings/registration/` | GET/POST | 超级管理员、二次确认、审计 |

路由命名和 allauth 版本必须通过实际集成测试最终确定；上表是目标契约，不暗示现存可调用端点。

## 4. Outbox 事件

| 类型 | 最小 payload | 幂等键 | 后续消费者 |
|---|---|---|---|
| `account.registered.v1` | user_id, channel | event UUID | 管理指标/欢迎邮件 |
| `discussion.topic_created.v1` | topic_id, author_id, node_id | event UUID | 搜索索引/订阅通知 |
| `discussion.reply_created.v1` | reply_id, topic_id, author_id | event UUID | 主题订阅与提及通知 |
| `moderation.content_hidden.v1` | action_id, target_kind, target_id | event UUID | 失效缓存/搜索移除 |
| `account.email_verified.v1` | user_id | event UUID | 注册状态投影 |

outbox 与业务数据同事务提交，worker 允许至少一次执行；消费者用 `(consumer_name, event_id)` 去重或目标表的业务唯一键控制。敏感信息不进入事件 payload；失败进入可重试队列且监控，不能静默丢弃。

## 5. 数据导出契约
站点数据归所有者：提供版本化 schema、SQL 导出、附件键清单、公开 URL 映射和用户导出。向另一个服务器或云服务迁移时，不要求专有供应商 token 或不可逆数据库格式。对用户请求的个人数据导出须进行鉴权和隐私脱敏。

---

## FINAL 接口版本补充

`SearchProvider` 定义查询/分页/相关性/权限后校验/重建接口；`StoragePort` 提供对象操作与 checksum 可迁移契约；Outbox Worker 的发布、领取、幂等与租约参见 [19](19-RELIABLE-JOBS-AND-OUTBOX.md)，不能仅凭 HTTP 异步视图保存重要任务。HTMX 响应只是 UI 表现，不应成为领域服务输入输出接口。详细见 [18](18-SSR-HTMX-AND-DESIGN-SYSTEM.md)、[20](20-MULTILINGUAL-SEARCH-CONTRACT.md)、[21](21-OBJECT-STORAGE-AND-UPLOADS.md)。

---


<!-- SOURCE: docs/13-EMAIL-AND-DELIVERY.md -->

# ByteMoot v1.0 · 邮件投递与账号通知规范

## 1. 邮件使用边界
邮箱是三种身份入口之一：**邮箱 + 密码注册/登录**，通过邮件完成地址验证、密码找回及账户安全提示。Google/GitHub 是另外两种注册登录入口，其成功验证不等于绕过站点邀请码要求。v1 不默认提供免密码邮件验证码登录；未来若新增，该入口须复用统一账户创建门禁。

## 2. 发信架构
- 统一 `MailService` 适配器，可替换 SMTP/事务邮件服务商；不把服务商 ID 写为业务唯一标识。
- `mail.from_name=ByteMoot`；正式域名和发信地址按部署实际 DNS 选定，配置 SPF、DKIM、DMARC，测试外部 Gmail/Outlook 等投递情况。
- 投递任务通过数据库 outbox+worker 处理；队列任务携带模板 ID、目标用户 ID、事件 ID，不在 payload 中放密码、邀请码或邮箱 token。
- 验证/重置邮件的 token 在发信前按专用安全组件创建和验证；不在应用日志、指标、异常栈或监控告警中记录明文。
- SMTP 密钥用服务器 Secret 管理，staging 使用受控测试服务和独立凭证，禁止冒充生产真实用户邮件。

## 3. 必须准备的模板

| 模板 ID | 触发 | 关键变量（示意） | 注意 |
|---|---|---|---|
| `account.verify_email.v1` | 新邮箱注册、变更邮箱 | username、verification_url、expiry | 强制验证；时间限制；链接不能外传 |
| `account.password_reset.v1` | 密码找回 | reset_url、expiry | 提示未经本人可忽略；不回显是否已有账户 |
| `account.email_changed.v1` | 完成邮箱修改 | timestamp、security_url | 旧邮箱收到安全提醒，敏感数据最小化 |
| `account.provider_linked.v1` | 绑定 Google/GitHub | provider_name、timestamp | 非本人操作提供恢复路径 |
| `account.provider_unlinked.v1` | 解绑社交身份 | provider_name、timestamp | 不能解绑最后一个可用方式 |
| `account.security_notice.v1` | 高风险账户事件 | event_label、security_url | 禁止邮件发送明文密码、邀请码 |
| `moderation.action_notice.v1` | 用户内容被处理 | public_target_url、reason_summary | 必要的申诉说明，不泄漏其他用户信息 |

原始邀请码是否通过邮件发送仅在管理员显式授权给受邀者时才允许；对邀请邮件单独审查模板与收件对象、最短有效期，避免群发和第三方跟踪像素。邀请邮件应以一次性链接/手工码为目的，不把码放进埋点和日志。

## 4. 邮件性能与容错
- 验证邮件/找回邮件需要响应合理及时；worker 重试上限、退避时间和永久失败转人工处置。
- 在同一地址/IP/会话上限制重复发送，确保普通用户可以安全重发，避免邮件轰炸。
- 同一个邮件事件采用唯一 `idempotency_key` 避免重复任务生成；SMTP 无端到端 exactly-once 保证，重复投递需可接受且 token 校验仍有效。
- 邮件链接仅指向 ByteMoot 明确配置的可信站点域名，防止 Host Header 注入和开放重定向。
- 对被退信/投诉的地址限制继续发送非必要通知，但安全恢复功能需要经过专门保护与合理提示。

## 5. UI 文案与隐私
- 验证邮箱：说明链接有效期限、重发冷却与垃圾邮件检查。
- 邀请制下邮箱和 OAuth 首次注册都显示同一规则说明：`当前社区仅接受邀请码注册`。
- 已有账号登录、密码重置及社交绑定不要求邀请码；界面不能错误索取邀请码。
- 所有密码找回/是否存在账号提示采用统一中性语句，避免用户枚举。

## 6. 验收
- 成功：邮箱验证、密码重置、邮箱修改提醒、绑定通知；邮件样式桌面和手机均可读。
- 异常：邮件服务超时、429 限额、5xx、永久退信、重复任务、过期链接、修改 Host Header、恶意重定向。
- 邮件认证和可靠投递属于上线前 P1 门禁；**尚未配置真实 SMTP，也未执行任何发送测试**。

---

## FINAL 投递实现补充

邮件可以用 SMTP 或可替换供应商，投递事件继续落入事务 Outbox。`at least once` 代表外部邮件可能重复，必须对 token 验证、频率和收件人权限保持幂等与安全；SMTP 投递成功不可仅由队列 ack 证明到达收件箱。Google/GitHub 账户的安全绑定通知不能将 OAuth access token 写入任何模板或日志。参见 [19](19-RELIABLE-JOBS-AND-OUTBOX.md)、[24](24-OBSERVABILITY-SLO-AND-RUNBOOKS.md)。

---


<!-- SOURCE: docs/14-DJANGO-MODELS-IMPLEMENTATION.md -->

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

---


<!-- SOURCE: docs/15-MIGRATIONS-PLAN.md -->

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

---


<!-- SOURCE: docs/16-AUTH-INTEGRATION-IMPLEMENTATION.md -->

# ByteMoot v1.0 · 邮箱 / Google / GitHub 认证实施计划

**阶段**：P2（依赖 P1 的自定义 User 和首迁移）；**状态**：代码集成和第三方真实回调尚未执行。  
**本文件的最高依据**：`03-AUTHENTICATION-AND-INVITES.md` 的 S0 不变量和 `09-ACCEPTANCE-AND-TEST-MATRIX.md` 的 AUTH/SEC 门禁。

## 1. 实施选型与版本冻结

- 使用 Django 官方认证机制 + 经过版本/安全审计并锁定的 `django-allauth`。使用 `allauth.account`、`allauth.socialaccount` 和 Google/GitHub provider；不自行重写 OAuth 2.0/OIDC、安全 token 校验和密码哈希。
- 2026-10 制定本计划时参考 allauth 65.x 的官方配置文档，但**精确版本必须在 P1 锁定后才填入 lock 文件**；升级必须跑完整 AUTH 回归。官方公开 hook 不等于可以任意包裹自带流程后假定原子性。
- 保留 ByteMoot 独立的 `RegistrationPolicy`、`Invitation`、`Redemption`；不能让 Google/GitHub 的“自动注册”选项成为绕过的邀请码捷径。
- 新网站默认 `CLOSED`、Google/GitHub 新注册开关默认为 false。只有渠道真实配置完成、通过测试并经授权，才允许开放。

## 2. 各入口对应的开发文件与责任

| 建议文件 | 核心职责 | 禁止事项 |
|---|---|---|
| `apps/accounts/models.py` | 自定义 User 与账户状态 | 不写邮件投递与邀请核销 |
| `apps/accounts/adapters.py` | allauth AccountAdapter、SocialAccountAdapter | 不能仅靠早期 hook 判断最终注册资格 |
| `apps/accounts/services.py` | 注册编排、账号绑定解绑、状态转换 | 不凭邮箱直接合并外部身份 |
| `apps/invitations/services.py` | HMAC 摘要查找、有效性与原子核销 | 不存明文码，不靠缓存作为资格来源 |
| `apps/siteconfig/services.py` | 模式切换、渠道开关、版本与审计 | 不接受普通用户写入策略 |
| `web/views/auth.py` | 邀请码预收集、表单、回调完成页及错误说明 | 不允许视图直接调用 `User.objects.create` 绕过服务 |
| `tests/auth/` | 邮箱与 OAuth 每个注册/登录/绑定/拒绝路径 | 不只测试正常路径 |

实现前需要对 allauth 所选版本做源码审查，列出所有可能最终保存 `User`、`SocialAccount`、`EmailAddress` 的路径；应以代码/数据库约束和测试保证无绕过。外部 provider 网络调用先完成并验证，**仅本地账户创建事务**进入数据库锁区，避免持锁等待第三方网络。

## 3. 统一注册门禁的不可变时序

```mermaid
flowchart TD
  A[邮箱提交或 OAuth 回调] --> B{是否已绑定合法本地账户?}
  B -->|是| C[按账户状态登录，不要求邀请码]
  B -->|否| D{是否处于已登录用户主动绑定流程?}
  D -->|是且通过重新认证| E[仅绑定 provider subject，不创建账户]
  D -->|否| F[进入新账户创建流程]
  F --> G[验证 email / provider stable subject]
  G --> H{邮箱或外部主体撞已有账户?}
  H -->|是| I[拒绝自动创建/自动合并，提示原账户登录绑定]
  H -->|否| J[数据库事务内锁策略单例行]
  J --> K{当前注册模式与渠道允许?}
  K -->|CLOSED/禁用| L[拒绝创建并回滚]
  K -->|INVITE_ONLY| M[同事务锁定并核验邀请码]
  K -->|OPEN| N[创建 User 与邮箱/社交关联]
  M --> N
  N --> O[同事务核销邀请码和记录 outbox]
  O --> P[提交事务后建立站内会话]
```

**必须实现的细节**：

1. `is_open_for_signup` 仅用于早期阻断；`pre_social_login` 区分已绑定、需主动绑定和新账号；`save_user`/最终创建服务必须覆盖所有写入路径。按锁定版本真实行为确认具体调用顺序，不能照抄伪代码便声称成功。
2. OAuth 跳转前可预收邀请码，但必须在服务端短期受保护会话/安全暂存中关联流程；不能把明文邀请码放 `state`、URL、Referer、第三方参数、JS 本地存储或日志。回调后**再次校验策略和邀请码**。
3. 用 DB 事务与唯一约束保证 `User + EmailAddress + SocialAccount（如适用）+ Redemption + uses + Outbox` 一致；若 allauth 某版本的默认保存路径使之无法保证，禁止上线该路径，应修改集成方式或关闭自动注册。
4. Google 必须以 OIDC 稳定 `sub` 标识用户，校验 token 签名、签发者、audience、过期、nonce（适用时）和已验证邮箱；由经过审计的库完成协议验证。
5. GitHub 使用稳定 numeric user ID 作为外部主体，不能用可变登录名；需要访问经过验证的主邮箱，没有可用邮箱时不自动创建用户。
6. 同邮箱不能自动合并；绑定新第三方身份只能从**已登录并重新认证**的本地账户发起，且外部主体不能已归属其他账户。
7. 初次 OAuth 新用户在 OPEN 可自动完成资料步骤；在 INVITE_ONLY 未提供有效邀请码时，必须拒绝落库。`SOCIALACCOUNT_AUTO_SIGNUP` 的确切配置在完成代码审查和 100% 负向路径验证前不能作为定案。
8. 邮箱验证与本地 `User.status / is_active` 生命周期一致；待验证账户不可发帖。登录和修改邮箱、密码找回与**新注册**分开管理；关闭注册不能把已有账户锁死。

## 4. 认证配置矩阵

| 功能 | development | staging | production |
|---|---|---|---|
| OAuth Client ID/Secret | 本地受控测试凭证或 provider mock | staging 独立真实应用 | production 独立真实应用 |
| 回调地址 | 显式开发地址 | staging HTTPS 固定 URL | production HTTPS 固定 URL |
| SMTP | 本地捕获/测试邮箱 | 测试域与实际投递联调 | 正式域 SPF/DKIM/DMARC |
| 注册模式 | 默认为 CLOSED，测试显式切换 | 默认 CLOSED | 默认 CLOSED，审批开放 |
| 密钥、Session、CSRF | 独立随机值 | 独立随机值 | 独立随机值，不与测试共享 |
| 第三方绑定/解绑 | mock 与端到端模拟 | 真实 provider 手工联调 | 发布烟测，不记录敏感凭证 |

所有凭证必须经 secret 管理，不出现在仓库、环境日志和站点设置公共表里。完成 CI 时必须有异常回调/重试/网络断线以及 CSRF/state 伪造的负向用例。

## 5. 首次注册、已有登录、绑定应分别验收

| 场景 | 预期动作 |
|---|---|
| OPEN + 邮箱首次注册 | 创建 PENDING_VERIFICATION 并发送验证邮件 |
| INVITE_ONLY + 邮箱首次注册 | 邀请有效才创建账号和核销；无邀请不创建 |
| INVITE_ONLY + Google 首次使用 | 邀请有效、OIDC 合法才创建；否则零写入 |
| INVITE_ONLY + GitHub 首次使用 | 邀请有效、GitHub 稳定 ID 和已验证邮箱合规才创建 |
| CLOSED + 任意首次使用 | 不创建新账号 |
| 任意模式 + 已有已绑定 provider 登录 | 不消耗邀请码，但执行状态/风险检查 |
| 任意模式 + 已有账号新增 Google/GitHub 绑定 | 已登录并重新认证；不消耗邀请码 |
| 同邮箱、外部 subject 未绑定 | 不自动合并、不抢占本地身份 |
| 授权取消/回调重放/邀请码耗尽/切换注册策略 | 无孤儿 User/SocialAccount、无超卖、错误可恢复 |

必须执行 `AUTH-001..024` 和 `SEC-007`，其中 AUTH-023 与 AUTH-024 专门阻断**新增 API/管理导入绕过统一注册门禁**和**allauth 升级后默认自动注册行为改变**。公开入口只能使用统一创建服务；管理员特批导入需权限、理由、审计及单独测试。

## 6. 第三方真实联调何时写报告

Google/GitHub Client ID、Secret、域名与回调需要在各自开发者后台真实注册。只有搭好 staging 并实际运行提供商回调，才能记录授权成功、异常与截图、日志证据。当前规范包**不包含真实 OAuth 凭证、已验证回调或测试通过结论**。

**参考**：https://docs.allauth.org/en/latest/socialaccount/advanced.html ；https://docs.allauth.org/en/latest/socialaccount/adapter.html ；https://developers.google.com/identity/openid-connect/openid-connect ；https://docs.github.com/en/rest/users/emails

---

## FINAL allauth 升级与邀请码防绕过要求

锁定准确 allauth 依赖版后，把 SocialAccount/EmailAddress/User 最终落库事务作为核心安全边界做白盒审计和模拟竞态测试；如无法确保 auto-signup 路径都被统一门禁覆盖，设置 `SOCIALACCOUNT_AUTO_SIGNUP=False` 并走明确注册资料页。**已登录主动绑定**与**首次建号**必须按不同路径建模，不消耗邀请码也不创建第二个 User。增补 AUTH-025..033 见 [25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。

---


<!-- SOURCE: docs/17-ENVIRONMENT-IMPLEMENTATION.md -->

# ByteMoot v1.0 · 运行环境搭建与联调实施规范

**阶段**：P1 建立本地/测试骨架，P2 OAuth 回调联调，P4 补齐生产运维与恢复；**状态**：部署方案已制定，尚未创建、启动或验证服务器环境。

## 1. 环境交付必须分开

| 环境 | 交付物 | 外部访问 | 数据 |
|---|---|---|---|
| local/development | Compose 本地开发配置、日志与测试邮件捕获 | 仅开发人员 | 造数；允许删除 |
| staging | 独立 HTTPS 测试域名、真实 OAuth 测试应用、自动化测试与回滚演练 | 访问受控，不面向公众索引 | 独立匿名/模拟数据 |
| production | 最小权限 Compose、证书、密钥、备份、监控、异常恢复 | 仅经已批准的入口 | 真实用户数据，禁止用于开发试错 |

**生产环境配置是开发阶段设计和实施的成果，不等于已经获准上线。** 未经所有者明确授权，不触碰真实站点 DNS、数据库或生产服务。

## 2. 代码仓库应该具备的配置产物

```text
infra/
  compose.dev.yml             # local 项目启动（开发时生成）
  compose.staging.yml         # staging 叠加配置（开发时生成）
  compose.prod.yml            # production 基线（开发时生成，默认不运行）
  nginx/bytemoot.conf         # HTTP/HTTPS、代理头、安全与缓存边界
  docker/Dockerfile           # 非 root、不可变版本、构建产物
config/settings/
  base.py
  development.py
  staging.py
  production.py
.env.example                # 变量名/占位符，不包含密码
scripts/
  preflight.sh                # 配置检查（开发时创建）
  backup-check.sh             # 备份状态检查（开发时创建）
  restore-drill.sh            # 隔离恢复演练（开发时创建）
```

这里只是**文件实施蓝图**，上述路径目前不是已生成的 Docker/脚本或可执行项目。具体文件名可在 P1 与仓库实际结构统一，经变更审查即可调整。

## 3. 运行服务及可信边界

- `nginx` 对公网仅暴露批准的 HTTP/HTTPS 入口，连接 `web` 内部端口。对应用只信任受控反向代理传递的协议与客户端地址；不可直接信任互联网任意 `X-Forwarded-*` 或 `CF-Connecting-IP`。
- `web`：Gunicorn + Django WSGI，启用严格主机/CSRF/Cookie/安全头设置、静态文件由 Nginx/CDN 提供；Gunicorn 进程数、连接数待压测后确定。
- `postgres`：PostgreSQL 18 维护补丁，持久卷；仅私有 Compose 网络可连接；做清晰的角色/数据库权限隔离。
- `redis`：作为缓存/短期可重建状态，不存唯一身份、邀请核销真值。Redis 故障应降级或明确报错，不能导致错误创建用户。
- `worker`：复用相同受审计 Django 构建，消费数据库 Outbox；任务支持租约、重试、幂等和可观测失败。
- `backup`：按调度/显式命令执行，不必常驻；数据库 base backup、WAL 归档、逻辑备份和附件备份到**独立故障域**，验证实际恢复。

Compose 依赖启动要有 healthcheck，并通过 `depends_on.condition: service_healthy` 等方式避免数据库尚未就绪就开始应用初始化；但健康不等于业务 ready，仍需应用 readiness、迁移与端到端检查。

## 4. 密钥、变量和配置责任表

| 类型 | 例子 | 存放与规则 |
|---|---|---|
| Django 运行秘密 | `DJANGO_SECRET_KEY` | 独立环境 secret 文件/受控密钥系统；生产必须独立 |
| 数据库凭证 | DB user/password | 最小权限、私网连接、不进代码库 |
| OAuth | Google/GitHub client ID/secret | 三环境分别建立应用，按需安全挂载 secrets |
| 邮件 | SMTP 用户/密码、发件地址 | 独立配置、TLS 校验、发信域名认证 |
| 邀请码保护 | HMAC key、key version | 独立高熵密钥，版本化轮换；不写到站点设置表 |
| Session/CSRF | Cookie/域名/HTTPS 策略 | `Secure`、`HttpOnly`、`SameSite`；测试域隔离 |
| 公开显示设置 | 网站名称、默认语言等 | 可在站点设置表管理，但不得混入秘密 |

`.env.example` 只记录变量名、用途与无敏感值示例；生产秘密不放在环境配置示例、构建镜像、日志、备份公开目录。Docker Compose Secrets 应明确授予服务权限，不能错误认为其单独等于完整密钥管理系统。

## 5. 搭建与初始化顺序

1. 确认机器 CPU/内存/盘/系统版本、Docker Engine + Compose 插件、网络访问与端口占用，**不自动安装到已有生产网站服务器**。
2. 锁定镜像 digest 和 Python 依赖 lock，配置开发/测试环境的 secret；创建私有网络、持久卷及 DB 健康检查。
3. 启动数据库/缓存并创建独立 Django DB 角色，再使用 migration 将空库重建；`RegistrationPolicy` 必须按可审计初始化流程填 `CLOSED`。
4. 运行 `web` 和 `worker`；确认应用健康、反代头、CSRF、安全 Cookies、静态资源与出站邮件捕获。
5. 在 staging 配置 Google/GitHub 测试应用的真实 HTTPS redirect URI，分别测试 OPEN/INVITE_ONLY/CLOSED 的注册、登录及绑定。
6. 运行负载、异常与恢复演练：Redis/SMTP 断连、数据库重连、WAL 恢复、镜像回滚、CPU/磁盘压力和告警可达性。
7. 对照 `09-ACCEPTANCE-AND-TEST-MATRIX.md` 提交证据包；所有阻断测试通过且**明确批准**后才允许生产上线。

## 6. 运行后才生成的证据

`artifacts/environment-evidence/<commit>/` 保存实际脱敏的：镜像摘要、Compose 校验输出、健康检查、服务器资源与端口检查、OAuth 回调测试、证书链、备份恢复耗时、关键错误日志及扫描报告。

**本规范阶段只确定检查项，不能提前写“运行正常、无漏洞、联调通过”。** 生产配置文件不是上线记录；一次 staging 成功也不代表生产可用。

**参考**：https://docs.docker.com/compose/how-tos/startup-order/ ；https://docs.docker.com/compose/how-tos/use-secrets/ ；https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/

---

## FINAL 部署组件与验证补充

生产优先 R2 但必须提供独立离线对象副本；staging 与生产分离邮箱/OAuth 凭证和数据。第一版维持 Gunicorn/WSGI，不因 Django 支持 async 就必须引入 ASGI；所有关键任务保持独立 Worker。定期补丁、证书、备份/PITR、故障演练见 [21](21-OBJECT-STORAGE-AND-UPLOADS.md)、[23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md)、[24](24-OBSERVABILITY-SLO-AND-RUNBOOKS.md)。

---


<!-- SOURCE: docs/18-SSR-HTMX-AND-DESIGN-SYSTEM.md -->

# 18 · SSR、HTMX 与 ByteMoot 设计系统规范

**裁决**：Django Templates 为所有公开页面的首选；HTMX 为**按场景选择的局部交互层**；原生 JavaScript 实现少量客户端行为。禁止把 HTMX 当作绕过后端权限、CSRF 或缓存规则的工具。v1 不引入 React/Vue SPA、不默认引入 Alpine.js，不使用无必要的全站 WebSocket。

## 1. 组件责任划分

| 交互类型 | 首选实现 | 服务端要求 | 渐进降级 |
|---|---|---|---|
| 首页、节点页、主题页、个人资料页 | SSR，完整 HTML | 缓存/分页/可见性 | 无 JS 可完整阅读 |
| 分页、排序、筛选 | GET + 链接；可用 HTMX 增强 | 完整 URL 表示状态，canonical 有效 | 普通链接正常 |
| 收藏、关注、取消操作 | POST + HTMX 局部 HTML | CSRF、登录、权限、幂等 | 普通表单提交/重定向 |
| 编辑器预览 | 服务端可信 Markdown 渲染；可延迟预览 | 使用相同 sanitizer | 提交前可不预览 |
| 复制链接、菜单、焦点行为 | 简短原生 JS | 不产生业务权限 | 正常导航 |
| 通知列表与已读 | GET/POST 局部刷新 | 私人缓存隔离 | 完整页面可操作 |

任何 HTMX 请求都是普通 HTTP 请求：必须逐请求认证、对象级授权、CSRF 校验和服务端字段校验。不得依赖 `HX-Request` 或隐藏按钮鉴权。POST 被重复触发时仍需业务层幂等。

## 2. HTML 片段契约

- 所有对用户可见的重要操作均有不依赖 JS 的完整页面或表单路径；服务器根据请求协商返回完整页面或指定片段，绝不在核心业务规则上分叉。
- `GET` 只读，`POST`/`DELETE` 更改状态；不允许通过预取 GET 引发收藏、登出、删除或关注变化。
- 片段有明确的 template、目标 DOM ID、HTTP 状态码、错误态、空态、加载态和权限拒绝态；不能把 `200 + 成功 HTML` 作为唯一返回路径。
- HTMX 导航应保留浏览器前进/后退、焦点位置、无障碍提示、URL 可分享；高风险表单跳转到完整错误页更稳妥。
- 客户端不得信任服务端返回的原始富文本：Markdown 在服务端渲染前完成安全净化；禁止从用户输入动态生成任意 HTML 属性/脚本。

## 3. HTMX + CSRF + CSP

- 锁定经审计的 HTMX **具体版本**，自托管脚本文件，启用 SRI（若 CDN）或自托管 CSP；禁止未经审批加载外部运行时代码。
- Django CSRF 中间件启用；HTML 表单使用 `{% csrf_token %}`；HTMX 非表单更改请求通过可信模板显式注入 `X-CSRFToken`。不得直接将 cookie 内容拼接进不受控 DOM。
- 禁止使用 HTMX `javascript:`/`js:` 属性求值、`hx-on` 内联脚本或未经评估的动态 `hx-vals`；CSP 尽量不开放 `unsafe-eval` / `unsafe-inline`，先在 staging 实测具体版本。
- 每个响应验证 `Vary`, `Cache-Control`; 登录态、通知、邀请码、后台及 CSRF 相关片段设 `private, no-store`；匿名缓存不包含登录用户个性化信息。
- 显示新发帖/回复的局部 HTML 必须由同一授权和可见性逻辑生成，严禁返回草稿/隐藏/已删除内容给非授权用户。

## 4. 页面与视觉系统

设计参考优先级 V2EX > NodeSeek，但不复制其 HTML、CSS、商标、图片。色板克制、排版紧凑但易读、节点组织清晰、少阴影少大卡片、不采用 Hacker News 视觉。主内容列宽、行高、字体、边距、按钮尺寸等写入 token，**不在此时冻结具体像素**，必须通过真实桌面/手机设计评审决定。

基础 token：`color.bg`, `color.surface`, `color.text`, `color.muted`, `color.border`, `color.accent`, `space.1..8`, `radius.sm/md`, `typography.body/small/title`, `focus.ring`。支持浅色/深色时，应保持对比度与组件语义一致，而不是机械反转色彩。

页面模块：首页、节点页、主题页、回复编辑、账户、邀请码、通知、收藏、管理后台。组件：导航、节点标签、主题行、用户头像、回复楼层、分页、表单字段、错误提示、操作菜单、确认对话框、加载/空状态。

## 5. 无障碍与性能预算（上线门禁）

- 采用 WCAG 2.2 AA 作为目标：键盘可达、清楚的 focus ring、可访问名称、表单报错关联、状态变化可读屏通知；动效遵循 `prefers-reduced-motion`。
- 首屏页面关键内容 SSR；正常网络下限制首屏 JavaScript 体积，**具体阈值在性能基准数据确认后冻结**，不能先编造实测速度。
- 通过 320px、375px、768px、1280px 常见宽度与键盘/屏幕阅读器抽样；无横向溢出和隐藏关键操作。
- 浏览器测试 Chrome/Firefox/WebKit 的主路径；CI 与人工抽检均保存版本、截图、控制台错误、网络请求日志。

## 6. 添加前端依赖的条件

只有在相同功能采用原生 JS 的实现成本/缺陷率明显升高、HTMX 不适用、或业务需要复杂本地状态时，才提出 Alpine.js / 其他框架 ADR，提供真实用例、bundle 增量、CSP 影响与退出策略。

**官方文档**：https://htmx.org/docs/ ; https://htmx.org/attributes/hx-headers/ ; https://docs.djangoproject.com/en/5.2/ref/csrf/ ; https://www.w3.org/TR/WCAG22/

---


<!-- SOURCE: docs/19-RELIABLE-JOBS-AND-OUTBOX.md -->

# 19 · Transactional Outbox、后台任务与投递可靠性

**裁决**：v1 优先使用既有 `notifications_outbox_event` 与单独 Worker；Redis 是缓存和限流辅助，不充当重要任务唯一持久记录；Celery 不是上线前强制依赖。Django `async def`/ASGI **不等于**持久化任务队列。

## 1. 需要异步处理的业务

验证/密码恢复邮件、站内通知、搜索索引同步、内容缓存失效、上传扫描/缩略图（若使用）、异步审计导出和低优先级统计。不得把密码校验、邀请码资格、封禁授权、回复楼层分配延迟到异步流程：这些必须在 HTTP 事务内同步完成。

## 2. 状态机与数据库契约

使用现有表 `notifications_outbox_event` 字段及约束（02 文档定义），现有字典的状态为 `PENDING → PROCESSING → DONE` 或 `FAILED`；对临时失败通过 `next_attempt_at` 和 `attempts` 重新排程，达到重试上限后使用 `FAILED` 表示需要人工处理，不新增未经审查的 `DEAD/CLAIMED/RETRY` 数据库状态。任务领取采用 PostgreSQL `FOR UPDATE SKIP LOCKED`，锁定只用于**短暂领取与租约更新**，不得在持有长事务锁的情况下执行外部 SMTP/HTTP 请求。

- 领域服务与事件 outbox **在同一数据库事务**创建；提交失败不产生事件。
- Worker 按批领取任务，原子记录 `locked_until` / attempts（以字段字典现存列为准）；处理耗时超过租约要续期或审慎重新领取。
- 任务执行后短事务提交完成状态；重试使用指数退避 + jitter + 封顶次数；永久失败进入 FAILED 并触发告警和可审批人工重放。
- 每个消费者定义 idempotency key；例如站内通知 `(event_id,recipient_id,kind)` 的业务唯一性约束必须由实现证明；邮件商不提供端到端 exactly-once，避免重复投递造成越权或重复付费。
- 对同一实体的事件排序必须有明确契约；不假设多个 Worker 按消息创建先后执行。搜索删除/隐藏必须优先保护可见性，搜索查询再由数据库实时执行最终可见性过滤。

## 3. 独立 Worker 运行规则

Worker 作为 Compose 独立服务运行，非 root、健康检查、优雅终止和确定的并发上限；进程崩溃后到期租约可恢复任务。允许根据事件类型分配优先级/队列，但第一版保持一个管理命令和少量并发，避免自造大型调度框架。

任何任务的 payload 只保留实体 ID、事件类型、版本、事件 UUID 与必要元数据；不存密码、OAuth token、邀请码、明文验证码。发送邮件时根据 user_id 和授权读取目标邮箱及模板，令牌生成/一次性使用要单独审查，避免日志泄漏。

## 4. 观测与故障预案

监测：PENDING 数量、最老待处理事件年龄、FAILED 比例、重试频率、投递延迟、死锁、Worker 存活。SMTP 断开时认证状态不得出现不可恢复的半成功；Redis 故障时可不缓存但不能丢失 outbox 事件。

运行手册应提供：暂停 Worker、读取状态、审计安全重放、判断幂等、手动标记不可恢复事件需双人审核、清理过期 DONE 记录的保留期。

## 5. 何时评估 Celery / 独立队列

持续积压超过经负载测试设定的阈值；不同任务明显需要独立调度、优先级、长耗时处理；现有 Worker 代码复杂度高于成熟队列的维护成本。引入时保留数据库 Outbox 作为跨事务可靠性边界，并新增版本化消息消费者，不要求业务服务直接操作消息队列。

**禁止**：只调用 `transaction.on_commit(lambda: celery.delay(...))` 就宣称绝不丢消息；只靠内存队列保存注册后发信；未做幂等就无限自动重试。

**参考**：https://docs.djangoproject.com/en/5.2/topics/db/transactions/ ; https://docs.djangoproject.com/en/5.2/topics/async/ ; https://www.postgresql.org/docs/current/sql-select.html

---


<!-- SOURCE: docs/20-MULTILINGUAL-SEARCH-CONTRACT.md -->

# 20 · 中文/英文混合搜索设计与验收规范

**裁决**：公开搜索能力依赖独立 `SearchProvider` 契约，v1 默认 PostgreSQL 起步，但**只有中文、英文和技术字符串测试全部满足最低目标时才能上线此实现**。不按“帖子超过十万”这样的单一数字决定是否换引擎。

## 1. 搜索范围与授权

内容源：公开可见主题标题、主题正文、节点名和必要的公开用户字段；允许分栏权重（标题 > 节点 > 正文）。审核隐藏、删除、锁定、私有数据均须通过当前数据库最终可见性检查。搜索索引只是一份派生数据，**永不作为隐私授权来源**。

索引更新通过 outbox 事件与定期对账实现；重复事件幂等，删除/隐藏时禁止继续通过旧索引暴露内容，必要时从 DB 查询层再次过滤；提供全量重建命令和故障恢复手册。

## 2. 查询规范

- 输入先 Unicode 规范化与安全过滤，长度上限和每 IP/账号限流；不允许用户任意执行 SQL 或查询 DSL。
- 测试语料必须涵盖中文单词和短语、英文术语、混合拼写、`VPS`/`IPv6`/`Cloudflare`、域名与 URL、版本号 `PHP 8.3`、代码标识符 `AUTH_USER_MODEL`、错字和大小写；中文短词和单个汉字不得默认为正常命中。
- 搜索结果具备稳定分页、明确排序、可解释权重、命中位置安全高亮（高亮 HTML 仍需白名单净化）。
- 遵循 robots 与权限策略，禁止爬虫以搜索侧通道获取不公开内容；搜索请求可能含隐私文字，日志不原样保存搜索词。

## 3. 两级实现路径

**候选 A（首选验证）**：Django + PostgreSQL 原生 FTS + `pg_trgm` 组合、经验证的中文分词/字元方案（如果现有 FTS 对中文效果不足）。记录索引维护成本、延迟和召回情况；不得把 PostgreSQL 英文默认 FTS 等同于完整中文搜索。

**候选 B（条件触发）**：替换/增加自托管 Meilisearch 等专用引擎；通过 SearchProvider 保持查询契约，配置新引擎后跑相同语料评分，保留一键重建与从主库回退能力。新引擎生产数据视为可重建衍生缓存，要求接口鉴权、私网部署、无公网管理端口。

## 4. 上线验证阈值（待真实语料验证，可调但须 ADR）

- 至少 100 组人工标注查询（建议中文 ≥40、英文 ≥30、混合/技术标识符 ≥30），包含正向、负向、同义、权限变化和删除案例。
- TOP10 结果命中相关主题比例与 MRR@10 以经过双方同意的标注集确立门槛；**没有基准集之前不虚构“召回率 95%”之类通过结论**。
- 在声明的测试数据规模和目标并发下记录 p50/p95/p99、CPU、数据库查询计划、慢查询和索引更新延迟，按实际服务器预算定上线目标。
- 对隐藏主题的搜索请求执行强制回归：0 条未授权内容返回，不得因索引滞后漏出正文。

**参考**：https://docs.djangoproject.com/en/5.2/ref/contrib/postgres/search/ ; https://www.postgresql.org/docs/current/textsearch.html

---


<!-- SOURCE: docs/21-OBJECT-STORAGE-AND-UPLOADS.md -->

# 21 · 对象存储、图片上传和数据可迁移规范

**裁决**：生产首选 Cloudflare R2 Standard，对象操作通过自有 `StoragePort` 和 S3 兼容实现完成；开发环境可使用受控本地私有存储；未来可切换 S3/OSS/其他服务。**R2 不能成为原始业务数据的唯一副本或单点供应商锁定。**

## 1. 存储边界

- PostgreSQL `media_asset` 为文件元数据唯一权威：拥有者、状态、MIME、字节数、校验摘要、存储逻辑键、创建/删除状态，具体字段遵循既有 02 文档。
- ByteMoot 业务层只认识 `storage_key`，不能把 R2 bucket URL 或某厂商资源标识作为核心业务主键。
- 存储接口至少包含 `put_stream`, `get_stream`, `delete`, `exists`, `stat`, `copy_if_needed`；返回结构是自有类型且记录校验摘要，包含异常映射、超时和重试语义。
- 按类别区分头像、帖子内图片、附件、临时未发布上传；对象 key 由服务器生成，客户端不能提交任意路径或前缀。
- 未发布临时上传应有 TTL、按账号限额和过期清理，避免无限占空间。

## 2. 上传处理流水线

**申请上传** → 鉴权与限流 → 限制大小/数量 → 上传到隔离/私有区域 → 魔数 MIME 与图像解码检测 → 安全处理/可选恶意扫描 → 原子提交元数据与引用 → 发布可读取对象。

不信任浏览器声称的 MIME、后缀、宽高。推荐首版只开放 JPEG/PNG/WebP（最终白名单在实现前冻结），不直接开放 SVG、HTML、任意可执行文件；头像须剥离 EXIF/敏感元数据。图像解码/缩略图有像素上限以防解压炸弹；安全检查失败默认不发布。

上传与数据库是不同事务域，必须设计补偿清理、未引用对象对账和后台重试，不能宣称 R2 和 PostgreSQL 原子提交。

## 3. 公共/私有权限

公共已审核图片可经 CDN 缓存；私有或未审核内容使用鉴权代理/短时签名访问，避免暴露未授权附件。对象响应设置安全 Content-Type、必要 Content-Disposition、`X-Content-Type-Options: nosniff`，用户上传内容优先经隔离域提供；不得允许 HTML 在主站同源执行。

个人头像替换采用不可变对象键或带版本指纹的 URL，避免缓存旧图引起隐私/展示不一致。用户删除内容需与缓存失效、对象保留和法律/隐私策略同步。

## 4. R2、备份与可退出性

Cloudflare R2 对公网出站流量不计费，但存储、Class A/B 操作仍计费，Infrequent Access 有额外读取成本，默认采用 Standard。设置运营成本告警。

- 定期导出 manifest（逻辑键、物理位置、校验摘要、大小、引用、权限标记），支持迁移到另一个 S3 兼容存储并通过随机抽样/全量 checksum 核查。
- 所有者持有独立的加密异地副本/备份恢复权限，不能仅依赖主 R2 桶的版本化。
- 存储 provider 切换执行“双写或先复制→校验→切换读端→观察→停旧端”的受控方案，关键路径不得直接修改数据库业务 ID。
- 保留签名 URL 密钥轮换、过期行为、错误重试、R2 故障的用户友好降级和成本演练。

**参考**：https://developers.cloudflare.com/r2/pricing/ ; https://developers.cloudflare.com/r2/api/s3/api/ ; https://docs.djangoproject.com/en/5.2/topics/files/

---


<!-- SOURCE: docs/22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md -->

# 22 · 反滥用、账号防护与邀请码威胁模型

**裁决**：邀请码是**新账号准入资格**，不是登录凭据；不把“只允许 GitHub 登录”误认为天然防刷。边缘层、应用层和数据库三层独立防护，关键策略可观测、可审计、可紧急回滚。

## 1. 威胁清单与边界

主要风险：批量注册、邀请码猜测与倒卖、同邮箱 OAuth 自动合并、伪造 email_verified、OAuth state/nonce/回调篡改、撞库和密码重置轰炸、内容灌水、投票操纵、恶意链接、恶意附件、管理员账号劫持、伪造代理来源、会话固定、缓存泄露跨用户数据。

必须坚持 03/16 文档：**邮箱、Google、GitHub 首次建号同一后端门禁；已有合法账号登录无需邀请码；原账号已登录并重认证后主动绑定 OAuth 不消耗邀请码；绝不仅凭邮箱相同自动合并。** 新 OAuth 提供商默认 CLOSED，获安全评审后才开放。

## 2. 限流维度与动态阈值

对 `signup`, `login`, `password_reset`, `send_verification`, `oauth_start`, `oauth_callback`, `invite_verify`, `create_topic`, `create_reply`, `search`, `upload`, `report` 分别设置预算；判定维度组合账户、IP/网段、会话、设备风险、邀请码 digest 的非敏感标识和操作类型。**不要规定“一 IP 每分钟 5 帖”作为跨场景的硬编码定理。**

采用 Redis 原子令牌桶/滑动窗口或经过测试的库。高安全操作的最终 DB 策略和唯一约束不依赖 Redis 存活。Redis 失败采取风险分级：普通匿名浏览可降级；注册、邀请码穷举、密码重置等高风险动作降级为保守限额或暂时不可用，不能因限流失效无限放行。

限流响应：合适 HTTP 429 与 `Retry-After`，明确但不泄密的错误；对 NAT 和共用出口 IP 提供申诉与人工恢复路径；为登录和密码恢复实施适当账号枚举防护。

## 3. 邀请码与注册临界区

- 使用 ≥128 bit CSPRNG 熵，数据库只存版本化 HMAC 摘要；缓存/日志/分析/查询字符串不可泄露明文。
- 邀请预检不占额度；注册最终事务内 `SELECT FOR UPDATE` 锁定注册策略与邀请码记录；邀请码额度、账号、第三方绑定、核销和 outbox 同事务。
- OAuth state 随机且一次性，严格绑定会话和流程；邀请码原文不嵌入 OAuth state。回调直接访问、session 丢失、策略从 OPEN 切到 INVITE_ONLY、重复回调/并发提交都不得产生绕过。
- 管理员关闭新注册 `CLOSED` 不等于禁止既有账号登录；更换第三方 provider 配置前确保既有用户仍有登录手段。
- 建议启用管理员 MFA/TOTP 或 WebAuthn（具体实现需与 allauth 兼容性审查），高风险变更要求近期重认证，敏感角色最小化。

## 4. 账号恢复、会话和绑定

明确三种操作：首次注册、已存在身份登录、已登录后绑定。社交账号只认 `(provider, stable_subject)`；同邮箱出现冲突时先使用原有登录方式证明账户持有权，再执行近期重新认证、唯一性检查和安全通知。

取消绑定前必须确认还有至少一种**实际可用且已验证**的登录方式；不可把尚未验证的邮箱或已停用的 provider 算作替代手段。改密码/解绑/改邮箱/提权需会话管理与审计，并支持撤销异常活跃会话。

## 5. 插件治理

`django-axes` 仅列为候选：选型必须证明与锁定版本的 django-allauth、代理 IP 识别、登录失败的语义、隐私留存和合法用户解锁流程兼容；如不能证明，就使用自有轻量限流策略与 Django 原生认证保护。不能仅靠 Cloudflare 规则替代应用级对象权限。

## 6. 必须通过的攻击面测试

同邀请码 100 并发、邮箱/Google/GitHub 在 INVITE_ONLY/CLOSED 的各种首登、同邮箱不合并、已有用户绑定不耗邀请码、代理头伪造、权限绕过、CSRF、点击劫持、恶意 SVG、重复 POST、Redis 停机、密码恢复枚举、OAuth replay、敏感日志审查。每项必须有失败时不变的数据断言及可复现证据。

**参考**：https://cheatsheetseries.owasp.org/cheatsheets/OAuth2_Cheat_Sheet.html ; https://docs.allauth.org/en/latest/socialaccount/advanced.html ; https://docs.djangoproject.com/en/5.2/topics/security/

---


<!-- SOURCE: docs/23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md -->

# 23 · 2026–2031 长期维护、版本升级与兼容性政策

**原则**：保证产品核心架构**3–5 年不因技术选型失误而推倒重来**，而不是承诺零升级、零迁移或零补丁。禁止把过期版本长期固定为“稳定”。

## 1. 基线与官方支持时间

| 组件 | 2026-10-16 基线 | 官方计划/应对 | 冻结政策 |
|---|---|---|---|
| Python | 3.13 最新维护补丁 | 跟进 Python 维护窗口与 Django/allauth 兼容 | 只锁运行镜像与依赖，按计划换受支持分支 |
| Django | 5.2 LTS / 5.2.18 | 官方延长支持截止 **2028-04**；**2027-04 Django 6.2 LTS** 计划发布、支持至 2030-04；2028 后 Django 转年度版本新策略 | 2027–2028 分阶段完成 LTS 升级；审查 allauth、模板/ORM/Migrations 兼容 |
| PostgreSQL | 18 / 18.6 | 18 主版本支持至 **2030-11-14** | 主版本通常按年不必追新；始终升级当前 18.x 安全/修复补丁；2029–2030 筹划下一大版本 |
| django-allauth | 与 Django 5.2 经联调锁定的具体版 | 无法预承诺未来所有版本 API 兼容 | 一次只跨经测试的小版本；每次执行邀请码全矩阵 |
| HTMX | 首版实际验证的稳定版本 | 维护与安全公告驱动 | 无强依赖新语法，封装片段/响应约定 |
| Redis/Nginx/Gunicorn/基础镜像 | 经安全审计的受支持稳定版 | 与 OS、TLS、Python runtime 一起滚动维护 | 以镜像 digest/锁文件保证可复现，打补丁需重新构建与烟测 |

不要在上线文档中把上述**当前补丁号**称为 2030 年仍需使用的版本。部署前核对发行说明；发生重大安全漏洞时安全优先于常规升级窗口。

## 2. 维护节奏建议

- **每周**：关键告警/备份状况、即将到期证书/域名、严重漏洞快速审查、关键 OAuth 和邮件投递指标。
- **每月**：维护窗口更新补丁和镜像，运行 staging 集成/浏览器回归、漏洞扫描、查看慢查询、索引膨胀、队列状态；必要时上线低风险更新。
- **每季度**：真实数据量级的性能回归、数据库恢复演练、容量/费用预算、依赖和许可证清单、授权权限复核、异常用户访问评审。
- **每半年**：灾难恢复完整演练、对象存储出口迁移演练、设计系统与可访问性审查、运营数据保留策略复核。
- **每年**：重大框架版本升级预研、威胁建模、外部安全评审（条件允许）、数据库主版本寿命和技术债审查。

应在 issue tracker 中自动生成维护任务而不是依赖人工记忆；维护时间可根据实际运行风险调整，但不允许出现无人维护的状态。

## 3. 安全响应和发布优先级（目标，并非已达到）

| 风险 | 分级依据 | 响应目标 | 动作 |
|---|---|---|---|
| S0/Critical | 已知可利用的账户接管、数据泄露、生产中断 | 当日评估、优先隔离与修复 | 允许打破正常发布冻结；关键路径全回归 |
| S1/High | 重要认证/授权漏洞、安全更新公告 | 1 个工作日内分派，尽快提供修复或缓解 | staging 验证后受控发布 |
| S2/Medium | 有前提的弱点与普通功能缺陷 | 纳入当前迭代并说明时限 | 常规发布 |
| S3/Low | 低风险体验问题 | 优先级管理 | 常规发布 |

目标不等于对外 SLA；若无法及时修复，必须提供隔离、禁用风险功能、回滚等减灾措施。

## 4. 数据库迁移长期规则

- 保持 **expand → backfill → switch → contract** 的兼容发布流程；大表加索引尽量避免长时间阻断写入，审查 `CREATE INDEX CONCURRENTLY` 与 Django `atomic=False` 约束。
- 不删除不可恢复的数据列，除非已经完成迁移、备份与观测窗口；业务 URL 和内部主键尽可能永久稳定。
- Django migration 是生产数据库变更的事实日志；每次改动保留意图、关联 issue、正向/降级策略和实测结果。不得改写已在生产执行的迁移历史。
- PostgreSQL 大版本升级必须测试扩展兼容、备份、恢复、排序规则变化和查询计划；保留经验证的逻辑/物理迁移策略。

## 5. 架构重审的明确触发条件

发生以下之一，才允许重审核心选择：合规要求显著变化；Django/PG 失去可接受的长期维护路径；可测量的性能瓶颈无法靠索引、缓存、多副本/分离 PG 解决；业务必须跨区域主动多活；现有安全风险有不可接受的不可修复缺陷；维护成本被客观量化并明显超标。

**不属于触发条件**：其他论坛改用 Go、新 JS 框架流行、某个“百万 QPS”基准、一次偶发峰值或工程师个人语言偏好。

**官方依据**：https://www.djangoproject.com/download/ ; https://www.djangoproject.com/weblog/2026/aug/10/annual-release-cycle/ ; https://www.postgresql.org/support/versioning/ ; https://devguide.python.org/versions/

---


<!-- SOURCE: docs/24-OBSERVABILITY-SLO-AND-RUNBOOKS.md -->

# 24 · 监控、可靠性目标、告警与日常运维手册

## 1. 不虚构的 SLI/SLO

在测试环境建立测量指标，再冻结合理 SLO；上线前不得宣称已经达到任何可用率。候选指标：HTTP 可用率、匿名首页/主题详情 p95、注册成功率、邮件发信队列滞后、OAuth 回调错误率、数据库资源余量、恢复点新鲜度、备份可还原率。真实阈值在性能压测和测试运营周期后基于数据设定。

故障恢复**设计目标**：RPO ≤1h、RTO ≤4h，但上线前必须完成隔离服务器的恢复演练，记录实际时长；目标本身不证明具备此能力。

## 2. 指标与告警最小集

| 领域 | 指标 | 最低要求 |
|---|---|---|
| Web | 5xx、请求 p50/p95/p99、慢 endpoint、Gunicorn worker 重启 | 根据基线异常阈值告警 |
| DB | 连接数、长事务、锁等待、死锁、慢 SQL、复制/备份/WAL 延迟、剩余磁盘 | 保留查询计划与容量趋势 |
| Redis | 内存、淘汰率、不可用、连接数 | 不影响主数据一致性 |
| OAuth/Auth | provider 错误率、登录失败、邀请码拒绝、邮箱验证耗时 | 不记录 secret 或明文邀请码 |
| Jobs | pending/failed/dead、最老事件、重试和 worker 心跳 | 死信必须有可重放流程 |
| Storage | 上传失败、未引用对象、费用、容量、备份校验 | 保留 manifest 与恢复能力 |
| Edge/TLS | WAF 拦截、源站旁路、证书有效期、DNS 改动 | 监控主域/邮件相关域 |

日志最少字段：UTC 时间、环境、服务、request_id / event_id、严重性、粗分类错误码、耗时。避免全文记录请求体、Authorization、Cookie、OAuth code/token、密码、邀请码或用户私人资料；Sentry 等外部观测服务如加入必须做数据出境与访问权限审查。

## 3. 运行手册索引

- `RUN-A01` 站点 5xx 升高：先确认变更/基础设施 → 禁用相关开关或回滚应用 → DB/Redis/边缘分层定位 → 全程记录事件时间线。
- `RUN-A02` 注册/OAuth 故障：安全优先，必要时把注册切为 CLOSED（不影响合法既有登录）→ 验证 email/google/github 状态 → 看无敏感字段的审计数据 → staging 重现。
- `RUN-A03` 邀请码异常：暂停发码/新注册、对账 uses 与 redemption → 按事务日志定位竞态 → 不直接修改数量掩盖原因。
- `RUN-A04` outbox 堵塞：检查 worker 进程、最老消息、失败类型、幂等约束，分批重放，严禁全量无差别重发邮件。
- `RUN-A05` 存储不可用：暂停新上传或降级，已上传对象核对 manifest，不在未知状态下清理元数据。
- `RUN-A06` 数据库空间不足或 WAL 积压：先保护写入与数据；检查归档滞后、存储预算、长事务，禁止不经审查直接清 WAL 文件。
- `RUN-A07` 安全事件：隔离威胁、保全证据、滚动 Secret、撤销会话、审计访问、修复与通知。
- `RUN-A08` 全站恢复：使用经演练的离线备份/密钥恢复，PG 恢复到指定点，恢复对象，运行只读校验与业务烟测，审批后切流。

每份真正可执行运行手册开发时必须列：执行人权限、前置检查、命令（环境限定）、预期输出、失败分支、撤销方式、证据存放。当前是**流程蓝图而非经过实测的命令操作手册**。

## 4. 发布后 24h 观察

每次发布设置观察窗口：错误率/延时/数据库锁、邀请制创建数量、OAuth 登录、邮件发送和缓存命中；异常立即评估是否回滚。日志/指标不能替代人工对关键业务的端到端抽检。

---


<!-- SOURCE: docs/25-RELEASE-QUALITY-AND-SECURITY-GATES.md -->

# 25 · 研发质量门禁、测试金字塔与上线证明

**原则**：所有业务变更必须有可复现验证；不得因为 AI 辅助开发而降低验收标准。文档是需求和测试约束，**不能将未执行的用例标为 PASS**。

## 1. 各类测试的验收对象

- **单元**：邀请策略判定、账号状态转换、节点 URL/slug、Markdown 安全清洗、权限纯函数、查询排序/分页、搜索词规范化、对象键生成。
- **数据库集成**：PostgreSQL **真实库**的事务与行锁、唯一索引、ORM 查询、migrations、索引查询计划、outbox worker、回滚；SQLite 只能用于轻量单测，**不得替代**关键 PG 并发测试。
- **认证集成**：锁定 django-allauth 版本模拟 Google/GitHub OIDC/OAuth；验证所有注册/登录/绑定分叉、state/nonce、邮箱验证、邀请制/关闭模式负向路径。
- **真实联调**：独立 staging 运行 Google/GitHub 授权、真实可控发信与回调；生产凭证不借给测试环境。
- **浏览器端到端**：Playwright 等工具跨桌面/移动端检查交互、键盘、无 JS 降级、HTMX CSRF、会话登出隐私、返回状态和控制台异常。
- **性能与恢复**：PostgreSQL 数据量模拟、索引、p95、竞争楼层与邀请码、多 worker、Redis/SMTP/R2 异常、备份恢复、应用回滚。
- **安全**：静态/依赖/容器扫描、secret 扫描、权限矩阵、用户输入恶意样本、代理绕过、管理员高危操作、隐私导出。

## 2. 分阶段门禁

| 阶段 | 必须通过 | 需要提交的证据 |
|---|---|---|
| PR | 格式化/lint/类型检查（合理范围）、单元及受影响模块集成测试、依赖与 secret 扫描 | CI run + commit + 失败记录 |
| P1 工程 | 空库迁移、模型/字段字典一致性、配置与健康检查 | 真实 migration graph、PG DDL、检查输出 |
| P2 认证 | AUTH-001..024 + AUTH-025..033（详见矩阵）；100 并发邀请码，真实 staging 两种 OAuth | 事务断言、回调/浏览器日志（已脱敏）、第三方账号无凭据截图 |
| P3 社区 | DB/SEC 核心用例、节点/主题/回复/版主权限、可见性、SEO | DB 检查 + UI 截图 + 日志 |
| P4 运维 | 对象存储退出测试、worker 重试、WAL/PITR 恢复、回滚 | 时长、校验摘要、失败演练修复 |
| P5 UI | Chrome/Firefox/WebKit 主流程、320px+ 屏幕、无障碍、HTMX 容错 | 截图/测试脚本/控制台报告 |
| Release | 重大漏洞=0、阻断用例=0、密钥隔离/访问检查、所有者显式生产部署授权 | 已签字的 Release Evidence |

## 3. 新增验收测试（补充原 09 文档）

| ID | 要求 | 严重度 |
|---|---|---|
| AUTH-025 | 新增/升级 allauth，直接请求自动注册端点无法绕过最终事务门禁 | P0 |
| AUTH-026 | 未登录 OAuth 回调但已有受信任邮箱匹配，不创建新 User、不自动合并 | P0 |
| AUTH-027 | 绑定 OAuth 时已登录且近期重认证，无需邀请码；不引发二次建号 | P0 |
| AUTH-028 | 邀请模式变更与 OAuth 回调并发竞争，按最终锁定策略判定 | P0 |
| AUTH-029 | OAuth 会话丢失、重复 state、恶意 next URL，拒绝且无部分记录 | P0 |
| AUTH-030 | Email pending 状态和超时清理不出现幽灵邀请码或多次扣码 | P0 |
| AUTH-031 | Google/GitHub 已绑定身份在 INVITE_ONLY/CLOSED 下仍可合法登录 | P0 |
| AUTH-032 | 关闭 provider 新注册不误封已绑定账号登录；显式登录停用另行审批 | P0 |
| AUTH-033 | allauth 第三方迁移更新后验证唯一性、事务和用户 ID 永久稳定 | P0 |
| UI-011 | HTMX POST 未带 CSRF 被拒绝；有 CSRF 时仍执行对象级授权 | P0 |
| UI-012 | 无 JS 时收藏/分页/回复等关键路径按降级约定工作 | P1 |
| UI-013 | Fragment 无私人缓存串号，HX 错误态不渲染其他用户内容 | P0 |
| SRCH-001 | 中文/英文/中英混合/技术符号基准集评估并记录排名和响应延迟 | P1 |
| SRCH-002 | 隐藏/删除内容不因旧索引可被非授权访问 | P0 |
| JOB-001 | 业务 DB 回滚不产生外部邮件或不一致 outbox | P0 |
| JOB-002 | Worker 失败/租约过期/重复投递时消费者幂等 | P0 |
| JOB-003 | SMTP 不可用时任务可重试且不会重复创建账户 | P1 |
| STORE-001 | MIME 伪装、恶意 SVG、巨型图片和未发布私有对象无法绕过扫描 | P0 |
| STORE-002 | R2/本地存储切换时保留 key、checksum、访问权限及备份出口 | P1 |
| STORE-003 | 数据库成功/对象写入失败与反向故障均可恢复且无永久孤儿 | P1 |
| OPS-011 | 部署仅受信任代理写 Forwarded Headers，直连源站和伪造头无法绕防护 | P0 |
| OPS-012 | 空 VPS 恢复主库 PITR + 附件 + Secrets，测量实际 RPO/RTO | P0 |
| OPS-013 | 演练 Redis 停机，公开读可以降级而高风险限流不能失效放行 | P0 |
| OPS-014 | 依赖更新、镜像 rebuild 后完整执行 auth/DB/UI/备份回归 | P1 |
| PRIV-001 | 账号数据导出与清除流程保护第三方隐私，修订历史和缓存策略一致 | P0 |

## 4. 每次验证记录模板

`test_id | commit_sha | artifact_digest | environment | dependencies_locked | dataset_version | command/steps | expected | observed | PASS/FAIL/BLOCKED | evidence_file | date | reviewer`。

首次创建测试记录时全部标 `NOT_RUN`，禁止生成伪造 PASS。阻断用例不能在没有授权的情况下通过“暂时忽略”跳过；例外必须公开风险、到期日、缓解措施和所有者签字。

## 5. 性能测试不得脱离需求

至少三组可复现数据规模：小型/目标/压力极限。记录主题列表、详情/分页、每主题并发回复、注册、邮件任务、搜索和上传吞吐；服务器、数据量、缓存命中、用户行为配比写在报告里。只有测到真正瓶颈才扩容或考虑新服务。

---


<!-- SOURCE: docs/26-DATA-OWNERSHIP-RETENTION-AND-PORTABILITY.md -->

# 26 · 数据所有权、可迁移性、保留与隐私处理

## 1. 什么叫做真正自主拥有数据

ByteMoot 拥有和控制自有源码、PostgreSQL 数据库、上传文件、域名和品牌资产；第三方 OAuth 只作为**可撤销的外部身份认证来源**，不得将 OAuth 身份当作唯一用户主键。自有 `accounts_user.id` 永久稳定，允许同一用户绑定多个第三方身份。所有服务商的凭证和外部资源 ID 均应局限在集成层。

## 2. 可迁移出口（必须在 v1 制定，开发后验证）

| 数据类别 | 必备出口 | 一致性验证 |
|---|---|---|
| 站点自有关系数据 | `pg_dump` / 版本化逻辑 schema + 关系导出 | 用户/节点/主题/回复/邀请码核销等行数与外键校验 |
| 用户隐私数据 | 认证后个人数据导出，结构化格式 | 不能包含其他用户隐私、管理员审计细节或 OAuth 密钥 |
| 头像/附件 | storage manifest + 对象文件 + checksum | 随机抽样和全量 hash；校验访问权限 |
| 主题链接 | `/t/{id}` 稳定 ID 与节点 slug 映射 | 迁移后 URL 未失效 |
| 搜索/缓存/队列 | 可重建的派生数据及 outbox 状态 | 允许索引重建；邮件重放须幂等 |
| 基础设施 | Compose、密钥注入清单、版本锁、恢复 runbook | 在独立新服务器能恢复服务 |

通过真实故障演练验证退出：假设 R2、Cloudflare、邮件服务商或源 VPS 不能使用，按文档更换替代服务并恢复主要功能。避免双重锁定——不要把所有备份只放在同一 Cloudflare 账户。

## 3. 数据保留与清除原则

- 公共内容不等于永远保留：公开删除、版主管理隐藏、个人数据清除、法律留存、备份轮替分别建规则。禁止以“软删除”代替合法清除义务。
- 对审计日志、登录失败、代理日志、审核凭证、邮箱和邀请码元数据设不同保留期限，按最小必要保存；建议期限是待法律审查的运营初始值，不是法定答案。
- 删除/匿名化用户时须检查作者、回复引用、头像附件、topic/reply revisions、搜索索引、通知、备份与审计的关联影响；明确哪些数据按合规要求留存以及如何限制访问。
- 导出和删除请求必须重新认证、记录请求和完成时间、允许用户查看状态；管理员批量导出需额外授权、审批与审计。
- 供应商与跨境数据传输依据实际经营地法规和数据类型做合规评审，不提前宣称 GDPR/PDPA 或其他法律已合规。

## 4. 恢复一致性

关系数据库 PITR 与对象存储不是一个事务：备份恢复后进行对账（数据库引用缺对象、存储存在孤儿对象、对象状态与可见性矛盾）。恢复期间默认阻止新上传与新注册，待一致性确认及审计后放行。

## 5. 资产与许可证

维护 `THIRD_PARTY_LICENSES`、SBOM、图片/字体来源、业务源码版权归属、商标与 logo 的资产清单；严禁把未经许可的 V2EX、NodeSeek 前端资产或字体文件打包分发。记录软件依赖许可证和告知义务，采用可自托管与可替换方案。

---


<!-- SOURCE: docs/27-CHANGE-CONTROL-AND-ADR-REVIEW.md -->

# 27 · 定稿后的变更控制与技术选型重审制度

## 1. 本规范的“冻结”含义

本文件为 2026-10-16 **设计基线冻结**，而不是承诺所有数据库字段、功能和依赖 5 年不得修改。

| 层次 | 分类 | 修改所需动作 |
|---|---|---|
| S0 强安全不变量 | 不得越过 | 安全评审、负向测试；不能以产品体验为由取消 |
| S1 长期架构 | Django 模块化单体、PG、自有业务数据、SSR、账户稳定 ID、外部服务可替换 | ADR + 成本/收益证据 + 兼容迁移预案 + 回滚 + 用户/所有者批准 |
| S2 组件实现 | HTMX 按需、Worker、对象存储适配器、Redis 配置、具体版本补丁 | 依赖审查 + CI + staging + 变更记录；安全补丁正常推进 |
| S3 产品呈现 | 字号、间距、页布局、内容分类/运营配置 | UI review + 回归；不触动身份、权限和数据契约 |

## 2. 修改或新增模块的提案模板

`Proposal ID; 背景与问题; 可测量目标; 现状证据; 候选解法; 复用现有结构可能性; 数据/权限影响; 新依赖/许可证; 兼容性及迁移; 性能/成本; 预期测试; 回滚/备份; 用户影响; 决策人/日期; 实施后复核。`

新增模块必须指出独立实体与责任边界、与现有模块的事件/查询/命令接口、数据库关系和授权入口。禁止把独立模块变成微服务的默认下一步，或用 `common` 存放无法归属的业务规则。

## 3. 新功能开发必须遵守

- 先审查现有模型、服务 API 和 ADR，最小必要变更，不静默覆盖业务规则。
- Django 模型变更先写迁移和回滚/降级计划；跨模块数据操作经归属模块服务；新增业务服务必须有授权与幂等性讨论。
- 涉及邮箱/Google/GitHub/邀请码的任何变更必须重复执行完整 AUTH-P0 矩阵，包含并发与 allauth 内部升级路径。
- 禁止在生产服务器直接修改源码或运行未经审查的 SQL；调试数据不得混入生产。
- 已发布 URL 与用户 ID 不得因优化随意变更；必要时提供 301/308 映射与历史链接测试。

## 4. 定期技术债审查与拒绝清单

季度评估：慢 SQL、页面性能、Python/Django/PG 生命周期、日志量/费用、备份恢复、邮件和存储供应商故障、依赖已知漏洞、读写连接压力。所有扩容/重构请求优先给出“仅索引和缓存优化”“单机资源扩充”“Web 多副本”“数据库独立部署”四种替代方案的费用比较。

未经明确证据**拒绝**：改写成 Go/Node、新建微服务网关、强制 SPA、加 Redis Streams/Kafka + Celery + Elasticsearch 全家桶、仅因技术潮流更换数据库。

## 5. 真正的完成定义

定稿文档：链接齐全、版本一致、字段与原有数据字典一致、测试矩阵覆盖明确、不宣称已有运行结果。

实际代码：真实 Django 模型和迁移、allauth 回调、邮件、Docker、备份/恢复、浏览器交互均有实施与测试证据。

正式上线：关键阻断项无遗漏、备份恢复验证、用户明确授权部署生产。

---


<!-- SOURCE: docs/28-FINAL-REVIEW-AND-GAP-REGISTER.md -->

# 28 · v1.0.1 FINAL 审查结论、风险登记与实施前检查表

## 1. 本次定稿的基本裁决

1. **保持不变**：Django / Python、PostgreSQL、模块化单体、SSR、稳定账户 ID、24 张业务表/204 字段、三态注册政策、邮箱+Google/GitHub 三入口及统一邀请码门禁、同邮箱不自动合并、业务事务 outbox、WSGI/Gunicorn、Docker Compose。
2. **明确增强**：按需 HTMX（而非强制所有 UI）、自主 StoragePort 优先对接 R2、中文搜索可测试指标、Redis 故障时敏感操作保守降级、稳定的事故处理与 3–5 年滚动维护方案。
3. **明确不引入**：默认 Alpine.js、默认 Celery/Kafka、默认 Elasticsearch、默认 ASGI/Uvicorn、默认微服务、默认 K8s。
4. **严格区分**：规范冻结 ≠ Django 代码实现 ≠ 测试通过 ≠ 可以生产部署。

## 2. 关键设计风险台账

| 风险 | 可能后果 | 缓解措施 | 阻断证据 |
|---|---|---|---|
| allauth 内部路径绕过注册门禁 | 邀请制失效 | 统一注册编排、适配器拦截 + 最终原子事务，锁定版本 | AUTH-004/006/012/024/025/028 |
| OAuth 通过邮箱错误自动关联 | 账号劫持 | `(provider, subject)` 识别、禁止自动合并、重认证绑定 | AUTH-017/026/027 |
| 并发注册超卖邀请码 | 数据不一致 | PG 行锁/约束/幂等 | AUTH-013/015/030 |
| 在 WSGI 下误把 async 当队列 | 丢任务/重复通知 | Outbox+Worker 持久化 | JOB-001/002/003 |
| 公众上传绕过内容校验 | XSS/恶意文件 | 私有隔离、解码验证、白名单 | STORE-001 |
| 中文搜索召回差或漏隐私 | 搜索不可用/内容泄漏 | 语料测试、数据库最终授权 | SRCH-001/002 |
| Cloudflare 源站直连旁路 | 绕过 WAF 与限流 | 可信源站连接/防火墙/头清洗 | OPS-011 |
| 只备份 DB 丢对象 | 附件丢失 | 同步 manifest、独立备份和恢复对账 | STORE-002/OPS-012 |
| 依赖过期 | 安全与维护风险 | 维护日历、季度演练、升级 ADR | OPS-014 |
| UI 过度复杂 | 偏离品牌、可维护性下降 | V2EX 优先，设计 token、渐进增强 | UI-012/013 |

## 3. 开发前还须验证的真正未知项

以下不能靠写更多文档“宣布解决”：django-allauth 锁定版本下 social auto-signup 的最终 DB 写入覆盖程度；Python 3.13 + Django 5.2 + 所有包真实兼容；PG18 索引与大数据量搜索质量；R2 接入错误路径；SMTP 验证邮件发到主要邮箱服务的交付；对象存储故障下媒体一致性；目标 VPS 在真实流量模型下的 p95；备份恢复的实际时长。

这几项全部有明确的测试/阶段对应关系。不能将“纸上设计”当作实现已经完成，也不能用静态检验代替服务端真实功能测试。

## 4. 第一阶段最小开发入口（不再拖延技术争论）

- P1：建立完整仓库与 Python 锁文件、Docker 开发环境、PG 真实 migration、`accounts.User` 第一个迁移、CI 和最小站点。
- P2：邮箱登录、Google/GitHub OAuth、统一邀请门禁（先负向安全用例，再打通正向路径）；独立 staging 真实回调。
- P3：节点、主题、回复、楼层、审核、通知、媒体、检索接口、主题 SSR/HTMX。
- P4：对象存储、邮件可靠投递、Outbox Worker、备份/PITR、可观测、测试与安全审查。
- P5：品牌化完整 UI、桌面/移动端浏览器、性能与恢复验收。
- P6：所有者授权后才发布生产。

## 5. 版本含义与验收状态

本包名称：**ByteMoot 技术规范与开发实施蓝图 v1.0.1 FINAL（2026-10-16）**；v1.0.1 表示设计基线编号，FINAL 表示该阶段定稿，不表示功能已交付。所有新增测试用例初始状态 `NOT_RUN`。

先保持 24 张表和字段字典不变；编码时若发现真实框架结构或性能必须调整，按 27 文档 ADR 流程变更，并同步迁移文件、字段字典、自动化测试与变更记录。

---