# 32 · ByteMoot RC.4 最终收口安全审计与独立验收报告

**研发基线**：`feat/ui-vercel-geek`（核心代码与回归基线 `715fb85` / `e030c8e`）  
**状态**：所有核心代码审计发现已完成整改、全量 CI（含原 4 项性能基准）及授权 Staging 测试机（`202.182.108.7`）真实浏览器验收已通过；**生产发布与实际资金托管仍处于等待所有者合规确认与明确授权门禁状态**，未合并 `main`、未建发布 Tag、未部署生产环境。

---

## 1. 最终独立安全审计发现与整改证据

| 编号 | 风险域 | 审计发现 | 整改实现与文件定位 | 自动化验证用例 |
|---|---|---|---|---|
| **AUD-01** | 出站 SSRF / DNS Rebinding TOCTOU | `diagnostics.py` 校验 `getaddrinfo` 后仍将主机名交由 `get_connection()` / `urllib` 二次解析；`MailService` 正常发信路径缺少 Pinned-IP 与 SSRF 防护；IPv4-mapped IPv6（如 `::ffff:127.0.0.1`）未拆包检查。 | 新建 [`common/net_safety.py`](../common/net_safety.py)（`is_forbidden_ip` 递归拆包 IPv4-mapped IPv6、`PinnedSMTP`/`PinnedSMTP_SSL`/`PinnedSMTPEmailBackend` 直接连已校验 `pinned_ip` 并用原始域名作 TLS SNI 与证书校验、`PinnedHTTPSConnection` + `NoRedirectHandler`）；加固 [`apps/notifications/mail.py`](../apps/notifications/mail.py)、[`apps/console/diagnostics.py`](../apps/console/diagnostics.py) 与 [`apps/accounts/turnstile.py`](../apps/accounts/turnstile.py)。 | `test_ssrf_and_dns_rebinding_protection_in_diagnostics`<br>`test_pinned_smtp_connects_to_resolved_ip_with_original_sni_hostname`<br>`test_mail_service_enforces_ssrf_and_pinned_ip_on_normal_delivery` |
| **AUD-02** | SMTP 主机切换导致凭证外泄 | 部署级 `SMTP_PASSWORD` 在修改后台 `smtp_host` 后可能被发往未经授权的第三方服务器。 | 在 [`config/settings/base.py`](../config/settings/base.py) 引入 `SMTP_ALLOWED_HOSTS`；在 [`apps/siteconfig/runtime.py`](../apps/siteconfig/runtime.py) 增加 `is_smtp_host_authorized_for_deploy_secret()`；在 [`apps/siteconfig/services.py`](../apps/siteconfig/services.py) 保存拦截；在 `MailService` 与 `run_smtp_diagnostic` 运行时双拦截并标注 `STATE_MISCONFIGURED` / `BLOCKED`。 | `test_smtp_host_change_blocks_deploy_password_exfiltration` |
| **AUD-03** | 动态配置缓存并发覆盖竞态 | 原单键 `cache.set(RUNTIME_CACHE_KEY, ...)` 在多 Worker 并发下，慢读取 Worker A 会在 Worker B 写入新配置后将旧快照回写覆盖，造成安全配置“回弹”；`set_maintenance` CLI 未递增版本也未失效缓存。 | [`apps/siteconfig/runtime.py`](../apps/siteconfig/runtime.py) 改用递增 Epoch 隔离键 `bytemoot:runtime_config:epoch:v2` + 回写前 CAS 双检（`epoch_after == epoch_before`）+ `cache.add` 不可覆盖；Redis 故障降级实时直读 PostgreSQL；修复 [`set_maintenance.py`](../apps/siteconfig/management/commands/set_maintenance.py) 版本号递增与 `on_commit` 失效。 | `test_runtime_config_epoch_prevents_stale_cache_overwrite_race`<br>`test_runtime_config_redis_outage_falls_back_to_postgresql_realtime` |
| **AUD-04** | 维护模式登录 / OTP 绕过风险 | 原 `MaintenanceMiddleware` 放行 `/accounts/login/code/`，导致维护期间普通用户仍可触发 OTP Outbox 发信并验证登录；普通成员在 `/accounts/login/` 仍执行标准认证。 | [`apps/web/middleware.py`](../apps/web/middleware.py) 移除 `login-code` 白名单；[`apps/web/views.py`](../apps/web/views.py) 在 `sign_in` 维护态下仅允许活跃超管认证并自动跳转 `/console/`，非超管直接等时拒签返回 503；`sign_in_code` 入口纵深返回 503；[`maintenance.html`](../apps/web/templates/web/maintenance.html) 仅为已登录活跃超管显示后台恢复入口。 | `test_maintenance_mode_blocks_member_login_and_otp_allows_su_logout_recovery` |
| **AUD-05** | 诊断工具虚假就绪语义 | 原 OAuth / Turnstile / R2 仅配置存在即可能反馈“已就绪”，未清晰区分端点可达、凭证有效与业务实测成功；本地存储未显著声明未启用 R2。 | [`apps/console/diagnostics.py`](../apps/console/diagnostics.py) 实现六级语义模型（`UNCONFIGURED` / `BLOCKED` / `CONFIG_PRESENT` / `ENDPOINT_REACHABLE` / `CREDENTIAL_VERIFIED` / `FUNCTIONAL_VERIFIED`），在 [`base.html`](../apps/console/templates/console/base.html) 展示验证深度徽章与适用边界 `limitation`。 | `test_diagnostic_four_level_semantics_no_false_ready` |
| **AUD-06** | 后台缺陷、死表单与误记录事件 | `email.html`“重试全部失败任务”含空隐藏密码导致未重认证必败；`views_core.py` 统计未读通知误用 `is_read`（实际字段 `read_at`）导致 `/console/email/` 500；`reauth` 失败错误写入 `SecurityEvent(LOGIN_SUCCEEDED)`；`site.maintenance_mode` 顶栏标记缺失；列表缺分页。 | 修正 `Notification.read_at__isnull=True`；`email.html` 改用可见密码输入与 Outbox 筛选分页；`reauth` 失败写入 `ChangeLog(subject="console_reauth_failed")`；[`context_processors.py`](../apps/web/context_processors.py) 透传 `maintenance_mode`；补齐全部后台列表页分页与 `lotteries` 实际中奖人数统计；[`site.css`](../apps/web/static/web/site.css) 修复 320px 超管长用户名折行。 | `test_reauth_enforcement_ttl_and_csrf_protection`<br>`test_console_security_invites_oauth_and_email_ops`<br>Staging 真实 Chrome 320px 验收 |
| **AUD-07** | 未合规前开放实际资金托管 | 在《服务条款》运营主体与资金通道尚未正式签发确认前，担保交易中心支持直接发起托管单与流转确认。 | [`apps/escrow/services.py`](../apps/escrow/services.py) 引入 `ESCROW_CUSTODY_ENABLED`（默认 `False`）并在服务入口硬门禁；在 [`escrow_hub.html`](../apps/web/templates/web/escrow_hub.html)、[`escrow_detail.html`](../apps/web/templates/web/escrow_detail.html)、[`topic_detail.html`](../apps/web/templates/web/topic_detail.html) 与 [`console/escrow.html`](../apps/console/templates/console/escrow.html) 显著警示“实际资金托管暂未开放”。 | `test_escrow_custody_disabled_by_default_blocks_service_and_web` |
| **AUD-08** | 审计与账本缺少数据库级防篡改 | 此前 `ChangeLog`、`EscrowEvent`、`LedgerEntry` 仅靠 ORM/界面只读约定，无法防范越过服务层的 SQL `UPDATE`/`DELETE`。 | 新增 3 个可逆数据库触发器迁移（见第 2 节）。 | `test_append_only_database_triggers_block_update_and_delete`<br>CI `drill_database_restore.py` & `drill_pitr.py` |

