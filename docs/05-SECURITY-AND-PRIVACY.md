# ByteMoot v1.0 · 安全、隐私与威胁模型

## 1. 威胁模型（v1）
主要对手包括垃圾注册/撞库、盗号、恶意上传、XSS/CSRF/SQL 注入、滥用 OAuth 回调、邀请码穷举、假冒代理 IP、越权读取私有通知、并发双重核销、供应链问题和服务器失陷。安全控制按**身份—授权—输入—运行—恢复**分层。

## 2. 强制安全控制

| 控制点 | S0 基线 | 验证方式 |
|---|---|---|
| 认证 | 邮件核验；Google OIDC issuer/audience/subject；GitHub ID 与 verified email；不自动按 email 绑定 | 集成测试与模拟异常 provider |
| 邀请 | 全部新账户走统一门禁，DB 事务核销+唯一约束 | 100 并发抢单一码测试 |
| 会话 | Secure+HttpOnly Cookie；CSRF token；SameSite=Lax（按回调实测）；登录/提权轮换会话 | 浏览器实测 Cookie/重放 |
| 密码 | Django 支持的成熟哈希（推荐 Argon2）、强密码策略、限速、重置一次性 token | 安全测试 |
| 授权 | 对象级访问控制；后台操作 RBAC + scope；隐藏内容直接 URL 不泄漏 | 权限矩阵测试 |
| 输入 | ORM 参数化；Markdown 严格清洗；URL scheme 白名单；限制字段大小 | XSS/注入测试 |
| 上传 | MIME+文件签名检测、尺寸/像素/容量上限、恶意内容扫描、隔离存储、安全 Content-Disposition | 恶意样本和边界测试 |
| 网络 | 仅 HTTPS；可信代理覆盖 X-Forwarded-*，源站限制；内部数据库/Redis 端口不公开 | 网络端口扫描/伪造头测试 |
| 反滥用 | 分层速率限制、邮箱/邀请码/IP 多维信号、错误提示防枚举 | 限流、NAT 误伤测试 |
| Secrets | 每环境独立、按权限注入、定期轮换；禁止 git/log/前端泄露 | secret 扫描 |
| 日志 | 请求 ID、必要操作日志；token/邀请码/密码掩码 | 日志审查 |
| 依赖 | 锁定版本、SCA 漏洞扫描、许可证审查、SBOM | CI 报告 |
| 应急 | 备份恢复演练、权限最小化、可撤销会话、故障响应预案 | 灾备演练 |

## 3. 隐私与保留
- 公共用户 ID、公开用户名、显示名与公开主题可被索引；邮箱、OAuth provider subject、邀请领取情况、通知、审核细节默认不公开。
- 安全事件原始 IP 不作长期默认保存：优先短期保留截断 IP/哈希并确定合理期限。建议安全审计初始保留 90 天，运营可依适用法律与调查需求审查调整；不能把建议当法律结论。
- 被删除的公开内容先停止公开展示，后续保留/清除依据内容争议、法定义务和隐私政策；修订历史中可能含隐私信息，需要一并处理。
- 提供账户数据导出、关闭账户、删除个人信息的受控流程；备份中残留信息按滚动保留和重建策略处理，不能承诺“立即从所有备份彻底消失”。
- 服务器/存储/邮件服务商应纳入数据处理者清单，海外传输和隐私政策在真实经营地法规下由合格人员复核。

## 4. 前端安全
- 模板默认转义；CSP 分阶段从 Report-Only 走向强制；原则上不允许 inline JS。
- 公开链接统一 URL 规范化、拒绝 `javascript:`、`data:` 等非必要协议。
- 任何管理员页面的用户输入都按不可信数据处理。
- 用户上传文件应通过独立下载域或受控代理，避免与主站脚本执行上下文混淆。

## 5. 代理与部署边界
- 只有明确可信的入口代理可以写 `X-Forwarded-Proto` / `X-Forwarded-For`；入口必须**先剥离外部提交的同名头，再重建**。Django `SECURE_PROXY_SSL_HEADER` 仅在验证该条件后设置。
- Cloudflare 可以替换，不能成为应用唯一安全校验源；绕过 Cloudflare 的直连路径也必须被网络访问控制阻止或受严格限制。
- Redis 和 PostgreSQL 仅绑定私有网络，不开放公网端口。

## 6. 最小安全发布门槛
`python manage.py check --deploy`、权限矩阵、依赖漏洞审查、完整 OAuth state/回调测试、邀请码并发测试、邮件投递验证、上传安全、备份恢复、配置安全、回滚演练，任一关键项失败不得上线。

## 7. 事故处置
发现问题时：保全必要日志 → 评估波及范围 → 阻断攻击路径/撤销凭据 → 在 staging 重现与修复 → 运行回归 → 分阶段部署 → 按适用义务通知。禁止通过改数据库直接“修正”异常的邀请码核销数而不追踪根因。

参考：https://docs.djangoproject.com/en/5.2/topics/security/ ；https://docs.djangoproject.com/en/5.2/ref/settings/#secure-proxy-ssl-header

---

## 8. FINAL 前端/存储与反滥用增强

HTMX POST 与普通表单同样强制 CSRF 和对象级授权；谨慎使用其内联求值能力，CSP 应在 staging 实测。Cloudflare 是边缘防护，不代表源站默认隐藏。对象上传采取隔离存储、MIME/图像解码验证和发布前审核；账号安全需考虑 Redis 故障下的高风险操作保守降级。参见 [18](18-SSR-HTMX-AND-DESIGN-SYSTEM.md)、[21](21-OBJECT-STORAGE-AND-UPLOADS.md)、[22](22-ABUSE-CONTROL-AND-IDENTITY-SECURITY.md)。
