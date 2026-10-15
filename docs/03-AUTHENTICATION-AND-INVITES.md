# ByteMoot v1.0 · 邮箱、Google/GitHub 与邀请码规范

**状态**：S0 强制约束。该文件在认证实现中优先级高于 UI 设计和第三方库默认行为。

## 1. 统一注册策略

`siteconfig_registration_policy` 中 `mode ∈ {OPEN, INVITE_ONLY, CLOSED}`：

| 操作/用户 | OPEN | INVITE_ONLY | CLOSED |
|---|---|---|---|
| 新用户：邮箱注册 | 允许（若渠道开启） | **必须有效邀请码** | 禁止 |
| 新用户：Google 首次登录 / 创建站内账号 | 允许（若渠道开启） | **必须有效邀请码** | 禁止 |
| 新用户：GitHub 首次登录 / 创建站内账号 | 允许（若渠道开启） | **必须有效邀请码** | 禁止 |
| 已有账号：邮箱密码登录 | 允许 | 允许 | 允许 |
| 已绑定 Google/GitHub：登录既有账号 | 允许 | 允许 | 允许 |
| 已登录账号：主动绑定新的 Google/GitHub 身份 | 允许（需重新认证） | 允许（无需邀请码） | 允许（无需邀请码） |
| 密码重置 / 邮箱重新验证 | 允许 | 允许 | 允许 |
| 受停用/封禁账号登录 | 按账户状态限制 | 按账户状态限制 | 按账户状态限制 |

新部署的默认模式为 `CLOSED`，经管理员完成邮件/OAuth 配置和验收后方可切换。`CLOSED` 表示禁止**新用户注册**，不是全站维护模式，不应让老用户突然无法登录。后续新增 Apple、Passkey 等注册入口默认拒绝，直到显式接入统一策略。

额外的 `email_signup_enabled/google_signup_enabled/github_signup_enabled` 只控制相应**新注册**是否开放；不能无提示使已绑定该方式的老用户无法登录。若确须关闭登录提供商，需先提示、迁移替代登录方式、审批后变更。

### 严格判断函数

```text
can_create_account(channel, verified_identity, invitation, current_policy):
  IF current_policy.mode == CLOSED: DENY
  IF channel.signup_enabled == false: DENY
  IF verified_identity not acceptable: DENY
  IF existing linked account: NOT_SIGNUP (use login)
  IF email conflicts with existing account: NOT_SIGNUP (prove ownership, then link)
  IF current_policy.mode == INVITE_ONLY AND not valid_invite_for_email(invitation): DENY
  ALLOW_NEW_ACCOUNT
```

**同一判定同时用于**邮箱最终注册写入、OAuth 回调/资料完善后的最终写入、管理员审批的公开导入通道、未来 JSON API。页面是否显示“注册”按钮不能取代服务器判定。

## 2. 邮箱注册与登录

- 邮箱 + 密码自主注册；邮箱唯一（规范化后）、展示用户名唯一；邮箱核验为强制；未验证账户不得发帖/互动。
- 邮箱密码采用 Django 内置安全哈希器及密码校验，优先经过支持的 Argon2 后端；禁止自行编写散列算法、明文密码或可逆加密。
- SMTP 服务端投递验证码/确认链接，验证 token 一次性、有限时效、速率限制、异常返回不泄露账号存在与否。
- 密码找回和邮箱修改是既有身份恢复/敏感操作，不受邀请模式约束，但需要安全校验、重新验证与审计。
- 若邮箱注册需要验证码，**邀请码先做格式和资格预校验，最终原子核销仍在创建用户记录时发生**；仅收邮件验证请求绝不占用邀请码。
- 邮箱注册成功创建 `PENDING_VERIFICATION` 用户并核销邀请码（若为邀请制）；邮件验证后改为 `ACTIVE`。待验证超时账户不自动重放邀请码：清理和补发由可审计策略操作处理。

## 3. Google OIDC 与 GitHub OAuth

### 3.1 身份与邮箱校验
- Google：仅申请 `openid email profile` 必要 scope，验证标准 OIDC ID token 签名、`iss`、`aud`、`exp`、`nonce`（适用时），稳定身份使用 Google `sub`；要求 `email_verified=true` 才可把邮件视为已验证。
- GitHub：用 OAuth state 防 CSRF、采用应用/库支持的 PKCE（如提供）；身份使用 GitHub API 用户不可变 numeric ID，非可改的 `login` 或邮箱。GitHub OAuth App 需 `user:email` scope 访问 `/user/emails`，选择 `primary && verified`，无可接受验证邮箱则拒绝注册并提供邮箱验证回退方案。
- 授权码只向服务端回调提交，不出现在站内日志；**不持久化第三方 access/refresh token**，除非后续有经单独审批的业务用途。
- 客户端 OAuth `client_id`/`client_secret` 分环境注册，回调 URL 精确白名单，凭证通过 secret 管理，不放入站点设置数据库或仓库。

