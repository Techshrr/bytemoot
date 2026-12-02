# ByteMoot · 技术规范与开发实施蓝图（v1.0.1 FINAL）

> 官方仓库：https://github.com/Techshrr/bytemoot

**当前实施与审计修复状态（RC.4 准备阶段）：** 已完成核心模块化单体系统、ADR-009 公开路由（`/nodes`、`/go/<slug>`、`/t/<id>`、`/u/<id>`）、多维连接池限流与可信代理链校验、`BMENC1` 分块流式 `AES-256-GCM`（AEAD）认证加密备份、生产持续 WAL 归档与定时加密异地备份编排（`compose.pitr.yaml`、`deploy/wal-archiver-daemon.py`、`deploy/scheduled-backup.sh`、`deploy/monitoring/backup.rules.yaml`）、受门禁保护的 GHCR 不可变镜像发行流以及入库的三引擎 Playwright E2E 回归套件。在 `v1.0.0-rc.3` 独立工程审计（`NO-GO`）后，已批准的阻断项与上线前修复项正在 `fix/rc4-audit-remediation` 分支完成修复与 CI 回归；实机/第三方联调类用例在重新实测前于 [quality/TEST-REGISTER.csv](quality/TEST-REGISTER.csv) 中如实标注为 `BLOCKED`/`NOT_RUN`，**绝不将旧版本通过结论自动结转，P6 正式生产部署仍须待独立复审、实机复测与所有者明确授权。**

> **设计基线定稿：2026-10-16。** 下文保留 v1.0.1 FINAL 设计基线与文档索引，并同步 ADR-022/023/024 后的最新数据结构统计（25 张表 / 207 个逻辑字段）。

## 0. 定稿决策速览

| 领域 | 正式设计基线 |
|---|---|
| 核心 | Python 3.13 / Django 5.2 LTS（撰写时补丁 5.2.18）；Modular Monolith |
| 数据 | PostgreSQL 18（撰写时 18.6），24 张自有业务表、204 个逻辑字段 |
| 身份 | 自有 User；django-allauth 集成邮箱密码、Google OIDC 和 GitHub OAuth |
| 注册 | OPEN / INVITE_ONLY / CLOSED；**所有新账户包括社交自动注册都强制走统一门禁** |
| UI | Django Templates SSR + **按需 HTMX** + 少量原生 JS；V2EX 第一参考，NodeSeek 第二参考 |
| 缓存/任务 | Redis 缓存与限流；PG Transactional Outbox + 独立 Worker，暂不强制 Celery |
| 检索 | SearchProvider；PG 起步，中文+英文+技术符号语料不达标时替换 |
| 媒体 | StoragePort；生产优先 Cloudflare R2 Standard，保持 S3 可替换和异地备份 |
| 服务与部署 | Linux LTS / Docker Compose / Nginx / Gunicorn + WSGI / Cloudflare 可替换 |
| 运维 | staging/production 分离、PITR、加密异地备份、告警、定期恢复演练 |

## 1. S0 不可妥协安全不变量

1. 邀请制统一管控所有新站内账号的创建：邮箱、Google、GitHub、OAuth 自动注册与未来 API，不得直接绕过 `RegistrationService` 最终事务门禁。
2. 已有账户的合法登录（含已绑定的 Google/GitHub）不需要邀请码；已登录且重新认证后绑定 provider 不需要邀请码，但绝不自动按同邮箱合并。
3. 数据库邀请码行锁 + 使用量约束 + 唯一核销关系 + 原子创建账号/第三方绑定 + 事务 outbox。管理员更新注册模式必须与最终注册提交竞争同一策略锁。
4. 对象权限、用户私密内容、审核隐藏内容和搜索可见性都以服务端授权为准；Redis/CDN/HTMX/邮件/第三方身份不能成为绕过入口。
5. 生产部署需所有者明确授权；未通过真实 OAuth 回调、安全、备份恢复、数据库一致性及浏览器测试不得宣称上线就绪。

## 2. 文档索引（28 份专题规范）

