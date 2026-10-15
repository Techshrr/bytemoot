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
