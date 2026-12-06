"""HTTP-level tests for the user API.

These go through FastAPI's TestClient, which calls the application directly -
real request parsing, validation, dependencies and database, but no network and
no server process.

The security tests here are the point of this file. Every one of them
corresponds to a bug that was actually in this code and was fixed: an
unprotected listing endpoint, a login that revealed which emails were
registered, and a login that revealed the same thing through response time.
Verifying a fix by hand once proves it worked that day; a test is what stops it
coming back.
"""

import time

import pytest

from app.security import create_access_token

PASSWORD_FIELDS = {"password", "password_hash", "hashed_password"}


# ----------------------------------------------------------------- basics


def test_root_reports_the_service_is_running(client):
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"message": "Backend API is running"}


def test_health_check(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


# ------------------------------------------------------------ create user


def test_create_user_returns_201_and_the_created_record(client):
    response = client.post(
        "/users",
        json={"name": "Ada", "email": "ada@example.com", "password": "a-good-password"},
    )

    assert response.status_code == 201
    body = response.json()
    # A 201 should describe what was created, including the id the database
    # assigned - otherwise the caller has to go looking for it.
    assert body["id"] > 0
    assert body["name"] == "Ada"
    assert body["email"] == "ada@example.com"


def test_create_user_never_echoes_any_form_of_the_password(client):
    response = client.post(
        "/users",
        json={"name": "Ada", "email": "ada@example.com", "password": "a-good-password"},
    )

    body = response.json()
    assert not PASSWORD_FIELDS & set(body)
    # Nor the plaintext anywhere in the payload.
    assert "a-good-password" not in response.text


def test_duplicate_email_is_rejected_with_409(client):
    payload = {"name": "Ada", "email": "ada@example.com", "password": "a-good-password"}
    assert client.post("/users", json=payload).status_code == 201

    second = client.post("/users", json=payload)

    # 409 Conflict, raised from Postgres rejecting the unique constraint rather
    # than from a prior SELECT, so two simultaneous signups cannot both win.
    assert second.status_code == 409
    assert second.json()["detail"] == "Email already registered"


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Ada", "email": "not-an-email", "password": "a-good-password"},
        {"name": "Ada", "email": "ada@example.com", "password": "short"},
        {"name": "", "email": "ada@example.com", "password": "a-good-password"},
        {"email": "ada@example.com", "password": "a-good-password"},
    ],
    ids=["bad email", "password too short", "empty name", "name missing"],
)
def test_create_user_validates_its_input(client, payload):
    assert client.post("/users", json=payload).status_code == 422


# -------------------------------------------------------------- list users


def test_listing_users_without_a_token_is_rejected(client, registered_user):
    """The bug this guards: /users used to return every account to anybody.

    No Authorization header at all must not reach the handler.
    """
    response = client.get("/users")

    assert response.status_code in (401, 403)
    assert "test.user@example.com" not in response.text


def test_listing_users_with_a_garbage_token_is_rejected(client, registered_user):
    response = client.get("/users", headers={"Authorization": "Bearer not-a-real-token"})

    assert response.status_code == 401
    assert "test.user@example.com" not in response.text


def test_listing_users_with_a_valid_token_succeeds(client, auth_headers):
    response = client.get("/users", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["limit"] == 50
    assert body["offset"] == 0
    assert len(body["users"]) == 1


def test_user_listing_never_includes_password_data(client, auth_headers):
    response = client.get("/users", headers=auth_headers)

    for user in response.json()["users"]:
        assert not PASSWORD_FIELDS & set(user)


def test_user_listing_is_paginated(client, auth_headers):
    for index in range(4):
        client.post(
            "/users",
            json={
                "name": f"User {index}",
                "email": f"user{index}@example.com",
                "password": "a-good-password",
            },
        )

    first = client.get("/users?limit=2&offset=0", headers=auth_headers).json()
    second = client.get("/users?limit=2&offset=2", headers=auth_headers).json()

    assert len(first["users"]) == 2
    assert len(second["users"]) == 2
    # Different pages must not overlap.
    assert {u["id"] for u in first["users"]}.isdisjoint({u["id"] for u in second["users"]})


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "limit=-1", "offset=-1"])
def test_pagination_bounds_are_enforced(client, auth_headers, query):
    # An unbounded limit would let one request try to load the whole table.
    assert client.get(f"/users?{query}", headers=auth_headers).status_code == 422


# ------------------------------------------------------------------ login


