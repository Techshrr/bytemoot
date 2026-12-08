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

> **容器与脚本零凭证暴露隔离**：
> - `compose.yaml` 与 `compose.mail.yaml` 已将 `web`、`notification-worker`、`mail-worker` 切换为仅挂载 `db_app_password`（不再挂载超级用户密码 `db_password`），开启 `compose.db-roles.yaml` 后彻底杜绝运行时容器接触数据库超级密码。
> - [`deploy/pg-harden-roles.sh`](../deploy/pg-harden-roles.sh) 严禁使用 `-v` 传递任何密码或拼接明文口令入 SQL/GUC：由宿主机 `python3` 按路径直读 Secret 文件派生符合 RFC 7677 的 `SCRAM-SHA-256$4096:...` 不可逆校验码，在 `BEGIN; SET LOCAL log_statement = 'none'; SET LOCAL log_min_duration_statement = -1;` 事务内通过标准输入 `COPY pg_temp._bytemoot_role_creds FROM STDIN` 写入 `ON COMMIT DROP` 事务临时表，再由 `DO $$` 变量引用设密并 `TRUNCATE` 清除，杜绝 `ps`、Docker exec 元数据及 PostgreSQL 语句日志中出现口令或校验码。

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
| 10 | 校验 [`deploy/pg-harden-roles.sh`](../deploy/pg-harden-roles.sh) 零 CLI/GUC 明文传密、RFC 7677 测试向量精确匹配，以及通过 `COPY STDIN` 写入 `SCRAM-SHA-256` 校验码后 `psycopg` 真实明文鉴权与错密拒绝 | 全部通过 | `tests/test_deploy_scripts.py` + `test_scram_sha256_verifier_copy_stdin_authenticates_real_postgres_role` |

---

## 3. P2 · 超级管理后台全量产品文案与 UX 审查总结

依据新制定的 [`docs/33-CONSOLE-UX-CONTENT-GUIDELINES.md`](../docs/33-CONSOLE-UX-CONTENT-GUIDELINES.md)，完成了 `/console/*` 全部 **20 条路由**、视图反馈、[`console_tags.py`](../apps/console/templatetags/console_tags.py)、[`secrets.py`](../apps/siteconfig/secrets.py)、[`runtime.py`](../apps/siteconfig/runtime.py)、[`diagnostics.py`](../apps/console/diagnostics.py) 及确认弹窗的端到端中文产品化改造：
- 消除 `S0`、`ADR-*`、`SecretProvider`、`Secret`、`ChangeLog`、`LedgerEntry`、`Outbox`、`Siteverify`、`Django ORM`、`Runtime Config`、`PostgreSQL`、`Redis`、`Docker`、裸状态枚举及环境变量名等内部开发术语在常规管理员视觉主界面的出现；
- 最终核查并迁移仪表盘「第三方服务状态」主表中原先直接显示的 `SMTP Host:Port` 与 `R2 存储桶名称` 至卡片底部默认折叠的 `.c-tech-details`（`技术详情（服务端连接与存储参数）`），确保普通管理员仅见清晰中文状态与引导文案；
- 新增全量自动化内容审查单测 [`tests/test_console_ux_copy.py`](../tests/test_console_ux_copy.py) 遍历全 20 条路由强制断言禁止词汇及 `localhost:587` 均不在主界面正文出现，且必选中文规范文案与折叠区技术参数齐全；
- 扩展 [`tests/e2e/run_playwright_e2e.cjs`](../tests/e2e/run_playwright_e2e.cjs) 在 Chromium / Firefox / WebKit 三引擎遍历全部 20 条管理路由核验零报错、零横向溢出。

---

## 4. 全量 CI 回归与授权 Staging 实测证据

> 以下记录均以最终代码提交 `88350bc` 及其后文档收口后的实际执行命令及输出为依据。

### 4.1 Staging 暴露核查、凭证轮换与全服务角色验证（`202.182.108.7`）

- **整改前历史记录核查**：
  - 核查主机 `/root/.bash_history`、`docker inspect`、`journalctl -u docker`：含口令关键词匹配数均为 `0`；
  - 核查此前旧脚本执行失败时的 `bytemoot-staging-postgres-1` 容器日志：因首次未抑制 `bytemoot._pw` 报错回显曾留存 `pw_guc=3`、`upper_password=6`；已通过重建 `postgres` 容器（保留持久化数据卷）彻底清除旧容器标准日志，并轮换全部 3 个 Staging 数据库角色口令。
