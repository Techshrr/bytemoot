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
| ADR-022 | 新增 `nodes_node_slug_alias` 保存历史节点 slug 并做权限安全 301 重定向 | Accepted | 节点 URL 规则变更或清理历史别名策略 |
| ADR-023 | 新增 `accounts_user.session_revision` UUID 列支持主动会话吊销（封禁/解绑/全设备登出） | Accepted | 会话架构迁移至服务端集中存储时 |
| ADR-024 | 新增 `idx_topics_public_feed` 部分索引加速首页公开话题流（`status='PUBLISHED'`） | Accepted | 首页排序逻辑变更或 PostgreSQL 索引维护成本过高 |

细节见 [18](18-SSR-HTMX-AND-DESIGN-SYSTEM.md)–[28](28-FINAL-REVIEW-AND-GAP-REGISTER.md)。

## ADR-022：节点历史 slug（`nodes_node_slug_alias`）

为落实 08 文档的旧节点链接跳转要求，新增由 nodes 模块管理的
`nodes_node_slug_alias`。历史 slug 以主键保留，关联稳定的节点 ID。旧链接在每次
请求时查找当前公开节点，直接 301 到当前 slug。隐藏节点或分组使旧链接返回 404。
历史 slug 保留给原节点，配置命令拒绝再次分配。

这是冻结版数据字典的增补。新表有两个非空字段，`slug VARCHAR(48)` 是主键并沿用
节点 slug 格式约束，`node_id BIGINT` 是指向 `nodes_node.id` 的外键并建有索引。

节点创建与改名均经 `configure_node`，在事务中序列化 slug 分配。改名、别名和
变更审计一起提交。迁移只创建新表和外键，无旧行回填。升级应先应用迁移再启动
新应用。应用回滚时保留该表及其数据，并暂停旧版的节点配置操作。反向迁移会
丢失旧链接记录，应先备份并审阅。

## ADR-023：账号停用与会话版本（`accounts_user.session_revision`）

账号停用、恢复、第三方身份解绑与用户主动全设备登出均在事务内修改 `session_revision` 并写入审计。新增可空 UUID 字段
`accounts_user.session_revision`，用于让旧会话校验值失效。迁移无默认值及回填，
现有账号在状态变更前继续使用原会话校验。
回退到忽略该字段的版本前，应按运维审批使旧会话失效，否则已恢复账号的旧会话
可能重新生效。

## ADR-024：公开主题流部分索引（`idx_topics_public_feed`）

为保证 10 万级主题规模下首页与公开列表查询维持稳定低延迟，在 `discussions_topic` 上通过
`AddIndexConcurrently`（`apps/discussions/migrations/0004_public_feed_index.py`）新增条件部分索引
`idx_topics_public_feed(-is_pinned, -last_activity_at, -id) WHERE status = 'PUBLISHED'`。
该迁移无锁表阻塞，反向迁移直接删除索引不影响业务数据。

## ADR-025：主题分类与状态流转字段（`discussions_topic.kind` / `resolution_status`）

为支撑高密度极客与交易社区对帖子类型的即时筛选与生命周期管理，在 `discussions_topic` 新增两个非空列：
- `kind VARCHAR(16) NOT NULL DEFAULT 'DISCUSSION'`：枚举覆盖 `DISCUSSION` / `BENCHMARK` / `ROUTE` / `GUIDE` / `HELP` / `TRADE_SELL` / `TRADE_BUY` / `TRADE_GROUP`，并设数据库 `CHECK(kind IN (...))` 约束。
- `resolution_status VARCHAR(16) NOT NULL DEFAULT 'OPEN'`：枚举覆盖 `OPEN` / `IN_PROGRESS` / `COMPLETED` / `SOLVED`，并设数据库 `CHECK(resolution_status IN (...))` 约束。

`apps/discussions/migrations/0006_topic_kind_and_resolution.py` 使用 Django `db_default` 在 PostgreSQL 18 上实现无重写表的瞬间加列；`0007_topic_kind_index.py` 使用 `AddIndexConcurrently` 创建条件部分索引 `idx_topics_kind_feed(kind, -is_pinned, -last_activity_at, -id) WHERE status = 'PUBLISHED'`，确保按类型筛选与排序不发生全表扫或锁表阻塞。仅主题作者或当前节点有权限的版主可通过 `update_topic_resolution` 在事务行锁内推进状态（已锁定或非 `PUBLISHED` 主题禁止修改）。反向迁移先删除部分索引、再移除两列及约束，不影响其余主题与回复数据。

