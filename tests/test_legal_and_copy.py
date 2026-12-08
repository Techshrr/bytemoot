"""Tests for standardized legal pages, partner governance, ?next= safety, and copy hygiene."""

from __future__ import annotations

from pathlib import Path

import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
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
    assert "商家入驻与核验流程表" in partners_html
    assert "商家信息强制披露规范表" in partners_html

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


def test_v51_polish_csp_seo_a11y_and_copy():
    base = Path(settings.BASE_DIR)
    enhance_js = (base / "apps/web/static/web/enhance.js").read_text(encoding="utf-8")
    assert "style=" not in enhance_js

    escrow_detail = (base / "apps/web/templates/web/escrow_detail.html").read_text(
        encoding="utf-8"
    )
    assert "id_escrow_dispute_reason" in escrow_detail
    assert 'data-confirm-dialog="' in escrow_detail
    assert escrow_detail.count("data-confirm-dialog=") >= 5
    assert 'value="arbitrate_refund"' in escrow_detail

    c = Client()
    home_html = c.get(reverse("home")).content.decode("utf-8")
    assert '<h1 class="sr-only">' in home_html

    partners_html = c.get(reverse("partners-directory")).content.decode("utf-8")
    assert "申请合作展示了" not in partners_html
    assert "申请合作展示者" in partners_html

    seo_routes = (
        "terms",
        "privacy",
        "about",
        "partners-directory",
        "escrow-hub",
        "featured-topics",
        "lottery-hub",
        "checkin-hub",
        "links-directory",
    )
    for route_name in seo_routes:
        resp = c.get(reverse(route_name))
        assert resp.status_code == 200
        html = resp.content.decode("utf-8")
        assert '<link rel="canonical"' in html
        assert '<meta name="description"' in html
        assert 'property="og:title"' in html


def test_standardized_two_column_legal_docs_and_console_topbar_link():
    c = Client()
    for route_name in ("terms", "privacy", "about", "partners-directory"):
        html = c.get(reverse(route_name)).content.decode("utf-8")
        assert 'class="doc-shell"' in html
        assert 'class="doc-rail"' in html
        assert 'class="doc-article"' in html

    terms_html = c.get(reverse("terms")).content.decode("utf-8")
    assert "十、条款修订、法律适用与争议解决" in terms_html
    assert "【待运营主体确认】" in terms_html

    privacy_html = c.get(reverse("privacy")).content.decode("utf-8")
    assert "sessionid" in privacy_html
    assert "bm-theme" in privacy_html
    assert "bm-ann-seen" in privacy_html
    assert ".jsonl" in privacy_html
    assert "90 天" in privacy_html

    su = User.objects.create_superuser(
        username="navsu", email="navsu@example.test", password=PASSWORD
    )
    User.objects.filter(pk=su.pk).update(status=User.Status.ACTIVE, is_active=True)
    sc = Client()
    sc.force_login(su)
    home_su = sc.get(reverse("home")).content.decode("utf-8")
    assert reverse("console:dashboard") in home_su
