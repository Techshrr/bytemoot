# 升级说明

## M1 升级到 M2a（仅开发环境）

保留数据卷与已有密钥。重新运行 `bash scripts/init-local-secrets.sh`，仅补充独立的
`invitation_code_key` 与 `invitation_email_key`。重新构建 web，使用新镜像执行
`python manage.py migrate --noinput`，再重建 web 容器。详见 [M2a 说明](docs/M2-CORE.md)。
本次新增 allauth 邮箱相关表、五张业务表及默认 CLOSED 策略；已有策略不会被种子迁移覆盖。
应用回滚时保留新增表，不对已有数据执行反向删表。尚未批准生产升级。

官方仓库：https://github.com/Techshrr/bytemoot

M1 为原设计规范增加可执行源码，目前没有已发布应用版本需要升级。请使用新的开发数据库，按 [M1 开发说明](docs/M1-DEVELOPMENT.md) 运行，保留已有凭据文件与数据卷。

Redis 新增独立密码文件 `deploy/secrets/redis_password`。重新运行本地秘密初始化脚本只补充缺失文件，然后重建开发服务即可；不要直接覆盖已有数据库密码。

生产安装、升级和发布脚本仍处于阻断状态。撤销首次用户迁移会删除用户数据，仅允许在可丢弃测试库中验证。后续升级前应先备份数据。
