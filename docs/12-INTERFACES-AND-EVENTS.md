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
