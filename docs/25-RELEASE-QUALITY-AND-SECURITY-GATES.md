# 25 · 研发质量门禁、测试金字塔与上线证明

**原则**：所有业务变更必须有可复现验证；不得因为 AI 辅助开发而降低验收标准。文档是需求和测试约束，**不能将未执行的用例标为 PASS**。

## 1. 各类测试的验收对象

- **单元**：邀请策略判定、账号状态转换、节点 URL/slug、Markdown 安全清洗、权限纯函数、查询排序/分页、搜索词规范化、对象键生成。
- **数据库集成**：PostgreSQL **真实库**的事务与行锁、唯一索引、ORM 查询、migrations、索引查询计划、outbox worker、回滚；SQLite 只能用于轻量单测，**不得替代**关键 PG 并发测试。
- **认证集成**：锁定 django-allauth 版本模拟 Google/GitHub OIDC/OAuth；验证所有注册/登录/绑定分叉、state/nonce、邮箱验证、邀请制/关闭模式负向路径。
- **真实联调**：独立 staging 运行 Google/GitHub 授权、真实可控发信与回调；生产凭证不借给测试环境。
- **浏览器端到端**：Playwright 等工具跨桌面/移动端检查交互、键盘、无 JS 降级、HTMX CSRF、会话登出隐私、返回状态和控制台异常。
- **性能与恢复**：PostgreSQL 数据量模拟、索引、p95、竞争楼层与邀请码、多 worker、Redis/SMTP/R2 异常、备份恢复、应用回滚。
- **安全**：静态/依赖/容器扫描、secret 扫描、权限矩阵、用户输入恶意样本、代理绕过、管理员高危操作、隐私导出。

## 2. 分阶段门禁

| 阶段 | 必须通过 | 需要提交的证据 |
|---|---|---|
| PR | 格式化/lint/类型检查（合理范围）、单元及受影响模块集成测试、依赖与 secret 扫描 | CI run + commit + 失败记录 |
| P1 工程 | 空库迁移、模型/字段字典一致性、配置与健康检查 | 真实 migration graph、PG DDL、检查输出 |
| P2 认证 | AUTH-001..024 + AUTH-025..033（详见矩阵）；100 并发邀请码，真实 staging 两种 OAuth | 事务断言、回调/浏览器日志（已脱敏）、第三方账号无凭据截图 |
| P3 社区 | DB/SEC 核心用例、节点/主题/回复/版主权限、可见性、SEO | DB 检查 + UI 截图 + 日志 |
| P4 运维 | 对象存储退出测试、worker 重试、WAL/PITR 恢复、回滚 | 时长、校验摘要、失败演练修复 |
| P5 UI | Chrome/Firefox/WebKit 主流程、320px+ 屏幕、无障碍、HTMX 容错 | 截图/测试脚本/控制台报告 |
| Release | 重大漏洞=0、阻断用例=0、密钥隔离/访问检查、所有者显式生产部署授权 | 已签字的 Release Evidence |

## 3. 新增验收测试（补充原 09 文档）

| ID | 要求 | 严重度 |
|---|---|---|
| AUTH-025 | 新增/升级 allauth，直接请求自动注册端点无法绕过最终事务门禁 | P0 |
| AUTH-026 | 未登录 OAuth 回调但已有受信任邮箱匹配，不创建新 User、不自动合并 | P0 |
| AUTH-027 | 绑定 OAuth 时已登录且近期重认证，无需邀请码；不引发二次建号 | P0 |
| AUTH-028 | 邀请模式变更与 OAuth 回调并发竞争，按最终锁定策略判定 | P0 |
| AUTH-029 | OAuth 会话丢失、重复 state、恶意 next URL，拒绝且无部分记录 | P0 |
| AUTH-030 | Email pending 状态和超时清理不出现幽灵邀请码或多次扣码 | P0 |
| AUTH-031 | Google/GitHub 已绑定身份在 INVITE_ONLY/CLOSED 下仍可合法登录 | P0 |
| AUTH-032 | 关闭 provider 新注册不误封已绑定账号登录；显式登录停用另行审批 | P0 |
| AUTH-033 | allauth 第三方迁移更新后验证唯一性、事务和用户 ID 永久稳定 | P0 |
| UI-011 | HTMX POST 未带 CSRF 被拒绝；有 CSRF 时仍执行对象级授权 | P0 |
| UI-012 | 无 JS 时收藏/分页/回复等关键路径按降级约定工作 | P1 |
| UI-013 | Fragment 无私人缓存串号，HX 错误态不渲染其他用户内容 | P0 |
| SRCH-001 | 中文/英文/中英混合/技术符号基准集评估并记录排名和响应延迟 | P1 |
| SRCH-002 | 隐藏/删除内容不因旧索引可被非授权访问 | P0 |
| JOB-001 | 业务 DB 回滚不产生外部邮件或不一致 outbox | P0 |
| JOB-002 | Worker 失败/租约过期/重复投递时消费者幂等 | P0 |
| JOB-003 | SMTP 不可用时任务可重试且不会重复创建账户 | P1 |
| STORE-001 | MIME 伪装、恶意 SVG、巨型图片和未发布私有对象无法绕过扫描 | P0 |
| STORE-002 | R2/本地存储切换时保留 key、checksum、访问权限及备份出口 | P1 |
| STORE-003 | 数据库成功/对象写入失败与反向故障均可恢复且无永久孤儿 | P1 |
| OPS-011 | 部署仅受信任代理写 Forwarded Headers，直连源站和伪造头无法绕防护 | P0 |
| OPS-012 | 空 VPS 恢复主库 PITR + 附件 + Secrets，测量实际 RPO/RTO | P0 |
| OPS-013 | 演练 Redis 停机，公开读可以降级而高风险限流不能失效放行 | P0 |
| OPS-014 | 依赖更新、镜像 rebuild 后完整执行 auth/DB/UI/备份回归 | P1 |
| PRIV-001 | 账号数据导出与清除流程保护第三方隐私，修订历史和缓存策略一致 | P0 |

## 4. 每次验证记录模板

`test_id | commit_sha | artifact_digest | environment | dependencies_locked | dataset_version | command/steps | expected | observed | PASS/FAIL/BLOCKED | evidence_file | date | reviewer`。

首次创建测试记录时全部标 `NOT_RUN`，禁止生成伪造 PASS。阻断用例不能在没有授权的情况下通过“暂时忽略”跳过；例外必须公开风险、到期日、缓解措施和所有者签字。

## 5. 性能测试不得脱离需求

至少三组可复现数据规模：小型/目标/压力极限。记录主题列表、详情/分页、每主题并发回复、注册、邮件任务、搜索和上传吞吐；服务器、数据量、缓存命中、用户行为配比写在报告里。只有测到真正瓶颈才扩容或考虑新服务。
