# 29 · Docker 工程与长期发行规范（RC.4 审计修复版，P6 待实机复测与所有者授权）

**当前状态更新：** M1–M4 应用与运维工具链均已实现，并针对 `v1.0.0-rc.3` 独立工程审计完成了 RC.4 定向加固：全部上游基础镜像锁定 `@sha256` 摘要；生产镜像清理冗余基础 `pip`/`setuptools`/`ensurepip`；新增生产持续 WAL 归档叠层 `compose.pitr.yaml`（`archive_timeout=180` + 非 root `wal-archiver` 守护进程）、定时加密异地备份 `deploy/scheduled-backup.sh` + `deploy/systemd/bytemoot-backup.*` 与 Prometheus 备份/WAL 告警规则 `deploy/monitoring/backup.rules.yaml`；`release-image.yml` 强制校验 `main` 祖先、`Application foundation` CI 成功状态、`gitleaks git` 全历史扫描与 Trivy `os,library` 扫描。当前自动化 CI 与待实机复测边界详见 [VERIFICATION-REPORT.md](VERIFICATION-REPORT.md) 与 [TEST-REGISTER.csv](../quality/TEST-REGISTER.csv)。**正式生产部署（P6）仍须在独立复审、新机实测与所有者明确授权后方可执行。**

## 基线

- 单仓库、单 Dockerfile（builder / production / development 阶段）；`compose.yaml` 是共享服务配置，叠加 `compose.dev.yaml` 或 `compose.prod.yaml`，禁止混用。
- PostgreSQL 18 官方容器持久卷使用 `/var/lib/postgresql`；数据与应用镜像分离。不得自动执行 `down -v`、删除卷、清理用户数据。
- 内部网络限定数据库与 Redis，Web 有受控 egress 以访问 OAuth/SMTP/R2；开发对外端口只绑定 127.0.0.1。
- 生产默认仅绑定 127.0.0.1:8080，需另配经过验证的 HTTPS 入口、可信反向代理、安全防火墙与客户端真实 IP 处理；该 HTTP 入口不能直接对公网开放。
- 生产部署只接受明确授权的不可变镜像 digest，镜像与 Git tag 关联。GitHub Private 仓库对应 GHCR 若为私有需要授权凭据，不使用长效令牌硬编码。
- Python/Django/PostgreSQL/Redis/nginx 镜像与依赖需要持续补丁更新；架构 3–5 年可演进，不能承诺 5 年零升级。

## 当前配置阶段

| 阶段 | 已交付的文件/接口 | 真实可运行条件 |
|---|---|---|
| M0 规范与基础设施 | Dockerfile、Compose、秘密模板、Nginx、静态 CI、安装与升级保护脚本 | 静态校验，不能当作已部署 |
| M1 Django 工程 | 预留构建/启动接口 | 需提交真实 `manage.py`、`config/wsgi.py`、自有 User 模型、迁移、`pyproject.toml` 和审查过的 `uv.lock`；完成开发镜像构建与 healthcheck |
| M2 统一注册与通知 | 服务分工、密钥接口 | 完成 allauth Google/GitHub、邮箱与所有新账号邀请码事务门禁及真实 staging 检查 |
| M3 社区业务 | 保持模块化单体 | 主题/回复/审核/搜索/媒体实际功能、R2 adapter、出站服务联调 |
| M4 正式交付 | 提前定义发行和运行手册 | 完成 GHCR 构建/签名/扫描、PITR、备份恢复与演练、非破坏性一键安装/升级/回滚、人工签字 |

### 本地开发环境启动

```bash
bash scripts/init-local-secrets.sh
bash scripts/preflight.sh
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
docker compose -f compose.yaml -f compose.dev.yaml exec web python manage.py migrate
docker compose -f compose.yaml -f compose.dev.yaml down
```

开发密码在本地生成且不提交 Git；生产环境必须使用宿主机独立 `0700`/`0600` 托管密钥（`/etc/bytemoot/secrets`），并按 `deploy/env.production.example` 配置可信代理网段（`DJANGO_TRUSTED_CLIENT_IP_PROXIES`）与 `BYTEMOOT_PITR_ENABLED=1`（开启 `compose.pitr.yaml` 持续 WAL 归档）。