---

## 2. 数据库层防篡改评估与兼容/恢复方案

### 2.1 防篡改实现方案（零表结构破坏，保持 38 表 / 380 字段）

| 受保护数据表 | 新增可逆迁移 | 触发器保护规则 | 合法兼容通道 |
|---|---|---|---|
| `siteconfig_change_log` | [`apps/siteconfig/migrations/0007_append_only_changelog_trigger.py`](../apps/siteconfig/migrations/0007_append_only_changelog_trigger.py) | `BEFORE UPDATE OR DELETE`；拦截一切常规修改与删除（抛出 PostgreSQL `ERRCODE = '55000'`）。 | 允许外键合法 `ON DELETE SET NULL`（仅当 `actor_id` 变更为 `NULL` 且 `id, subject, old_values, new_values, reason, request_id, created_at` 全部 `IS NOT DISTINCT FROM` 时放行）；受控冷归档须事务内显式执行 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'`。 |
| `escrow_event` | [`apps/escrow/migrations/0003_append_only_escrow_event_trigger.py`](../apps/escrow/migrations/0003_append_only_escrow_event_trigger.py) | `BEFORE UPDATE OR DELETE`；全面拒绝 `UPDATE` 与 `DELETE`。 | 仅限受控事务内 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'`（由已审核运维归档脚本当且仅当独立备份后执行）。 |
| `economy_ledger` | [`apps/economy/migrations/0003_append_only_ledger_trigger.py`](../apps/economy/migrations/0003_append_only_ledger_trigger.py) | `BEFORE UPDATE OR DELETE`；全面拒绝 `UPDATE` 与 `DELETE`。 | 仅限受控事务内 `SET LOCAL bytemoot.allow_audit_maintenance = 'on'`；业务补正统一通过追加 `ADMIN_ADJUST` 冲正流水实现。 |

