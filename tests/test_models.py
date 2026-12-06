"""Tests for the request and response models.

Most of these are exercised indirectly through the API's 422 responses. The
tests here cover guarantees that are easy to break by "tidying up" the models
later and that no endpoint test would notice.
"""

import pytest
from pydantic import ValidationError

from app.models import LoginRequest, UserCreate, UserOut


def test_login_does_not_apply_the_signup_password_policy():
    """The reason LoginRequest exists separately from UserCreate.

    Account creation enforces a minimum password length. Authentication must
    not: if that minimum is raised later, every existing user with a shorter
    password would be locked out of their own account by a validation error
    before the password was even checked.
    """
    short = "abc"
    with pytest.raises(ValidationError):
        UserCreate(name="A", email="a@example.com", password=short)

    # Same value, accepted for login.
    assert LoginRequest(email="a@example.com", password=short).password == short


def test_login_request_has_no_name_field():
    """Callers used to have to send a `name` that was then ignored."""
    assert "name" not in LoginRequest.model_fields


def test_user_out_cannot_carry_a_password_in_any_form():
    """Structural, not a habit each endpoint has to remember.

    Pydantic drops fields that are not declared, so even handing UserOut a hash
    cannot produce one in a response.
    """
    assert not {"password", "password_hash"} & set(UserOut.model_fields)

    leaky = UserOut.model_validate(
        {"id": 1, "name": "A", "email": "a@example.com", "password_hash": "$2b$12$secret"},
    )

    assert "secret" not in leaky.model_dump_json()


def test_password_length_is_capped_at_bcrypts_limit():
    """bcrypt only reads the first 72 bytes, so anything longer is silently
    ignored rather than adding security. The cap makes that explicit."""
    with pytest.raises(ValidationError):
        UserCreate(name="A", email="a@example.com", password="x" * 73)


def test_invalid_email_is_rejected():
    with pytest.raises(ValidationError):
        UserCreate(name="A", email="not-an-email", password="a-good-password")