### 生产持续 WAL 归档、定时加密备份与运维工具链

- `.github/workflows/release-image.yml`：受 `BYTEMOOT_RELEASE_ENABLED=true` 与 `production-release` 环境保护的手动发版工作流；校验 `vX.Y.Z` / `vX.Y.Z-rc.N` 标签、强制校验 Tag 为 `main` 祖先且对应提交的 `Application foundation` CI 已成功、运行 `gitleaks dir+git` / `pip-audit` / 生产镜像运行时与本地媒体写入校验 / Trivy `os,library` 全量+门禁扫描 / SPDX SBOM，推送至 GHCR 并留存 90 天不可变 `@sha256` `release-manifest.json` 与 `SHA256SUMS`。
- `compose.pitr.yaml` 与 `deploy/wal-archiver-daemon.py`：当 `BYTEMOOT_PITR_ENABLED=1` 时自动叠加到生产编排。PostgreSQL 开启 `wal_level=replica`、`archive_mode=on`、`archive_timeout=180`（≤180s 段切换等待 + ≤120s 加密上传与重试余量 = ≤300s 完整 RPO 预算），经磁盘水位保护原子写入 `wal_spool`；非 root（UID `999:999`）`wal-archiver` 守护进程逐段 `BMENC1` 加密（绑定 `wal_name`）并上传校验至独立 R2 桶，成功后清理本地明文，故障时按指数退避重试并原子写出 `bytemoot-wal-archive.prom`。
- `deploy/scheduled-backup.sh` 与 `deploy/systemd/bytemoot-backup.{service,timer}`：每日定时执行 `deploy/backup.sh --include-media --encrypt-passphrase-file`，校验上传至 R2 `full/` 前缀后执行安全保留裁剪（`keep_min >= 2`，默认保留 7 份且校验最新基线具备 `aead_format=BMENC1`），并原子写出 `bytemoot-backup.prom`。
- `deploy/monitoring/backup.rules.yaml` 与 `backup.rules.test.yaml`：覆盖 WAL 归档失败、积压、停滞（>360s）、spool 磁盘低水位（<15%）、每日全量备份失败/超时（>26h）与指标过期告警，已接入 CI `promtool test rules`。
- `scripts/preflight.sh`：校验 Docker/Compose、`.env`、`BYTEMOOT_SECRETS_DIR` 中 5 项必需密钥、生产/代理部署必需的 `DJANGO_TRUSTED_CLIENT_IP_PROXIES`，以及已启用 overlay（TLS/Google/GitHub/SMTP/R2/PITR）对应密钥与证书文件。
- `deploy/install.sh`：强制 `--approved`、`BYTEMOOT_RELEASE_READY=true` 与不可变 GHCR `@sha256` 摘要；拒绝覆盖已存在 PostgreSQL 容器的项目；执行 `migrate`、`check --deploy`、`check_local_media_write`（本地模式）、启动服务、校验 `/healthz` + `/readyz` 并重载 Nginx。
- `deploy/upgrade.sh`：强制 `--approved`、`BYTEMOOT_RELEASE_READY=true` 与不可变 GHCR `@sha256` 摘要；对 `bytemoot-prod*` 强制要求 `--encrypt-passphrase-file`（除非显式 `--allow-unencrypted-prebackup`）；记录迁移前后 `showmigrations --plan` 快照并在部分迁移失败时明确告警禁止将镜像回切误判为数据库回滚；切换/回滚后执行 `migrate --check`、核心路由与 ORM 冒烟验证及 `nginx -s reload`。
- `deploy/backup-crypto.py`：零新增依赖（直接使用锁定的 `cryptography.AESGCM`），实现 `BMENC1` 分块流式 `AES-256-GCM`（PBKDF2-HMAC-SHA256 600,000 次迭代，128-bit 完整标签，64 GiB 单密钥保守上限，强制必填元数据/非零 `base_nonce`/非未来时间、`wal_name` 绑定与 `--historical-restore` 显式历史恢复分离，禁止旧 CBC 自动降级，异常/信号安全清理）及 `safe-extract` 防路径穿越/禁符号链接解包；规范见 [31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md](31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md)。
- `deploy/backup.sh`：支持可选 `--maintenance-actor` 维护窗口保障 DB+媒体一致性、直接流式导出媒体并按 `media-manifest.ndjson` 逐对象校验 SHA-256、无加密时准确记录 `encryption_format="NONE"`、加密模式输出 `BMENC1` 归档与全流验签。
- `deploy/wal-archive.sh` 与 `deploy/pitr-backup.sh`：提供绑定 `wal_name` 的分段 WAL 认证加密归档/恢复及 PostgreSQL 18 PITR 基础备份+WAL `BMENC1` 认证打包/提取。
- `deploy/offsite-backup.py`：复用锁定的 `boto3`，采用 multipart `upload_file`（支持 >5 GiB 归档，120s 读超时）、`mkstemp` `0600` 原子下载、强制 `BMENC1` 头部检查及安全保留裁剪 `prune`（硬底线 `keep_min >= 2` 且校验最新基线 `BMENC1`）。
- `deploy/restore.sh`：默认强制 `--expect-source-project` 等于目标项目及 `--max-backup-age-hours 168`（历史恢复须显式传 `--historical-restore`）；新增 `--restore-media-to-r2` 支持将加密备份中的媒体回灌至全新 R2 桶；全量认证解密并通过 `safe-extract` 校验后再操作数据库与媒体。
- `deploy/restore-drill.sh`：保留 `logical`、`archive` 与 `pitr` 隔离演练入口，供 CI 与日常本地演练持续运行。

