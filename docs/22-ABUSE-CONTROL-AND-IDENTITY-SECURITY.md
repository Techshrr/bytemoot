# 22 · 反滥用、账号防护与邀请码威胁模型

**裁决**：邀请码是**新账号准入资格**，不是登录凭据；不把“只允许 GitHub 登录”误认为天然防刷。边缘层、应用层和数据库三层独立防护，关键策略可观测、可审计、可紧急回滚。

## 1. 威胁清单与边界

主要风险：批量注册、邀请码猜测与倒卖、同邮箱 OAuth 自动合并、伪造 email_verified、OAuth state/nonce/回调篡改、撞库和密码重置轰炸、内容灌水、投票操纵、恶意链接、恶意附件、管理员账号劫持、伪造代理来源、会话固定、缓存泄露跨用户数据。

必须坚持 03/16 文档：**邮箱、Google、GitHub 首次建号同一后端门禁；已有合法账号登录无需邀请码；原账号已登录并重认证后主动绑定 OAuth 不消耗邀请码；绝不仅凭邮箱相同自动合并。** 新 OAuth 提供商默认 CLOSED，获安全评审后才开放。

## 2. 限流维度与动态阈值

对 `signup`, `login`, `password_reset`, `send_verification`, `oauth_start`, `oauth_callback`, `invite_verify`, `create_topic`, `create_reply`, `search`, `upload`, `report` 分别设置预算；判定维度组合账户、IP/网段、会话、设备风险、邀请码 digest 的非敏感标识和操作类型。**不要规定“一 IP 每分钟 5 帖”作为跨场景的硬编码定理。**

采用 Redis 原子令牌桶/滑动窗口或经过测试的库。高安全操作的最终 DB 策略和唯一约束不依赖 Redis 存活。Redis 失败采取风险分级：普通匿名浏览可降级；注册、邀请码穷举、密码重置等高风险动作降级为保守限额或暂时不可用，不能因限流失效无限放行。

限流响应：合适 HTTP 429 与 `Retry-After`，明确但不泄密的错误；对 NAT 和共用出口 IP 提供申诉与人工恢复路径；为登录和密码恢复实施适当账号枚举防护。

## 3. 邀请码与注册临界区

- 使用 ≥128 bit CSPRNG 熵，数据库只存版本化 HMAC 摘要；缓存/日志/分析/查询字符串不可泄露明文。
- 邀请预检不占额度；注册最终事务内 `SELECT FOR UPDATE` 锁定注册策略与邀请码记录；邀请码额度、账号、第三方绑定、核销和 outbox 同事务。
- OAuth state 随机且一次性，严格绑定会话和流程；邀请码原文不嵌入 OAuth state。回调直接访问、session 丢失、策略从 OPEN 切到 INVITE_ONLY、重复回调/并发提交都不得产生绕过。
- 管理员关闭新注册 `CLOSED` 不等于禁止既有账号登录；更换第三方 provider 配置前确保既有用户仍有登录手段。
- 建议启用管理员 MFA/TOTP 或 WebAuthn（具体实现需与 allauth 兼容性审查），高风险变更要求近期重认证，敏感角色最小化。

## 4. 账号恢复、会话和绑定

明确三种操作：首次注册、已存在身份登录、已登录后绑定。社交账号只认 `(provider, stable_subject)`；同邮箱出现冲突时先使用原有登录方式证明账户持有权，再执行近期重新认证、唯一性检查和安全通知。

取消绑定前必须确认还有至少一种**实际可用且已验证**的登录方式；不可把尚未验证的邮箱或已停用的 provider 算作替代手段。改密码/解绑/改邮箱/提权需会话管理与审计，并支持撤销异常活跃会话。

## 5. 插件治理

`django-axes` 仅列为候选：选型必须证明与锁定版本的 django-allauth、代理 IP 识别、登录失败的语义、隐私留存和合法用户解锁流程兼容；如不能证明，就使用自有轻量限流策略与 Django 原生认证保护。不能仅靠 Cloudflare 规则替代应用级对象权限。

## 6. 必须通过的攻击面测试

同邀请码 100 并发、邮箱/Google/GitHub 在 INVITE_ONLY/CLOSED 的各种首登、同邮箱不合并、已有用户绑定不耗邀请码、代理头伪造、权限绕过、CSRF、点击劫持、恶意 SVG、重复 POST、Redis 停机、密码恢复枚举、OAuth replay、敏感日志审查。每项必须有失败时不变的数据断言及可复现证据。

**参考**：https://cheatsheetseries.owasp.org/cheatsheets/OAuth2_Cheat_Sheet.html ; https://docs.allauth.org/en/latest/socialaccount/advanced.html ; https://docs.djangoproject.com/en/5.2/topics/security/
