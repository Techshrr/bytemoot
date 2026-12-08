# ByteMoot v1.0 · 站点设置与后台管理

## 1. 后台范围与底线
Django Admin 保持禁用；系统采用自研独立超级管理后台（`apps/console` 挂载于 `/console/*`，兼容既有 `/manage/*`），遵循 `ADR-012` 与 `ADR-034` 分层配置架构，不存储也不回显任何环境变量或 Secret 文件中的敏感密钥，禁止任意底层模型直改（如绕过 `RegistrationService`、钱包账本或担保状态机）。所有敏感操作执行服务端超管校验、近期密码重认证、防重复提交、CSRF、Redis 限流、二次确认与脱敏 `ChangeLog` 审计。

## 2. 站点设置规范

| 设置键 / 存放处 | 初始值 | 允许修改者 | 生效语义 |
|---|---|---|---|
| `registration_policy.mode` | `CLOSED`（默认拒绝新注册；配置完成后选择 OPEN 或 INVITE_ONLY） | Superadmin | OPEN / INVITE_ONLY / CLOSED；影响所有新账号 |
| `registration_policy.email_signup_enabled` | `true` | Superadmin | 只影响新邮箱注册 |
| `registration_policy.google_signup_enabled` | `false`（配置及 OAuth 真回调验证后开启） | Superadmin | 只影响新 Google 注册 |
| `registration_policy.github_signup_enabled` | `false`（配置及 OAuth 真回调验证后开启） | Superadmin | 只影响新 GitHub 注册 |
| `site_settings.site_name` | `ByteMoot` | Admin | 页面、SEO、邮件展示名 |
| `site_settings.site_description` | `A community for builders and tech enthusiasts.` | Admin | 首页说明，可本地化 |
| `site_settings.default_locale` | `zh-hans` | Admin | 默认语言，不限制以后多语言 |
| `site_settings.maintenance_mode` | `false` | Superadmin | 对访问实施维护提示；与 CLOSED 不同 |
| `site_settings.robots_indexing_enabled` | `false`（测试环境固定 false） | Admin（生产环境） | 生产开放前经 SEO 检查开启 |

**禁止把 OAuth Client Secret、SMTP 密码、Django SECRET_KEY 或数据库密码放可编辑的站点设置表。** 密钥只能走部署环境的 Secret 配置。生产环境与 staging 不能共用 Google/GitHub OAuth 应用或回调 URI。

## 3. 邀请管理面板
- 管理员可创建随机邀请码、指定总使用次数（默认 1）、失效时间、可选绑定邮箱、内部备注。
- 原始邀请码只在创建成功时显示一次；重新访问仅可看到掩码/尾号、使用次数、状态、创建者和核销记录。
- 可撤销未用完邀请码，但撤销**不反向撤销已经成功注册的账户**；处罚账户应使用单独的审核流程。
- 支持按邀请码状态、创建人和日期过滤；只有管理员能访问使用记录；不得公开用户注册邮箱。
- 邀请码绑定邮箱的比较采用规范化和 HMAC；审计显示被核销用户 ID 而非明文 token。
- 批量生成应具备数量上限、二次确认、权限审查、审计与节流。

## 4. 角色权限矩阵

| 操作 | 访客 | 用户 | 节点版主 | Admin | Superadmin |
|---|---|---|---|---|---|
| 查看公开主题 | ✓ | ✓ | ✓ | ✓ | ✓ |
| 发表主题/回复 | × | 合规时✓ | 合规时✓ | ✓ | ✓ |
| 编辑/删除自身内容 | × | 按窗口规则✓ | 按窗口规则✓ | 按窗口规则✓ | 按窗口规则✓ |
| 节点内容审核 | × | × | 授权范围✓ | ✓ | ✓ |
| 全站封禁用户 | × | × | × | 审批后✓ | ✓ |
| 生成/撤销邀请码 | × | × | × | 授权后✓ | ✓ |
| 调整注册模式 | × | × | × | × | ✓ |
| 变更 OAuth/SMTP 凭证 | × | × | × | × | 部署流程专属 |
| 导出个人数据 | 自身无账户 | 自身✓ | 本人数据✓ | 需审批的受限导出 | 需审批的受限导出 |
| 修改/授予系统管理员 | × | × | × | × | ✓ + 二次确认 |

注：用户拥有内容不等于永远可编辑/删除（例如已锁定、审核中、依法保留）；真正的数据主体访问/删除权利通过单独的隐私流程实现。

## 5. 操作审计
`siteconfig_change_log` 必须记录：操作者、动作、旧值摘要、新值摘要、原因、时间、请求关联 ID。记录敏感变更如注册模式、注册渠道开关、权限赋予/回收、邀请撤销及账号封禁。审计日志只允许追加，删除需受控留存策略。

## 6. 禁止的默认行为
- 通过 Django Admin 直接任意改写 `invitation.uses`、验证码有效性或社交身份关系。
- 为“方便注册”临时绕过服务端统一策略。
- 禁用某登录渠道而不考虑只绑定该渠道的现有用户。
- 任意持久保存 OAuth token、第三方完整用户 JSON、真实原始 IP 或多余的个人信息。

---

## 7. FINAL 管理员设置补充

增加可配置的风险政策**声明型配置**而不是可执行任意脚本：匿名读缓存时长、敏感操作频率预算、上传尺寸/类型、搜索开关、站点通知等，经角色审批、限值检查和审计后才能修改。生产密钥不在此类设置中；风险阈值变更须有回滚值和影响范围。参见 [22](22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md)、[24](24-OBSERVABILITY-SLO-AND-RUNBOOKS.md)。
