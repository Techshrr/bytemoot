# ByteMoot v1.0 · 邮件投递与账号通知规范

## 1. 邮件使用边界
邮箱是三种身份入口之一：**邮箱 + 密码注册/登录**，通过邮件完成地址验证、密码找回及账户安全提示。Google/GitHub 是另外两种注册登录入口，其成功验证不等于绕过站点邀请码要求。v1 不默认提供免密码邮件验证码登录；未来若新增，该入口须复用统一账户创建门禁。

## 2. 发信架构
- 统一 `MailService` 适配器，可替换 SMTP/事务邮件服务商；不把服务商 ID 写为业务唯一标识。
- `mail.from_name=ByteMoot`；正式域名和发信地址按部署实际 DNS 选定，配置 SPF、DKIM、DMARC，测试外部 Gmail/Outlook 等投递情况。
- 投递任务通过数据库 outbox+worker 处理；队列任务携带模板 ID、目标用户 ID、事件 ID，不在 payload 中放密码、邀请码或邮箱 token。
- 验证/重置邮件的 token 在发信前按专用安全组件创建和验证；不在应用日志、指标、异常栈或监控告警中记录明文。
- SMTP 密钥用服务器 Secret 管理，staging 使用受控测试服务和独立凭证，禁止冒充生产真实用户邮件。

## 3. 必须准备的模板

| 模板 ID | 触发 | 关键变量（示意） | 注意 |
|---|---|---|---|
| `account.verify_email.v1` | 新邮箱注册、变更邮箱 | username、verification_url、expiry | 强制验证；时间限制；链接不能外传 |
| `account.password_reset.v1` | 密码找回 | reset_url、expiry | 提示未经本人可忽略；不回显是否已有账户 |
| `account.email_changed.v1` | 完成邮箱修改 | timestamp、security_url | 旧邮箱收到安全提醒，敏感数据最小化 |
| `account.provider_linked.v1` | 绑定 Google/GitHub | provider_name、timestamp | 非本人操作提供恢复路径 |
| `account.provider_unlinked.v1` | 解绑社交身份 | provider_name、timestamp | 不能解绑最后一个可用方式 |
| `account.security_notice.v1` | 高风险账户事件 | event_label、security_url | 禁止邮件发送明文密码、邀请码 |
| `moderation.action_notice.v1` | 用户内容被处理 | public_target_url、reason_summary | 必要的申诉说明，不泄漏其他用户信息 |

原始邀请码是否通过邮件发送仅在管理员显式授权给受邀者时才允许；对邀请邮件单独审查模板与收件对象、最短有效期，避免群发和第三方跟踪像素。邀请邮件应以一次性链接/手工码为目的，不把码放进埋点和日志。

## 4. 邮件性能与容错
- 验证邮件/找回邮件需要响应合理及时；worker 重试上限、退避时间和永久失败转人工处置。
- 在同一地址/IP/会话上限制重复发送，确保普通用户可以安全重发，避免邮件轰炸。
- 同一个邮件事件采用唯一 `idempotency_key` 避免重复任务生成；SMTP 无端到端 exactly-once 保证，重复投递需可接受且 token 校验仍有效。
- 邮件链接仅指向 ByteMoot 明确配置的可信站点域名，防止 Host Header 注入和开放重定向。
- 对被退信/投诉的地址限制继续发送非必要通知，但安全恢复功能需要经过专门保护与合理提示。

## 5. UI 文案与隐私
- 验证邮箱：说明链接有效期限、重发冷却与垃圾邮件检查。
- 邀请制下邮箱和 OAuth 首次注册都显示同一规则说明：`当前社区仅接受邀请码注册`。
- 已有账号登录、密码重置及社交绑定不要求邀请码；界面不能错误索取邀请码。
- 所有密码找回/是否存在账号提示采用统一中性语句，避免用户枚举。

## 6. 验收
- 成功：邮箱验证、密码重置、邮箱修改提醒、绑定通知；邮件样式桌面和手机均可读。
- 异常：邮件服务超时、429 限额、5xx、永久退信、重复任务、过期链接、修改 Host Header、恶意重定向。
- 邮件认证和可靠投递属于上线前 P1 门禁；**尚未配置真实 SMTP，也未执行任何发送测试**。

---

## FINAL 投递实现补充

邮件可以用 SMTP 或可替换供应商，投递事件继续落入事务 Outbox。`at least once` 代表外部邮件可能重复，必须对 token 验证、频率和收件人权限保持幂等与安全；SMTP 投递成功不可仅由队列 ack 证明到达收件箱。Google/GitHub 账户的安全绑定通知不能将 OAuth access token 写入任何模板或日志。参见 [19](19-RELIABLE-JOBS-AND-OUTBOX.md)、[24](24-OBSERVABILITY-SLO-AND-RUNBOOKS.md)。