### 2.2 备份、迁移回滚与 PITR 兼容性证明

1. **逻辑备份与恢复（`pg_dump -Fc` + `pg_restore`）**：`pg_restore` 严格在导入 `DATA` 阶段结束后，于 `POST-DATA` 阶段创建函数与触发器，历史数据导入零阻碍。CI 已在 `e030c8e` 上以 `Restore drill passed in 6.68s after dump creation.` 实测通过（`715fb85` 为 `6.60s`）。
2. **持续 WAL 与 PITR（`pg_basebackup` + WAL 回放）**：物理块复制与 WAL 重演正常恢复触发器定义，且已在 CI `715fb85` 与 `e030c8e` 上连续以 `PITR passed in 0.34s from recovery startup.` 实测通过。
3. **Django 迁移可逆性**：3 个迁移均提供完整 `reverse_sql`（`DROP TRIGGER IF EXISTS ...; DROP FUNCTION IF EXISTS ...;`），可执行 `python manage.py migrate <app> <prev_migration>` 无损回退。
4. **独立审计归档演进建议**：生产高安全等级建议在宿主机层面将 `pg_audit` 或定期 `siteconfig_change_log` / `economy_ledger` 只读增量导出写入对象存储（开启 Object Lock WORM 锁），以进一步防范宿主机高权限 DBA 误操作。

---

## 3. 超级管理后台（`/console/*`）完整功能覆盖矩阵

> 全部 20 条路由均统一受 `console_required()`（校验 `is_authenticated and is_active and status == ACTIVE and is_superuser`）、`Same-Origin Referrer-Policy`、`no-store`、`X-Robots-Tag: noindex, nofollow`、CSRF 及 Redis `auth_budget` 速率限制保护；全部写操作及敏感诊断触发器均要求 15 分钟近期重认证或当前管理员密码校验，禁止依赖菜单隐藏。