### 3.2 既有账号与自动绑定
- 一旦 `(provider, provider_subject)` 存在且关联有效站内用户：视为**登录**，不检验邀请码；再检查封禁/会话条件。
- 新外部身份若其已验证邮箱与某个本地账号相同：**不得仅凭同邮箱自动登录或自动绑定**。提示用户先用原有方式登录，再经重新认证主动绑定提供商。
- 一个站内账号可以绑定 Google 和 GitHub；同一个外部主体在系统中只能绑定一个站内账号；解绑最后一种可用登录方式必须先新增并验证其他方式。
- 第三方认证成功并不等于本地账号已创建；首次使用属于**注册流程**，必须经过模式与邀请码门禁。

### 3.3 邀请制下的完整 OAuth 时序

```mermaid
sequenceDiagram
  participant U as 用户
  participant W as ByteMoot
  participant P as Google/GitHub
  participant DB as PostgreSQL
  U->>W: 选择 Google/GitHub 登录
  W->>P: 服务端发起 OAuth (state; PKCE 如支持)
  P-->>W: 回调授权码
  W->>P: 验证令牌并读取已验证邮箱/稳定 subject
  P-->>W: provider subject + verified email
  W->>DB: 查询已有 provider 身份
  alt 已绑定站内账户
    W-->>U: 账户状态检查后登录（不需邀请码）
  else 未绑定且邮箱匹配既有站内账户
    W-->>U: 提示登录原账户后主动绑定（不新建账号）
  else 新账号
    W->>DB: 读取注册模式 + 注册渠道开关
    alt OPEN
      W-->>U: 资料确认/自动注册（按站点政策）
    else INVITE_ONLY
      W-->>U: 需要邀请码，收集并服务端验证
    else CLOSED
      W-->>U: 拒绝创建站内账号
    end
    W->>DB: 最终写入前重新校验政策 + 邀请额度
    W->>DB: 同事务创建 User、SocialAccount、核销记录
    DB-->>W: 全成功 / 全回滚
    W-->>U: 成功登录 / 统一错误提示
  end
```

`django-allauth` 的社交自动注册默认配置可能尝试跳过注册表单，因此必须用自定义 `AccountAdapter` + `SocialAccountAdapter` 和**统一的注册编排服务**接管最终新账号写入。`is_open_for_signup` 用于早期拦截，`pre_social_login` 用于区分已有身份，`save_user` / 实际持久化路径必须被最终事务门禁保护；不得只用信号、模板字段或单一 hook 充当安全边界。集成测试必须证明每条路径无绕过。

建议审查并锁定如下意图配置（键名以安装版本确认）：

```python
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_SIGNUP_FIELDS = ["username*", "email*", "password1*", "password2*"]
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_PREVENT_ENUMERATION = True
SOCIALACCOUNT_EMAIL_REQUIRED = True
ACCOUNT_LOGIN_METHODS = {"email"}
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False  # 禁止同邮箱自动登录本地用户
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = False
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_LOGIN_ON_GET = False  # OAuth 发起操作采用 POST + CSRF
SOCIALACCOUNT_AUTO_SIGNUP = True    # 仅允许通过定制最终注册服务完成；无邀请码不自动落库
ACCOUNT_ADAPTER = "apps.accounts.adapters.ByteMootAccountAdapter"
SOCIALACCOUNT_ADAPTER = "apps.accounts.adapters.ByteMootSocialAdapter"
```

**邀请码用户体验建议**：处于 `INVITE_ONLY` 时，用户点击 Google/GitHub 前先要求输入邀请码并存入短期服务端会话；OAuth 回调重新验证且最终事务核销。直接访问 OAuth 回调或途中丢失会话时，应拒绝创建并回到邀请码输入页重新发起，不允许为保持“无缝体验”放行。

**注意**：`SOCIALACCOUNT_AUTO_SIGNUP=True` 不是放行许可，它只是开放模式下的简化体验。若无法保证新版 allauth 的每条自动注册路径都经过最后事务门禁，应设为 `False` 并统一进入资料完善表单，安全优先于一步注册体验。

## 4. 邀请码生命周期