- **轮换后部署与零日志泄露核查**：
  1. 在 `/etc/bytemoot-staging/secrets/` 重新生成 3 个随机 64 位十六进制口令文件 `db_app_password`、`db_migrator_password`、`db_audit_password`（均 `65 bytes`，权限 `0444`，目录权限 `0700`，未修改任何生产凭证）；
  2. 执行改造后的零明文传密 `bash deploy/pg-harden-roles.sh --env-file .env.staging` 完成无输出设密；
  3. 核查重建并执行设密后的全新 `bytemoot-staging-postgres-1` 容器日志：`FRESH_PG_LOG_COUNTS: {'pw_guc': 0, 'alter_role': 0, 'set_config': 0, 'scram_literal': 0, 'upper_password': 0, 'errors': 0}`，全部测试结束复查仍保持 `pw_guc=0, alter_role=0, set_config=0, scram_literal=0, upper_password=0`。
- **四大运行身份实测（轮换后凭证）**：
  - **`web` (`bytemoot-staging-web-1`)**：`https://202.182.108.7/healthz` 返回 `200`；`/run/secrets/` 仅挂载 `db_app_password`（无 `db_password`/`db_migrator_password`）；运行时连接 `('bytemoot_app', 'bytemoot_app')`；
  - **`notification-worker` (`bytemoot-staging-notification-worker-1`)**：运行时连接 `('bytemoot_app', 'bytemoot_app')`，正常查询 `notifications_outbox_event`；
  - **`mail-worker`（`compose.mail.yaml` + `compose.db-roles.yaml` 一次性隔离验证，使用内存临时 `smtp_password` 退出即销毁）**：解析配置 `DB_USER: bytemoot_app`、`DB_PASSWORD_FILE: /run/secrets/db_app_password`，挂载列表 `['db_app_password', 'django_secret_key', 'smtp_password']`，容器内连接 `('bytemoot_app', 'bytemoot_app')`；
  - **`migrator`（`compose.db-roles.yaml` `--profile migration`）**：执行 `python manage.py migrate --check` 退出码 `0`（无待应用迁移），容器内连接 `('bytemoot_migrator', 'bytemoot_schema_owner')`（自动切换为表所有者角色执行 DDL）。
- **负向与正向边界复测（使用轮换后凭证）**：
  - `bytemoot_app` 设维护 GUC 后 `UPDATE` / `DELETE` -> `ERROR: permission denied for table siteconfig_change_log`（`rc=3`）；
  - `bytemoot_app` 执行 `TRUNCATE public.economy_ledger` -> `ERROR: permission denied for table economy_ledger`（`rc=3`）；
  - `bytemoot_app` 执行 `SET ROLE bytemoot_audit_maintenance` / `bytemoot_schema_owner` -> `ERROR: permission denied to set role ...`（`rc=3`）；
  - `bytemoot_app` 执行 `ALTER TABLE public.siteconfig_change_log DISABLE TRIGGER ALL` -> `ERROR: must be owner of table siteconfig_change_log`（`rc=3`）；
  - `bytemoot_app` 尝试在 `pg_temp` 创建伪造函数 -> `ERROR: permission denied to create temporary tables in database "bytemoot"`（`rc=3`）；
  - `bytemoot_audit_operator` 无 GUC 直接 `DELETE` -> `ERROR: siteconfig_change_log is append-only (operation DELETE forbidden)`（`rc=3`）；
  - `bytemoot_audit_operator` 在同一事务内执行 `SET LOCAL bytemoot.allow_audit_maintenance='on'` 后 `DELETE 1` 并立即 `ROLLBACK`（`rc=0`，零污染线上数据）。

### 4.2 GitHub Actions CI 回归与 `4 skipped` 测试逐项审查（提交 `88350bc`）

针对最终代码提交 `88350bc`（`feat/ui-vercel-geek`），全部 3 条 CI Workflow 均以 `success` 通过：

