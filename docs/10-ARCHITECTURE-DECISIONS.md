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
