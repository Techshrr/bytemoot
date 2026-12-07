# 34 · ByteMoot RC.4 数据库防篡改权限整改与超级后台文案优化验收报告

**研发基线**：`feat/ui-vercel-geek`（起始 `f3dda2f`，本次包含 P1 数据库权限模型整改、P2 后台全量中文产品文案规范与自动化回归验证）  
**操作边界声明**：本阶段未合并 `main`、未创建生产发布 Tag、未部署生产环境、未启用实际资金托管（`BYTEMOOT_ESCROW_CUSTODY_ENABLED=False`），全部前台法律文档继续维持 `v1.0-draft` 草案状态。

---

## 1. P1 · PostgreSQL 数据库防篡改权限整改报告

### 1.1 原有架构风险复核

此前迁移 `siteconfig.0007`、`escrow.0003`、`economy.0003` 仅依赖触发器检查 `current_setting('bytemoot.allow_audit_maintenance', true) = 'on'`，且 Compose 默认以初始化超级用户身份（`POSTGRES_USER=bytemoot`，拥有 `SUPERUSER`、`CREATEROLE` 与表所有权）运行 `web`、`notification-worker` 和迁移命令：
- 自定义 PostgreSQL GUC 参数不属于权限边界，任意普通会话均可执行 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'`；
- 当应用连接使用超级用户或表所有者身份时，甚至可以直接 `ALTER TABLE ... DISABLE TRIGGER` 或 `DROP TRIGGER` 绕过保护。

### 1.2 职责分离四角色与权限边界模型

通过新增可逆触发器强化迁移、幂等角色固化脚本 [`deploy/pg-harden-roles.sh`](../deploy/pg-harden-roles.sh) 与隔离部署层 [`compose.db-roles.yaml`](../compose.db-roles.yaml)，建立真正的数据库身份边界：

| 角色身份 | 登录与角色属性 | 成员关系 | 核心权限与禁止项 |
|---|---|---|---|
| **Schema Owner** (`bytemoot_schema_owner`) | `NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS` | 无特权；仅授予 `bytemoot_migrator` | 拥有 `public` schema、全部数据表、序列、视图与触发器/辅助函数所有权；禁止作为 Web/Worker 登录账号 |
| **Application Role** (`bytemoot_app`) | `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS` | 严禁加入 Schema Owner / Migrator / Audit Maintenance | 仅拥有业务表常规 DML；对 `siteconfig_change_log`、`escrow_event`、`economy_ledger` **撤销表级 `UPDATE`/`DELETE`/`TRUNCATE`/`TRIGGER` 与 `ALL`**，仅保留 `SELECT, INSERT`（及 `siteconfig_change_log.actor_id` 单列 `UPDATE` 用于用户删除 `SET NULL`）；挂载独立 `db_app_password` |
| **Audit Maintenance Role** (`bytemoot_audit_maintenance` + 可选操作员 `bytemoot_audit_operator`) | 维护基角色 `NOLOGIN`；仅向独立授权操作账号授予成员资格 | 禁止授予 `bytemoot_app` 及 `bytemoot_migrator` | 触发器授权唯一认证目标，且需同时满足 `session_user` 成员资格与事务内 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'` |
| **Migration Role** (`bytemoot_migrator`) | `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOBYPASSRLS` | 仅加入 `bytemoot_schema_owner` 且默认 `SET role = 'bytemoot_schema_owner'` | 仅在一次性 `migrator` 容器执行 `migrate --noinput` 时使用独立 `db_migrator_password`；不具备 `bytemoot_audit_maintenance` 权限 |

> **容器 Secret 隔离**：`compose.yaml` 与 `compose.mail.yaml` 已将 `web`、`notification-worker`、`mail-worker` 切换为仅挂载 `db_app_password`（不再挂载超级用户密码 `db_password`），开启 `compose.db-roles.yaml` 后彻底杜绝运行时容器接触数据库超级密码。

### 1.3 双重防篡改触发器与可逆迁移设计

新增 3 个可逆迁移（未改动任何已发布历史迁移）：
- [`apps/siteconfig/migrations/0008_harden_append_only_changelog_trigger.py`](../apps/siteconfig/migrations/0008_harden_append_only_changelog_trigger.py)
- [`apps/escrow/migrations/0004_harden_append_only_escrow_event_trigger.py`](../apps/escrow/migrations/0004_harden_append_only_escrow_event_trigger.py)
- [`apps/economy/migrations/0004_harden_append_only_ledger_trigger.py`](../apps/economy/migrations/0004_harden_append_only_ledger_trigger.py)