| Workflow 名称 | Run ID | 结果 | 核心验证产出 |
| --- | --- | --- | --- |
| `Specification baseline check` | `47996653058` | `success` | `SPEC CHECK PASS: 28 docs; 38 tables; 380 fields; 76 test cases; links/guidance present` |
| `Docker infrastructure static checks` | `47996653003` | `success` | `DOCKER STRUCTURE PASS: required files, isolation and release guards present`；`check_compose_network.py --tls --oauth --mail --r2 --pitr --db-roles` 四组配置检查全部通过 |
| `Application foundation` (`application` Job) | `47996653005` (`147241542417`) | `success` | 默认测试集 `317 passed, 4 skipped, 1 warning in 31.03s`；性能基准专项 `4 passed, 1 warning in 35.54s`；逻辑备份恢复演练 `Restore drill passed in 6.73s after dump creation.`；PITR 演练 `PITR passed in 0.40s from recovery startup (role memberships intact).`；`pip-audit` `No known vulnerabilities found`；Trivy OS 与库漏洞阻断门零高危/严重漏洞 |
| `Application foundation` (`e2e-playwright` Job) | `47996653005` (`147241542709`) | `success` | `E2E PASS: chromium` / `firefox` / `webkit`，`ALL PLAYWRIGHT E2E ENGINES PASSED: chromium, firefox, webkit` |

#### `317 passed, 4 skipped` 中 4 个被跳过测试的完整清单

默认 `uv run --locked pytest` 阶段被跳过的 4 个测试全部来自压测/性能基准模块（另有 `tests/test_deploy_scripts.py::test_deploy_scripts_bash_syntax_and_fail_closed_guards` 的 `@pytest.mark.skipif(not BASH)` 在 Linux CI 与本地 Windows Git Bash 均已实际执行通过，未跳过）：

| 测试全名 | 跳过条件 | 跳过原因与安全影响 | 实际补齐执行情况 |
| --- | --- | --- | --- |
| `tests/test_community_performance.py::test_community_performance_baseline[small]` | `BYTEMOOT_COMMUNITY_BENCH != "1"` | 1,000 主题社区列表/详情 P50/P95/P99 与并发压测（`opt-in benchmark`），需启动 `live_server` 并构造大批量合成数据，避免阻塞常规功能测试反馈环；**无安全回归影响** | 已在同一 CI Job `147241542417` 下一步 `Run opt-in community & search performance benchmarks` 设置 `BYTEMOOT_COMMUNITY_BENCH=1` **实际执行通过** |
| `tests/test_community_performance.py::test_community_performance_baseline[target]` | 同上 | 10,000 主题目标规模并发性能基准（`opt-in benchmark`）；**无安全回归影响** | 同上，**已在 CI 实际执行通过** |
| `tests/test_community_performance.py::test_community_performance_baseline[stress]` | 同上 | 100,000 主题压力规模并发性能基准（`opt-in benchmark`）；**无安全回归影响** | 同上，**已在 CI 实际执行通过** |
| `tests/test_search_performance.py::test_search_performance_baseline` | `BYTEMOOT_SEARCH_BENCH != "1"` | 10,000 主题多线程全文检索延迟基准（`opt-in benchmark`），默认使用独立环境标记避免拖慢常规单测；**无安全回归影响**（可选 pg_trgm 分支 `BYTEMOOT_SEARCH_TRIGRAM=1` 用于选配 PostgreSQL trigram 扩展回归） | 已在同一 CI Job `147241542417` 设置 `BYTEMOOT_SEARCH_BENCH=1` **实际执行通过**（4 个基准测试合并结果为 `4 passed, 1 warning in 35.54s`） |

### 4.3 Staging 全量 20 路由真实浏览器回归（`f86d557`/`88350bc`）

使用 Chromium 针对 `https://202.182.108.7` 完成全量 20 条后台管理路由桌面端浅色（`1280x800`）、8 条核心页面桌面端深色（`1280x800`）及移动端（`375x812` 与 `320x568`）真实浏览器遍历，输出摘要：`totalRoutes: 20`、`consoleErrors: []`、`pageErrors: []`、`httpErrors: []`、`overflow320: false`、`routesWithIssues: []`（包含硬断言验证仪表盘可见正文不包含 `localhost:587` 及 `bytemoot-backups`，而默认折叠的 `.c-tech-details` 保留连接参数）。验收用临时超级管理员在结束后立即删除并核实 `CLEANUP_DELETED=1`、`USER_COUNT_AFTER=2`。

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
