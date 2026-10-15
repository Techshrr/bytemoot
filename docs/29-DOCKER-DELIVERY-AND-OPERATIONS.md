# 29 · Docker 工程与长期发行规范（M0）

**状态：已制定并提交文件骨架；尚无真实 Django 应用、迁移、OAuth 联调、Docker build/up、GHCR 镜像或真实安装/备份/恢复证明。** 本文是 v1.0.1 FINAL 的后续实施补充，**不修改**原始 28 篇规范或 24 表/204 字段的设计基线。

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

### 安装、升级及恢复保护

- `deploy/install.sh`：当前仅有显式批准与 digest 检查，**不实际安装**。
- `deploy/upgrade.sh`：当前拒绝升级，待落实可逆迁移、备份与健康检查。
- `deploy/backup.sh`、`deploy/restore-drill.sh`：明确阻断，**没有创建任何真实备份**。
- 新增 GitHub Actions 仅检查 Docker Compose 静态结构与 Shell 语法；`release-image.yml` 必须人工解锁且仍故意失败，防止在功能不完整时向 GHCR 发布伪安装镜像。

### 生产上线前的不可豁免要求

1. 自定义 User 在首次迁移前确定；PostgreSQL 18 真实表与约束、ORM、S0 邀请码并发 100 请求、授权和邮件、Google/GitHub 测试均在 staging 实测。
2. 完成真实 HTTPS、可信代理、Cookie/CSRF/host 配置、对象存储、通知 Worker、监控、数据库备份与 WAL/PITR。
3. 使用真实镜像扫描、来源证明、指定版本 tag + digest；配置 GitHub Branch Ruleset、PR 必需 CI、手动发版审核。
4. 升级时先确认跨故障域完整备份及隔离恢复成功，再审核迁移、有限停机切换、回滚程序；不得假定旧容器直接回退即可兼容数据库变更。
5. 部署生产环境必须获得所有者明确授权，不允许借口“一键安装”擅自修改现有服务器。

参见 [17](17-ENVIRONMENT-IMPLEMENTATION.md)、[23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md)、[25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md) 及 [30](30-DOCKER-IMPLEMENTATION-BACKLOG.md)。
