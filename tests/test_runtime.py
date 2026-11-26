from socket import socket
from unittest.mock import patch

import pytest
from django.db import OperationalError
from redis.exceptions import RedisError

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.notifications.models import OutboxEvent
from apps.notifications.worker import process_next_registration
from apps.siteconfig.models import RegistrationPolicy


@pytest.mark.django_db
def test_home_is_honest_and_no_signup(client):
    response = client.get('/')
    assert response.status_code == 200
    assert 'ByteMoot' in response.content.decode()
    assert client.get('/accounts/signup/').status_code == 404
    assert client.get('/admin/').status_code == 404


@pytest.mark.django_db
def test_signup_enforces_policy_and_queues_confirmation(client):
    url = '/accounts/signup/'
    data = {
        'username': 'member', 'email': 'member@example.com',
        'password': 'test-only-password-938!',
    }
    assert client.post(url, data).status_code == 404
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={'mode': 'INVITE_ONLY'})
    with patch('apps.web.views._signup_budget', return_value=True):
        assert client.post(url, data).status_code == 400
        assert not User.objects.exists()
        RegistrationPolicy.objects.filter(pk=1).update(mode='OPEN')
        first = client.post(url, data)
        duplicate = client.post(url, data)
    assert first.status_code == duplicate.status_code == 200
    assert first.context['message'] == duplicate.context['message']
    assert User.objects.get().status == User.Status.PENDING_VERIFICATION
    assert OutboxEvent.objects.filter(event_type='account.registered.v1').count() == 1


@pytest.mark.django_db
def test_signup_denies_writes_when_rate_limit_unavailable(client):
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={'mode': 'OPEN'})
    with patch('apps.web.views._signup_budget', side_effect=RedisError):
        assert client.post('/accounts/signup/').status_code == 503
    assert not User.objects.exists()


def test_liveness_needs_no_database(client):
    assert client.get('/healthz').json() == {'status': 'ok'}


def test_readiness_hides_backend_failure(client):
    with patch('apps.web.views.connection.cursor', side_effect=OperationalError('secret')):
        response = client.get('/readyz')
    assert response.status_code == 503
    assert 'secret' not in response.content.decode()
    assert response['Cache-Control'] == 'no-store'


def test_pending_migrations_are_not_ready(client):
    with patch('apps.web.views.connection.cursor'), patch(
        'django.db.migrations.executor.MigrationExecutor'
    ) as executor, patch('apps.web.views.Redis.from_url') as redis:
        executor.return_value.migration_plan.return_value = [('accounts.0001_initial', False)]
        response = client.get('/readyz')
    assert response.status_code == 503
    assert response.json() == {'status': 'unavailable'}
    assert response['Cache-Control'] == 'no-store'
    redis.assert_not_called()


def test_ready_passes_redis_password(client, settings):
    settings.REDIS_PASSWORD = 'disposable-test-password'
    with patch('apps.web.views.connection.cursor'), patch(
        'django.db.migrations.executor.MigrationExecutor'
    ) as executor, patch('apps.web.views.Redis.from_url') as redis:
        executor.return_value.migration_plan.return_value = []
        response = client.get('/readyz')
    assert response.status_code == 200
    assert redis.call_args.kwargs['password'] == settings.REDIS_PASSWORD


@pytest.mark.django_db
def test_readiness_real_dependencies(client):
    assert client.get('/readyz').status_code == 200


