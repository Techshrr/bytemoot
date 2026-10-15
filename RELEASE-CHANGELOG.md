# ByteMoot 技术规范与开发实施蓝图 — 版本说明

**版本**：v1.0.1 FINAL  
**定稿日期**：2026-10-16  
**基于**：2026-10-15 v1.0.1 技术规范与开发实施蓝图增补版  
**用途**：供开发团队与 AI 辅助工程使用的设计基线；**不是可运行项目、测试报告或生产部署许可**。

## 保留的核心设计（不重构）

- Python 3.13 / Django 5.2 LTS、PostgreSQL 18、Redis、Nginx + Gunicorn/WSGI、Docker Compose、Django Templates 和模块化单体。
- 24 张自有业务表与 204 个设计字段保持结构不变；沿用独立 schema generator/CSV/ERD，不虚构已经生成的 Django migrations。
- 邮箱、Google、GitHub 三种注册登录；注册模式 OPEN/INVITE_ONLY/CLOSED；所有新账号统一邀请码门禁、最终原子事务核销。
- 已绑定账号登录和已登录后再绑定 OAuth 无需邀请码；禁止按同邮箱自动合并；注册策略切换时最终提交重新检查。
- Transactional Outbox + 独立 Worker；Django Admin 负责内部基础数据，自主业务 UI 负责运营流程。

## 新增与强化（docs/18–28）

1. SSR/HTMX/原生 JS 使用边界，CSRF、CSP、UI 设计系统、无 JS 降级及无障碍。
2. Outbox Worker 状态机、租约、幂等与故障重放，明确不强制 Celery/ASGI。
3. 中英文混合搜索验收语料、隐私权限和替换搜索引擎的触发条件。
4. 生产优先 R2 Standard + 自有 StoragePort + 独立对象备份，保持服务商可替换。
5. 反滥用/登录/邀请码多维度风控和 Redis 故障安全降级。
6. 2026–2031 生命周期管理、Django/PG 安全补丁与升级窗口。
7. SLI/SLO、告警、恢复运行手册与维护日历。
8. 25 个新增可追踪验收条目，并将全部已有及新增用例置为 NOT_RUN。
9. 账户、对象与关系数据的导出/隐私/退出策略，长期 ADR 变更控制。

## 暂不采纳

默认 Alpine.js、Celery、Elasticsearch、ASGI/Uvicorn、React SPA、Kubernetes、微服务。未来可以用 ADR 和实测证据引入，而不是永久禁止。

## 特别声明

所谓“3–5 年不改变架构”是稳定业务协议、数据主键、模块边界与运行模式；**任何安全补丁与受支持大版本迁移都必须照常进行**。Django 5.2 官方扩展支持预计到 2028-04，PostgreSQL 18 到 2030-11；以官方公告为准。