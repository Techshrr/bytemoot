# ByteMoot v1.0 · 邮箱 / Google / GitHub 认证实施计划

**阶段**：P2（依赖 P1 的自定义 User 和首迁移）；**状态**：代码集成和第三方真实回调尚未执行。  
**本文件的最高依据**：`03-AUTHENTICATION-AND-INVITES.md` 的 S0 不变量和 `09-ACCEPTANCE-AND-TEST-MATRIX.md` 的 AUTH/SEC 门禁。

## 1. 实施选型与版本冻结

- 使用 Django 官方认证机制 + 经过版本/安全审计并锁定的 `django-allauth`。使用 `allauth.account`、`allauth.socialaccount` 和 Google/GitHub provider；不自行重写 OAuth 2.0/OIDC、安全 token 校验和密码哈希。
- 2026-10 制定本计划时参考 allauth 65.x 的官方配置文档，但**精确版本必须在 P1 锁定后才填入 lock 文件**；升级必须跑完整 AUTH 回归。官方公开 hook 不等于可以任意包裹自带流程后假定原子性。
- 保留 ByteMoot 独立的 `RegistrationPolicy`、`Invitation`、`Redemption`；不能让 Google/GitHub 的“自动注册”选项成为绕过的邀请码捷径。
- 新网站默认 `CLOSED`、Google/GitHub 新注册开关默认为 false。只有渠道真实配置完成、通过测试并经授权，才允许开放。

## 2. 各入口对应的开发文件与责任

| 建议文件 | 核心职责 | 禁止事项 |
|---|---|---|
| `apps/accounts/models.py` | 自定义 User 与账户状态 | 不写邮件投递与邀请核销 |
| `apps/accounts/adapters.py` | allauth AccountAdapter、SocialAccountAdapter | 不能仅靠早期 hook 判断最终注册资格 |
| `apps/accounts/services.py` | 注册编排、账号绑定解绑、状态转换 | 不凭邮箱直接合并外部身份 |
| `apps/invitations/services.py` | HMAC 摘要查找、有效性与原子核销 | 不存明文码，不靠缓存作为资格来源 |
| `apps/siteconfig/services.py` | 模式切换、渠道开关、版本与审计 | 不接受普通用户写入策略 |
| `web/views/auth.py` | 邀请码预收集、表单、回调完成页及错误说明 | 不允许视图直接调用 `User.objects.create` 绕过服务 |
| `tests/auth/` | 邮箱与 OAuth 每个注册/登录/绑定/拒绝路径 | 不只测试正常路径 |

实现前需要对 allauth 所选版本做源码审查，列出所有可能最终保存 `User`、`SocialAccount`、`EmailAddress` 的路径；应以代码/数据库约束和测试保证无绕过。外部 provider 网络调用先完成并验证，**仅本地账户创建事务**进入数据库锁区，避免持锁等待第三方网络。

## 3. 统一注册门禁的不可变时序

```mermaid
flowchart TD
  A[邮箱提交或 OAuth 回调] --> B{是否已绑定合法本地账户?}
  B -->|是| C[按账户状态登录，不要求邀请码]
  B -->|否| D{是否处于已登录用户主动绑定流程?}
  D -->|是且通过重新认证| E[仅绑定 provider subject，不创建账户]
  D -->|否| F[进入新账户创建流程]
  F --> G[验证 email / provider stable subject]
  G --> H{邮箱或外部主体撞已有账户?}
  H -->|是| I[拒绝自动创建/自动合并，提示原账户登录绑定]
  H -->|否| J[数据库事务内锁策略单例行]
  J --> K{当前注册模式与渠道允许?}
  K -->|CLOSED/禁用| L[拒绝创建并回滚]
  K -->|INVITE_ONLY| M[同事务锁定并核验邀请码]
  K -->|OPEN| N[创建 User 与邮箱/社交关联]
  M --> N
  N --> O[同事务核销邀请码和记录 outbox]
  O --> P[提交事务后建立站内会话]
```

**必须实现的细节**：