### 生产上线前的不可豁免要求

1. 自定义 User 在首次迁移前确定；PostgreSQL 18 真实表与约束、ORM、S0 邀请码并发 100 请求、授权和邮件、Google/GitHub 测试均在 staging 实测。
2. 完成真实 HTTPS、可信代理、Cookie/CSRF/host 配置、对象存储、通知 Worker、监控、数据库备份与 WAL/PITR。
3. 使用真实镜像扫描、来源证明、指定版本 tag + digest；配置 GitHub Branch Ruleset、PR 必需 CI、手动发版审核。
4. 升级时先确认跨故障域完整备份及隔离恢复成功，再审核迁移、有限停机切换、回滚程序；不得假定旧容器直接回退即可兼容数据库变更。
5. 部署生产环境必须获得所有者明确授权，不允许借口“一键安装”擅自修改现有服务器。

参见 [17](17-ENVIRONMENT-IMPLEMENTATION.md)、[23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md)、[25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md) 及 [30](30-DOCKER-IMPLEMENTATION-BACKLOG.md)。
默认本地媒体存放在 Compose 的 `private_media` 卷中，只有 Web 容器挂载。
更换旧版容器前，若曾上传媒体，应先从旧容器的 `/app/private/media` 导出并
迁入该卷，再核对对象的大小和校验和。逻辑数据库备份不包含媒体卷。
### Debian 基础镜像复核

使用相同 Trivy 版本对本地构建的应用镜像做系统包扫描。Debian 12 更新可修补包后，
报告 45 条 HIGH 和 2 条 CRITICAL 记录。Debian 13.8 候选镜像报告 53 条 HIGH，
无 CRITICAL。两组剩余记录的扫描结果均没有列出对应发行版的修复版本。
Debian 13.8 候选通过了应用导入、逻辑恢复和旧镜像回复写入演练。
复核 Debian 公告后，默认 Python 基础镜像改为固定摘要的 Debian 13.8。
Debian 12 的 SQLite 安装版本仍受 CVE-2025-7458 影响，候选镜像中的版本已修复。
Debian 12 的 zlib 记录涉及其二进制包未编译的 MiniZip 代码，按发行版说明评估。
此前候选仍有未解决的 HIGH 记录，发布门禁继续按原有阈值执行。

2026-11-25 本地复扫（Trivy 0.76.2，应用镜像 ID
`sha256:c227643298bcf1c7edb5b5dcd4fc701b9530c363baa7bdd4288ddbe0a2e7ebe8`）
结果为 **FAIL**。53 条 HIGH 记录对应 13 个 CVE，无 CRITICAL。
其中 4 个 util-linux CVE 各归到 9 个二进制包，共 36 条记录。
本次报告的 HIGH 记录均无 Debian 13 修复版本。Debian 跟踪器也将抽查的
util-linux、OpenSSL 和 SQLite 条目标记为 trixie 受影响。

