# 升级、备份与灾难恢复说明

官方仓库：https://github.com/Techshrr/bytemoot

## 不可变 GHCR 镜像发行

预发布与生产部署**必须**使用 `.github/workflows/release-image.yml` 产出的不可变 GHCR
SHA256 摘要（`ghcr.io/techshrr/bytemoot@sha256:<64位十六进制>`）。`deploy/install.sh`、
`deploy/upgrade.sh` 与 `deploy/restore.sh` 均强制拒绝可变标签（如 `:latest`、`:main`、`:v1.0.0`）。

部署主机需使用仅授予 `read:packages` 权限的只读凭据登录 `ghcr.io`，禁止在 Git 或 `.env` 中保存令牌。

## 首次安装

```bash
bash scripts/preflight.sh .env
BYTEMOOT_RELEASE_READY=true bash deploy/install.sh --approved --env-file .env
```

`deploy/install.sh` 检测到同名项目的 PostgreSQL 容器已存在时会直接拒绝覆盖；通过后依次执行迁移、
`manage.py check --deploy`、本地媒体写校验（未启用 R2 时）、启动应用并校验 `/healthz` 与 `/readyz`、
自动重载 Nginx。

## 标准升级（升级前强制验证备份 + 异常自动回滚）

```bash
BYTEMOOT_RELEASE_READY=true bash deploy/upgrade.sh \
  --approved \
  --image ghcr.io/techshrr/bytemoot@sha256:<目标摘要> \
  --env-file .env \
  [--encrypt-passphrase-file /etc/bytemoot/backup-secrets/backup_passphrase]
```

升级流程：
1. 执行 `scripts/preflight.sh`，校验不可变摘要与项目名。
2. 强制调用 `deploy/backup.sh` 创建并校验升级前备份（`pg_dump` + `pg_restore` 解码校验 + `export_media_manifest` + `SHA256SUMS`，可选 AES-256-CBC 加密）。
3. 拉取不可变镜像、原子更新 `.env`（保持 `0600` 权限）、执行前向迁移（`migrate --noinput`）。
4. 重建服务容器、执行 `nginx -s reload` 刷新上游解析、轮询 `/healthz` 与 `/readyz`。
5. **失败自动回滚**：迁移、容器重建或就绪探针失败时，自动恢复旧 `BYTEMOOT_IMAGE`、重建服务、重载 Nginx、校验 `/healthz` + `/readyz` 并记录 `action=auto-rollback`。

## 显式应用回滚

```bash
BYTEMOOT_RELEASE_READY=true bash deploy/upgrade.sh \
  --approved \
  --rollback \
  --image ghcr.io/techshrr/bytemoot@sha256:<上一版本摘要> \
  --env-file .env
```

回滚模式**保留数据库前向结构，不自动执行反向删表迁移**。如需恢复数据库结构或时间点状态，请使用验证过的加密备份或 PITR 快照在空库执行 `deploy/restore.sh`。

## 认证加密异地备份（BMENC1 / AES-256-GCM AEAD）与空机灾难恢复

ByteMoot 全部加密备份、PITR 归档与 WAL 分段统一采用 **`BMENC1` 分块流式 AES-256-GCM（AEAD）**
（基于锁定的 `cryptography.AESGCM` + `PBKDF2-HMAC-SHA256` 600,000 次迭代，每次随机 16B Salt
与 12B Base Nonce，完整 128-bit 认证标签，文件头/块序号/结束标记全部受 AAD 保护；详见
[docs/31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md](docs/31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md)）。
外层 `.sha256` 与归档内 `SHA256SUMS` 仅用于传输损坏检测与文件清点，**不替代 AEAD 真实性认证**；
旧版未认证 OpenSSL CBC（`Salted__`）文件会被直接拒绝，禁止自动降级。

1. **生成 AEAD 认证加密备份包（含数据库与媒体）**：
   ```bash
   bash deploy/backup.sh \
     --project bytemoot-prod \
     --output-dir /var/backups/bytemoot \
     --env-file .env \
     --include-media \
     --encrypt-passphrase-file /etc/bytemoot/backup-secrets/backup_passphrase
   ```
2. **上传至跨账号隔离的异地 S3/R2 备份桶**（`deploy/offsite-backup.py upload`，上传前强制校验 `BMENC1` 格式并拒绝旧 CBC，核验远端字节数与元数据）。
3. **在全新空机下载、先全量 AEAD 认证解密再安全解包恢复**（`deploy/restore.sh` 在解包与恢复前完成全文件 GCM 验签、备份身份/时效校验及防路径穿越/禁符号链接检查，且拒绝覆盖非空 `accounts_user` 数据库）：
   ```bash
   BYTEMOOT_RELEASE_READY=true bash deploy/restore.sh \
     --approved \
     --confirm-empty-db \
     --backup /tmp/restore/<bundle>.tar.gz.enc \
     --decrypt-passphrase-file /etc/bytemoot/backup-secrets/backup_passphrase \
     --expect-source-project bytemoot-prod \
     --max-backup-age-hours 24 \
     --env-file /opt/bytemoot/.env
   ```
4. **认证加密 PITR 与 WAL 归档**：使用 `deploy/wal-archive.sh archive|restore` 与 `deploy/pitr-backup.sh package|extract`。

## 早期开发迁移说明（M1 -> M2a）

开发环境中保留既有数据卷与密钥文件，重新运行 `bash scripts/init-local-secrets.sh` 仅补充缺失的 `redis_password`、`invitation_code_key` 与 `invitation_email_key`，再执行 `migrate --noinput`。撤销 `accounts.0001_initial` 会清空用户数据，仅允许在可丢弃测试库中进行。