1. `is_open_for_signup` 仅用于早期阻断；`pre_social_login` 区分已绑定、需主动绑定和新账号；`save_user`/最终创建服务必须覆盖所有写入路径。按锁定版本真实行为确认具体调用顺序，不能照抄伪代码便声称成功。
2. OAuth 跳转前可预收邀请码，但必须在服务端短期受保护会话/安全暂存中关联流程；不能把明文邀请码放 `state`、URL、Referer、第三方参数、JS 本地存储或日志。回调后**再次校验策略和邀请码**。
3. 用 DB 事务与唯一约束保证 `User + EmailAddress + SocialAccount（如适用）+ Redemption + uses + Outbox` 一致；若 allauth 某版本的默认保存路径使之无法保证，禁止上线该路径，应修改集成方式或关闭自动注册。
4. Google 必须以 OIDC 稳定 `sub` 标识用户，校验 token 签名、签发者、audience、过期、nonce（适用时）和已验证邮箱；由经过审计的库完成协议验证。
5. GitHub 使用稳定 numeric user ID 作为外部主体，不能用可变登录名；需要访问经过验证的主邮箱，没有可用邮箱时不自动创建用户。
6. 同邮箱不能自动合并；绑定新第三方身份只能从**已登录并重新认证**的本地账户发起，且外部主体不能已归属其他账户。
7. 初次 OAuth 新用户在 OPEN 可自动完成资料步骤；在 INVITE_ONLY 未提供有效邀请码时，必须拒绝落库。`SOCIALACCOUNT_AUTO_SIGNUP` 的确切配置在完成代码审查和 100% 负向路径验证前不能作为定案。
8. 邮箱验证与本地 `User.status / is_active` 生命周期一致；待验证账户不可发帖。登录和修改邮箱、密码找回与**新注册**分开管理；关闭注册不能把已有账户锁死。

## 4. 认证配置矩阵

| 功能 | development | staging | production |
|---|---|---|---|
| OAuth Client ID/Secret | 本地受控测试凭证或 provider mock | staging 独立真实应用 | production 独立真实应用 |
| 回调地址 | 显式开发地址 | staging HTTPS 固定 URL | production HTTPS 固定 URL |
| SMTP | 本地捕获/测试邮箱 | 测试域与实际投递联调 | 正式域 SPF/DKIM/DMARC |
| 注册模式 | 默认为 CLOSED，测试显式切换 | 默认 CLOSED | 默认 CLOSED，审批开放 |
| 密钥、Session、CSRF | 独立随机值 | 独立随机值 | 独立随机值，不与测试共享 |
| 第三方绑定/解绑 | mock 与端到端模拟 | 真实 provider 手工联调 | 发布烟测，不记录敏感凭证 |

所有凭证必须经 secret 管理，不出现在仓库、环境日志和站点设置公共表里。完成 CI 时必须有异常回调/重试/网络断线以及 CSRF/state 伪造的负向用例。

## 5. 首次注册、已有登录、绑定应分别验收

| 场景 | 预期动作 |
|---|---|
| OPEN + 邮箱首次注册 | 创建 PENDING_VERIFICATION 并发送验证邮件 |
| INVITE_ONLY + 邮箱首次注册 | 邀请有效才创建账号和核销；无邀请不创建 |
| INVITE_ONLY + Google 首次使用 | 邀请有效、OIDC 合法才创建；否则零写入 |
| INVITE_ONLY + GitHub 首次使用 | 邀请有效、GitHub 稳定 ID 和已验证邮箱合规才创建 |
| CLOSED + 任意首次使用 | 不创建新账号 |
| 任意模式 + 已有已绑定 provider 登录 | 不消耗邀请码，但执行状态/风险检查 |
| 任意模式 + 已有账号新增 Google/GitHub 绑定 | 已登录并重新认证；不消耗邀请码 |
| 同邮箱、外部 subject 未绑定 | 不自动合并、不抢占本地身份 |
| 授权取消/回调重放/邀请码耗尽/切换注册策略 | 无孤儿 User/SocialAccount、无超卖、错误可恢复 |

必须执行 `AUTH-001..024` 和 `SEC-007`，其中 AUTH-023 与 AUTH-024 专门阻断**新增 API/管理导入绕过统一注册门禁**和**allauth 升级后默认自动注册行为改变**。公开入口只能使用统一创建服务；管理员特批导入需权限、理由、审计及单独测试。

## 6. 第三方真实联调何时写报告

Google/GitHub Client ID、Secret、域名与回调需要在各自开发者后台真实注册。只有搭好 staging 并实际运行提供商回调，才能记录授权成功、异常与截图、日志证据。当前规范包**不包含真实 OAuth 凭证、已验证回调或测试通过结论**。

**参考**：https://docs.allauth.org/en/latest/socialaccount/advanced.html ；https://docs.allauth.org/en/latest/socialaccount/adapter.html ；https://developers.google.com/identity/openid-connect/openid-connect ；https://docs.github.com/en/rest/users/emails

---

## FINAL allauth 升级与邀请码防绕过要求

锁定准确 allauth 依赖版后，把 SocialAccount/EmailAddress/User 最终落库事务作为核心安全边界做白盒审计和模拟竞态测试；如无法确保 auto-signup 路径都被统一门禁覆盖，设置 `SOCIALACCOUNT_AUTO_SIGNUP=False` 并走明确注册资料页。**已登录主动绑定**与**首次建号**必须按不同路径建模，不消耗邀请码也不创建第二个 User。增补 AUTH-025..033 见 [25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。
