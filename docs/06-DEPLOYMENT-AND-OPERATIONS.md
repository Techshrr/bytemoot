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