核心鉴权函数 `public.bytemoot_is_audit_maintenance_authorized()`（`STABLE SECURITY INVOKER SET search_path = pg_catalog, public`）强制要求三条件同时成立：
1. `pg_catalog.current_setting('bytemoot.allow_audit_maintenance', true) IS NOT DISTINCT FROM 'on'`；
2. `pg_catalog.pg_roles` 中存在 `bytemoot_audit_maintenance`（若角色不存在直接 Fail-Closed 返回 `false`）；
3. `pg_catalog.pg_has_role(session_user, role_oid, 'member')` 为真（校验 `session_user` 而非 `current_user`，并锁定 `search_path = pg_catalog, public` 防 `pg_temp` 函数劫持）。

同时完整保留：
- `siteconfig_change_log` 在其余全部不可变字段 `IS NOT DISTINCT FROM` 且 `NEW.actor_id IS NULL` 时允许合法外键 `ON DELETE SET NULL`；
- `economy_ledger` 正常新增 `ADMIN_ADJUST` 负向冲正流水；
- 3 个迁移完整 `reverse_sql` 无损回滚至 `0007`/`0003`/`0003`；
- 逻辑恢复（`pg_dump -Fc` / `pg_restore`）与持续 WAL PITR（`pg_basebackup`）完整兼容（演练脚本已增加对恢复后未授权 GUC 阻断和角色成员保留的自动化断言）。

---

## 2. 安全负向测试与自动化覆盖矩阵

新增实库隔离测试套件 [`tests/test_db_immutability_security.py`](../tests/test_db_immutability_security.py)，建立真实独立 PostgreSQL 角色并通过独立 `psycopg` 连接（验证真实 `session_user`）实测全部 9 项安全边界：

| 序号 | 测试场景 | 预期结果 | 测试定位 |
|---|---|---|---|
| 1 | 应用账号设 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'` 后 `UPDATE` 三张保护表 | 权限层+触发器双重阻断 | `test_postgres_role_separation_and_negative_tamper_boundaries` |
| 2 | 应用账号设维护 GUC 后 `DELETE` 三张保护表 | 权限层+触发器双重阻断 | 同上 |
| 3 | 应用账号设维护 GUC 后 `TRUNCATE` 三张保护表 | `InsufficientPrivilege` 阻断 | 同上 |
| 4 | 应用账号尝试 `SET ROLE bytemoot_audit_maintenance` 或 `SET ROLE bytemoot_test_owner` | `InsufficientPrivilege` 阻断 | 同上 |
| 5 | 应用账号尝试 `DISABLE TRIGGER`、`DROP TRIGGER` 或替换守卫函数 | `InsufficientPrivilege` 阻断 | 同上 |
| 6 | 即使临时赋予 DML 权限，非维护成员设维护 GUC + `pg_temp.pg_has_role` 伪造函数仍无法篡改 | 触发器抛出 `ERRCODE 55000` (`append-only`) | 同上 |
| 7 | 未授权只读账号尝试执行归档删除 | `InsufficientPrivilege` 阻断 | 同上 |
| 8 | 合法维护账号无 GUC 尝试删除 -> 被阻；事务内设 GUC 删除 -> 成功；提交后再次删除 -> 被阻 | 精确事务作用域生效 | 同上 |
| 9 | 合法业务路径：`INSERT` 三表、纯 `actor_id = NULL`（阻断同时改 `reason`）、`ADMIN_ADJUST` 冲正流水 | 全部正常放行 | 同上 |

---

## 3. P2 · 超级管理后台全量产品文案与 UX 审查总结

依据新制定的 [`docs/33-CONSOLE-UX-CONTENT-GUIDELINES.md`](../docs/33-CONSOLE-UX-CONTENT-GUIDELINES.md)，完成了 `/console/*` 全部 **20 条路由**、视图反馈、[`console_tags.py`](../apps/console/templatetags/console_tags.py)、[`secrets.py`](../apps/siteconfig/secrets.py)、[`runtime.py`](../apps/siteconfig/runtime.py)、[`diagnostics.py`](../apps/console/diagnostics.py) 及确认弹窗的端到端中文产品化改造：
- 消除 `S0`、`ADR-*`、`SecretProvider`、`Secret`、`ChangeLog`、`LedgerEntry`、`Outbox`、`Siteverify`、`Django ORM`、`Runtime Config`、`PostgreSQL`、`Redis`、`Docker`、裸状态枚举及环境变量名等内部开发术语在常规管理员视觉主界面的出现；
- 确需保留给技术人员排查的字段映射与底层参数统一收敛至默认折叠的 `.c-tech-details`「技术详情」区域；
- 新增全量自动化内容审查单测 [`tests/test_console_ux_copy.py`](../tests/test_console_ux_copy.py) 遍历全 20 条路由强制断言禁止词汇零残留且必选中文规范文案齐全；
- 扩展 [`tests/e2e/run_playwright_e2e.cjs`](../tests/e2e/run_playwright_e2e.cjs) 在 Chromium / Firefox / WebKit 三引擎遍历全部 20 条管理路由核验零报错、零横向溢出。

