"""Tests for unified transactional HTML + plain-text email templates (V5)."""

from __future__ import annotations

import pytest
from django.core import mail

from apps.notifications.mail import MailService
from apps.siteconfig.models import SiteSettings

pytestmark = pytest.mark.django_db


def test_all_mail_types_emit_unified_html_and_text_without_engineering_jargon():
    SiteSettings.objects.update_or_create(pk=1, defaults={"site_name": "ByteMoot"})
    mail.outbox.clear()

    MailService.send_verification(
        "u1@example.test", "https://bytemoot.example/accounts/verify-email/#t=1"
    )
    MailService.send_password_reset(
        "u2@example.test", "https://bytemoot.example/accounts/reset/1/#t=2"
    )
    MailService.send_login_code("u3@example.test", "482910")
    MailService.send_provider_linked("u4@example.test", "github")
    MailService.send_provider_unlinked("u5@example.test", "google")
    MailService.send_moderation_hidden("u6@example.test", target_kind="topic")
    MailService.send_escrow_status(
        "u7@example.test",
        order_no="BM-ESC-20261207-ABC123",
        topic_title="[出售] 东京 CN2-GIA",
        status_label="资金已托管",
        amount_display="¥288.00",
        detail_url="https://bytemoot.example/escrow/orders/1/",
        note="担保专员已核验到账",
    )

    assert len(mail.outbox) == 7
    for msg in mail.outbox:
        assert "webmaster@localhost" not in (msg.from_email or "")
        assert len(msg.alternatives) == 1
        html_body, mimetype = msg.alternatives[0]
        assert mimetype == "text/html"
        assert "ByteMoot" in msg.body and "ByteMoot" in html_body
        assert "安全通知邮件" in html_body
        assert "Self-Hosted Security Baseline" not in html_body

    login_msg = mail.outbox[2]
    assert "482910" in login_msg.body
    assert "482910" in login_msg.alternatives[0][0]

    escrow_msg = mail.outbox[6]
    assert "BM-ESC-20261207-ABC123" in escrow_msg.body
    assert "¥288.00" in escrow_msg.alternatives[0][0]