@pytest.mark.django_db
def test_redis_connection_loss_keeps_public_reads_and_durable_mail(client, settings, mailoutbox):
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "OPEN"})
    user = RegistrationService.register_email(
        username="outage", email="outage@example.test", password="test-only-outage-915!",
    )
    # Reserve a local port without listening, so Redis gets a real connection error.
    with socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        settings.REDIS_URL = f"redis://127.0.0.1:{unavailable.getsockname()[1]}/0"
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        assert client.get("/").status_code == 200
        assert client.get("/search/", {"q": "IPv6"}).status_code == 503
        response = client.post("/accounts/signup/", {
            "username": "blocked",
            "email": "blocked@example.test",
            "password": "test-only-outage-916!",
        })
        assert response.status_code == 503
        assert not User.objects.filter(username="blocked").exists()
        assert OutboxEvent.objects.count() == 1
        assert process_next_registration("https://bytemoot.example")
    assert OutboxEvent.objects.get(aggregate_id=user.pk).status == OutboxEvent.Status.DONE
    assert len(mailoutbox) == 1
    assert mailoutbox[0].to == [user.email]


def test_secret_missing_fails_closed(monkeypatch):
    from django.core.exceptions import ImproperlyConfigured

    from config.settings.base import secret

    monkeypatch.delenv('M1_TEST_SECRET', raising=False)
    monkeypatch.delenv('M1_TEST_SECRET_FILE', raising=False)
    with pytest.raises(ImproperlyConfigured):
        secret('M1_TEST_SECRET')


def test_secret_file_and_conflict(monkeypatch, tmp_path):
    from django.core.exceptions import ImproperlyConfigured

    from config.settings.base import secret

    source = tmp_path / 'secret'
    source.write_text('unit-test-value\n', encoding='utf-8')
    monkeypatch.setenv('M1_TEST_SECRET_FILE', str(source))
    monkeypatch.delenv('M1_TEST_SECRET', raising=False)
    assert secret('M1_TEST_SECRET') == 'unit-test-value'
    monkeypatch.setenv('M1_TEST_SECRET', 'conflict')
    with pytest.raises(ImproperlyConfigured):
        secret('M1_TEST_SECRET')


@pytest.mark.django_db
def test_security_headers(client):
    response = client.get('/')
    assert response['X-Frame-Options'] == 'DENY'
    assert "frame-ancestors 'none'" in response['Content-Security-Policy']
    assert response['X-Content-Type-Options'] == 'nosniff'


def test_redis_failure_is_not_ready(client):
    from redis.exceptions import ConnectionError

    with patch('apps.web.views.connection.cursor'), patch(
        'django.db.migrations.executor.MigrationExecutor'
    ) as executor, patch(
        'apps.web.views.Redis.from_url', side_effect=ConnectionError('private endpoint')
    ) as redis:
        executor.return_value.migration_plan.return_value = []
        response = client.get('/readyz')
    redis.assert_called_once()
    assert response.status_code == 503
    assert response.json() == {'status': 'unavailable'}


def test_smtp_port_465_uses_implicit_ssl(monkeypatch):
    import importlib

    import config.settings.base as base_settings

    monkeypatch.setenv('SMTP_PORT', '465')
    try:
        reloaded = importlib.reload(base_settings)
        assert reloaded.EMAIL_USE_SSL is True
        assert reloaded.EMAIL_USE_TLS is False
    finally:
        monkeypatch.delenv('SMTP_PORT', raising=False)
        importlib.reload(base_settings)


@pytest.mark.django_db
def test_oauth_start_csp_allows_only_matching_provider_origin(client, settings):
    settings.SOCIALACCOUNT_PROVIDERS = {
        'google': {'APP': {'client_id': 'g-id', 'secret': 'g-sec'}},
        'github': {'APP': {'client_id': 'gh-id', 'secret': 'gh-sec'}},
    }
    home_csp = client.get('/')['Content-Security-Policy']
    assert "form-action 'self'" in home_csp
    assert 'accounts.google.com' not in home_csp and 'github.com' not in home_csp

    google_csp = client.get('/accounts/oauth/google/')['Content-Security-Policy']
    assert "form-action 'self' https://accounts.google.com" in google_csp
    assert 'github.com' not in google_csp

    github_csp = client.get('/accounts/oauth/github/')['Content-Security-Policy']
    assert "form-action 'self' https://github.com" in github_csp
    assert 'accounts.google.com' not in github_csp