---

## ADR-026：社区成长体系、每日随机签到、鸡腿账本与等级权益（2026-12-06）

- **状态**：已批准。
- **背景**：纯讨论列表缺少日常活跃激励、等级成长感与高信誉成员贡献回馈机制。原 `docs/01` §1.2 与 `docs/11` 将积分商城与排行榜列为后续以独立 ADR 审批的功能。
- **决策**：
  1. **独立有界模块 `apps.economy`**：全部持久化状态保存于 PostgreSQL 主库三张表：
     - `economy_wallet`：用户鸡腿余额（`drumsticks >= 0`）、累计成长经验（`experience >= 0`）、自动计算的等级 `level (0..6)`、连续签到天数 `checkin_streak`、累计签到次数 `total_checkins` 与 `last_checkin_date`。
     - `economy_ledger`：不可变收支流水账本（`CHECKIN`、`CHECKIN_STREAK_BONUS`、`TOPIC_REWARD`、`REPLY_REWARD`、`FREE_FEED_RECEIVED`、`INVITE_REDEEM`、`ADMIN_ADJUST`），通过唯一 `idempotency_key` 严格防止并发双领。
     - `economy_free_feed`：每日免费投喂记录（不扣减投喂者自有余额，额度按用户等级每日刷新），强制 `UNIQUE(giver_id, target_kind, target_id)` 与 `CHECK(giver_id <> recipient_id)` 防刷。
  2. **核心规则与权益**：
     - **每日签到**：使用密码学随机 `3–10` 鸡腿与等量经验；连续每满 7 天额外奖励 `+5` 鸡腿与 `+5` 经验；事务内 `select_for_update()` 行锁保护，100 并发同一用户仅允许成功一次。
     - **日常创作激励**：每日最多奖励 2 篇公开主题（每次 `+5` 🍗/`+5` 经验）与 5 条有效回复（每次 `+2` 🍗/`+2` 经验；回复自己的主题不奖励）。
     - **等级体系 `Lv.0 ~ Lv.6`**：按累计 `experience` 自动计算（0/50/150/400/1000/2500/6000），消费鸡腿不会降低等级；高等级解锁每日更多免费投喂额度（1..8 次/日）、发帖设置查看权限等级（`Lv.1+` 可设登录/回复可见；`Lv.N` 最高可设为 `Lv.N` 可见）及 `Lv.3+` 兑换邀请码（消耗 150 🍗，在 `INVITE_ONLY` 模式下每 30 天最多兑换 2 枚单次邀请码，仍经由统一 `Invitation` 与 `ChangeLog` 审计写入）。
  3. **Redis 边界**：签到、发帖奖励、免费投喂与邀请码兑换真值全部落 PostgreSQL 事务，Redis 仅用于 HTTP 防刷限流。

---

## ADR-027：主题服务端阅读权限控制（2026-12-06）

- **状态**：已批准。
- **背景**：社区教程、资源或交易讨论贴往往需要针对访客、未回复用户或低等级成员设置合理的阅读门槛。
- **决策**：
  1. 在 `discussions_topic` 增加两列（使用 `db_default` 零锁表加列）：`read_permission`（`PUBLIC`、`LOGIN`、`REPLY`、`LEVEL`，默认 `PUBLIC`）与 `min_read_level`（`0..6`，默认 `0`），数据库 `CHECK` 约束保证仅当 `read_permission = 'LEVEL'` 时 `min_read_level BETWEEN 1 AND 6`，其余模式必须为 `0`。
  2. 全链路服务端对象级授权（`can_view_topic_content`）：作者本人、超级管理员与所属节点版主始终可看；普通访客/成员必须严格满足模式条件（`LOGIN` 需已激活登录，`REPLY` 需已在该主题下发表至少一条 `PUBLISHED` 回复，`LEVEL` 需满足 `wallet.level >= min_read_level`）。
  3. **防侧信道与信息泄露**：受限制主题在未满足条件时，服务端不渲染主题正文、不放行附件下载（返回 `404`）、不暴露修订历史、不生成首页列表摘要与 `<meta name="description">`，且公开搜索对其仅匹配标题而不检索 `body_md`。

---

## ADR-028：已激活账号邮箱动态验证码免密登录（2026-12-06）