| 文档 | 标题与作用 |
|---|---|
| [01-TECHNICAL-ARCHITECTURE](docs/01-TECHNICAL-ARCHITECTURE.md) | ByteMoot v1.0 · 技术架构与开发规范 |
| [02-DATABASE-ERD-AND-FIELDS](docs/02-DATABASE-ERD-AND-FIELDS.md) | ByteMoot v1.0 · 数据库 ERD 与字段规范 |
| [03-AUTHENTICATION-AND-INVITES](docs/03-AUTHENTICATION-AND-INVITES.md) | ByteMoot v1.0 · 邮箱、Google/GitHub 与邀请码规范 |
| [04-SITE-SETTINGS-AND-ADMIN](docs/04-SITE-SETTINGS-AND-ADMIN.md) | ByteMoot v1.0 · 站点设置与后台管理 |
| [05-SECURITY-AND-PRIVACY](docs/05-SECURITY-AND-PRIVACY.md) | ByteMoot v1.0 · 安全、隐私与威胁模型 |
| [06-DEPLOYMENT-AND-OPERATIONS](docs/06-DEPLOYMENT-AND-OPERATIONS.md) | ByteMoot v1.0 · 部署、监控、备份及灾难恢复 |
| [07-ENGINEERING-STANDARDS](docs/07-ENGINEERING-STANDARDS.md) | ByteMoot v1.0 · 开发工程与交付规范 |
| [08-ROUTES-SEO-UX](docs/08-ROUTES-SEO-UX.md) | ByteMoot v1.0 · URL、SEO 与用户体验规范 |
| [09-ACCEPTANCE-AND-TEST-MATRIX](docs/09-ACCEPTANCE-AND-TEST-MATRIX.md) | ByteMoot v1.0 · 验收与测试矩阵 |
| [10-ARCHITECTURE-DECISIONS](docs/10-ARCHITECTURE-DECISIONS.md) | ByteMoot v1.0 · ADR 架构决策记录 |
| [11-IMPLEMENTATION-ROADMAP](docs/11-IMPLEMENTATION-ROADMAP.md) | ByteMoot v1.0 · 里程碑、依赖关系和发布门禁 |
| [12-INTERFACES-AND-EVENTS](docs/12-INTERFACES-AND-EVENTS.md) | ByteMoot v1.0 · 业务接口、事件与幂等契约 |
| [13-EMAIL-AND-DELIVERY](docs/13-EMAIL-AND-DELIVERY.md) | ByteMoot v1.0 · 邮件投递与账号通知规范 |
| [14-DJANGO-MODELS-IMPLEMENTATION](docs/14-DJANGO-MODELS-IMPLEMENTATION.md) | ByteMoot v1.0 · Django Models 实施蓝图 |
| [15-MIGRATIONS-PLAN](docs/15-MIGRATIONS-PLAN.md) | ByteMoot v1.0 · 数据库迁移实施与回滚规范 |
| [16-AUTH-INTEGRATION-IMPLEMENTATION](docs/16-AUTH-INTEGRATION-IMPLEMENTATION.md) | ByteMoot v1.0 · 邮箱 / Google / GitHub 认证实施计划 |
| [17-ENVIRONMENT-IMPLEMENTATION](docs/17-ENVIRONMENT-IMPLEMENTATION.md) | ByteMoot v1.0 · 运行环境搭建与联调实施规范 |
| [18-SSR-HTMX-AND-DESIGN-SYSTEM](docs/18-SSR-HTMX-AND-DESIGN-SYSTEM.md) | 18 · SSR、HTMX 与 ByteMoot 设计系统规范 |
| [19-RELIABLE-JOBS-AND-OUTBOX](docs/19-RELIABLE-JOBS-AND-OUTBOX.md) | 19 · Transactional Outbox、后台任务与投递可靠性 |
| [20-MULTILINGUAL-SEARCH-CONTRACT](docs/20-MULTILINGUAL-SEARCH-CONTRACT.md) | 20 · 中文/英文混合搜索设计与验收规范 |
| [21-OBJECT-STORAGE-AND-UPLOADS](docs/21-OBJECT-STORAGE-AND-UPLOADS.md) | 21 · 对象存储、图片上传和数据可迁移规范 |
| [22-ABUSE-CONTROL-AND-IDENTITY-SECURITY](docs/22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md) | 22 · 反滥用、账号防护与邀请码威胁模型 |
| [23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES](docs/23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md) | 23 · 2026–2031 长期维护、版本升级与兼容性政策 |
| [24-OBSERVABILITY-SLO-AND-RUNBOOKS](docs/24-OBSERVABILITY-SLO-AND-RUNBOOKS.md) | 24 · 监控、可靠性目标、告警与日常运维手册 |
| [25-RELEASE-QUALITY-AND-SECURITY-GATES](docs/25-RELEASE-QUALITY-AND-SECURITY-GATES.md) | 25 · 研发质量门禁、测试金字塔与上线证明 |
| [26-DATA-OWNERSHIP-RETENTION-AND-PORTABILITY](docs/26-DATA-OWNERSHIP-RETENTION-AND-PORTABILITY.md) | 26 · 数据所有权、可迁移性、保留与隐私处理 |
| [27-CHANGE-CONTROL-AND-ADR-REVIEW](docs/27-CHANGE-CONTROL-AND-ADR-REVIEW.md) | 27 · 定稿后的变更控制与技术选型重审制度 |
| [28-FINAL-REVIEW-AND-GAP-REGISTER](docs/28-FINAL-REVIEW-AND-GAP-REGISTER.md) | 28 · v1.0.1 FINAL 审查结论、风险登记与实施前检查表 |

## 3. 可机读附件与变更记录

