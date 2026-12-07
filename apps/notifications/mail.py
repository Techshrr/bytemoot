"""Unified transactional HTML + plain-text email service reading dynamic site branding."""

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection, send_mail
from django.template.loader import render_to_string

from apps.siteconfig.models import SiteSettings
from apps.siteconfig.runtime import effective_smtp_config
from apps.siteconfig.secrets import get_secret_raw_for_integration


def current_site_name() -> str:
    name = SiteSettings.objects.filter(pk=1).values_list("site_name", flat=True).first()
    return (name or "").strip() or "ByteMoot"


class MailService:
    @staticmethod
    def _render_and_send(
        *,
        subject: str,
        template_base: str,
        context: dict,
        recipient: str,
        label: str,
    ) -> None:
        site_name = current_site_name()
        ctx = {
            "site_name": site_name,
            "subject": subject,
            **context,
        }
        text_body = render_to_string(f"emails/{template_base}.txt", ctx).strip()
        html_body = render_to_string(f"emails/{template_base}.html", ctx)
        smtp_cfg = effective_smtp_config()
        if not smtp_cfg.db_override:
            if (
                send_mail(
                    subject,
                    text_body,
                    smtp_cfg.from_email or None,
                    [recipient],
                    html_message=html_body,
                )
                != 1
            ):
                raise RuntimeError(f"{label} email was not accepted")
            return

        password = get_secret_raw_for_integration(
            "SMTP_PASSWORD", setting_name="EMAIL_HOST_PASSWORD"
        )
        conn = get_connection(
            host=smtp_cfg.host,
            port=smtp_cfg.port,
            username=smtp_cfg.user,
            password=password,
            use_tls=smtp_cfg.use_tls,
            use_ssl=smtp_cfg.use_ssl,
            timeout=int(getattr(settings, "EMAIL_TIMEOUT", 15) or 15),
        )
        msg = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=smtp_cfg.from_email,
            to=[recipient],
            connection=conn,
        )
        msg.attach_alternative(html_body, "text/html")
        if msg.send() != 1:
            raise RuntimeError(f"{label} email was not accepted")

    @classmethod
    def send_verification(cls, recipient: str, link: str) -> None:
        site = current_site_name()
        cls._render_and_send(
            subject=f"确认你的 {site} 邮箱",
            template_base="verify_email",
            context={"heading": f"确认你的 {site} 邮箱", "link": link},
            recipient=recipient,
            label="Verification",
        )

    @classmethod
    def send_password_reset(cls, recipient: str, link: str) -> None:
        site = current_site_name()
        cls._render_and_send(
            subject=f"重置 {site} 密码",
            template_base="password_reset",
            context={"heading": "密码重置请求", "link": link},
            recipient=recipient,
            label="Password reset",
        )

    @classmethod
    def send_login_code(cls, recipient: str, code: str) -> None:
        site = current_site_name()
        cls._render_and_send(
            subject=f"{site} 登录验证码：{code}",
            template_base="login_code",
            context={"heading": "邮箱一次性登录验证码", "code": code},
            recipient=recipient,
            label="Login code",
        )

    @classmethod
    def send_provider_linked(cls, recipient: str, provider: str) -> None:
        site = current_site_name()
        provider_label = "Google" if provider == "google" else "GitHub"
        cls._render_and_send(
            subject=f"{site} 安全提醒：已绑定第三方登录",
            template_base="provider_notice",
            context={
                "heading": f"已绑定 {provider_label} 登录方式",
                "action_mode": "linked",
                "provider_label": provider_label,
            },
            recipient=recipient,
            label="Security notice",
        )

    @classmethod
    def send_provider_unlinked(cls, recipient: str, provider: str) -> None:
        site = current_site_name()
        provider_label = "Google" if provider == "google" else "GitHub"
        cls._render_and_send(
            subject=f"{site} 安全提醒：已解绑第三方登录",
            template_base="provider_notice",
            context={
                "heading": f"已解除 {provider_label} 登录绑定",
                "action_mode": "unlinked",
                "provider_label": provider_label,
            },
            recipient=recipient,
            label="Security notice",
        )

    @classmethod
    def send_moderation_hidden(cls, recipient: str, *, target_kind: str) -> None:
        site = current_site_name()
        kind_label = "主题" if target_kind == "topic" else "回复"
        cls._render_and_send(
            subject=f"{site} 社区审核通知",
            template_base="moderation_hidden",
            context={"heading": "社区内容状态变更通知", "kind_label": kind_label},
            recipient=recipient,
            label="Moderation notice",
        )

    @classmethod
    def send_escrow_status(
        cls,
        recipient: str,
        *,
        order_no: str,
        topic_title: str,
        status_label: str,
        amount_display: str,
        detail_url: str,
        note: str = "",
    ) -> None:
        site = current_site_name()
        cls._render_and_send(
            subject=f"{site} 担保交易更新：{order_no}（{status_label}）",
            template_base="escrow_status",
            context={
                "heading": f"担保订单 {status_label}",
                "order_no": order_no,
                "topic_title": topic_title,
                "status_label": status_label,
                "amount_display": amount_display,
                "detail_url": detail_url,
                "note": note,
            },
            recipient=recipient,
            label="Escrow status notice",
        )
