"""Tests for standardized legal pages, partner governance, ?next= safety, and copy hygiene."""

from __future__ import annotations

import pytest
from allauth.account.models import EmailAddress
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.nodes.models import Group, Node
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db
PASSWORD = "legal-copy-password-921!"


def test_legal_pages_auth_links_and_zero_engineering_jargon():
    c = Client()
    for url_name in ("about", "terms", "privacy", "partners-directory", "escrow-hub"):
        resp = c.get(reverse(url_name))
        assert resp.status_code == 200, url_name
        html = resp.content.decode("utf-8")
        assert "Self-Hosted Security Baseline" not in html
        assert "单事务 S0 门禁" not in html
        assert "技术栈基线" not in html
        assert "LLMs 检索索引" not in html

    partners_html = c.get(reverse("partners-directory")).content.decode("utf-8")
    assert "商家入驻与合作规则" in partners_html
    assert "商家申请与信息披露规范" in partners_html

    terms_html = c.get(reverse("terms")).content.decode("utf-8")
    assert "服务条款" in terms_html

    # Auth pages expose Terms & Privacy notices and strip theme toggle.
    for route in ("login", "login-code", "recover-account"):
        html = c.get(reverse(route)).content.decode("utf-8")
        assert reverse("terms") in html
        assert reverse("privacy") in html
        assert "data-theme-toggle" not in html

    # Default closed indexing omits llms-txt <link> from home <head>.
    home_html = c.get(reverse("home")).content.decode("utf-8")
    assert 'title="LLMs Context"' not in home_html
    assert "Self-Hosted Security Baseline" not in home_html
    assert "LLMs 检索索引" not in home_html


def test_login_safe_next_redirect_and_rejects_external_open_redirect():
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "email_signup_enabled": True}
    )
    user = RegistrationService.register_email(
        username="nextuser", email="nextuser@example.test", password=PASSWORD
    )
    User.objects.filter(pk=user.pk).update(status=User.Status.ACTIVE, is_active=True)
    EmailAddress.objects.filter(user=user).update(verified=True)

    group = Group.objects.create(slug="nxt-g", name="Next")
    Node.objects.create(group=group, slug="nxt-n", name="Next Node")

    c = Client()
    safe_resp = c.post(
        reverse("login"),
        {"email": "nextuser@example.test", "password": PASSWORD, "next": "/escrow/"},
    )
    assert safe_resp.status_code == 302
    assert safe_resp["Location"] == "/escrow/"

    c2 = Client()
    evil_resp = c2.post(
        reverse("login"),
        {"email": "nextuser@example.test", "password": PASSWORD, "next": "https://evil.example/"},
    )
    assert evil_resp.status_code == 302
    assert evil_resp["Location"] == "/"