| 模块域 | 路由入口 | 核心业务能力与所属领域服务 | 审计事件 (`ChangeLog.subject`) | 本阶段修复 / 验证状态 |
|---|---|---|---|---|
| 概览仪表盘 | `/console/` | 真实统计 KPI（成员/主题/举报/争议担保/Outbox）、外部集成**配置态**总览、待审举报、近期 `ChangeLog` | 只读（`console_access_denied` 拦截非超管） | **PASS**（已修正配置态标题防误导；Chrome Light/Dark & Mobile 实测） |
| 管理员重认证与安全事件 | `/console/reauth/` | 15 分钟重认证窗口签发、失败 403 拒签、近期重认证审计日志 + 脱敏 `SecurityEvent` | `console_reauth`, `console_reauth_failed` | **PASS**（修复失败误写 `LOGIN_SUCCEEDED` Bug；Staging 403+302 实测） |
| 全站品牌与 SEO | `/console/settings/` | 站点名称/描述/关键词/页脚/`legal_version`/维护模式/SEO 开关、乐观锁冲突保护、历史快照安全回滚（`update_site_settings` / `rollback_site_settings`） | `site_settings` | **PASS**（修复维护态顶栏提示丢失；Staging 修改保存与「恢复此快照」实测） |
| 注册策略、邀请与 Turnstile | `/console/security/` | S0 注册策略（`CLOSED`/`INVITE_ONLY`/`OPEN`）、分渠道开关、Secret 只读托管状态、邀请码签发（单次展示明文）与撤销（`issue` / `revoke`）、Turnstile 配置与 **Pinned-IP Siteverify 诊断** | `registration_policy`, `integration_config`, `invitation_issued`, `invitation_revoked`, `diagnostic_turnstile` | **PASS**（补全邀请码分页；新增 Turnstile 分层语义与单测） |
| 第三方 OAuth 登录 | `/console/oauth/` | Google OIDC / GitHub OAuth 开关与 Client ID 管理、Secret 零泄漏托管、回调 URI 与 S0 不变量核验、**Pinned-IP 官方端点连通性探测** | `integration_config`, `diagnostic_oauth` | **PASS**（最高报 `ENDPOINT_REACHABLE` 不虚报凭证有效） |
| SMTP 与邮件/通知队列 | `/console/email/` | 自定义 SMTP 参数与 `SMTP_ALLOWED_HOSTS` 主机绑定校验、6 类 HTML+TXT 邮件模板安全预览、**Pinned-IP 测试发信**、Outbox 状态筛选/分页与单条/批量重试、站内 `Notification` 未读统计 | `integration_config`, `diagnostic_smtp`, `outbox_retry` | **PASS**（修复 `read_at__isnull` 500、批量重试隐藏密码 Bug 与 Outbox 分页） |
| 用户、角色权限与钱包调整 | `/console/users/`<br>`/console/users/<id>/` | 搜索与状态/角色筛选分页；账户停用/恢复（`admin_set_account_status`）、真实全端下线（`revoke_sessions`）、超管授撤（防最后一名超管被撤销）、站级与节点版主角色授权（`admin_set_site_role` / `set_node_moderator`）、幂等钱包增减（`admin_adjust_wallet`） | `account_status`, `force_logout`, `superuser_flag`, `site_role`, `node_moderator`, `wallet_adjust` | **PASS**（`test_last_superuser_protection_and_real_force_logout` + `test_console_operations`） |
| 鸡腿经济与等级体系 | `/console/economy/` | `Wallet` 总额汇总、`LEVEL_TABLE` 等级规则、签到/发帖/兑换参数展示、`LedgerEntry` 类型筛选与分页 | 只读（写操作经用户详情 `admin_adjust_wallet`） | **PASS**（补齐分页导航；`economy.0003` 数据库触发器防篡改） |
| 节点分组与讨论节点 | `/console/nodes/` | 节点分组与讨论版块创建/更新（`save_node_group` / `save_node`，保留历史 Slug 别名互斥保护） | `node_group`, `node` | **PASS**（`test_console_users_economy_nodes_topics_replies_and_reports_ops`） |
| 主题与回复治理 | `/console/topics/`<br>`/console/replies/` | 标题/作者/类型/状态/节点组合筛选与分页；批量置顶/取消置顶/锁定/解锁/隐藏/恢复/移版（`control_topic` / `admin_set_topic_visibility` / `admin_move_topic_node` / `admin_set_reply_visibility`）；直达 `topic-revisions` / `reply-revisions` | `moderation_action`, `topic_moved`, `reply_visibility` | **PASS**（补齐分页导航并保留全量筛选条件） |
| 举报审核队列 | `/console/reports/` | 按 `OPEN`/`TRIAGED`/`RESOLVED`/`REJECTED` 筛选分页；隐藏目标/驳回/撤销隐藏恢复（`review_report` / `restore_report_target`） | `report_reviewed`, `report_restored` | **PASS**（补齐分页导航；事务外键约束修复并通过） |
| 担保交易与版本化费率 | `/console/escrow/` | 全站担保订单筛选分页、专员工作台入口、发布不可变 `EscrowPolicyVersion`（`publish_escrow_policy_version`，不影响历史订单）及合规门禁提示 | `escrow_policy`, `escrow_arbitrated` | **PASS**（增设 `ESCROW_CUSTODY_ENABLED=False` 合规门禁提示与分页） |
| 抽奖活动监管 | `/console/lotteries/` | 状态筛选分页、参与门槛、`winner_count` 与真实数据库 `Count("winners")` 中奖人数对比展示、直达抽奖管理页 | 关联开奖/补抽写入 `lottery_drawn` / `lottery_redrawn` / `lottery_cancelled` | **PASS**（修复中奖人数真实统计与分页） |
| 媒体与 R2 存储巡检 | `/console/media/` | 按用途筛选分页、R2/本地存储配置态与大小格式限制、**只读孤立对象扫描**（区分 `PrivateR2Storage` 读凭证验证与本地存储非 R2 提醒） | `diagnostic_storage` | **PASS**（补齐分页；Staging 实测 R2 `ListObjects` 返回 `CREDENTIAL_VERIFIED`） |
| 公告与商家/友站目录 | `/console/announcements/`<br>`/console/directory/` | 发布全站公告/版本递增切换启停；新增与上下线合作商家/推广/友站条目（与遗留 `/manage/*` 共享同等级重认证与审计保护） | `announcement`, `directory_item` | **PASS**（`test_legacy_manage_endpoints_and_admin_adjust_wallet_guards`） |
| 全局审计与系统运维 | `/console/audit/`<br>`/console/system/` | 按审计域与关键词搜索分页查阅全站 `ChangeLog`；真实展示 PG 版本、迁移记录数、Redis 健康、应用构建版本、S3 备份/PITR 开关、资金托管开关及失败队列重试 | `system_outbox_retry` | **PASS**（Staging 真实展示 PostgreSQL 18.6、`v1.0.1-rc4` 与 76 迁移） |

