# ByteMoot v1.0 · 运行环境搭建与联调实施规范

**阶段**：P1 建立本地/测试骨架，P2 OAuth 回调联调，P4 补齐生产运维与恢复；**状态**：部署方案已制定，尚未创建、启动或验证服务器环境。

## 1. 环境交付必须分开

| 环境 | 交付物 | 外部访问 | 数据 |
|---|---|---|---|
| local/development | Compose 本地开发配置、日志与测试邮件捕获 | 仅开发人员 | 造数；允许删除 |
| staging | 独立 HTTPS 测试域名、真实 OAuth 测试应用、自动化测试与回滚演练 | 访问受控，不面向公众索引 | 独立匿名/模拟数据 |
| production | 最小权限 Compose、证书、密钥、备份、监控、异常恢复 | 仅经已批准的入口 | 真实用户数据，禁止用于开发试错 |

**生产环境配置是开发阶段设计和实施的成果，不等于已经获准上线。** 未经所有者明确授权，不触碰真实站点 DNS、数据库或生产服务。

## 2. 代码仓库应该具备的配置产物

```text
infra/
  compose.dev.yml             # local 项目启动（开发时生成）
  compose.staging.yml         # staging 叠加配置（开发时生成）
  compose.prod.yml            # production 基线（开发时生成，默认不运行）
  nginx/bytemoot.conf         # HTTP/HTTPS、代理头、安全与缓存边界
  docker/Dockerfile           # 非 root、不可变版本、构建产物
config/settings/
  base.py
  development.py
  staging.py
  production.py
.env.example                # 变量名/占位符，不包含密码
scripts/
  preflight.sh                # 配置检查（开发时创建）
  backup-check.sh             # 备份状态检查（开发时创建）
  restore-drill.sh            # 隔离恢复演练（开发时创建）
```

这里只是**文件实施蓝图**，上述路径目前不是已生成的 Docker/脚本或可执行项目。具体文件名可在 P1 与仓库实际结构统一，经变更审查即可调整。

## 3. 运行服务及可信边界

- `nginx` 对公网仅暴露批准的 HTTP/HTTPS 入口，连接 `web` 内部端口。对应用只信任受控反向代理传递的协议与客户端地址；不可直接信任互联网任意 `X-Forwarded-*` 或 `CF-Connecting-IP`。
- `web`：Gunicorn + Django WSGI，启用严格主机/CSRF/Cookie/安全头设置、静态文件由 Nginx/CDN 提供；Gunicorn 进程数、连接数待压测后确定。
- `postgres`：PostgreSQL 18 维护补丁，持久卷；仅私有 Compose 网络可连接；做清晰的角色/数据库权限隔离。
- `redis`：作为缓存/短期可重建状态，不存唯一身份、邀请核销真值。Redis 故障应降级或明确报错，不能导致错误创建用户。
- `worker`：复用相同受审计 Django 构建，消费数据库 Outbox；任务支持租约、重试、幂等和可观测失败。
- `backup`：按调度/显式命令执行，不必常驻；数据库 base backup、WAL 归档、逻辑备份和附件备份到**独立故障域**，验证实际恢复。

Compose 依赖启动要有 healthcheck，并通过 `depends_on.condition: service_healthy` 等方式避免数据库尚未就绪就开始应用初始化；但健康不等于业务 ready，仍需应用 readiness、迁移与端到端检查。

## 4. 密钥、变量和配置责任表

| 类型 | 例子 | 存放与规则 |
|---|---|---|
| Django 运行秘密 | `DJANGO_SECRET_KEY` | 独立环境 secret 文件/受控密钥系统；生产必须独立 |
| 数据库凭证 | DB user/password | 最小权限、私网连接、不进代码库 |
| OAuth | Google/GitHub client ID/secret | 三环境分别建立应用，按需安全挂载 secrets |
| 邮件 | SMTP 用户/密码、发件地址 | 独立配置、TLS 校验、发信域名认证 |
| 邀请码保护 | HMAC key、key version | 独立高熵密钥，版本化轮换；不写到站点设置表 |
| Session/CSRF | Cookie/域名/HTTPS 策略 | `Secure`、`HttpOnly`、`SameSite`；测试域隔离 |
| 公开显示设置 | 网站名称、默认语言等 | 可在站点设置表管理，但不得混入秘密 |

`.env.example` 只记录变量名、用途与无敏感值示例；生产秘密不放在环境配置示例、构建镜像、日志、备份公开目录。Docker Compose Secrets 应明确授予服务权限，不能错误认为其单独等于完整密钥管理系统。

## 5. 搭建与初始化顺序

1. 确认机器 CPU/内存/盘/系统版本、Docker Engine + Compose 插件、网络访问与端口占用，**不自动安装到已有生产网站服务器**。
2. 锁定镜像 digest 和 Python 依赖 lock，配置开发/测试环境的 secret；创建私有网络、持久卷及 DB 健康检查。
3. 启动数据库/缓存并创建独立 Django DB 角色，再使用 migration 将空库重建；`RegistrationPolicy` 必须按可审计初始化流程填 `CLOSED`。
4. 运行 `web` 和 `worker`；确认应用健康、反代头、CSRF、安全 Cookies、静态资源与出站邮件捕获。
5. 在 staging 配置 Google/GitHub 测试应用的真实 HTTPS redirect URI，分别测试 OPEN/INVITE_ONLY/CLOSED 的注册、登录及绑定。
6. 运行负载、异常与恢复演练：Redis/SMTP 断连、数据库重连、WAL 恢复、镜像回滚、CPU/磁盘压力和告警可达性。
7. 对照 `09-ACCEPTANCE-AND-TEST-MATRIX.md` 提交证据包；所有阻断测试通过且**明确批准**后才允许生产上线。

## 6. 运行后才生成的证据

`artifacts/environment-evidence/<commit>/` 保存实际脱敏的：镜像摘要、Compose 校验输出、健康检查、服务器资源与端口检查、OAuth 回调测试、证书链、备份恢复耗时、关键错误日志及扫描报告。

**本规范阶段只确定检查项，不能提前写“运行正常、无漏洞、联调通过”。** 生产配置文件不是上线记录；一次 staging 成功也不代表生产可用。

**参考**：https://docs.docker.com/compose/how-tos/startup-order/ ；https://docs.docker.com/compose/how-tos/use-secrets/ ；https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/

---

## FINAL 部署组件与验证补充

生产优先 R2 但必须提供独立离线对象副本；staging 与生产分离邮箱/OAuth 凭证和数据。第一版维持 Gunicorn/WSGI，不因 Django 支持 async 就必须引入 ASGI；所有关键任务保持独立 Worker。定期补丁、证书、备份/PITR、故障演练见 [21](21-OBJECT-STORAGE-AND-UPLOADS.md)、[23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md)、[24](24-OBSERVABILITY-SLO-AND-RUNBOOKS.md)。
