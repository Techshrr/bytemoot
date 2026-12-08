"""Template filters for /console/ unified Chinese status, labels, and formatting."""

from __future__ import annotations

from django import template

register = template.Library()

_SUCCESS_CODES = {
    "READY",
    "ACTIVE",
    "PUBLISHED",
    "COMPLETED",
    "DONE",
    "RESOLVED",
    "DRAWN",
    "TRUE",
    "FUNCTIONAL_VERIFIED",
    "CREDENTIAL_VERIFIED",
}
_WARN_CODES = {
    "PENDING_ACCEPT",
    "AWAITING_DEPOSIT",
    "FUNDED",
    "DELIVERED",
    "PENDING",
    "PENDING_VERIFICATION",
    "PROCESSING",
    "OPEN",
    "TRIAGED",
    "READ_ONLY",
    "UNCONFIGURED",
    "CONFIG_PRESENT",
    "ENDPOINT_REACHABLE",
    "INVITE_ONLY",
}
_DANGER_CODES = {
    "DISPUTED",
    "SUSPENDED",
    "REVOKED",
    "FAILED",
    "MISCONFIGURED",
    "STATE_MISCONFIGURED",
    "UNAVAILABLE",
    "HIDDEN",
    "REJECTED",
    "CANCELLED",
    "CLOSED",
    "BLOCKED",
    "EXPIRED",
    "EXHAUSTED",
    "DELETED",
    "QUARANTINED",
}

STATUS_LABELS = {
    "DISABLED": "已关闭",
    "UNSET": "尚未配置",
    "UNCONFIGURED": "尚未配置",
    "DEFAULT": "使用默认设置",
    "DEPLOY": "由服务器统一管理",
    "READY": "配置已就绪",
    "CONFIG_PRESENT": "已填写，尚未验证",
    "ENDPOINT_REACHABLE": "服务地址可以正常连接",
    "CREDENTIAL_VERIFIED": "密钥验证通过",
    "FUNCTIONAL_VERIFIED": "功能测试成功",
    "BLOCKED": "已被安全策略拦截",
    "MISCONFIGURED": "配置存在问题",
    "STATE_MISCONFIGURED": "配置存在问题",
    "UNAVAILABLE": "服务暂不可用",
    "CLOSED": "已关闭",
    "INVITE_ONLY": "仅邀请注册",
    "OPEN": "待处理",
    "ACTIVE": "正常",
    "PENDING_VERIFICATION": "待邮箱验证",
    "SUSPENDED": "已停用",
    "EXHAUSTED": "已用尽",
    "EXPIRED": "已过期",
    "REVOKED": "已撤销",
    "PUBLISHED": "已发布",
    "HIDDEN": "已隐藏",
    "READ_ONLY": "只读锁定",
    "ARCHIVED": "已归档",
    "PENDING": "等待发送",
    "PROCESSING": "正在发送",
    "DONE": "已发送",
    "FAILED": "发送失败",
    "TRIAGED": "复核中",
    "RESOLVED": "已办结",
    "REJECTED": "已驳回",
    "DELETED": "已删除",
    "QUARANTINED": "已隔离",
}

REG_MODE_LABELS = {
    "CLOSED": "关闭注册",
    "INVITE_ONLY": "仅允许邀请码注册",
    "OPEN": "开放注册",
}

SOURCE_LABELS = {
    "DEPLOY": "由服务器统一管理",
    "DEPLOY_OVERRIDE": "由服务器强制关闭",
    "DB": "管理后台配置",
    "DEFAULT": "使用默认设置",
    "UNSET": "尚未配置",
    "SECRET_MISSING": "缺少安全密钥",
    "FAIL_CLOSED_DEPLOY": "已沿用服务器安全配置",
    "UNAVAILABLE": "服务暂不可用",
    "FILE": "由服务器安全文件提供",
    "ENV": "由服务器环境配置提供",
    "SETTINGS": "由服务器运行配置提供",
}