- 原始邀请码由 CSPRNG 生成，至少 128 bit 熵；只在创建时显示一次；数据库仅保存 `HMAC-SHA256(invite_key, code)` 与 key version；拒绝可猜的连续数字邀请码。
- `max_uses` 默认为 1，可审批配置大于 1；`uses` 从 0 起，必须满足 `0 <= uses <= max_uses`。
- 支持失效时间、人工撤销、可选绑定邮箱（绑定采用独立 key HMAC 标识，不把真实邮箱放邀请码 URL）、创建者、备注和审计记录。
- 会话中只保存短期的邀请凭据引用/加密服务器侧状态。不得把邀请码加入 Google/GitHub OAuth `state` 明文、回调 query、日志、分析埋点、邮件模板公开列表或 Referer。
- 邀请码预校验**不占用额度**；只有创建新站内账号成功时核销一次。
- 数据库事务中用 `SELECT FOR UPDATE` 锁定策略行和邀请码行；重新读取模式、渠道、邀请码状态/过期/绑定邮箱/剩余名额。创建用户 + 社交身份（如适用）+ 核销记录 + `uses+1` 全部在同一事务；冲突回滚。
- 核销表 `invites_redemption.user_id UNIQUE` 防止同一用户重复占码，邀请码表 `uses <= max_uses` CHECK，重试请求应幂等；数据库唯一约束处理竞态。
- 并发测试：单次邀请码被 100 个客户端同时提交，最多 1 次成功；管理员同时切换 OPEN→INVITE_ONLY 时，任何在新策略生效后**提交账号创建事务**的注册都不可绕过新策略。
- 邀请被撤销、已耗尽、过期、绑定邮箱不一致均拒绝注册；给用户提供中性提示，避免泄漏邀请码关联邮箱或使用者身份。

### 4.1 原子操作契约（伪代码，不是可直接执行的 Django 实现）

```python
@transaction.atomic

def create_account_with_gate(signup):
    policy = lock_singleton_registration_policy()
    assert_channel_enabled_or_raise(policy, signup.channel)
    if policy.mode == "CLOSED":
        raise SignupClosed()
    identity = validate_verified_identity(signup)
    ensure_no_conflicting_identity(identity)  # 依赖 DB 唯一索引最终保障
    invite = None
    if policy.mode == "INVITE_ONLY":
        invite = lock_and_validate_invitation(signup.invite_code, identity.email)
    user = create_local_user(signup)
    if signup.channel in ("google", "github"):
        create_social_binding(user, identity.provider, identity.subject)
    if invite is not None:
        record_unique_redemption_and_increment_count(invite, user, signup.channel)
    emit_user_registered_outbox_event(user)
    return user
```

### 4.2 注册模式切换时序
- 每次切换递增 `policy.version` 并记录管理员、旧值、新值、理由；变更必须立即作用于服务器端新账号最终提交。
- OPEN → INVITE_ONLY：已打开的邮箱页、正在跳往 OAuth 提供商的注册请求在**完成落库前**必须补交邀请码。
- INVITE_ONLY → OPEN：不再核销邀请码，既有邀请码仍保留；不得误把旧的邀请码当作账户授权令牌。
- 任何模式下已存在的有效账户可正常登录；密码重置与用户验证不属于注册。

## 5. OAuth 错误与恢复
- 授权拒绝、超时、state 不符、令牌校验失败、邮箱未验证、GitHub 隐藏邮箱、邀请过期、用户被封禁、重复外部主体等，应返回明确但不泄密的用户提示与可操作的恢复路径。
- 不记录请求原始 OAuth token、邮箱验证码或邀请码；记录结构化事件 ID 便于排错。
- OAuth 回调必须限制可跳转目标为站内相对路径或明确白名单，防止 open redirect。
- 频率限制以账户、IP/网段、邀请码摘要关联，多维校验；NAT 共享 IP 不应导致长期无差别封锁。

## 6. 不可跳过的回归门禁
所有场景见 `09-ACCEPTANCE-AND-TEST-MATRIX.md`，其中**社交账户首次注册要求邀请码**、既有账号无需邀请码登录、同邮箱禁止自动绑定、邀请码并发原子性、注册模式并发变更是部署阻断级测试。

## 官方依据
- allauth social configuration：https://docs.allauth.org/en/latest/socialaccount/configuration.html
- allauth adapter hooks：https://docs.allauth.org/en/latest/socialaccount/advanced.html
- Google OIDC subject/email：https://developers.google.com/identity/openid-connect/reference
- GitHub verified emails：https://docs.github.com/en/rest/users/emails

---

## 7. FINAL 定稿安全补充

- 邀请码是**新建站内账号**的资格，关闭注册不能误伤已有合法登录；第三方账户的主动绑定必须先以站内账号登录并近期重认证。
- 对任何 django-allauth 更新必须完整重新运行 AUTH-001..033，含真正的 SocialAccount/User/EmailAddress 持久化路径验证。参考 [22](22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md)、[25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。
- **最关键的实现前门禁**：确认锁定 allauth 版本的自动注册路径可安全纳入最终事务；如果不能证明，关闭 auto-signup 并使用自有注册编排。仅靠 adapter 早期拒绝并不能证明数据库层无竞态。