---

## 4. 全量 CI 回归与授权 Staging 实测证据

> 以下记录均以实际执行命令及输出为依据。

### 4.1 授权 Staging（`202.182.108.7`）数据库角色分离与正负向实测

- 实施流程：
  1. 在 `/etc/bytemoot-staging/secrets/` 下生成独立口令文件 `db_app_password`、`db_migrator_password`、`db_audit_password`（权限 `0444`，目录权限 `0700`，全程零口令打印）；
  2. 执行 `bash deploy/pg-harden-roles.sh --env-file .env.staging` 初始化角色分离与对象所有权转移；
  3. 使用 `compose.db-roles.yaml` 的 `--profile migration` 一次性 `migrator` 服务（身份 `bytemoot_migrator`）执行 `python manage.py migrate --noinput`，成功应用 `siteconfig.0008_harden_append_only_changelog_trigger`、`economy.0004_harden_append_only_ledger_trigger`、`escrow.0004_harden_append_only_escrow_event_trigger`；
  4. 二次幂等运行 `deploy/pg-harden-roles.sh --env-file .env.staging`，使用 `compose.db-roles.yaml` 叠加重建 `web` 与 `notification-worker`。
- Web 容器运行时隔离核查：
  - `/run/secrets/` 仅挂载 `db_app_password`、`django_secret_key`、`invitation_code_key`、`invitation_email_key`、`r2_access_key_id`、`r2_secret_access_key`、`redis_password`，不存在 `db_password` 或 `db_migrator_password`；
  - Django 运行时连接查询返回：`('bytemoot_app', 'bytemoot_app', False, False, False)`（即 `session_user = bytemoot_app`，`current_user = bytemoot_app`，非 `bytemoot_audit_maintenance`、`bytemoot_schema_owner`、`bytemoot_migrator` 成员）。
- 实测 PostgreSQL `pg_roles` / `pg_tables` / `pg_proc` 状态：

| 角色 / 对象 | 关键权限 / 所有者实测值 |
| --- | --- |
| `bytemoot_app` | `rolsuper=f`, `rolcreaterole=f`, `rolcreatedb=f`, `rolcanlogin=t`, `rolinherit=f`, `rolbypassrls=f` |
| `bytemoot_schema_owner` | `rolsuper=f`, `rolcreaterole=f`, `rolcreatedb=f`, `rolcanlogin=f`, `rolinherit=f`, `rolbypassrls=f` |
| `bytemoot_audit_maintenance` | `rolsuper=f`, `rolcreaterole=f`, `rolcreatedb=f`, `rolcanlogin=f`, `rolinherit=f`, `rolbypassrls=f` |
| `bytemoot_audit_operator` | `rolsuper=f`, `rolcreaterole=f`, `rolcreatedb=f`, `rolcanlogin=t`, `rolinherit=t`, `rolbypassrls=f` |
| `bytemoot_migrator` | `rolsuper=f`, `rolcreaterole=f`, `rolcreatedb=f`, `rolcanlogin=t`, `rolinherit=t`, `rolbypassrls=f` |
| 三张防篡改审计表 (`siteconfig_change_log` / `escrow_event` / `economy_ledger`) | `tableowner = bytemoot_schema_owner` |
| 四个防护函数 (`bytemoot_is_audit_maintenance_authorized` 及三表 guard 触发器函数) | `owner = bytemoot_schema_owner` |

- 负向与正向边界实测结果（Staging）：
  - `bytemoot_app` 执行 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'` 后尝试 `UPDATE` 或 `DELETE public.siteconfig_change_log` -> `ERROR: permission denied for table siteconfig_change_log`；
  - `bytemoot_app` 执行 `TRUNCATE public.economy_ledger` -> `ERROR: permission denied for table economy_ledger`；
  - `bytemoot_app` 执行 `SET ROLE bytemoot_audit_maintenance` / `SET ROLE bytemoot_schema_owner` -> `ERROR: permission denied to set role ...`；
  - `bytemoot_app` 执行 `ALTER TABLE public.siteconfig_change_log DISABLE TRIGGER ALL` -> `ERROR: must be owner of table siteconfig_change_log`；
  - `bytemoot_app` 尝试在 `pg_temp` 构造同名函数绕过 -> `ERROR: permission denied to create temporary tables in database "bytemoot"`；
  - `bytemoot_audit_operator` 未设置事务 GUC 直接 `DELETE` -> `ERROR: siteconfig_change_log is append-only (operation DELETE forbidden)`；
  - `bytemoot_audit_operator` 在同一事务内执行 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'` 后 `DELETE 1`，并以 `ROLLBACK` 干净回滚，零修改线上数据。