AUDIT_SUBJECT_LABELS = {
    "console_reauth": "管理员身份验证成功",
    "console_reauth_failed": "管理员身份验证失败",
    "console_access_denied": "越权访问管理后台已拦截",
    "site_settings": "全站设置与品牌调整",
    "registration_policy": "注册方式与通道调整",
    "integration_config": "第三方服务配置调整",
    "invitation_issued": "签发新邀请码",
    "invitation_revoked": "撤销邀请码",
    "diagnostic_turnstile": "测试 Cloudflare 人机验证",
    "diagnostic_oauth": "测试第三方登录服务",
    "diagnostic_smtp": "测试邮件发送服务",
    "diagnostic_storage": "检查文件存储与冗余资源",
    "outbox_retry": "重新发送失败邮件",
    "system_outbox_retry": "系统重排失败邮件队列",
    "account_status": "调整成员账号状态",
    "force_logout": "强制退出成员登录",
    "superuser_flag": "调整超级管理员权限",
    "site_role": "调整全站版主/管理员角色",
    "node_moderator": "调整版块版主权限",
    "wallet_adjust": "调整成员鸡腿与经验",
    "node_group": "管理版块分组",
    "node": "管理讨论版块",
    "moderation_action": "执行主题管理操作",
    "topic_moved": "移动主题所属版块",
    "reply_visibility": "调整回复展示状态",
    "report_reviewed": "处理成员举报",
    "report_restored": "恢复已隐藏内容",
    "escrow_policy": "发布担保费率与规则版本",
    "escrow_arbitrated": "担保争议裁决",
    "lottery_drawn": "抽奖活动开奖",
    "lottery_redrawn": "抽奖活动补抽",
    "lottery_cancelled": "取消抽奖活动",
    "announcement": "发布或切换全站公告",
    "directory_item": "管理合作商家与友站目录",
    "maintenance_cli": "通过运维工具切换维护状态",
}

EVENT_TYPE_LABELS = {
    "account.verification_requested.v1": "注册邮箱验证邮件",
    "account.login_code_requested.v1": "一次性登录验证码邮件",
    "account.password_reset_requested.v1": "找回密码重置邮件",
    "account.provider_linked.v1": "第三方登录绑定提醒",
    "account.provider_unlinked.v1": "第三方登录解绑提醒",
    "moderation.target_hidden.v1": "内容违规隐藏通知",
    "escrow.status_changed.v1": "担保交易进度通知",
    "discussion.reply_created.v1": "新回复站内通知",
    "email.signup_code": "注册验证邮件",
}

SECURITY_EVENT_LABELS = {
    "LOGIN_SUCCEEDED": "登录成功",
    "LOGIN_FAILED": "登录失败",
    "PASSWORD_CHANGED": "修改密码",
    "PASSWORD_RESET_COMPLETED": "完成密码重置",
    "EMAIL_VERIFIED": "完成邮箱验证",
    "OAUTH_LINKED": "绑定第三方账号",
    "OAUTH_UNLINKED": "解绑第三方账号",
    "LOGOUT_ALL": "退出全部设备登录",
    "ACCOUNT_SUSPENDED": "账号被停用",
    "ACCOUNT_RESTORED": "账号恢复正常",
    "ACCOUNT_CLOSED": "账号已注销",
}

REPORT_CATEGORY_LABELS = {
    "SPAM": "垃圾广告 / 刷屏",
    "ABUSE": "人身攻击 / 不当言论",
    "FRAUD": "欺诈 / 虚假交易信息",
    "ILLEGAL": "违法违规内容",
    "OTHER": "其他违规问题",
}

CREATED_VIA_LABELS = {
    "EMAIL": "邮箱注册",
    "GOOGLE": "Google 注册",
    "GITHUB": "GitHub 注册",
    "ADMIN": "管理员创建",
}

READ_PERM_LABELS = {
    "PUBLIC": "公开浏览",
    "LOGIN": "登录后可见",
    "REPLY": "回复后可见",
    "LEVEL": "指定等级可见",
}

ASSET_PURPOSE_LABELS = {
    "AVATAR": "用户头像",
    "ATTACHMENT": "帖子附件图片",
}

TOPIC_KIND_LABELS = {
    "DISCUSSION": "普通讨论",
    "BENCHMARK": "测评报告",
    "PROMO": "商业推广",
    "LOTTERY": "抽奖活动",
    "HELP": "求助问答",
    "TRADE_SELL": "资源出售",
    "TRADE_BUY": "资源求购",
    "TRADE_GROUP": "合租拼车",
}

INVITE_STATE_LABELS = {
    "ACTIVE": "有效可用",
    "EXHAUSTED": "已用完",
    "EXPIRED": "已过期",
    "REVOKED": "已撤销",
}

