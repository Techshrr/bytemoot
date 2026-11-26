# 29 · Docker 工程与长期发行规范（M0–M4 已实施，P6 待所有者授权）

**2026-11-27 状态更新：** M1–M4 与 P5 全部工程、GHCR 不可变 SHA256 镜像发行工作流（`v1.0.0-rc.1`）、非破坏性安装/升级/自动回滚/加密备份/异地跨机恢复工具链及 Stage C/D/E 实机验收均已完成并记录于 [VERIFICATION-REPORT.md](VERIFICATION-REPORT.md) 与 [TEST-REGISTER.csv](../quality/TEST-REGISTER.csv)（**76/76 PASS**）。**正式生产部署（P6）仍处于人工门禁保护下，须在轮换测试凭证并获得所有者明确授权后方可执行。** 本文保留原始 v1.0.1 FINAL 架构基线，不修改原始 28 篇规范或 24 表/204 字段设计字典。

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

### M1 就绪后，开发环境按此启动

```bash
bash scripts/init-local-secrets.sh
bash scripts/preflight.sh
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
docker compose -f compose.yaml -f compose.dev.yaml exec web python manage.py migrate
docker compose -f compose.yaml -f compose.dev.yaml down
```

这些命令目前**并不能启动完整 Django 服务**，因为 M1 工程与锁文件尚未实现。开发密码本地生成且不提交。若 Django 移动到生产环境，必须使用外部托管密钥/Secrets 并记录权限控制。

### 安装、升级、备份与异地恢复工具链（Stage D / Stage C 已实机验收）

- `.github/workflows/release-image.yml`：受 `BYTEMOOT_RELEASE_ENABLED=true` 与 `production-release` 环境保护的手动发版工作流；校验 `vX.Y.Z` / `vX.Y.Z-rc.N` 标签、运行 `gitleaks` / `pip-audit` / 生产镜像运行时与本地媒体写入校验 / Trivy 全量+门禁扫描 / SPDX SBOM，推送至 GHCR 并留存 90 天不可变 `@sha256` `release-manifest.json` 与 `SHA256SUMS`。
- `scripts/preflight.sh`：校验 Docker/Compose、`.env`、`BYTEMOOT_SECRETS_DIR` 中 5 项必需密钥及已启用 overlay（TLS/Google/GitHub/SMTP/R2）对应密钥与证书文件。
- `deploy/install.sh`：强制 `--approved`、`BYTEMOOT_RELEASE_READY=true` 与不可变 GHCR `@sha256` 摘要；拒绝覆盖已存在 PostgreSQL 容器的项目；执行 `migrate`、`check --deploy`、`check_local_media_write`（本地模式）、启动服务、校验 `/healthz` + `/readyz` 并重载 Nginx。
- `deploy/upgrade.sh`：强制 `--approved`、`BYTEMOOT_RELEASE_READY=true` 与不可变 GHCR `@sha256` 摘要；升级前自动执行 `deploy/backup.sh` 校验备份；切换后自动 `nginx -s reload` 与就绪检查；迁移/启动/探针失败时自动回滚并记录 `action=auto-rollback`；支持显式 `--rollback`（保留数据库前向结构）。
- `deploy/backup-crypto.py`：零新增依赖（直接使用锁定的 `cryptography.AESGCM`），实现 `BMENC1` 分块流式 `AES-256-GCM`（PBKDF2-HMAC-SHA256 600,000 次迭代，128-bit 完整标签，文件头/块序号/结束标记 AAD 保护，禁止旧 CBC 自动降级，异常/信号安全清理）及 `safe-extract` 防路径穿越/禁符号链接解包；规范见 [31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md](31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md)。
- `deploy/backup.sh`：保留旧 `--staging bytemoot-staging OUTPUT.dump` 模式，并支持 `--project ... --output-dir DIR [--include-media] [--encrypt-passphrase-file FILE]`，执行 `pg_dump`、`pg_restore` 解码校验、`export_media_manifest`、`copy_media_objects`、`SHA256SUMS` 以及 `BMENC1` AES-256-GCM 认证加密与全流验签（外层 `.sha256` 仅作传输核验）。
- `deploy/wal-archive.sh` 与 `deploy/pitr-backup.sh`：提供分段 WAL 认证加密归档/恢复及 PostgreSQL 18 PITR 基础备份+WAL `BMENC1` 认证打包/提取。
- `deploy/offsite-backup.py`：零新增依赖（复用锁定的 `boto3`），实现跨账号 S3/R2 加密备份上传/下载；上传前强制校验 `BMENC1` 头部并拒绝旧 CBC，外层 `.sha256` 仅用于传输损坏检测，不替代 AEAD 认证。
- `deploy/restore.sh`：强制 `--approved`、`--confirm-empty-db`、`BYTEMOOT_RELEASE_READY=true` 与不可变摘要；支持 `--expect-source-project` / `--expect-backup-id` / `--max-backup-age-hours`；先全量完成 `BMENC1` AES-256-GCM 认证解密，再经 `safe-extract` 防穿越/禁符号链接解包、交叉核验 `backup-metadata.json` 与 `SHA256SUMS`、拒绝覆盖非空 `accounts_user` 数据库、执行 `pg_restore`、`migrate --check`、流式恢复本地媒体、`verify_media_objects`、启动服务、重载 Nginx 并输出实测 `RTO`。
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