---

## 4. Pytest `4 skipped` 测试专项核查与 CI 实测结果

在默认 pytest（`312 passed, 4 skipped`）中，存在如下 4 个 `skipif` 用例，无任何测试被删减或弱化：

| 用例定位 | 跳过条件与原因 | 适用条件与安全影响 | 实际补齐执行结果（CI `47801774559`） |
|---|---|---|---|
| `tests/test_community_performance.py::test_community_performance_baseline[small]` | `@pytest.mark.skipif(os.environ.get("BYTEMOOT_COMMUNITY_BENCH") != "1", reason="opt-in benchmark")` | 生成 1,000 篇主题 + 100 条回复并运行多线程压力探针；默认跳过以控单测耗时；开启可验证首页（≤6 SQL）与主题页（≤8 SQL）查询效率与 p95 延迟不退化。 | **PASSED**（已写入 `.github/workflows/application.yml` 独立步骤每次 CI 必跑） |
| `tests/test_community_performance.py::test_community_performance_baseline[target]` | 同上 | 生成 10,000 篇主题进行压测，验证中型数据量下索引命中与响应边界。 | **PASSED** |
| `tests/test_community_performance.py::test_community_performance_baseline[stress]` | 同上 | 生成 100,000 篇主题进行压力测试，确保无 N+1 查询或全表扫描退化。 | **PASSED** |
| `tests/test_search_performance.py::test_search_performance_baseline` | `@pytest.mark.skipif(os.environ.get("BYTEMOOT_SEARCH_BENCH") != "1", reason="opt-in benchmark")` | 生成 10,000 篇中英文混排主题并发测试搜索性能基线与 SQL `EXPLAIN ANALYZE`。 | **PASSED**（4 项共计耗时 `35.17s` 全部通过） |

