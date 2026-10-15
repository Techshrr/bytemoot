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