### 4.2 GitHub Actions CI 回归记录

针对核心代码修复提交 `81180e9`（`feat/ui-vercel-geek`），全部 3 条 CI Workflow 均以 `success` 通过：

| Workflow 名称 | Run ID | 结果 | 核心验证产出 |
| --- | --- | --- | --- |
| `Specification baseline check` | `47943738445` | `success` | `SPEC CHECK PASS: 28 docs; 38 tables; 380 fields; 76 test cases; links/guidance present` |
| `Docker infrastructure static checks` | `47943738399` | `success` | `DOCKER STRUCTURE PASS: required files, isolation and release guards present`；`check_compose_network.py --tls --oauth --mail --r2 --pitr --db-roles` 四组配置检查全部通过 |
| `Application foundation` (`application` Job) | `47943738419` (`147063659234`) | `success` | `314 passed, 4 skipped, 1 warning in 29.16s`（含 9 场景 PostgreSQL 隔离与负向防篡改单测与全 20 路由 UX 文案单测）；性能基准 `4 passed, 1 warning in 37.62s`；逻辑备份恢复演练 `Restore drill passed in 7.34s after dump creation.`；PITR 演练 `PITR passed in 1.59s from recovery startup (role memberships intact).`；`pip-audit` `No known vulnerabilities found`；Trivy OS `debian 13.8` 高危/严重漏洞 `0` |
| `Application foundation` (`e2e-playwright` Job) | `47943738419` (`147063659746`) | `success` | `E2E PASS: chromium` / `firefox` / `webkit`，`ALL PLAYWRIGHT E2E ENGINES PASSED: chromium, firefox, webkit`（覆盖全部 20 条 `/console/*` 路由） |

### 4.3 Staging 全量 20 路由真实浏览器验收截图清单

使用 Chromium 针对 `https://202.182.108.7` 完成全量 20 条后台管理路由桌面端浅色（`1280x800`）、8 条核心页面桌面端深色（`1280x800`）及移动端（`375x812` 与 `320x568`）真实浏览器遍历，输出摘要：`totalRoutes: 20`、`consoleErrors: []`、`pageErrors: []`、`httpErrors: []`、`overflow320: false`、`routesWithIssues: []`。验收用临时超级管理员在结束后立即删除并核实 `CLEANUP_DELETED=1`、`USER_COUNT_AFTER=2`。

所有 37 张验收截图保存在会话产物目录 `staging-rc4-p2-screenshots/`，清单如下：
- **桌面浅色全覆盖（20 张）**：`01-dashboard-light.png`、`02-reauth-light.png`、`03-settings-light.png`、`04-security-light.png`、`05-oauth-light.png`、`06-email-light.png`、`07-users-light.png`、`08-user-detail-light.png`、`09-economy-light.png`、`10-nodes-light.png`、`11-topics-light.png`、`12-replies-light.png`、`13-reports-light.png`、`14-escrow-light.png`、`15-lotteries-light.png`、`16-media-light.png`、`17-announcements-light.png`、`18-directory-light.png`、`19-audit-light.png`、`20-system-light.png`。
- **桌面深色关键页面（8 张）**：`01-dashboard-dark.png`、`04-security-dark.png`、`05-oauth-dark.png`、`06-email-dark.png`、`07-users-dark.png`、`14-escrow-dark.png`、`19-audit-dark.png`、`20-system-dark.png`。
- **移动端窄屏关键页面（9 张）**：`01-dashboard-mobile-320.png`、`01-dashboard-mobile-375.png`、`04-security-mobile-375.png`、`05-oauth-mobile-375.png`、`06-email-mobile-375.png`、`07-users-mobile-375.png`、`14-escrow-mobile-375.png`、`19-audit-mobile-375.png`、`20-system-mobile-375.png`。
- 视觉复核确认：`.c-badge` 增加 `white-space: nowrap` 后 375px 窄屏状态徽章单行展示不再断字；深/浅色对比度正常；「技术详情」折叠区默认收起，界面术语统一且无内部工程代号外露。

---

## 5. 待站点所有者确认事项（边界保持不变）

1. **法律文档 12 项未决运营主体事实**：继续以 `v1.0-draft` 草案形式保留于 `/terms/`、`/privacy/`、`/about/`、`/partners/`。
2. **实际资金托管功能**：继续保持 `BYTEMOOT_ESCROW_CUSTODY_ENABLED=False` 默认门禁，未获法律及支付合规授权前绝不开放真实下单与放款。
3. **正式发布与独立归档操作人启用**：生产合并 `main`、打正式 Tag 及生产部署需待所有者显式批准；若需启用独立归档运维账号 `bytemoot_audit_operator`，由运维通过 Secrets 目录注入 `db_audit_password` 并重跑 `deploy/pg-harden-roles.sh` 即可激活。