- [Debian SQLite 公告](https://security-tracker.debian.org/tracker/CVE-2025-7458)
- [Debian zlib 公告](https://security-tracker.debian.org/tracker/CVE-2023-45853)
- [Debian util-linux 跟踪记录](https://security-tracker.debian.org/tracker/CVE-2026-76642)
- [Debian OpenSSL 跟踪记录](https://security-tracker.debian.org/tracker/CVE-2026-107494)
- [Debian SQLite 跟踪记录](https://security-tracker.debian.org/tracker/CVE-2026-119373)

### RC.4 最终收口运行期安全开关与数据库防篡改运维说明

- `SMTP_ALLOWED_HOSTS`：逗号分隔的受信任 SMTP 主机白名单。当后台通过 `IntegrationConfig` 覆盖 `smtp_host` 且部署环境配置了 `SMTP_PASSWORD` 时，运行时与 `update_integration_config` 仅允许向白名单内主机或与部署级 `EMAIL_HOST` 完全一致的非本机主机发送凭证，阻断因主机切换导致的部署口令泄露。
- `BYTEMOOT_ESCROW_CUSTODY_ENABLED`：实际资金托管功能开关（默认关闭 `False`）。在未完成运营主体、资金托管通道与法律合规正式签发前保持关闭，服务端拒绝 `create_escrow_order`、`confirm_deposit`、`confirm_completion` 与 `arbitrate_dispute`；等级准入提示与四档费率试算器继续可用。
- `BYTEMOOT_APP_VERSION`：可选只读构建版本标签（默认回退 `v1.0.1-rc4`），供超级管理后台 `/console/system/` 观测当前运行版本。
- **PostgreSQL 核心审计/账本表追加写保护触发器与四角色分离（P1 RC.4 加固）**：
  - 迁移 `siteconfig.0008`、`escrow.0004`、`economy.0004` 在触发器中引入 `bytemoot_is_audit_maintenance_authorized()`，强制要求事务标记 `bytemoot.allow_audit_maintenance = 'on'` **与** `pg_has_role(session_user, 'bytemoot_audit_maintenance', 'member')` 双重成立（无角色时 Fail-Closed）；
  - 启用四角色隔离：在 `.env` 配置 `BYTEMOOT_DB_ROLES_HARDENED=1`、`DB_APP_USER=bytemoot_app`、`DB_MIGRATOR_USER=bytemoot_migrator`、`DB_AUDIT_OPERATOR_USER=bytemoot_audit_operator`，并在 Secrets 目录配置 `db_app_password` 与 `db_migrator_password`（可选 `db_audit_password`），随后执行 `bash deploy/pg-harden-roles.sh --env-file .env`。脚本仅在宿主机读取 Secret 文件派生 RFC 7677 `SCRAM-SHA-256` 校验码并通过标准输入 `COPY ... FROM STDIN` 写入事务临时表完成设密，全程禁止任何口令或派生校验码出现在命令行参数、`bytemoot._pw_*` 会话变量或 PostgreSQL 语句日志中。
  - `deploy/install.sh`、`deploy/upgrade.sh` 与 `deploy/restore.sh` 会自动叠加 [`compose.db-roles.yaml`](../compose.db-roles.yaml)，确保 `web` / `notification-worker` / `mail-worker` 仅使用无 DDL 与无受保护表修改权限的 `bytemoot_app` 且绝不挂载超级密码 `db_password`，所有迁移专由 `migrator`（`bytemoot_migrator` -> `bytemoot_schema_owner`）执行。
  - 逻辑恢复（`pg_restore`）与物理 WAL PITR 均已验证兼容；如需代码回滚至 0007/0003 基线，须在旧镜像替换前先以 `migrator` 执行 `python manage.py migrate siteconfig 0007 && python manage.py migrate escrow 0003 && python manage.py migrate economy 0003`。
- 详见相关验收报告：[32-RC4-FINAL-ACCEPTANCE-AND-SECURITY-REPORT.md](32-RC4-FINAL-ACCEPTANCE-AND-SECURITY-REPORT.md) 与 [34-DB-APPEND-ONLY-ROLE-HARDENING-REPORT.md](34-DB-APPEND-ONLY-ROLE-HARDENING-REPORT.md)。

