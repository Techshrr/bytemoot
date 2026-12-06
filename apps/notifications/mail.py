"""Unified transactional email service reading dynamic site branding."""

from django.core.mail import send_mail

from apps.siteconfig.models import SiteSettings


def current_site_name() -> str:
    name = SiteSettings.objects.filter(pk=1).values_list("site_name", flat=True).first()
    return (name or "").strip() or "ByteMoot"


class MailService:
    @staticmethod
    def _send(subject: str, body: str, recipient: str, *, label: str) -> None:
        if send_mail(subject, body, None, [recipient]) != 1:
            raise RuntimeError(f"{label} email was not accepted")

    @classmethod
    def send_verification(cls, recipient: str, link: str) -> None:
        site = current_site_name()
        body = (
            f"你正在验证 {site} 的账户邮箱，请在 24 小时内打开以下链接并提交确认：\n"
            f"{link}\n\n"
            "如果这不是你的操作，请直接忽略此邮件。"
        )
        cls._send(f"确认你的 {site} 邮箱", body, recipient, label="Verification")

    @classmethod
    def send_password_reset(cls, recipient: str, link: str) -> None:
        site = current_site_name()
        body = (
            f"我们收到了你的 {site} 密码重置请求，请在 30 分钟内打开以下链接完成设置：\n"
            f"{link}\n\n"
            "如果这不是你的操作，请直接忽略此邮件，你的密码不会被修改。"
        )
        cls._send(f"重置 {site} 密码", body, recipient, label="Password reset")

    @classmethod
    def send_login_code(cls, recipient: str, code: str) -> None:
        site = current_site_name()
        body = (
            f"你正在使用邮箱动态验证码登录 {site}，本次 6 位登录验证码为：\n\n"
            f"{code}\n\n"
            "验证码 10 分钟内有效，单次使用后即失效。如果这不是你的操作，请直接忽略此邮件。"
        )
        cls._send(f"{site} 登录验证码：{code}", body, recipient, label="Login code")

    @classmethod
    def send_provider_linked(cls, recipient: str, provider: str) -> None:
        site = current_site_name()
        provider_label = "Google" if provider == "google" else "GitHub"
        body = (
            f"你的 {site} 账户刚刚绑定了 {provider_label} 第三方登录方式。\n\n"
            "如果这不是你的操作，请立即登录账户解除绑定、修改密码并退出其他全部设备。"
        )
        cls._send(f"{site} 安全提醒：已绑定第三方登录", body, recipient, label="Security notice")

    @classmethod
    def send_provider_unlinked(cls, recipient: str, provider: str) -> None:
        site = current_site_name()
        provider_label = "Google" if provider == "google" else "GitHub"
        body = (
            f"你的 {site} 账户已解除 {provider_label} 第三方登录绑定，"
            "系统已同步使其他设备上的旧登录会话失效。\n\n"
            "如果这不是你的操作，请立即重置密码并检查账户安全记录。"
        )
        cls._send(f"{site} 安全提醒：已解绑第三方登录", body, recipient, label="Security notice")

    @classmethod
    def send_moderation_hidden(cls, recipient: str, *, target_kind: str) -> None:
        site = current_site_name()
        kind_label = "主题" if target_kind == "topic" else "回复"
        body = (
            f"你在 {site} 发布的某条{kind_label}经社区审核处理后已设为隐藏状态。\n\n"
            "如有疑问，请通过社区合规渠道联系站点管理员。"
        )
        cls._send(f"{site} 社区审核通知", body, recipient, label="Moderation notice")
