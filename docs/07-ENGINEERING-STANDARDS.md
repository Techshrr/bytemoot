# ByteMoot v1.0 · 开发工程与交付规范

## 1. 原则
小步可审查、低耦合、可回滚、不修改生产试错。优先保持既有代码/设计/功能；无必要不得添加框架和依赖；关键代码必须由测试证明行为。

## 2. Python/Django
- Python 类型注解覆盖公共服务及边界；使用 `ruff`（格式/静态检查）、`mypy` 或兼容方案（在试点中选择并锁定）、`pytest` + pytest-django。
- 公共接口为 `services.py`, `selectors.py`，异常使用模块自有明确类型；视图薄，模型负责自身不变量，复杂业务进入服务层。
- 业务写入事务由用例服务掌管；并发约束由 DB 唯一索引、行锁和测试共同保证。
- 允许 Django ORM 外键跨模块；未经 ADR 不使用通用 EAV 数据模型或 `GenericForeignKey` 储存关键业务关系。
- `settings.AUTH_USER_MODEL='accounts.User'` 必须在首个 migration 之前设置；所有外键使用 `settings.AUTH_USER_MODEL`。
- 配置分环境、安全默认值；不可在模板中实现鉴权；路由和 View 都须有明确对象权限检查。

## 3. 模型与迁移
- 数据字段改动要同时更新 `02-DATABASE-ERD-AND-FIELDS.md`、机器字段字典、测试与 migration。
- 字段命名 `snake_case`；外键 `_id`；时间 `*_at`；枚举短小明确；存储 UTC；默认值使用数据库/ORM 明确声明。
- 新增非空列遵循 expand/contract：先兼容空值/回填再加非空约束；大量数据的索引变更规划非阻塞方案。
- 涉及删除/主键替换、缩窄字段、修改 email/OAuth/邀请码约束属于**高风险迁移**，必须审查预估影响与恢复步骤。
- 数据库约束是最终完整性防线，服务层先报可理解的错误，但不得仅靠 UI 校验。

## 4. 前端、可访问性与设计系统
- 极简、内容优先；参考 V2EX 的节点与主题密度、NodeSeek 的移动端交互，但 ByteMoot 采用独立品牌排版。
- 先建立 tokens（字体、间距、边框、阴影、颜色、动效）、基本组件（Header、TopicRow、NodeNav、Pagination、Form、Toast）。
- 支持 320px 至桌面宽度；正文/标题重排正确，键盘可导航、焦点可见、对比度达标、表单错误关联输入。
- 不为装饰添加 JS 动效；尊重 prefers-reduced-motion；图片限尺寸、懒加载；服务端渲染基本内容以利 SEO。
- 不允许纯客户端鉴权/隐藏按钮替代后端权限；公开缓存和登录态缓存必须隔离。

## 5. CI 门禁
**所有 PR**：格式/类型/静态分析 → migration check → 单测/集成 → 身份与邀请安全回归 → 依赖/secret 扫描 → 文档检查。发布分支再执行浏览器 E2E、性能、备份/恢复及 staging 演练。

建议检查命令（项目建立后才可运行）：

```bash
python manage.py check --deploy
python manage.py makemigrations --check --dry-run
python manage.py migrate --plan
pytest -q
ruff check .
```

这些只是预期命令，**本规范包未创建可执行 Django 项目，也未实际运行这些检查**。

## 6. 测试、审查与变更管理
- 每个 bug 先建立可复现测试，再修复；涉及安全问题优先补负向测试。
- PR 必须说明变更范围、风险、测试证据、数据库影响和回滚思路；拒绝“没有测试但声称已验证”。
- 模块公共 API 或架构变更应更新 ADR；确保相邻模块不回归。
- 禁止在生产临时 `DEBUG=True`、手工修改用户/邀请码计数、直接连接生产跑探索性脚本。
- 所有第三方包审核来源、许可证、维护频率、漏洞历史，并锁定直接和传递依赖版本。

## 7. 文件结构与命名
- Django App 只创建实需目录：`models/`, `services.py`, `selectors.py`, `permissions.py`, `admin.py`, `migrations/`, `tests/`。
- API 错误码稳定且机器可识别；不暴露内部栈、SQL、OAuth 令牌。
- `README` 解释启动与依赖，但所有凭证示例只使用占位符。

## 8. 规范与实施的分离

- `14`–`17` 是开发阶段的实施说明，不能替代真实的 Django Models、migrations、认证适配器和 Docker 配置。
- 功能代码、迁移文件、测试必须**同一开发 PR**提交；不是等所有网站功能写完才补迁移、权限或运行环境。
- 每个阶段的测试证据必须标记 `NOT_RUN`、`PASS`、`FAIL` 或 `BLOCKED`，未真实执行不得填写 PASS。

---

## FINAL 工程约束增补

每个涉及数据库、外部认证、对象存储的 PR 需要交付**真实测试证据**，不能把模型概念稿或伪代码当作实现。新增的 HTMX 脚本应自托管/锁定版本并审查 CSP，避免 npm 构建链污染极简 SSR。维护升级按 [23](23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md) 周期执行，重大改动走 [27](27-CHANGE-CONTROL-AND-ADR-REVIEW.md) ADR；质量门禁见 [25](25-RELEASE-QUALITY-AND-SECURITY-GATES.md)。