*(注：另 `tests/test_deploy_scripts.py::test_deploy_scripts_bash_syntax_and_fail_closed_guards` 仅在无 `bash` 的纯 Windows 环境会跳过，在 Ubuntu CI 环境已实际运行通过。)*

---

## 5. 法律文本待所有者确认清单与资金托管合规边界

前台法律与治理页面（`/terms/`、`/privacy/`、`/about/`、`/partners/`）保持 **`v1.0-draft` 草案状态**（`SiteSettings.legal_version = "v1.0-draft"`），严禁擅自声明为正式生效法律文件，亦未编造任何运营主体或法律承诺。所有已识别技术参数（Cookie 名称、PBKDF2 密码哈希、IP `/24` 与 `/48` 掩码、90 天 `SecurityEvent` 留存、`.jsonl` 导出边界、数据库触发器与 `close_own_account` 行为）与源码完全一致。

**待站点所有者审定确认的 12 项未决事项清单：**

1. 运营主体法定全称（个人/企业主体信息）——涉及 `terms.html`、`about.html`
2. 官方合规与一般联系邮箱——涉及 `terms.html`、`about.html`
3. 侵权/DMCA 书面通知受理邮箱或表单入口——涉及 `terms.html`
4. 违规处罚申诉复核受理通道——涉及 `terms.html`
5. 担保资金具体收付款通道、合规托管主体及资金权责说明——涉及 `terms.html`
6. 责任上限与赔偿边界法律约定——涉及 `terms.html`
7. 协议适用法律与争议管辖法院/仲裁机构——涉及 `terms.html`
8. 逾期未激活账户（`PENDING_VERIFICATION`）定期清理具体保留天数——涉及 `privacy.html`
9. 长期管理审计日志（`siteconfig_change_log`）归档留存年限——涉及 `privacy.html`
10. 运维整库全量备份与 WAL 历史片段保留/销毁周期——涉及 `privacy.html`
11. 主动注销（`CLOSED`）后底层历史归档字段彻底清理或脱敏执行周期——涉及 `privacy.html`
12. 商务合作、商家资质审核核验细则及官方申请对接渠道邮箱，以及安全应急/隐私专员联络邮箱——涉及 `privacy.html`、`partners.html`、`about.html`

> **资金托管合规门禁说明**：完成上述 12 项确认及支付托管合规接入之前，部署层保持 `BYTEMOOT_ESCROW_CUSTODY_ENABLED` 未设置（默认 `False`），实际担保交易资金单发起、托管到账、放款与仲裁均由服务端强拒绝。

---

## 6. 自动化 CI 与授权 Staging 真实浏览器验收证据

### 6.1 GitHub Actions CI 回归记录（`feat/ui-vercel-geek`）

- 提交 `e030c8e`（含 320px 移动端页头修复，最新代码基线）完整实跑证据：
  - `Specification baseline check` (`47801774650`): **success**
  - `Docker infrastructure static checks` (`47801774578`): **success**
  - `Application foundation` (`47801774559`): **success**（`application` 2m59s、`e2e-playwright` 6m21s）
    - `ruff check .` & `makemigrations --check --dry-run`：All checks passed!
    - 主单元测试集：`312 passed, 4 skipped, 1 warning in 31.19s`
    - 专项性能基准（原 4 个 skipped）：`4 passed, 1 warning in 35.17s`
    - 容器本地媒体写读校验：`Local media write and readback passed.`
    - PostgreSQL 18 逻辑备份与恢复演练（含 3 张防篡改触发器表）：`Restore drill passed in 6.68s after dump creation.`
    - PostgreSQL 18 WAL PITR 演练：`PITR passed in 0.34s from recovery startup.`
    - 生产镜像 Trivy `os,library` 扫描：CRITICAL = 0，忽略基线之外 `exit-code 0` 通过
    - 三引擎 Playwright E2E（Chromium / Firefox / WebKit）：`ALL PLAYWRIGHT E2E ENGINES PASSED: chromium, firefox, webkit`