- [schema/data_dictionary.csv](schema/data_dictionary.csv)：**25 张表 / 207 字段**数据字典（原 24 表 / 204 字段 + ADR-022 `nodes_node_slug_alias` + ADR-023 `accounts_user.session_revision`）。
- [schema/bytemoot-er-diagram.mmd](schema/bytemoot-er-diagram.mmd)：独立 Mermaid ERD。
- [schema/generate_schema.py](schema/generate_schema.py)：仓库内数据字典校验及派生摘要工具；不生成或改写 Django 迁移。
- [quality/TEST-REGISTER.csv](quality/TEST-REGISTER.csv)：**76** 个去重验收测试 ID 及当前真实 `PASS` / `BLOCKED` / `NOT_RUN` 状态。
- [quality/MAINTENANCE-CALENDAR.csv](quality/MAINTENANCE-CALENDAR.csv)：2026–2031 维护窗口建议，不是已安排的日历任务。
- [RELEASE-CHANGELOG.md](RELEASE-CHANGELOG.md)：相对于原 v1.0.1 实施蓝图的详细变更和不采纳项。
- [FULL-SPECIFICATION.md](FULL-SPECIFICATION.md)：以下 28 份专题规范的完整汇编。
- `RELEASE-MANIFEST.json`：仓库导入基线信息；仓库内文件完整性以 Git 对象和提交记录校验。

## 4. 使用顺序与交付界限

- **架构与产品设计**：读 01–13、18、20–22、23、26–28。
- **进入开发**：按 14–17 和 11 路线构建真实代码/迁移/部署配置，按 19 和 25 实现可靠任务与测试。
- **验收上线**：执行原 09 + 新 25 的所有关键用例，填入质量登记表并归档真实证据，复核 24 的运维手册，获得所有者明确生产授权。
- **长期运营**：按照 23/24/27 维护、修补漏洞、进行升级和 ADR 评审。

## 5. 唯一规范来源与优先顺序

S0 安全不变量 > 03/16/22 认证门禁 > 02/字段字典的逻辑结构 > 10/27 ADR > 01 与各专题实施规范 > README。若真实框架版本与规范不兼容，不能静默跳过安全控制，而必须提出 ADR、修订测试/文档并实施验证。

第三方 Django/allauth 自带表不计入 24 张自有业务表，真实 DDL 和外键约束以锁定版本的 `makemigrations/migrate` 实测结果核实。

## 6. 当前验收与发布边界

- **已完成并由 CI 持续验证**：Django 5.2 模块化单体实现、PostgreSQL 18 迁移与 100 路并发/约束测试、BMENC1 AEAD 加密与边界测试、持续 WAL 归档守护进程与告警规则测试、`gitleaks git` / `pip-audit` / Trivy `os,library` 扫描、以及 Chromium/Firefox/WebKit 三引擎 Playwright E2E 回归测试。
- **待实机复测与人工门禁**：真实新主机上的跨机全量恢复与低流量持续 WAL 归档端到端 RPO/RTO 实测、真实 Google/GitHub OAuth 与 SMTPS/R2 联调、测试凭据轮换，以及所有者最终签字授权的 P6 生产部署。详见 [docs/VERIFICATION-REPORT.md](docs/VERIFICATION-REPORT.md) 与 [RELEASE-READINESS-RC4.md](RELEASE-READINESS-RC4.md)。

## 7. 经核对的上游官方资料

- Django 支持计划：https://www.djangoproject.com/download/
- Django 年度版本政策：https://www.djangoproject.com/weblog/2026/aug/10/annual-release-cycle/
- Django 自有用户模型：https://docs.djangoproject.com/en/5.2/topics/auth/customizing/
- PostgreSQL 版本生命周期：https://www.postgresql.org/support/versioning/
- django-allauth 社交账号配置：https://docs.allauth.org/en/latest/socialaccount/configuration.html
- django-allauth 社交账号适配器：https://docs.allauth.org/en/latest/socialaccount/advanced.html
- HTMX CSRF 与安全：https://htmx.org/attributes/hx-headers/
- R2 费用：https://developers.cloudflare.com/r2/pricing/
- Django 上线检查：https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/

## Docker 工程与长期运维入口

- [Docker 交付规范与安全门禁](docs/29-DOCKER-DELIVERY-AND-OPERATIONS.md)
- [BMENC1 备份认证加密规范](docs/31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md)
- 开发环境：`compose.yaml` + `compose.dev.yaml`；生产发行：`compose.yaml` + `compose.prod.yaml`（启用 `BYTEMOOT_PITR_ENABLED=1` 时自动叠加 `compose.pitr.yaml` 开启 `archive_timeout=180` 持续 WAL 归档与 `wal-archiver`）。
- 生产部署、镜像发行与灾备操作全部受不可变 `@sha256` 摘要校验与显式门禁保护，详见 `deploy/` 脚本与 [docs/29-DOCKER-DELIVERY-AND-OPERATIONS.md](docs/29-DOCKER-DELIVERY-AND-OPERATIONS.md)。