SECRET_FRIENDLY_NAMES = {
    "DJANGO_SECRET_KEY": "网站核心安全密钥",
    "DB_PASSWORD": "数据库管理密码",
    "REDIS_PASSWORD": "缓存服务密码",
    "INVITATION_CODE_KEY": "邀请码加密密钥",
    "INVITATION_EMAIL_KEY": "邀请邮箱校验密钥",
    "TURNSTILE_SECRET_KEY": "Cloudflare 人机验证密钥",
    "GOOGLE_OAUTH_CLIENT_SECRET": "Google 登录密钥",
    "GITHUB_OAUTH_CLIENT_SECRET": "GitHub 登录密钥",
    "SMTP_PASSWORD": "邮件服务密码",
    "R2_ACCESS_KEY_ID": "对象存储访问 ID",
    "R2_SECRET_ACCESS_KEY": "对象存储访问密钥",
}


@register.filter
def fmt_bytes(value: int | None) -> str:
    size = int(value or 0)
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


@register.filter
def status_tone(status: str | None) -> str:
    code = (status or "").upper()
    if code in _SUCCESS_CODES:
        return "success"
    if code in _WARN_CODES:
        return "warn"
    if code in _DANGER_CODES:
        return "danger"
    return "neutral"


@register.filter
def status_label(status: str | None) -> str:
    code = (status or "").upper()
    return STATUS_LABELS.get(code, str(status or "-"))


@register.filter
def reg_mode_label(mode: str | None) -> str:
    code = (mode or "").upper()
    return REG_MODE_LABELS.get(code, str(mode or "-"))


@register.filter
def source_label(source: str | None) -> str:
    code = (source or "").upper()
    return SOURCE_LABELS.get(code, str(source or "-"))


@register.filter
def audit_subject_label(subject: str | None) -> str:
    key = (subject or "").strip()
    return AUDIT_SUBJECT_LABELS.get(key, key or "管理操作")


@register.filter
def event_type_label(event_type: str | None) -> str:
    key = (event_type or "").strip()
    return EVENT_TYPE_LABELS.get(key, "系统通知邮件")


@register.filter
def security_event_label(kind: str | None) -> str:
    key = (kind or "").upper()
    return SECURITY_EVENT_LABELS.get(key, str(kind or "账号安全事件"))


@register.filter
def report_category_label(category: str | None) -> str:
    key = (category or "").upper()
    return REPORT_CATEGORY_LABELS.get(key, str(category or "其他"))


@register.filter
def created_via_label(via: str | None) -> str:
    key = (via or "").upper()
    return CREATED_VIA_LABELS.get(key, str(via or "未知"))


@register.filter
def read_perm_label(perm: str | None) -> str:
    key = (perm or "").upper()
    return READ_PERM_LABELS.get(key, str(perm or "公开"))


@register.filter
def asset_purpose_label(purpose: str | None) -> str:
    key = (purpose or "").upper()
    return ASSET_PURPOSE_LABELS.get(key, str(purpose or "图片文件"))


@register.filter
def topic_kind_label(kind: str | None) -> str:
    key = (kind or "").upper()
    return TOPIC_KIND_LABELS.get(key, str(kind or "讨论"))


@register.filter
def invite_state_label(state: str | None) -> str:
    key = (state or "").upper()
    return INVITE_STATE_LABELS.get(key, str(state or "-"))


@register.filter
def secret_friendly_name(key_name: str | None) -> str:
    key = (key_name or "").upper()
    return SECRET_FRIENDLY_NAMES.get(key, "安全密钥")


@register.filter
def storage_backend_label(backend: str | None) -> str:
    val = (backend or "").strip()
    if val.endswith("PrivateR2Storage"):
        return "Cloudflare R2 云端对象存储"
    if "Local" in val or "FileSystem" in val:
        return "服务器本地私有存储"
    return "私有文件存储"


@register.filter
def search_provider_label(provider: str | None) -> str:
    val = (provider or "").strip()
    if "PostgreSQL" in val:
        return "内置数据库全文检索"
    return "站内全文检索"


@register.filter
def fmt_cents_yuan(cents: int | None) -> str:
    val = int(cents or 0)
    return f"¥{val / 100:.2f}"


@register.filter
def fmt_bps_pct(bps: int | None) -> str:
    val = int(bps or 0)
    return f"{val / 100:.2f}%"