- 前序审计修复基线提交 `715fb85` 同样全部通过（`47798666854` / `47798666827` / `47798666799`：`312 passed, 4 skipped` in `29.52s`，benchmarks `4 passed` in `34.31s`，Restore `6.60s`，PITR `0.34s`）。

### 6.2 授权 Staging（`202.182.108.7`）真实浏览器验收与清理核验

1. **部署升级**：拉取最新代码并重建不可变应用镜像 `bytemoot:rc4-ui`，成功执行 `economy.0003`、`escrow.0003`、`siteconfig.0007` 迁移，6 个生产叠层容器全部 Running / Healthy。
2. **真实 Chromium 浏览器验收**（`verify_staging_browser.cjs` 针对 `https://202.182.108.7`）：
   - 匿名浏览 `/`、`/terms/`、`/privacy/`、`/about/`、`/partners/`、`/escrow/`：正常展示“实际资金托管暂未开放（合规确认中）”横幅及 `v1.0-draft` / `【待运营主体确认】` 标签；
   - 普通成员隔离：登录临时成员账号访问 `/console/` 实测拦截返回 **HTTP 403**；
   - 超管操作闭环：浏览器登录 -> `/console/` 浅色与深色切换 -> `/console/reauth/` 输错密码触发 **HTTP 403** 与 `console_reauth_failed` 审计 -> 正确密码重认证解锁 -> `/console/settings/` 修改站点描述并保存 -> 点击「恢复此快照」执行回滚还原原描述 -> `/console/media/` 执行只读 R2 `ListObjects` 巡检返回 `凭证有效（待真实前台流程核验）` -> 遍历全部管理子页与 `/console/system/` 核实无报错与真实系统状态；
   - 多视口响应式：桌面 `1280×800` 及移动端 `375×812`、`320×568` 深/浅色全程 **0 console error、0 非预期 HTTP ≥ 400、0 横向溢出**（验收中主动发现并即时在 `e030c8e` 修复了 320px 下超管长用户名顶栏 `.account-links` 溢出至 348px 的问题并复测通过）。
3. **测试数据清理核实**：
   - 验证脚本结束后删除临时账号 `rc4_verify_su` 与 `rc4_verify_mem` 的钱包、资料、邮箱记录、会话与用户实体（安全保留合规 `ChangeLog` 轨迹且 `actor_id` 自动置 `NULL`），核查确认 `users=2`、`SiteSettings.site_name="ByteMoot"`、`SiteSettings.site_description="极客技术、基础设施测评与可信资源交易社区"`、`maintenance_mode=False`，所有容器健康。

---

## 7. 发布与回滚简要指引（未授权禁止用于生产）

1. **Staging / 预发布升级**：
   - 核实 CI 全绿并先完成数据库全量备份；拉取经审核的目标分支或 digest，执行 `docker compose ... run --rm --no-deps web python manage.py migrate --noinput` 与 `check`，随后滚动重建 `web`, `notification-worker`, `nginx`。
2. **安全回滚**：
   - 若仅回退应用配置（品牌/SEO/策略），优先通过 `/console/settings/`「恢复此快照」或 `set_maintenance` 执行审计回滚，不修改代码。
   - 若需回滚代码版本且涉及本阶段新增的 3 个触发器迁移，需先在新镜像下显式降级：`python manage.py migrate siteconfig 0006 && python manage.py migrate escrow 0002 && python manage.py migrate economy 0002`（或保持兼容触发器不变直接回退兼容代码版本），然后再切换回旧不可变镜像，绝不删除卷或编辑历史迁移。