def test_login_with_correct_credentials_returns_a_bearer_token(client, registered_user):
    response = client.post(
        "/login",
        json={"email": registered_user["email"], "password": registered_user["password"]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"].count(".") == 2  # header.payload.signature


def test_login_does_not_require_a_name_field(client, registered_user):
    """/login used to reuse the account-creation model, so callers had to send a
    `name` that was then ignored. A login body is email and password only."""
    response = client.post(
        "/login",
        json={"email": registered_user["email"], "password": registered_user["password"]},
    )

    assert response.status_code == 200


def test_unknown_email_and_wrong_password_are_indistinguishable(client, registered_user):
    """The user-enumeration fix, and the most important test in this file.

    This endpoint previously answered 404 "User not found" for an unregistered
    address and 401 "Invalid password" for a real one. That difference lets
    anybody submit a list of email addresses and learn which have accounts here,
    which is the first step of a credential-stuffing attack.

    Both responses must be identical - status and body.
    """
    unknown = client.post(
        "/login", json={"email": "nobody@example.com", "password": "some-password"}
    )
    wrong_password = client.post(
        "/login", json={"email": registered_user["email"], "password": "some-password"}
    )

    assert unknown.status_code == 401
    assert wrong_password.status_code == 401
    assert unknown.json() == wrong_password.json()
    assert unknown.json()["detail"] == "Invalid email or password"


def test_password_is_verified_even_when_the_email_is_unknown(client, monkeypatch):
    """The timing half of the same leak, tested deterministically.

    bcrypt is intentionally slow, so returning early for an unknown email makes
    that case measurably faster and leaks exactly what the identical error
    message hides. The fix verifies against a throwaway hash instead of
    returning early.

    Rather than timing anything - which is flaky - this asserts the mechanism:
    verify_password must still be called when no account matches.
    """
    calls = []
    import app.routes.users as users_module

    real_verify = users_module.verify_password

    def counting_verify(plain, hashed):
        calls.append(hashed)
        return real_verify(plain, hashed)

    monkeypatch.setattr(users_module, "verify_password", counting_verify)

    response = client.post(
        "/login", json={"email": "nobody@example.com", "password": "some-password"}
    )

    assert response.status_code == 401
    assert len(calls) == 1, "verify_password was skipped, so the timing leak is back"
    assert calls[0] == users_module._TIMING_EQUALIZER_HASH


@pytest.mark.slow
def test_both_login_failures_take_a_similar_amount_of_time(client, registered_user):
    """Belt and braces over the deterministic test above.

    Timing assertions are inherently noisy, so the bound is deliberately loose:
    a genuine short-circuit shows up as roughly 0ms against bcrypt's ~100ms,
    which is far outside a factor of five.
    """

    def measure(email: str) -> float:
        start = time.perf_counter()
        client.post("/login", json={"email": email, "password": "some-password"})
        return time.perf_counter() - start

    unknown = min(measure("nobody@example.com") for _ in range(3))
    known = min(measure(registered_user["email"]) for _ in range(3))

    ratio = max(unknown, known) / min(unknown, known)
    assert ratio < 5, f"timing differs by {ratio:.1f}x, which leaks account existence"


# -------------------------------------------------------------------- /me


def test_me_returns_the_account_owning_the_token(client, registered_user, auth_headers):
    response = client.get("/me", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "id": registered_user["id"],
        "name": registered_user["name"],
        "email": registered_user["email"],
    }


def test_me_returns_the_token_owner_and_not_another_account(client, registered_user):
    """The authorization property: identity comes from inside the verified token,
    never from anything the caller supplies, so one user cannot read another."""
    other = client.post(
        "/users",
        json={"name": "Someone Else", "email": "other@example.com", "password": "another-password"},
    ).json()

    token = client.post(
        "/login", json={"email": "other@example.com", "password": "another-password"}
    ).json()["access_token"]

    response = client.get("/me", headers={"Authorization": f"Bearer {token}"})

    assert response.json()["id"] == other["id"]
    assert response.json()["email"] == "other@example.com"


def test_me_without_a_token_is_rejected(client):
    assert client.get("/me").status_code in (401, 403)


def test_me_with_an_expired_token_is_rejected(client, registered_user):
    expired = create_access_token(subject=registered_user["email"], expires_minutes=-1)

    response = client.get("/me", headers={"Authorization": f"Bearer {expired}"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Token has expired"


def test_me_with_a_token_signed_by_someone_else_is_rejected(client, registered_user):
    """A token with a valid shape but the wrong signing key must not be accepted,
    or anyone could mint their own."""
    import jwt

    forged = jwt.encode(
        {"sub": registered_user["email"], "exp": 9999999999},
        "not-the-real-secret",
        algorithm="HS256",
    )

    response = client.get("/me", headers={"Authorization": f"Bearer {forged}"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid token"


def test_me_for_a_deleted_account_returns_404(client, registered_user, auth_headers):
    """A validly signed token whose subject no longer exists."""
    from app.database import get_cursor

    with get_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE email = %s", (registered_user["email"],))

    response = client.get("/me", headers=auth_headers)

    assert response.status_code == 404