- **状态**：已批准。
- **背景**：完善交易型极客社区账户邮件体系，允许已注册且激活的成员使用 6 位一次性邮箱动态验证码快速登录，同时避免依赖不可信外部服务。
- **决策**：
  1. 新增 `accounts_login_code` 表存储 `salted_hmac` 哈希后的 6 位 CSPRNG 验证码（10 分钟有效、最多 5 次尝试、单次消费后立即作废）。
  2. **S0 注册策略绝对边界**：仅对库中已存在且 `status = 'ACTIVE' AND is_active = TRUE` 的用户发送与校验登录码；未注册邮箱返回统一中性提示（防枚举）且**绝不创建任何用户记录**。
  3. 验证码投递复用 PostgreSQL 事务性 Outbox（`account.login_code_requested.v1`，payload 采用短时签名封装并在 `mail-worker` 经统一 `MailService` 发出）。

---

## ADR-029：评论区幸运抽奖与完整开奖发奖管理体系（2026-12-07）

- **状态**：已批准。
- **背景**：极客与 VPS 交易社区高频举办评测赠送、算力/域名/周边抽奖活动；此前系统仅有静态讨论流，缺少抽奖规则配置、评论区参与识别、公平可验证开奖、弃权顺延补抽及开奖管理后台完整闭环。
- **决策**：
  1. **新增有界模块 `apps.lotteries`**：
     - `lotteries_lottery`：一对一绑定 `discussions_topic`，支持「评论即参与（`COMMENT`）」或「含指定口令参与（`KEYWORD`）」、最低等级门槛（`Lv.0–Lv.6`）、按用户去重（`deduplicate_user`）、排除楼主（`exclude_host`）、中奖名额（`1..50`）、预定自动开奖时间（`draw_at`）以及公开随机种子公示（`draw_seed`）。
     - `lotteries_winner`：记录中奖用户、中奖楼层与 `Reply` 外键、名次 `rank`、发奖状态（`PENDING` / `FULFILLED` / `FORFEITED`）及发奖备注，通过 `UNIQUE(lottery_id, user_id)` 防止同一活动重复中奖。
  2. **并发与公平性**：开奖在 `@transaction.atomic` + `select_for_update()` 行锁内完成，生成 256-bit CSPRNG 种子打乱按楼层排序的唯一有效池，立即向中奖者生成站内通知（`lottery.won`）并写入 `siteconfig_change_log` 审计。
  3. **全周期管理闭环**：提供 `/lotteries/` 抽奖大厅与 `/lotteries/<id>/manage/` 管理台（支持发起人/版主/超管提前一键开奖、到期由 `notification-worker` 自动开奖、标记已发奖、弃权顺延补抽与合规取消）。

---

## ADR-030：零外链 SVG 矢量卡通头像与社区目录配置（2026-12-07）

- **状态**：已批准。
- **背景**：纯首字母色块头像辨识度不足，而引入第三方头像 CDN 会违背严格 CSP（`default-src 'self'`）与零外部隐私泄漏原则；此外社区三栏架构需要持久化的友站链接、合作商家与推广条目配置。
- **决策**：
  1. **服务端矢量卡通头像**：在 `accounts_profile` 新增 `avatar_seed`（`db_default=0`），通过 `/avatars/generated/<user_id>.svg` 纯 Python 生成无脚本 SVG 卡通极客头像（多色背景、肤色、发型/帽饰、表情、眼镜与服饰组合），并在个人设置页提供「随机换一套卡通头像」与自定义 PNG 上传双路径。
  2. **社区目录配置表**：在 `apps.siteconfig` 新增 `siteconfig_directory_item`，统一管理友站链接（`FRIEND_LINK`）、合作商家（`PARTNER`）与推广展示（`PROMO`），经 `/partners/`、`/links/`、五栏页脚与超管 `/manage/directory/` 安全维护。

---

## ADR-031：站内公告条与版本记忆公告弹窗（2026-12-07）

- **状态**：已批准。
- **背景**：社区在活动期、版本升级或维护期间需要向来访成员及时传递说明，既不能每次刷新页面强行弹窗扰民，也不能缺少首次必达提醒。
- **决策**：
  1. 在 `apps.siteconfig` 新增 `siteconfig_announcement`，支持 Markdown 正文、级别分类（`INFO` / `EVENT` / `WARNING`）、顶部公告条开关（`show_banner`）、首次自动弹窗开关（`show_modal`）与递增版本号 `version`。
  2. 前端以原生 `<dialog>` 渲染公告弹窗并使用 `localStorage` 记录已读键 `id:version`；管理员未发布新版本前不重复弹窗，同时用户可随时点击首页顶部公告条再次打开查看。
  3. 仅超管可通过 `/manage/announcements/` 创建、启停或刷新公告版本，所有操作记录进 `siteconfig_change_log`。

