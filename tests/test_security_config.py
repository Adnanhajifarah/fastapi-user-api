"""Tests for the startup guard on the JWT signing key.

The key signs every token, so whoever holds it can forge a token for any user.
A development default is convenient locally but it is committed to a public
repository, which means it is not secret. Deploying without setting a real one
would silently sign real tokens with a publicly known string.

The guard turns that silent compromise into a loud startup failure. These tests
reload app.security under different environments to check it fires and, just as
importantly, that it does not fire when it should not.
"""

import importlib

import pytest

import app.security


@pytest.fixture(autouse=True)
def restore_security_module():
    """Put app.security back the way the suite expects after each reload."""
    yield
    importlib.reload(app.security)


def test_production_without_a_real_secret_refuses_to_start(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY must be set"):
        importlib.reload(app.security)


def test_production_with_a_real_secret_starts_normally(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_SECRET_KEY", "a-genuinely-secret-value")

    reloaded = importlib.reload(app.security)

    assert reloaded.SECRET_KEY == "a-genuinely-secret-value"


def test_development_without_a_secret_is_allowed(monkeypatch):
    """Local work must stay zero-setup; the guard is about production only."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    reloaded = importlib.reload(app.security)

    assert reloaded.SECRET_KEY == reloaded._DEVELOPMENT_SECRET


def test_a_token_cannot_be_verified_with_a_different_key(monkeypatch):
    """Why the guard matters: tokens are only trustworthy while the key is.

    A token signed with one key must be rejected by a service using another,
    which is exactly what would happen - in reverse - if an attacker knew the
    development key.
    """
    monkeypatch.setenv("JWT_SECRET_KEY", "key-number-one")
    first = importlib.reload(app.security)
    token = first.create_access_token(subject="someone@example.com")

    monkeypatch.setenv("JWT_SECRET_KEY", "key-number-two")
    second = importlib.reload(app.security)

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        second.decode_access_token(token)
    assert exc.value.status_code == 401
