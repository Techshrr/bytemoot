# 18 · SSR、HTMX 与 ByteMoot 设计系统规范

**裁决**：Django Templates 为所有公开页面的首选；HTMX 为**按场景选择的局部交互层**；原生 JavaScript 实现少量客户端行为。禁止把 HTMX 当作绕过后端权限、CSRF 或缓存规则的工具。v1 不引入 React/Vue SPA、不默认引入 Alpine.js，不使用无必要的全站 WebSocket。

## 1. 组件责任划分

| 交互类型 | 首选实现 | 服务端要求 | 渐进降级 |
|---|---|---|---|
| 首页、节点页、主题页、个人资料页 | SSR，完整 HTML | 缓存/分页/可见性 | 无 JS 可完整阅读 |
| 分页、排序、筛选 | GET + 链接；可用 HTMX 增强 | 完整 URL 表示状态，canonical 有效 | 普通链接正常 |
| 收藏、关注、取消操作 | POST + HTMX 局部 HTML | CSRF、登录、权限、幂等 | 普通表单提交/重定向 |
| 编辑器预览 | 服务端可信 Markdown 渲染；可延迟预览 | 使用相同 sanitizer | 提交前可不预览 |
| 复制链接、菜单、焦点行为 | 简短原生 JS | 不产生业务权限 | 正常导航 |
| 通知列表与已读 | GET/POST 局部刷新 | 私人缓存隔离 | 完整页面可操作 |

任何 HTMX 请求都是普通 HTTP 请求：必须逐请求认证、对象级授权、CSRF 校验和服务端字段校验。不得依赖 `HX-Request` 或隐藏按钮鉴权。POST 被重复触发时仍需业务层幂等。

## 2. HTML 片段契约

- 所有对用户可见的重要操作均有不依赖 JS 的完整页面或表单路径；服务器根据请求协商返回完整页面或指定片段，绝不在核心业务规则上分叉。
- `GET` 只读，`POST`/`DELETE` 更改状态；不允许通过预取 GET 引发收藏、登出、删除或关注变化。
- 片段有明确的 template、目标 DOM ID、HTTP 状态码、错误态、空态、加载态和权限拒绝态；不能把 `200 + 成功 HTML` 作为唯一返回路径。
- HTMX 导航应保留浏览器前进/后退、焦点位置、无障碍提示、URL 可分享；高风险表单跳转到完整错误页更稳妥。
- 客户端不得信任服务端返回的原始富文本：Markdown 在服务端渲染前完成安全净化；禁止从用户输入动态生成任意 HTML 属性/脚本。

## 3. HTMX + CSRF + CSP

- 锁定经审计的 HTMX **具体版本**，自托管脚本文件，启用 SRI（若 CDN）或自托管 CSP；禁止未经审批加载外部运行时代码。
- Django CSRF 中间件启用；HTML 表单使用 `{% csrf_token %}`；HTMX 非表单更改请求通过可信模板显式注入 `X-CSRFToken`。不得直接将 cookie 内容拼接进不受控 DOM。
- 禁止使用 HTMX `javascript:`/`js:` 属性求值、`hx-on` 内联脚本或未经评估的动态 `hx-vals`；CSP 尽量不开放 `unsafe-eval` / `unsafe-inline`，先在 staging 实测具体版本。
- 每个响应验证 `Vary`, `Cache-Control`; 登录态、通知、邀请码、后台及 CSRF 相关片段设 `private, no-store`；匿名缓存不包含登录用户个性化信息。
- 显示新发帖/回复的局部 HTML 必须由同一授权和可见性逻辑生成，严禁返回草稿/隐藏/已删除内容给非授权用户。

## 4. 页面与视觉系统

设计参考优先级 V2EX > NodeSeek，但不复制其 HTML、CSS、商标、图片。色板克制、排版紧凑但易读、节点组织清晰、少阴影少大卡片、不采用 Hacker News 视觉。主内容列宽、行高、字体、边距、按钮尺寸等写入 token，**不在此时冻结具体像素**，必须通过真实桌面/手机设计评审决定。

基础 token：`color.bg`, `color.surface`, `color.text`, `color.muted`, `color.border`, `color.accent`, `space.1..8`, `radius.sm/md`, `typography.body/small/title`, `focus.ring`。支持浅色/深色时，应保持对比度与组件语义一致，而不是机械反转色彩。

页面模块：首页、节点页、主题页、回复编辑、账户、邀请码、通知、收藏、管理后台。组件：导航、节点标签、主题行、用户头像、回复楼层、分页、表单字段、错误提示、操作菜单、确认对话框、加载/空状态。

## 5. 无障碍与性能预算（上线门禁）

- 采用 WCAG 2.2 AA 作为目标：键盘可达、清楚的 focus ring、可访问名称、表单报错关联、状态变化可读屏通知；动效遵循 `prefers-reduced-motion`。
- 首屏页面关键内容 SSR；正常网络下限制首屏 JavaScript 体积，**具体阈值在性能基准数据确认后冻结**，不能先编造实测速度。
- 通过 320px、375px、768px、1280px 常见宽度与键盘/屏幕阅读器抽样；无横向溢出和隐藏关键操作。
- 浏览器测试 Chrome/Firefox/WebKit 的主路径；CI 与人工抽检均保存版本、截图、控制台错误、网络请求日志。

## 6. 添加前端依赖的条件

只有在相同功能采用原生 JS 的实现成本/缺陷率明显升高、HTMX 不适用、或业务需要复杂本地状态时，才提出 Alpine.js / 其他框架 ADR，提供真实用例、bundle 增量、CSP 影响与退出策略。

**官方文档**：https://htmx.org/docs/ ; https://htmx.org/attributes/hx-headers/ ; https://docs.djangoproject.com/en/5.2/ref/csrf/ ; https://www.w3.org/TR/WCAG22/