---

## ADR-032：Cloudflare Turnstile 人机校验与按路由最小 CSP 放宽（2026-12-07）

- **状态**：已批准。
- **背景**：登录、邮箱动态验证码发送、账号注册、找回密码及低等级交易帖发布属于高频抗自动化滥用入口，同时系统必须延续零外部脚本泄漏与严格 `Content-Security-Policy` 基线。
- **决策**：
  1. **环境开关与配置隔离**：通过 `TURNSTILE_SITE_KEY`、`TURNSTILE_SECRET_KEY`（支持 `*_FILE`）、`TURNSTILE_HOSTNAMES` 控制是否启用；未配置时不向前端注入外链脚本并维持严格 `default-src 'self'` CSP，生产开启后严禁在允许主机清单包含 `localhost`/`127.0.0.1`。
  2. **按路由最小 CSP 放宽**：仅当 Turnstile 启用且命中受保护视图（`login`、`login-code`、`signup`、`recover-account`、`resend-verification`、`new-topic`）时，仅放宽 `script-src`、`frame-src` 与 `connect-src` 到 `https://challenges.cloudflare.com`，严禁 `'unsafe-inline'`；前端通过外置 `static/web/turnstile.js` 显式渲染并在失败/重发时重置一次性 Token。
  3. **Canonical 服务端 Siteverify 与 S0 事务锁红线**：`apps/accounts/turnstile.py` 强制校验响应 `success === True`、`action` 一致且 `hostname` 命中允许清单，任何超时、非 2xx 或解析异常均 fail-closed 拒绝；所有 `siteverify` 外部 HTTP 校验**必须在进入 `RegistrationService` 或邀请码行锁事务之前完成**，禁止持锁等待外部网络。
  4. **等级分层交易校验**：认证入口全量防护；主题发布页仅针对未达 Lv.2（`Lv.0–Lv.1`）且非超管成员发布交易帖时附加 Turnstile 校验。

---

## ADR-033：等级分层交易门禁与站内担保交易体系（`apps.escrow`）（2026-12-07）

- **状态**：已批准。
- **背景**：VPS/闲置资源与拼车交易具有较高信任门槛，仅靠免责文字提示无法防范零成本小号欺诈，且缺少结构化交易要素、托管流程追踪、费率标准与违约惩罚闭环。
- **决策**：
  1. **新增有界领域模块 `apps.escrow`（三张持久化表）**：
     - `escrow_trade_listing`：1:1 关联 `discussions_topic`，存储结构化交易模式（`DIRECT` / `MANDATORY_ESCROW` / `OPTIONAL_ESCROW`）、标价分与币种、交付方式（带原邮/Push/改密过户/拼车位/其他）与强制担保依据。
     - `escrow_order`：担保托管工单，覆盖完整状态机（`PENDING_ACCEPT` → `AWAITING_DEPOSIT` → `FUNDED` → `DELIVERED` → `COMPLETED` / `DISPUTED` → `REFUNDED` / `CANCELLED`）、`version` 乐观锁、验机倒计时、费率拆分、以及违约方 `violator_id` 标记。
     - `escrow_event`：不可变全流程状态变迁与审核日志，同步驱动站内通知及 `OutboxEvent`（`escrow.status_changed.v1`）。
  2. **等级分层发布门禁（服务端唯一裁判）**：
     - **Lv.0（见习）**：禁止发布 `TRADE_SELL` 与 `TRADE_GROUP`，允许发布受担保求购（`TRADE_BUY` + `MANDATORY_ESCROW`）。
     - **Lv.1–Lv.2（萌新/正式）**或近 90 天存在仲裁违约记录成员：允许发布全部分类交易帖，但服务端强制锁定为 `MANDATORY_ESCROW`（活跃进行中交易帖上限 2 篇）。
     - **Lv.3+（活跃及以上）**且无近 90 天违约记录：允许自选直接交易（`DIRECT`）或站内担保（`OPTIONAL_ESCROW` / `MANDATORY_ESCROW`），单笔 ≥ ¥500 强烈提示优先走担保。
  3. **四档阶梯费率与经济体系联动**：
     - 按交易金额分级（¥1–199.99 固定 ¥5；¥200–1,999.99 按 2.5% 范围 ¥6–¥50；¥2,000–9,999.99 按 2.0% 范围 ¥50–¥180；≥ ¥10,000 按 1.5% 封顶 ¥300）。
     - 会员折扣：Lv.3–4 享 9 折、Lv.5–6 享 8 折；在 `economy_ledger.kind` 新增 `ESCROW_FEE_DISCOUNT`，允许消耗 50 鸡腿抵扣 ¥5 手续费（仅扣鸡腿不扣经验；`FUNDED` 前取消订单原路幂等退还）。

---

## ADR-034：分层运行配置、受控超级后台 (`apps.console`) 与版本化担保规则（2026-12-07）

- **状态**：已批准。
- **背景**：生产社区运营需要一个完备、统一且具有独立交互秩序的超级管理后台，覆盖全站品牌与 SEO、Turnstile、第三方 OAuth、SMTP 发信、用户与权限、节点与内容治理、社区经济、担保仲裁、媒体与审计等核心域，同时严守 `ADR-012`（数据库不存密钥）、`ADR-032`（Turnstile 与严格 CSP）与 S0 注册门禁。
- **决策**：
  1. **自研独立超级管理后台 `apps/console`（Django 原生架构）**：
     - 挂载于 `/console/*`，采用独立设计体系（左侧分组导航、顶部状态与重认证计时、高密度筛选表格、统一反馈态与二次确认弹窗），零引入 React/Vue/django-unfold 等额外重型框架。
     - 所有后台视图强制服务端超级管理员权限校验与严格安全头（无 `'unsafe-inline'` CSP、`private, no-store`、`noindex, nofollow`、`Referrer-Policy: no-referrer`）；高危配置变更与敏感动作须通过 `/console/reauth/` 近期密码重认证、密码校验、Redis 限流、CSRF 防护、二次确认及 `ChangeLog` 脱敏审计，且严禁停用或撤销最后一个有效超级管理员。
     - 保留既有 `/manage/*` 路径并同步施加相同权限与安全基线，同时修复 `MaintenanceMiddleware` 以便超级管理员在维护模式下仍能登录并操作 `/console/*`。
  2. **分层配置与优先级仲裁（严守 `ADR-012`）**：
     - 严格遵循 `部署层显式强制配置及 SecretProvider > PostgreSQL 持久化非敏感配置 > 代码默认值` 三层模型。
     - 核心安全密钥（`DJANGO_SECRET_KEY`、`DB_PASSWORD`、`REDIS_PASSWORD`、`INVITATION_*_KEY`）与敏感集成凭证（Turnstile Secret、OAuth Client Secret、SMTP Password、R2 Access/Secret Key）禁止入库、禁止回显、禁止写入审计或日志；后台仅通过只读 `SecretProvider` 展示就绪状态、来源（`ENV`/`FILE`/`UNSET`）、文件时间戳与受控诊断结果。
     - 新增 `siteconfig_integration_config` 持久化非敏感运行配置，PostgreSQL 为事实来源、Redis 仅作短期快照缓存，事务提交即失效缓存以保证 Web 多 Worker 与独立邮件 Worker 一致；配置读取故障区分 `UNCONFIGURED` / `DISABLED` / `MISCONFIGURED` / `READY` / `UNAVAILABLE`，故障时不得静默降级关闭已启用的安全防线；配置回滚基于 `ChangeLog` 历史快照并强制重跑全量权限与合法性校验。
  3. **SSRF  hardened 受控诊断与版本化担保规则**：
     - SMTP 测试发信、OAuth 校验、Turnstile 连通性与 R2/存储检测均执行目标端口白名单、DNS 全解析 IP 检查（阻断回环/私网/链路本地 `169.254.169.254`/保留地址与 DNS Rebinding）、TLS 校验、`<= 5s` 超时与频率限制。
     - 新增版本化担保策略表 `escrow_policy_version`，费率、折扣、活跃单上限与默认验机期变更生成新版本；已成立担保单绑定其创建时适用规则，不受后续调价或费率变动追溯篡改。
  4. **审计留存与不可篡改边界**：
     - `siteconfig_change_log` 与 `escrow_event` 在应用层仅允许追加写入（无删除与修改视图/服务）；所有写操作及失败/越权敏感操作分别落入 `ChangeLog`（脱敏）与 `SecurityEvent`（90 天定期清理）。




